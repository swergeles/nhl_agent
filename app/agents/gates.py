"""Deterministic ADK BaseAgent pipeline gates and conditional stage wrappers."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import Any

from google.adk.agents import BaseAgent, InvocationContext
from google.adk.events import Event, EventActions
from google.genai import types
from pydantic import BaseModel

from app.formatting.sentences import validate_blurb_constraints
from app.formatting.templates import (
    format_next_game_summary,
    render_off_day_text,
    resolve_team_names,
)
from app.observability.logging import get_logger

_LOGGER = get_logger(__name__)


def _strip_json_fences(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            return "\n".join(lines[1:-1]).strip()
    return cleaned


def _parse_mapping_payload(value: Any) -> dict[str, Any] | None:
    """Safely coerce a Pydantic model, dict, or JSON string into a dict."""
    if value is None:
        return None
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        cleaned = _strip_json_fences(value)
        if not cleaned:
            return None
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            return None
        if isinstance(parsed, dict):
            return parsed
    return None


def _extract_blurb_text(value: Any) -> str:
    """Extract the plain blurb paragraph from ``GameBlurbOutput``, dict, JSON, or str."""
    parsed = _parse_mapping_payload(value)
    if parsed is not None:
        blurb = parsed.get("blurb")
        if isinstance(blurb, str):
            return blurb.strip()
    if isinstance(value, str):
        return _strip_json_fences(value)
    return ""


def _resolve_next_game_summary(next_game: Any) -> str | None:
    """Build ``Sat. Dec. 26 at 8:00 PM ET (Home vs ...)`` from a ``ScheduledGame`` payload."""
    game_dict = _parse_mapping_payload(next_game)
    if not game_dict:
        return None

    start_time_utc = game_dict.get("start_time_utc") or game_dict.get("startTimeUTC")
    is_home = game_dict.get("is_home_for_target")
    if is_home is None:
        is_home = game_dict.get("is_home")

    opponent_raw = game_dict.get("opponent")
    opponent_name = ""
    if isinstance(opponent_raw, dict):
        opponent_name = str(
            opponent_raw.get("full_name")
            or opponent_raw.get("common_name")
            or opponent_raw.get("abbrev")
            or ""
        ).strip()
    elif isinstance(opponent_raw, str):
        opponent_name = opponent_raw.strip()

    if (
        not isinstance(start_time_utc, str)
        or not start_time_utc.strip()
        or is_home is None
        or not opponent_name
    ):
        return None

    try:
        return format_next_game_summary(
            start_time_utc=start_time_utc.strip(),
            is_home=bool(is_home),
            opponent_full_name=opponent_name,
        )
    except ValueError:
        return None


def _apply_state_delta(ctx: InvocationContext, state_delta: dict[str, Any]) -> None:
    """Apply state updates directly on the live session state in addition to EventActions."""
    state = getattr(getattr(ctx, "session", None), "state", None)
    if state is not None:
        for key, val in state_delta.items():
            state[key] = val


class OffDayGateAgent(BaseAgent):
    """Deterministic gate that short-circuits game-day stages on NHL off-days.

    Inspects ``session.state["resolved_schedule"]`` (written by
    ``fetch_team_weekly_schedule`` / ``ObservabilityPlugin``) with fallback to
    ``session.state["schedule_result"]``. On off-days, renders the exact
    off-day notice, sets ``skip_game_day_stages = True``, and emits the final
    response event so zero downstream research/writer/critic LLM calls execute.
    """

    def __init__(
        self,
        *,
        name: str = "off_day_gate_agent",
        description: str = (
            "Deterministically evaluates schedule resolution and short-circuits "
            "game-day research, writing, and publishing on off-days."
        ),
    ) -> None:
        super().__init__(name=name, description=description)

    async def _run_async_impl(
        self, ctx: InvocationContext
    ) -> AsyncGenerator[Event, None]:
        state = ctx.session.state if ctx.session is not None else {}

        # Prefer deterministic tool-captured schedule, fall back to agent output_key.
        schedule_payload = _parse_mapping_payload(
            state.get("resolved_schedule")
        ) or _parse_mapping_payload(state.get("schedule_result"))

        if schedule_payload is None:
            # No structured schedule payload found; default safely to off-day text.
            fallback_team = str(
                state.get("requested_team_abbrev")
                or state.get("user:preferred_team")
                or "WSH"
            ).upper()
            _, team_full_name = resolve_team_names(fallback_team)
            off_day_text = render_off_day_text(team_full_name, None)
            state_delta: dict[str, Any] = {
                "skip_game_day_stages": True,
                "has_game": False,
                "final_output": off_day_text,
                "final_formatted_text": off_day_text,
                "final_blurb": "",
            }
            _apply_state_delta(ctx, state_delta)
            _LOGGER.warning(
                "off_day_gate_missing_schedule_payload",
                agent_name=self.name,
                fallback_team=fallback_team,
            )
            yield Event(
                invocation_id=ctx.invocation_id,
                author=self.name,
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=off_day_text)],
                ),
                actions=EventActions(state_delta=state_delta),
            )
            return

        has_game_raw = schedule_payload.get("has_game")
        game_obj = schedule_payload.get("game")
        has_game = bool(has_game_raw) and (
            game_obj is not None if "game" in schedule_payload else True
        )

        if not has_game:
            team_abbrev = str(
                schedule_payload.get("team_abbrev")
                or state.get("requested_team_abbrev")
                or state.get("user:preferred_team")
                or "WSH"
            ).upper()
            team_full_name = (
                str(schedule_payload.get("team_full_name") or "").strip()
                or resolve_team_names(team_abbrev)[1]
            )
            next_summary = _resolve_next_game_summary(schedule_payload.get("next_game"))
            off_day_text = render_off_day_text(team_full_name, next_summary)

            state_delta = {
                "skip_game_day_stages": True,
                "has_game": False,
                "final_output": off_day_text,
                "final_formatted_text": off_day_text,
                "final_blurb": "",
            }
            _apply_state_delta(ctx, state_delta)
            _LOGGER.info(
                "off_day_gate_short_circuit",
                agent_name=self.name,
                team_abbrev=team_abbrev,
                has_next_game=next_summary is not None,
            )
            yield Event(
                invocation_id=ctx.invocation_id,
                author=self.name,
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=off_day_text)],
                ),
                actions=EventActions(state_delta=state_delta),
            )
            return

        state_delta = {
            "skip_game_day_stages": False,
            "has_game": True,
        }
        _apply_state_delta(ctx, state_delta)
        _LOGGER.info(
            "off_day_gate_game_day_proceed",
            agent_name=self.name,
            team_abbrev=schedule_payload.get("team_abbrev"),
            game_id=game_obj.get("game_id") if isinstance(game_obj, dict) else None,
        )
        yield Event(
            invocation_id=ctx.invocation_id,
            author=self.name,
            actions=EventActions(state_delta=state_delta),
        )


class ConditionalStageAgent(BaseAgent):
    """Deterministic wrapper that skips its wrapped sub-agent when a skip flag is True."""

    skip_state_key: str = "skip_game_day_stages"

    async def _run_async_impl(
        self, ctx: InvocationContext
    ) -> AsyncGenerator[Event, None]:
        state = ctx.session.state if ctx.session is not None else {}
        if bool(state.get(self.skip_state_key, False)):
            _LOGGER.info(
                "conditional_stage_skipped",
                agent_name=self.name,
                skip_state_key=self.skip_state_key,
            )
            return

        for sub_agent in self.sub_agents:
            async for event in sub_agent.run_async(ctx):
                yield event


# Alias matching architecture documentation naming.
ConditionalSkipAgent = ConditionalStageAgent


class CriticExitGateAgent(BaseAgent):
    """Deterministic exit gate for ``blurb_draft_and_review_loop``.

    Combines ``blurb_critic_agent``'s ``SelfEvalVerdict`` with deterministic
    3-5 sentence and forbidden-content validation. Escalates to exit the
    ``LoopAgent`` early when all checks pass; otherwise writes concrete
    ``revision_feedback`` for the next iteration (and preserves the best
    available draft on the final iteration so downstream publishing never fails).
    """

    max_iterations: int = 2
    min_sentences: int = 3
    max_sentences: int = 5

    def __init__(
        self,
        *,
        name: str = "critic_exit_gate_agent",
        max_iterations: int = 2,
        min_sentences: int = 3,
        max_sentences: int = 5,
        description: str = (
            "Deterministically checks critic approval, grounding, sentence count "
            "(3-5 sentences), and policy guardrails before exiting the review loop."
        ),
    ) -> None:
        super().__init__(
            name=name,
            description=description,
            max_iterations=max_iterations,
            min_sentences=min_sentences,
            max_sentences=max_sentences,
        )

    async def _run_async_impl(
        self, ctx: InvocationContext
    ) -> AsyncGenerator[Event, None]:
        state = ctx.session.state if ctx.session is not None else {}
        iteration = int(state.get("_critic_loop_iteration") or 0) + 1

        blurb_text = _extract_blurb_text(state.get("draft_blurb"))
        verdict = _parse_mapping_payload(state.get("critic_verdict")) or {}

        deterministic_violations = (
            validate_blurb_constraints(
                blurb_text,
                min_sentences=self.min_sentences,
                max_sentences=self.max_sentences,
            )
            if blurb_text
            else ["Draft blurb is empty."]
        )

        raw_guardrail_issues = state.get("format_guardrail_issues") or []
        guardrail_issues = (
            [str(item).strip() for item in raw_guardrail_issues if str(item).strip()]
            if isinstance(raw_guardrail_issues, list)
            else []
        )

        critic_approved = bool(verdict.get("approved", False))
        critic_grounded = bool(
            verdict.get("grounded_in_tool_data", verdict.get("grounded", False))
        )
        critic_forbidden = bool(verdict.get("contains_forbidden_content", False))

        all_deterministic_issues: list[str] = list(deterministic_violations)
        for issue in guardrail_issues:
            if issue not in all_deterministic_issues:
                all_deterministic_issues.append(issue)

        passed = (
            bool(blurb_text)
            and critic_approved
            and critic_grounded
            and not critic_forbidden
            and not all_deterministic_issues
        )

        if passed:
            state_delta: dict[str, Any] = {
                "approved_blurb": blurb_text,
                "final_blurb": blurb_text,
                "revision_feedback": "",
                "_critic_loop_iteration": iteration,
                "critic_remaining_warnings": [],
            }
            _apply_state_delta(ctx, state_delta)
            _LOGGER.info(
                "critic_exit_gate_approved",
                agent_name=self.name,
                iteration=iteration,
            )
            yield Event(
                invocation_id=ctx.invocation_id,
                author=self.name,
                actions=EventActions(escalate=True, state_delta=state_delta),
            )
            return

        feedback_parts: list[str] = []
        raw_critic_issues = verdict.get("issues")
        if isinstance(raw_critic_issues, list):
            for item in raw_critic_issues:
                cleaned = str(item).strip()
                if cleaned and cleaned not in feedback_parts:
                    feedback_parts.append(cleaned)

        revision_instructions = str(verdict.get("revision_instructions") or "").strip()
        if revision_instructions and revision_instructions not in feedback_parts:
            feedback_parts.append(revision_instructions)

        if not critic_grounded and verdict:
            msg = "Ensure every stat, record, and player fact is strictly grounded in tool outputs."
            if msg not in feedback_parts:
                feedback_parts.append(msg)

        if critic_forbidden:
            msg = "Remove all betting, gambling, odds, unverified injury, starter, or trade-rumor claims."
            if msg not in feedback_parts:
                feedback_parts.append(msg)

        for issue in all_deterministic_issues:
            if issue not in feedback_parts:
                feedback_parts.append(issue)

        if not feedback_parts:
            feedback_parts.append(
                "Revise the draft to ensure 3 to 5 grounded sentences with zero forbidden content."
            )

        feedback_text = " ".join(feedback_parts)
        state_delta = {
            "revision_feedback": feedback_text,
            "_critic_loop_iteration": iteration,
        }
        if iteration >= self.max_iterations:
            state_delta["approved_blurb"] = blurb_text
            state_delta["final_blurb"] = blurb_text
            state_delta["critic_remaining_warnings"] = feedback_parts

        _apply_state_delta(ctx, state_delta)
        _LOGGER.info(
            "critic_exit_gate_revision_requested",
            agent_name=self.name,
            iteration=iteration,
            max_iterations=self.max_iterations,
            final_iteration=iteration >= self.max_iterations,
            issues_count=len(feedback_parts),
        )
        yield Event(
            invocation_id=ctx.invocation_id,
            author=self.name,
            actions=EventActions(escalate=False, state_delta=state_delta),
        )
