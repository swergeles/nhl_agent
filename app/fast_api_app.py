# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""FastAPI serving application exposing ADK, A2A, health, and pre-game blurb routes."""

from __future__ import annotations

import contextlib
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any

from a2a.server.tasks import InMemoryTaskStore
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from google.adk.cli.fast_api import get_fast_api_app
from google.adk.runners import Runner
from google.genai import types

from app.agents.gates import (
    _extract_blurb_text,
    _parse_mapping_payload,
    _resolve_next_game_summary,
)
from app.app_utils import services
from app.app_utils.a2a import attach_a2a_routes
from app.clients.nhl_api import close_nhl_client
from app.config.models import FAST_MODEL, REASONING_MODEL
from app.config.settings import get_settings
from app.formatting.broadcasts import format_broadcasts
from app.formatting.templates import (
    build_location_str,
    get_output_filenames,
    render_game_day_full,
    render_game_day_header,
    render_off_day_text,
    resolve_team_names,
)
from app.formatting.timezone import (
    format_et_date,
    format_et_time,
    parse_utc_to_et,
    today_et,
)
from app.observability.logging import configure_logging, get_logger
from app.observability.tracing import (
    configure_tracing,
    get_current_trace_id,
    get_tracer,
)
from app.plugins.memory_consolidation_plugin import AsyncMemoryConsolidationPlugin
from app.schemas.api import PregameBlurbRequest, PregameBlurbResponse

load_dotenv(override=False)
services.register_services()

_SETTINGS = get_settings()
_LOGGER = get_logger(__name__)

allow_origins = (
    os.getenv("ALLOW_ORIGINS", "").split(",") if os.getenv("ALLOW_ORIGINS") else None
)
otel_to_cloud = not _SETTINGS.local_test_mode

# Cloud Run marks about one request every 10 s per instance as sampled
# (https://cloud.google.com/run/docs/trace), and a load balancer or caller can do
# the same on GKE. The default sampler follows that flag and drops every span of
# the other requests, so record a trace for each request.
os.environ.setdefault("OTEL_TRACES_SAMPLER", "always_on")

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _create_shared_runner() -> tuple[Runner, Any, Any]:
    from app.agent import app as adk_app
    from app.agent import root_agent

    runner = Runner(
        app=adk_app,
        session_service=services.get_session_service(),
        artifact_service=services.get_artifact_service(),
        memory_service=services.get_memory_service(),
        auto_create_session=True,
    )
    return runner, adk_app, root_agent


def _create_pregame_blurb_runner() -> tuple[Runner, Any]:
    """Build a direct Runner rooted at ``pregame_blurb_pipeline``.

    Avoids spending an extra ``REASONING_MODEL`` coordinator transfer turn on
    ``POST /api/v1/pregame-blurb`` while preserving all default plugins,
    sessions, artifacts, and memory services.
    """
    from app.agent import build_app
    from app.agents.pipeline import build_pregame_blurb_pipeline

    blurb_app = build_app(root=build_pregame_blurb_pipeline(), name="app")
    runner = Runner(
        app=blurb_app,
        session_service=services.get_session_service(),
        artifact_service=services.get_artifact_service(),
        memory_service=services.get_memory_service(),
        auto_create_session=True,
    )
    return runner, blurb_app


def _get_or_create_runner(fastapi_app: FastAPI) -> tuple[Runner, str]:
    runner: Runner | None = getattr(fastapi_app.state, "runner", None)
    app_name: str | None = getattr(fastapi_app.state, "agent_app_name", None)
    if runner is not None and app_name:
        return runner, app_name

    runner, adk_app, _ = _create_shared_runner()
    fastapi_app.state.runner = runner
    fastapi_app.state.adk_app = adk_app
    fastapi_app.state.agent_app_name = adk_app.name
    return runner, adk_app.name


