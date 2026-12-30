"""Offline integration tests for FastAPI health, A2A agent card, lifespan, and pre-game blurb API."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from google.adk.events import Event
from google.adk.sessions.in_memory_session_service import InMemorySessionService
from google.genai import types

from app import fast_api_app
from app.config.models import FAST_MODEL, REASONING_MODEL
from app.fast_api_app import app as fastapi_app
from app.fast_api_app import lifespan
from app.observability.tracing import ZERO_TRACE_ID


class _FakeBlurbRunner:
    """Offline Runner stub capturing initial session state and injecting deterministic outputs."""

    def __init__(
        self,
        *,
        app_name: str,
        state_updates: dict[str, Any],
        final_text: str,
    ) -> None:
        self.app_name = app_name
        self.session_service = InMemorySessionService()
        self._state_updates = state_updates
        self._final_text = final_text
        self.observed_initial_states: list[dict[str, Any]] = []

    async def run_async(
        self,
        *,
        user_id: str,
        session_id: str,
        new_message: types.Content,
    ) -> AsyncGenerator[Event, None]:
        _ = new_message
        session = await self.session_service.get_session(
            app_name=self.app_name,
            user_id=user_id,
            session_id=session_id,
        )
        assert session is not None
        self.observed_initial_states.append(dict(session.state))

        # Mutate stored session state in-place inside InMemorySessionService
        stored = self.session_service.sessions[self.app_name][user_id][session_id]
        stored.state.update(self._state_updates)

        yield Event(
            invocation_id="inv-fake-1",
            author="blurb_publisher_agent",
            content=types.Content(
                role="model",
                parts=[types.Part.from_text(text=self._final_text)],
            ),
        )


class TestFastApiHealthA2aAndLifespan:
    """Verify /healthz, A2A agent card, and FastAPI lifespan startup & shutdown."""

    async def test_healthz_a2a_agent_card_and_lifespan_shutdown(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        drain_spy = AsyncMock()
        close_spy = AsyncMock()
        monkeypatch.setattr(fast_api_app, "_drain_async_memory_plugins", drain_spy)
        monkeypatch.setattr(fast_api_app, "close_nhl_client", close_spy)

        async with lifespan(fastapi_app):
            transport = httpx.ASGITransport(app=fastapi_app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                health_resp = await client.get("/healthz")
                assert health_resp.status_code == 200
                health_body = health_resp.json()
                assert health_body["status"] == "ok"
                assert health_body["fast_model"] == FAST_MODEL
                assert health_body["reasoning_model"] == REASONING_MODEL

                card_resp = await client.get("/a2a/app/.well-known/agent-card.json")
                assert card_resp.status_code == 200
                card_body = card_resp.json()
                assert card_body["name"] == "nhl_pregame_coordinator"

                assert fastapi_app.state.adk_app.root_agent.name == (
                    "nhl_pregame_coordinator"
                )
                assert fastapi_app.state.blurb_adk_app.root_agent.name == (
                    "pregame_blurb_pipeline"
                )
                assert fastapi_app.state.blurb_runner is not fastapi_app.state.runner

        drain_spy.assert_awaited_once()
        close_spy.assert_awaited_once()


class TestPregameBlurbEndpoint:
    """Verify POST /api/v1/pregame-blurb validation, game-day, and off-day JSON responses."""

    @pytest.mark.parametrize(
        "bad_payload",
        [
            {"team_abbrev": "1234"},
            {"team_abbrev": "WS"},
            {"team_abbrev": "WSH", "target_date": "2026-02-30"},
            {"team_abbrev": "WSH", "target_date": "12/21/2026"},
            {"team_abbrev": "WSH", "blurb_tone": "invalid_tone"},
            {"team_abbrev": "WSH", "unexpected_field": True},
        ],
    )
    async def test_invalid_request_returns_422(
        self, bad_payload: dict[str, Any]
    ) -> None:
        transport = httpx.ASGITransport(app=fastapi_app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            resp = await client.post("/api/v1/pregame-blurb", json=bad_payload)
        assert resp.status_code == 422

    async def test_game_day_dispatch_sets_read_only_mode_and_returns_exact_schema(
        self,
    ) -> None:
        header_text = (
            "Today's Capitals Game:\n"
            "Mon. Dec. 21\n"
            " TV: ESPN+/Hulu (Monumental), NHL Network, ESPN+\n"
            " Time: 2:00 PM ET\n"
            " Away @ Toronto Maple Leafs"
        )
        blurb_text = (
            "Washington visits Toronto carrying a 7-2-1 record over its last ten games. "
            "Alex Ovechkin brings a three-game goal streak while Charlie Lindgren owns a .921 save percentage. "
            "Watch special teams closely after both clubs converted on the power play earlier this month."
        )
        full_text = f"{header_text}\n\n{blurb_text}"

        fake_runner = _FakeBlurbRunner(
            app_name="app",
            state_updates={
                "has_game": True,
                "resolved_schedule": {
                    "status": "ok",
                    "team_abbrev": "WSH",
                    "team_common_name": "Capitals",
                    "team_full_name": "Washington Capitals",
                    "target_date": "2026-12-21",
                    "has_game": True,
                    "game": {
                        "game_id": 2026020585,
                        "game_date": "2026-12-21",
                        "start_time_utc": "2026-12-21T19:00:00Z",
                        "is_home_for_target": False,
                        "opponent": {"full_name": "Toronto Maple Leafs"},
                    },
                },
                "formatted_header": {
                    "status": "ok",
                    "game_date": "2026-12-21",
                    "has_game": True,
                    "header_text": header_text,
                },
                "approved_blurb": blurb_text,
                "final_output": full_text,
            },
            final_text=full_text,
        )

        prev_runner = getattr(fastapi_app.state, "blurb_runner", None)
        prev_app_name = getattr(fastapi_app.state, "agent_app_name", None)
        fastapi_app.state.blurb_runner = fake_runner
        fastapi_app.state.agent_app_name = "app"
        try:
            transport = httpx.ASGITransport(app=fastapi_app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                resp = await client.post(
                    "/api/v1/pregame-blurb",
                    json={"team_abbrev": "wsh", "target_date": "2026-12-21"},
                )
        finally:
            fastapi_app.state.blurb_runner = prev_runner
            fastapi_app.state.agent_app_name = prev_app_name

        assert resp.status_code == 200
        body = resp.json()
        assert body["game_date"] == "2026-12-21"
        assert body["team_abbrev"] == "WSH"
        assert body["has_game"] is True
        assert body["game_id"] == 2026020585
        assert body["formatted_text"] == full_text
        assert body["blurb"] == blurb_text
        assert body["archive_filename"] == "2026-12-21_WSH.txt"
        assert body["session_id"].startswith("blurb-")
        assert body["trace_id"]
        assert body["trace_id"] != ZERO_TRACE_ID

        assert len(fake_runner.observed_initial_states) == 1
        assert fake_runner.observed_initial_states[0]["read_only_mode"] is True

    async def test_off_day_dispatch_returns_exact_off_day_response(self) -> None:
        off_day_text = (
            "No Washington Capitals game scheduled for today, unfortunately.\n"
            "Next game: Sat. Dec. 26 at 8:00 PM ET (Home vs Columbus Blue Jackets)"
        )
        fake_runner = _FakeBlurbRunner(
            app_name="app",
            state_updates={
                "has_game": False,
                "skip_game_day_stages": True,
                "resolved_schedule": {
                    "status": "ok",
                    "team_abbrev": "WSH",
                    "team_common_name": "Capitals",
                    "team_full_name": "Washington Capitals",
                    "target_date": "2026-12-22",
                    "has_game": False,
                    "game": None,
                },
                "final_formatted_text": off_day_text,
                "final_output": off_day_text,
                "final_blurb": "",
            },
            final_text=off_day_text,
        )

        prev_runner = getattr(fastapi_app.state, "blurb_runner", None)
        prev_app_name = getattr(fastapi_app.state, "agent_app_name", None)
        fastapi_app.state.blurb_runner = fake_runner
        fastapi_app.state.agent_app_name = "app"
        try:
            transport = httpx.ASGITransport(app=fastapi_app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                resp = await client.post(
                    "/api/v1/pregame-blurb",
                    json={"team_abbrev": "WSH", "target_date": "2026-12-22"},
                )
        finally:
            fastapi_app.state.blurb_runner = prev_runner
            fastapi_app.state.agent_app_name = prev_app_name

        assert resp.status_code == 200
        body = resp.json()
        assert body["game_date"] == "2026-12-22"
        assert body["team_abbrev"] == "WSH"
        assert body["has_game"] is False
        assert body["game_id"] is None
        assert body["blurb"] == ""
        assert body["archive_filename"] is None
        assert body["formatted_text"] == off_day_text
        assert body["trace_id"]
        assert body["trace_id"] != ZERO_TRACE_ID
        assert fake_runner.observed_initial_states[0]["read_only_mode"] is True
