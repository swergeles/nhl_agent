"""Offline integration tests for ADK agent topology, pipeline gates, and HITL confirmation."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
from google.adk.agents import (
    BaseAgent,
    InvocationContext,
    LlmAgent,
    SequentialAgent,
)
from google.adk.apps import App, ResumabilityConfig
from google.adk.apps.app import EventsCompactionConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.events import Event
from google.adk.flows.llm_flows.functions import REQUEST_CONFIRMATION_FUNCTION_CALL_NAME
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import Runner
from google.adk.sessions.in_memory_session_service import InMemorySessionService
from google.adk.tools.preload_memory_tool import PreloadMemoryTool
from google.genai import types
from pydantic import PrivateAttr

from app.agent import app as adk_app
from app.agent import root_agent
from app.agents.gates import (
    ConditionalStageAgent,
    CriticExitGateAgent,
    OffDayGateAgent,
)
from app.agents.pipeline import reset_pipeline_state_callback
from app.config.models import FAST_MODEL, REASONING_MODEL
from app.config.settings import clear_settings_cache
from app.plugins import (
    AgentAsAJudgePlugin,
    AsyncMemoryConsolidationPlugin,
    BlurbFormatGuardrail,
    ModelArmorGuardrailPlugin,
    ObservabilityPlugin,
)
from app.schemas.blurb import GameBlurbOutput, SelfEvalVerdict
from app.tools import (
    clear_user_memory_and_preferences_tool,
    publish_game_blurb_draft_tool,
)


def _walk_agents(agent: BaseAgent) -> dict[str, BaseAgent]:
    found: dict[str, BaseAgent] = {agent.name: agent}
    for sub in agent.sub_agents:
        found.update(_walk_agents(sub))
    return found


class _ProbeStageAgent(BaseAgent):
    """Deterministic sub-agent recording whether it executed."""

    _run_count: int = PrivateAttr(default=0)

    @property
    def run_count(self) -> int:
        return self._run_count

    async def _run_async_impl(
        self, ctx: InvocationContext
    ) -> AsyncGenerator[Event, None]:
        self._run_count += 1
        yield Event(
            invocation_id=ctx.invocation_id,
            author=self.name,
            content=types.Content(
                role="model",
                parts=[types.Part.from_text(text=f"probe_ran_{self._run_count}")],
            ),
        )


class _ScriptedLlm(BaseLlm):
    """Deterministic offline BaseLlm emitting pre-scripted LlmResponse items."""

    model: str = "scripted-offline-llm"
    _responses: list[LlmResponse] = PrivateAttr(default_factory=list)
    _cursor: int = PrivateAttr(default=0)

    def __init__(self, responses: list[LlmResponse], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._responses = list(responses)
        self._cursor = 0

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        _ = (llm_request, stream)
        if self._cursor < len(self._responses):
            resp = self._responses[self._cursor]
            self._cursor += 1
        else:
            resp = LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_text(text="Done.")],
                )
            )
        yield resp


class TestAppTopologyAndModelRouting:
    """Verify ADK App configuration, plugins, compaction, resumability, and model tiers."""

    def test_root_agent_app_compaction_resumability_and_plugins(self) -> None:
        assert root_agent.name == "nhl_pregame_coordinator"
        assert adk_app.name == "app"
        assert adk_app.root_agent is root_agent

        # EventsCompactionConfig with LlmEventSummarizer on FAST_MODEL
        compaction = adk_app.events_compaction_config
        assert isinstance(compaction, EventsCompactionConfig)
        assert isinstance(compaction.summarizer, LlmEventSummarizer)
        assert compaction.summarizer._llm.model == FAST_MODEL

        # Resumability enabled for HITL pause/resume
        assert isinstance(adk_app.resumability_config, ResumabilityConfig)
        assert adk_app.resumability_config.is_resumable is True

        # ContextCacheConfig intentionally omitted for Gemini 4
        assert adk_app.context_cache_config is None

        # All 5 runner-wide plugins wired
        plugin_types = [type(p) for p in adk_app.plugins]
        assert plugin_types == [
            ObservabilityPlugin,
            ModelArmorGuardrailPlugin,
            AgentAsAJudgePlugin,
            BlurbFormatGuardrail,
            AsyncMemoryConsolidationPlugin,
        ]

        # PreloadMemoryTool attached to coordinator
        assert any(isinstance(t, PreloadMemoryTool) for t in root_agent.tools)

    def test_strategic_model_routing_and_tool_free_writer_critic(self) -> None:
        agents = _walk_agents(root_agent)

        fast_agents = (
            "schedule_resolver_agent",
            "team_matchup_analyst",
            "player_streaks_analyst",
            "blurb_publisher_agent",
        )
        reasoning_agents = (
            "nhl_pregame_coordinator",
            "blurb_writer_agent",
            "blurb_critic_agent",
        )

        for name in fast_agents:
            agent = agents[name]
            assert isinstance(agent, LlmAgent)
            assert agent.model.model == FAST_MODEL, f"{name} must use FAST_MODEL"

        for name in reasoning_agents:
            agent = agents[name]
            assert isinstance(agent, LlmAgent)
            assert agent.model.model == REASONING_MODEL, (
                f"{name} must use REASONING_MODEL"
            )

        writer = agents["blurb_writer_agent"]
        critic = agents["blurb_critic_agent"]
        assert isinstance(writer, LlmAgent)
        assert isinstance(critic, LlmAgent)
        assert list(writer.tools) == []
        assert list(critic.tools) == []
        assert writer.output_schema is GameBlurbOutput
        assert critic.output_schema is SelfEvalVerdict


class TestOffDayGateAndCrossTurnReset:
    """Verify OffDayGateAgent short-circuiting and cross-turn state reset."""

    async def test_off_day_with_and_without_next_game_skips_downstream_stages(
        self,
    ) -> None:
        session_svc = InMemorySessionService()

        # Case 1: Off-day WITH next game
        probe_with_next = _ProbeStageAgent(name="downstream_probe_1")
        pipeline_1 = SequentialAgent(
            name="test_off_day_pipeline_1",
            sub_agents=[
                OffDayGateAgent(),
                ConditionalStageAgent(
                    name="cond_probe_1",
                    sub_agents=[probe_with_next],
                ),
            ],
        )
        runner_1 = Runner(
            agent=pipeline_1, app_name="test_app", session_service=session_svc
        )
        sess_1 = await session_svc.create_session(
            app_name="test_app",
            user_id="u1",
            state={
                "resolved_schedule": {
                    "status": "ok",
                    "team_abbrev": "WSH",
                    "team_common_name": "Capitals",
                    "team_full_name": "Washington Capitals",
                    "target_date": "2026-12-22",
                    "has_game": False,
                    "game": None,
                    "next_game": {
                        "game_id": 2026020605,
                        "game_date": "2026-12-26",
                        "start_time_utc": "2026-12-27T01:00:00Z",
                        "is_home_for_target": True,
                        "opponent": {"full_name": "Columbus Blue Jackets"},
                    },
                }
            },
        )
        events_1 = [
            e
            async for e in runner_1.run_async(
                user_id="u1",
                session_id=sess_1.id,
                new_message=types.Content(
                    role="user", parts=[types.Part.from_text(text="Caps today?")]
                ),
            )
        ]
        updated_1 = await session_svc.get_session(
            app_name="test_app", user_id="u1", session_id=sess_1.id
        )
        assert updated_1 is not None
        assert probe_with_next.run_count == 0
        assert updated_1.state["skip_game_day_stages"] is True
        assert updated_1.state["final_blurb"] == ""
        expected_with_next = (
            "No Washington Capitals game scheduled for today, unfortunately.\n"
            "Next game: Sat. Dec. 26 at 8:00 PM ET (Home vs Columbus Blue Jackets)"
        )
        assert updated_1.state["final_output"] == expected_with_next
        assert any(
            e.content
            and e.content.parts
            and e.content.parts[0].text == expected_with_next
            for e in events_1
        )

        # Case 2: Off-day WITHOUT next game
        probe_no_next = _ProbeStageAgent(name="downstream_probe_2")
        pipeline_2 = SequentialAgent(
            name="test_off_day_pipeline_2",
            sub_agents=[
                OffDayGateAgent(),
                ConditionalStageAgent(
                    name="cond_probe_2",
                    sub_agents=[probe_no_next],
                ),
            ],
        )
        runner_2 = Runner(
            agent=pipeline_2, app_name="test_app", session_service=session_svc
        )
        sess_2 = await session_svc.create_session(
            app_name="test_app",
            user_id="u1",
            state={
                "resolved_schedule": {
                    "status": "ok",
                    "team_abbrev": "WSH",
                    "team_full_name": "Washington Capitals",
                    "target_date": "2026-06-30",
                    "has_game": False,
                    "game": None,
                    "next_game": None,
                }
            },
        )
        async for _ in runner_2.run_async(
            user_id="u1",
            session_id=sess_2.id,
            new_message=types.Content(
                role="user", parts=[types.Part.from_text(text="Caps today?")]
            ),
        ):
            pass
        updated_2 = await session_svc.get_session(
            app_name="test_app", user_id="u1", session_id=sess_2.id
        )
        assert updated_2 is not None
        assert probe_no_next.run_count == 0
        assert (
            updated_2.state["final_output"]
            == "No Washington Capitals game scheduled for today, unfortunately."
        )
        assert "Next game:" not in updated_2.state["final_output"]

    async def test_cross_turn_reset_clears_off_day_skip_and_preserves_user_state(
        self,
    ) -> None:
        session_svc = InMemorySessionService()
        schedules_by_turn: list[dict[str, Any]] = [
            {
                "status": "ok",
                "team_abbrev": "WSH",
                "team_full_name": "Washington Capitals",
                "target_date": "2026-12-22",
                "has_game": False,
                "game": None,
                "next_game": None,
            },
            {
                "status": "ok",
                "team_abbrev": "WSH",
                "team_full_name": "Washington Capitals",
                "target_date": "2026-12-26",
                "has_game": True,
                "game": {"game_id": 2026020605},
                "next_game": None,
            },
        ]

        class _ScheduleStubAgent(BaseAgent):
            _turn: int = PrivateAttr(default=0)

            async def _run_async_impl(
                self, ctx: InvocationContext
            ) -> AsyncGenerator[Event, None]:
                payload = schedules_by_turn[self._turn]
                self._turn += 1
                ctx.session.state["resolved_schedule"] = payload
                yield Event(invocation_id=ctx.invocation_id, author=self.name)

        probe = _ProbeStageAgent(name="game_day_probe")
        pipeline = SequentialAgent(
            name="test_reset_pipeline",
            sub_agents=[
                _ScheduleStubAgent(name="stub_schedule_resolver"),
                OffDayGateAgent(),
                ConditionalStageAgent(name="cond_game_day", sub_agents=[probe]),
            ],
            before_agent_callback=reset_pipeline_state_callback,
        )
        runner = Runner(
            agent=pipeline, app_name="test_app", session_service=session_svc
        )
        session = await session_svc.create_session(
            app_name="test_app",
            user_id="u1",
            state={
                "user:preferred_team": "WSH",
                "user:blurb_tone": "analytical",
                "read_only_mode": True,
            },
        )

        # Turn 1: Off-day -> skips probe
        async for _ in runner.run_async(
            user_id="u1",
            session_id=session.id,
            new_message=types.Content(
                role="user", parts=[types.Part.from_text(text="Turn 1 off-day")]
            ),
        ):
            pass
        after_turn_1 = await session_svc.get_session(
            app_name="test_app", user_id="u1", session_id=session.id
        )
        assert after_turn_1 is not None
        assert after_turn_1.state["skip_game_day_stages"] is True
        assert probe.run_count == 0

        # Turn 2: Game-day -> reset clears skip flag, probe runs, user prefs & read_only_mode preserved
        async for _ in runner.run_async(
            user_id="u1",
            session_id=session.id,
            new_message=types.Content(
                role="user", parts=[types.Part.from_text(text="Turn 2 game-day")]
            ),
        ):
            pass
        after_turn_2 = await session_svc.get_session(
            app_name="test_app", user_id="u1", session_id=session.id
        )
        assert after_turn_2 is not None
        assert after_turn_2.state["skip_game_day_stages"] is False
        assert probe.run_count == 1
        assert after_turn_2.state["user:preferred_team"] == "WSH"
        assert after_turn_2.state["user:blurb_tone"] == "analytical"
        assert after_turn_2.state["read_only_mode"] is True


class TestCriticExitGateAgent:
    """Verify CriticExitGateAgent escalation on valid approval and override on violations."""

    async def _run_gate(
        self, initial_state: dict[str, Any]
    ) -> tuple[list[Event], dict[str, Any]]:
        session_svc = InMemorySessionService()
        runner = Runner(
            agent=CriticExitGateAgent(max_iterations=2),
            app_name="test_app",
            session_service=session_svc,
        )
        session = await session_svc.create_session(
            app_name="test_app", user_id="u1", state=initial_state
        )
        events = [
            e
            async for e in runner.run_async(
                user_id="u1",
                session_id=session.id,
                new_message=types.Content(
                    role="user", parts=[types.Part.from_text(text="Check draft")]
                ),
            )
        ]
        updated = await session_svc.get_session(
            app_name="test_app", user_id="u1", session_id=session.id
        )
        assert updated is not None
        return events, dict(updated.state)

    async def test_approves_and_escalates_valid_four_sentence_grounded_blurb(
        self,
    ) -> None:
        valid_blurb = (
            "Washington hosts Columbus riding a 7-2-1 stretch over its last ten outings. "
            "Alex Ovechkin brings a three-game goal streak into Saturday's Metropolitan Division clash. "
            "Charlie Lindgren owns a .921 save percentage and 2.45 GAA across his last five starts. "
            "Watch whether the Capitals power play can generate early looks against the Blue Jackets."
        )
        events, state = await self._run_gate(
            {
                "draft_blurb": {"blurb": valid_blurb, "key_facts_cited": ["WSH 7-2-1"]},
                "critic_verdict": {
                    "approved": True,
                    "sentence_count_reported": 4,
                    "grounded_in_tool_data": True,
                    "contains_forbidden_content": False,
                },
            }
        )
        assert any(e.actions and e.actions.escalate is True for e in events)
        assert state["approved_blurb"] == valid_blurb
        assert state["final_blurb"] == valid_blurb
        assert state["revision_feedback"] == ""

    @pytest.mark.parametrize(
        ("blurb", "verdict", "expected_snippet"),
        [
            # Explicitly rejected by critic
            (
                "Sentence one. Sentence two. Sentence three.",
                {
                    "approved": False,
                    "sentence_count_reported": 3,
                    "grounded_in_tool_data": False,
                    "issues": ["Unverified stat cited."],
                    "revision_instructions": "Use only verified tool numbers.",
                },
                "Unverified stat cited.",
            ),
            # Critic mistakenly approves a 2-sentence blurb -> deterministic override blocks escalation
            (
                "Washington hosts Columbus tonight. Alex Ovechkin leads the offense.",
                {
                    "approved": True,
                    "sentence_count_reported": 2,
                    "grounded_in_tool_data": True,
                    "contains_forbidden_content": False,
                },
                "between 3 and 5 sentences",
            ),
            # Critic mistakenly approves betting odds -> deterministic override blocks escalation
            (
                "Washington hosts Columbus tonight. Take the Capitals on the moneyline betting odds. Watch special teams closely.",
                {
                    "approved": True,
                    "sentence_count_reported": 3,
                    "grounded_in_tool_data": True,
                    "contains_forbidden_content": False,
                },
                "betting_or_gambling_content",
            ),
        ],
    )
    async def test_blocks_escalation_and_writes_revision_feedback(
        self, blurb: str, verdict: dict[str, Any], expected_snippet: str
    ) -> None:
        events, state = await self._run_gate(
            {"draft_blurb": {"blurb": blurb}, "critic_verdict": verdict}
        )
        assert all(not (e.actions and e.actions.escalate) for e in events)
        assert expected_snippet in state["revision_feedback"]


class TestEndToEndRunnerHitlConfirmation:
    """End-to-end ADK Runner HITL pause, reject, and approve flows with ResumabilityConfig."""

    def _find_confirmation_call(
        self, events: list[Event]
    ) -> tuple[str, types.FunctionCall]:
        for event in events:
            for fc in event.get_function_calls():
                if fc.name == REQUEST_CONFIRMATION_FUNCTION_CALL_NAME:
                    return event.invocation_id, fc
        raise AssertionError("Expected ADK adk_request_confirmation FunctionCall")

    async def test_publish_game_blurb_pause_reject_and_approve(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("GAMES_TEXTS_DIR", str(tmp_path))
        clear_settings_cache()

        sample_text = (
            "Today's Capitals Game:\nSat. Dec. 26\n TV: ESPN+/Hulu (Monumental)\n"
            " Time: 8:00 PM ET\n Home vs Columbus Blue Jackets\n\n"
            "Sentence one. Sentence two. Sentence three."
        )
        tool_call_resp = LlmResponse(
            content=types.Content(
                role="model",
                parts=[
                    types.Part(
                        function_call=types.FunctionCall(
                            id="fc-publish-1",
                            name="publish_game_blurb_draft",
                            args={
                                "team_abbrev": "WSH",
                                "game_date": "2026-12-26",
                                "formatted_text": sample_text,
                                "has_game": True,
                            },
                        )
                    )
                ],
            )
        )
        final_resp = LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part.from_text(text="Publish flow finished.")],
            )
        )

        # --- Flow A: Pause -> Reject (confirmed=False) -> zero files written ---
        reject_agent = LlmAgent(
            name="hitl_test_agent_reject",
            model=_ScriptedLlm([tool_call_resp, final_resp]),
            tools=[publish_game_blurb_draft_tool],
        )
        reject_app = App(
            name="hitl_app",
            root_agent=reject_agent,
            resumability_config=ResumabilityConfig(is_resumable=True),
        )
        session_svc = InMemorySessionService()
        reject_runner = Runner(app=reject_app, session_service=session_svc)
        sess_reject = await session_svc.create_session(
            app_name="hitl_app", user_id="u1"
        )

        pause_events = [
            e
            async for e in reject_runner.run_async(
                user_id="u1",
                session_id=sess_reject.id,
                new_message=types.Content(
                    role="user", parts=[types.Part.from_text(text="Publish the blurb.")]
                ),
            )
        ]
        inv_id, confirm_fc = self._find_confirmation_call(pause_events)
        assert not (tmp_path / "todays_caps_game.txt").exists()

        # Resume with confirmed=False
        resume_reject_msg = types.Content(
            role="user",
            parts=[
                types.Part(
                    function_response=types.FunctionResponse(
                        id=confirm_fc.id,
                        name=REQUEST_CONFIRMATION_FUNCTION_CALL_NAME,
                        response={"confirmed": False},
                    )
                )
            ],
        )
        async for _ in reject_runner.run_async(
            user_id="u1",
            session_id=sess_reject.id,
            invocation_id=inv_id,
            new_message=resume_reject_msg,
        ):
            pass
        assert not (tmp_path / "todays_caps_game.txt").exists()
        assert not (tmp_path / "archive" / "2026-12-26_WSH.txt").exists()

        # --- Flow B: Pause -> Approve (confirmed=True) -> primary + archive files written ---
        approve_agent = LlmAgent(
            name="hitl_test_agent_approve",
            model=_ScriptedLlm([tool_call_resp, final_resp]),
            tools=[publish_game_blurb_draft_tool],
        )
        approve_app = App(
            name="hitl_app_approve",
            root_agent=approve_agent,
            resumability_config=ResumabilityConfig(is_resumable=True),
        )
        approve_runner = Runner(app=approve_app, session_service=session_svc)
        sess_approve = await session_svc.create_session(
            app_name="hitl_app_approve", user_id="u1"
        )

        pause_events_2 = [
            e
            async for e in approve_runner.run_async(
                user_id="u1",
                session_id=sess_approve.id,
                new_message=types.Content(
                    role="user", parts=[types.Part.from_text(text="Publish the blurb.")]
                ),
            )
        ]
        inv_id_2, confirm_fc_2 = self._find_confirmation_call(pause_events_2)
        assert not (tmp_path / "todays_caps_game.txt").exists()

        resume_approve_msg = types.Content(
            role="user",
            parts=[
                types.Part(
                    function_response=types.FunctionResponse(
                        id=confirm_fc_2.id,
                        name=REQUEST_CONFIRMATION_FUNCTION_CALL_NAME,
                        response={"confirmed": True},
                    )
                )
            ],
        )
        resumed_events = [
            e
            async for e in approve_runner.run_async(
                user_id="u1",
                session_id=sess_approve.id,
                invocation_id=inv_id_2,
                new_message=resume_approve_msg,
            )
        ]
        assert any(
            e.content
            and e.content.parts
            and e.content.parts[0].text == "Publish flow finished."
            for e in resumed_events
        )
        assert (tmp_path / "todays_caps_game.txt").read_text(
            encoding="utf-8"
        ).strip() == sample_text
        assert (tmp_path / "archive" / "2026-12-26_WSH.txt").read_text(
            encoding="utf-8"
        ).strip() == sample_text

    async def test_clear_user_memory_pause_and_approve_clears_state(self) -> None:
        tool_call_resp = LlmResponse(
            content=types.Content(
                role="model",
                parts=[
                    types.Part(
                        function_call=types.FunctionCall(
                            id="fc-clear-1",
                            name="clear_user_memory_and_preferences",
                            args={"confirm_reason": "User asked to reset"},
                        )
                    )
                ],
            )
        )
        final_resp = LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part.from_text(text="Preferences cleared.")],
            )
        )
        agent = LlmAgent(
            name="hitl_clear_agent",
            model=_ScriptedLlm([tool_call_resp, final_resp]),
            tools=[clear_user_memory_and_preferences_tool],
        )
        clear_app = App(
            name="hitl_clear_app",
            root_agent=agent,
            resumability_config=ResumabilityConfig(is_resumable=True),
        )
        session_svc = InMemorySessionService()
        runner = Runner(app=clear_app, session_service=session_svc)
        session = await session_svc.create_session(
            app_name="hitl_clear_app",
            user_id="u1",
            state={"user:preferred_team": "WSH", "user:blurb_tone": "energetic"},
        )

        pause_events = [
            e
            async for e in runner.run_async(
                user_id="u1",
                session_id=session.id,
                new_message=types.Content(
                    role="user", parts=[types.Part.from_text(text="Reset my settings.")]
                ),
            )
        ]
        inv_id, confirm_fc = self._find_confirmation_call(pause_events)

        paused_session = await session_svc.get_session(
            app_name="hitl_clear_app", user_id="u1", session_id=session.id
        )
        assert paused_session is not None
        assert paused_session.state["user:preferred_team"] == "WSH"

        resume_msg = types.Content(
            role="user",
            parts=[
                types.Part(
                    function_response=types.FunctionResponse(
                        id=confirm_fc.id,
                        name=REQUEST_CONFIRMATION_FUNCTION_CALL_NAME,
                        response={"confirmed": True},
                    )
                )
            ],
        )
        async for _ in runner.run_async(
            user_id="u1",
            session_id=session.id,
            invocation_id=inv_id,
            new_message=resume_msg,
        ):
            pass

        cleared_session = await session_svc.get_session(
            app_name="hitl_clear_app", user_id="u1", session_id=session.id
        )
        assert cleared_session is not None
        assert cleared_session.state.get("user:preferred_team") is None
        assert cleared_session.state.get("user:blurb_tone") is None