def _get_or_create_blurb_runner(fastapi_app: FastAPI) -> tuple[Runner, str]:
    runner: Runner | None = getattr(fastapi_app.state, "blurb_runner", None)
    app_name: str | None = getattr(fastapi_app.state, "agent_app_name", None)
    if runner is not None and app_name:
        return runner, app_name

    runner, blurb_app = _create_pregame_blurb_runner()
    fastapi_app.state.blurb_runner = runner
    fastapi_app.state.blurb_adk_app = blurb_app
    fastapi_app.state.agent_app_name = blurb_app.name
    return runner, blurb_app.name


async def _drain_async_memory_plugins(*adk_apps: Any) -> None:
    seen: set[int] = set()
    for adk_app in adk_apps:
        plugins = getattr(adk_app, "plugins", None) or []
        for plugin in plugins:
            if (
                isinstance(plugin, AsyncMemoryConsolidationPlugin)
                and id(plugin) not in seen
            ):
                seen.add(id(plugin))
                await plugin.drain_pending_tasks()


@contextlib.asynccontextmanager
async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
    """Initialize logging, tracing, shared Runner, A2A routes, and drain on shutdown."""
    configure_logging()
    configure_tracing()

    runner, adk_app, root_agent = _create_shared_runner()
    blurb_runner, blurb_adk_app = _create_pregame_blurb_runner()
    fastapi_app.state.runner = runner
    fastapi_app.state.adk_app = adk_app
    fastapi_app.state.blurb_runner = blurb_runner
    fastapi_app.state.blurb_adk_app = blurb_adk_app
    fastapi_app.state.agent_app_name = adk_app.name

    if not getattr(fastapi_app.state, "a2a_routes_attached", False):
        await attach_a2a_routes(
            fastapi_app,
            agent=root_agent,
            runner=runner,
            task_store=InMemoryTaskStore(),
            rpc_path=f"/a2a/{adk_app.name}",
        )
        fastapi_app.state.a2a_routes_attached = True

    try:
        yield
    finally:
        await _drain_async_memory_plugins(adk_app, blurb_adk_app)
        await close_nhl_client()


app: FastAPI = get_fast_api_app(
    agents_dir=AGENT_DIR,
    web=True,
    artifact_service_uri=services.ARTIFACT_SERVICE_URI,
    allow_origins=allow_origins,
    session_service_uri=services.SESSION_SERVICE_URI,
    memory_service_uri=services.MEMORY_SERVICE_URI,
    otel_to_cloud=otel_to_cloud,
    lifespan=lifespan,
)
app.title = "nhl-pregame-blurb-agent"
app.description = (
    "NHL Pre-Game Blurb multi-agent API serving ADK, A2A, and read-only "
    "dispatched pre-game blurb generation."
)


def _extract_event_text(event: Any) -> str:
    content = getattr(event, "content", None)
    parts = getattr(content, "parts", None) or []
    texts = [part.text for part in parts if getattr(part, "text", None)]
    return "\n".join(texts).strip()


def _render_header_from_schedule(
    schedule: dict[str, Any],
    team_abbrev: str,
) -> str | None:
    game = _parse_mapping_payload(schedule.get("game"))
    if not game:
        return None
    start_time_utc = game.get("start_time_utc") or game.get("startTimeUTC")
    is_home = game.get("is_home_for_target")
    if is_home is None:
        is_home = game.get("is_home")
    opponent = _parse_mapping_payload(game.get("opponent")) or {}
    opponent_name = str(
        opponent.get("full_name")
        or opponent.get("common_name")
        or opponent.get("abbrev")
        or ""
    ).strip()

    if not isinstance(start_time_utc, str) or is_home is None or not opponent_name:
        return None

    try:
        dt_et = parse_utc_to_et(start_time_utc)
    except ValueError:
        return None

    raw_broadcasts = game.get("tv_broadcasts") or []
    networks: list[str] = []
    if isinstance(raw_broadcasts, list):
        for item in raw_broadcasts:
            if isinstance(item, dict) and item.get("network"):
                networks.append(str(item["network"]))
            elif isinstance(item, str) and item.strip():
                networks.append(item.strip())

    common_name = (
        str(schedule.get("team_common_name") or "").strip()
        or resolve_team_names(team_abbrev)[0]
    )
    return render_game_day_header(
        team_common_name=common_name,
        formatted_date=format_et_date(dt_et),
        tv_line=format_broadcasts(networks, team_abbrev=team_abbrev),
        formatted_time=format_et_time(dt_et),
        location_str=build_location_str(bool(is_home), opponent_name),
    )


def _extract_game_id(schedule: dict[str, Any] | None) -> int | None:
    if not schedule:
        return None
    game = _parse_mapping_payload(schedule.get("game"))
    if not game:
        return None
    raw_id = game.get("game_id")
    if isinstance(raw_id, bool):
        return None
    try:
        parsed = int(raw_id)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _build_pregame_blurb_response(
    *,
    team_abbrev: str,
    requested_date: str,
    state: dict[str, Any],
    final_event_text: str,
    session_id: str,
    trace_id: str,
) -> PregameBlurbResponse:
    schedule = _parse_mapping_payload(
        state.get("resolved_schedule")
    ) or _parse_mapping_payload(state.get("schedule_result"))
    formatted_header = _parse_mapping_payload(state.get("formatted_header"))

    game_date = requested_date
    if schedule and isinstance(schedule.get("target_date"), str):
        game_date = schedule["target_date"]
    elif formatted_header and isinstance(formatted_header.get("game_date"), str):
        game_date = formatted_header["game_date"]

    has_game_state = state.get("has_game")
    if isinstance(has_game_state, bool):
        has_game = has_game_state
    elif schedule is not None and "has_game" in schedule:
        has_game = bool(schedule["has_game"])
    elif formatted_header is not None and "has_game" in formatted_header:
        has_game = bool(formatted_header["has_game"])
    else:
        lowered = final_event_text.lower()
        has_game = not (
            lowered.startswith("no ") and "game scheduled for today" in lowered
        )

    if not has_game:
        off_day_text = (
            str(state.get("final_formatted_text") or "").strip()
            or str(state.get("final_output") or "").strip()
            or final_event_text.strip()
        )
        if not off_day_text:
            team_full_name = (
                str((schedule or {}).get("team_full_name") or "").strip()
                or resolve_team_names(team_abbrev)[1]
            )
            next_summary = _resolve_next_game_summary((schedule or {}).get("next_game"))
            off_day_text = render_off_day_text(team_full_name, next_summary)

        return PregameBlurbResponse(
            game_date=game_date,
            team_abbrev=team_abbrev,
            has_game=False,
            game_id=None,
            formatted_text=off_day_text,
            blurb="",
            archive_filename=None,
            session_id=session_id,
            trace_id=trace_id,
        )

    game_id = _extract_game_id(schedule)
    header_text = str((formatted_header or {}).get("header_text") or "").strip() or (
        _render_header_from_schedule(schedule, team_abbrev) if schedule else None
    )

    blurb = (
        str(state.get("approved_blurb") or "").strip()
        or str(state.get("final_blurb") or "").strip()
        or _extract_blurb_text(state.get("draft_blurb"))
    )

    if not blurb and final_event_text:
        if "\n\n" in final_event_text:
            blurb = final_event_text.split("\n\n", 1)[1].strip()
        elif not final_event_text.startswith("Today's "):
            blurb = final_event_text.strip()

    if header_text and blurb:
        formatted_text = render_game_day_full(header_text, blurb)
    elif final_event_text:
        formatted_text = final_event_text.strip()
    elif header_text:
        formatted_text = header_text
    else:
        formatted_text = blurb or f"No pre-game blurb generated for {team_abbrev}."

    _, archive_filename = get_output_filenames(team_abbrev, game_date, True)
    return PregameBlurbResponse(
        game_date=game_date,
        team_abbrev=team_abbrev,
        has_game=True,
        game_id=game_id,
        formatted_text=formatted_text,
        blurb=blurb,
        archive_filename=archive_filename,
        session_id=session_id,
        trace_id=trace_id,
    )


@app.get("/health")
@app.get("/healthz")
async def healthz() -> dict[str, str]:
    """Lightweight liveness/readiness endpoint that never invokes an LLM."""
    settings = get_settings()
    return {
        "status": "ok",
        "service": settings.otel_service_name,
        "fast_model": FAST_MODEL,
        "reasoning_model": REASONING_MODEL,
    }


@app.post("/api/v1/pregame-blurb", response_model=PregameBlurbResponse)
async def generate_pregame_blurb(
    request: PregameBlurbRequest,
) -> PregameBlurbResponse:
    """Run the read-only pre-game blurb pipeline and return structured JSON."""
    configure_tracing()
    resolved_date = request.target_date or today_et()
    request_token = uuid.uuid4().hex[:12]
    user_id = f"pregame-blurb-dispatcher-{request_token}"

    with get_tracer(__name__).start_as_current_span(
        "api.pregame_blurb",
        attributes={
            "nhl.team_abbrev": request.team_abbrev,
            "nhl.target_date": resolved_date,
            "nhl.blurb_tone": request.blurb_tone,
            "nhl.read_only_mode": True,
        },
    ):
        trace_id = get_current_trace_id()
        runner, app_name = _get_or_create_blurb_runner(app)

        initial_state: dict[str, Any] = {
            "read_only_mode": True,
            "requested_team_abbrev": request.team_abbrev,
            "requested_target_date": resolved_date,
            "user:preferred_team": request.team_abbrev,
            "user:blurb_tone": request.blurb_tone,
        }
        session_id = f"blurb-{request_token}"
        session = await runner.session_service.create_session(
            app_name=app_name,
            user_id=user_id,
            state=initial_state,
            session_id=session_id,
        )

        prompt = (
            f"Generate the NHL pre-game blurb in read-only mode for team "
            f"{request.team_abbrev} on {resolved_date} "
            f"(America/New_York) using the {request.blurb_tone} tone. "
            f"Do not write or publish files to disk."
        )
        new_message = types.Content(
            role="user",
            parts=[types.Part.from_text(text=prompt)],
        )

        _LOGGER.info(
            "pregame_blurb_dispatch_started",
            team_abbrev=request.team_abbrev,
            target_date=resolved_date,
            blurb_tone=request.blurb_tone,
            session_id=session.id,
            trace_id=trace_id,
        )

        final_text = ""
        try:
            async for event in runner.run_async(
                user_id=user_id,
                session_id=session.id,
                new_message=new_message,
            ):
                event_text = _extract_event_text(event)
                if event_text:
                    final_text = event_text
        except Exception as exc:
            _LOGGER.error(
                "pregame_blurb_dispatch_failed",
                team_abbrev=request.team_abbrev,
                target_date=resolved_date,
                session_id=session.id,
                error_class=type(exc).__name__,
                trace_id=trace_id,
            )
            raise HTTPException(
                status_code=502,
                detail=(
                    f"Pre-game blurb pipeline failed ({type(exc).__name__}); "
                    "check Cloud Logging with the returned trace context."
                ),
            ) from exc

        updated_session = await runner.session_service.get_session(
            app_name=app_name,
            user_id=user_id,
            session_id=session.id,
        )
        final_state = dict(
            (updated_session.state if updated_session is not None else session.state)
            or {}
        )

        response = _build_pregame_blurb_response(
            team_abbrev=request.team_abbrev,
            requested_date=resolved_date,
            state=final_state,
            final_event_text=final_text,
            session_id=session.id,
            trace_id=trace_id,
        )

        _LOGGER.info(
            "pregame_blurb_dispatch_completed",
            team_abbrev=response.team_abbrev,
            game_date=response.game_date,
            has_game=response.has_game,
            game_id=response.game_id,
            archive_filename=response.archive_filename,
            session_id=response.session_id,
            trace_id=response.trace_id,
        )
        return response


# Main execution
if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
