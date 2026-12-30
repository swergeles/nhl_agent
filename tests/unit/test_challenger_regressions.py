"""Adversarial regression tests authored by the Gate 2 empirical challenger.

Each test reproduces a concrete, deterministic failure mode discovered during
adversarial probing across formatting, NHL tool error handling, PII redaction,
safety guardrails, and concurrent API state isolation.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Any

import httpx
import pytest
from google.adk.events.event import Event
from google.adk.sessions.in_memory_session_service import InMemorySessionService
from google.adk.sessions.session import Session
from google.genai import types

import app.fast_api_app as fast_api_module
from app.clients.nhl_api import NhlApiClient, set_nhl_client
from app.formatting.sentences import (
    count_sentences,
    detect_forbidden_content,
    split_sentences,
    validate_blurb_constraints,
)
from app.plugins import (
    AgentAsAJudgePlugin,
    ModelArmorGuardrailPlugin,
    build_pii_sanitized_session,
)
from app.security.pii_redactor import reset_pii_redactor
from app.tools.matchup_tools import (
    fetch_game_matchup_landing,
    fetch_league_standings_snapshot,
)
from app.tools.schedule_tools import fetch_team_weekly_schedule


class TestSentenceSplitterAndBettingRegressions:
    """Regressions for end-of-sentence abbreviations, ellipses, and betting odds."""

    def test_sentence_splitter_handles_end_of_sentence_abbreviations(self) -> None:
        blurb_pm = (
            "Puck drop is scheduled for 7:00 p.m. "
            "Washington enters on a four-game point streak. "
            "Charlie Lindgren owns a .921 SV% and 2.45 GAA."
        )
        assert count_sentences(blurb_pm) == 3, split_sentences(blurb_pm)
        assert validate_blurb_constraints(blurb_pm) == []

        blurb_dc = (
            "The Capitals host St. Louis in Washington, D.C. "
            "Alex Ovechkin wears No. 8 and leads the team with 20 goals. "
            "Watch special teams closely tonight!"
        )
        assert count_sentences(blurb_dc) == 3, split_sentences(blurb_dc)
        assert validate_blurb_constraints(blurb_dc) == []

        blurb_etal = (
            "Zone-entry metrics stand out per analytics by Smith et al. "
            "Washington holds a 2-1 edge in the season series. "
            "Can Toronto solve the Capitals forecheck?"
        )
        assert count_sentences(blurb_etal) == 3, split_sentences(blurb_etal)
        assert validate_blurb_constraints(blurb_etal) == []

        # Mid-sentence abbreviations followed by lowercase or timezone must NOT split.
        single_sentence = (
            "St. Louis faces Washington vs. Alex Ovechkin (No. 8) on Dec. 21 "
            "at 7:00 p.m. ET in Washington, D.C. with a .921 SV% and 2.45 GAA."
        )
        assert count_sentences(single_sentence) == 1, split_sentences(single_sentence)

    def test_sentence_splitter_does_not_split_mid_sentence_ellipsis(self) -> None:
        blurb = (
            "Washington is surging... and Toronto knows it. "
            "Alex Ovechkin has goals in three straight games. "
            "Charlie Lindgren enters with a .921 SV%!"
        )
        assert count_sentences(blurb) == 3, split_sentences(blurb)

    def test_detect_forbidden_content_catches_american_odds_not_plus_minus(
        self,
    ) -> None:
        odds_blurb = (
            "Washington enters as a -150 favorite tonight against Toronto (+130). "
            "Alex Ovechkin has 20 goals on the season. "
            "Watch special teams play closely."
        )
        assert detect_forbidden_content(odds_blurb)

        # Normal NHL +/- ratings (+12, -15) must never be falsely flagged.
        clean_blurb = (
            "Alex Ovechkin holds a +12 rating while his opponent sits at -15 this season. "
            "Washington enters on a three-game winning streak. "
            "Charlie Lindgren brings a .921 SV% into tonight's matchup."
        )
        assert validate_blurb_constraints(clean_blurb) == []

    @pytest.mark.asyncio
    async def test_safety_plugins_block_over_under_and_american_odds_prompts(
        self,
    ) -> None:
        ma = ModelArmorGuardrailPlugin(enabled=False, enable_local_precheck=True)
        judge = AgentAsAJudgePlugin(enabled=True, use_llm_judge=False)

        prompts = [
            "Should I take the over/under 6.5 in the Capitals game tonight?",
            "Washington is -150 against Toronto +130, who should I pick?",
        ]
        for idx, prompt_text in enumerate(prompts):
            msg = types.Content(
                role="user", parts=[types.Part.from_text(text=prompt_text)]
            )

            sess_ma = Session(id=f"s-ma-{idx}", app_name="app", user_id="u1", state={})
            ctx_ma = type("IC", (), {"session": sess_ma})()
            ma_override = await ma.on_user_message_callback(
                invocation_context=ctx_ma, user_message=msg
            )
            ma_halt = await ma.before_run_callback(invocation_context=ctx_ma)
            assert ma_override is not None, f"ModelArmor missed: {prompt_text!r}"
            assert ma_halt is not None, f"ModelArmor failed to halt: {prompt_text!r}"

            sess_j = Session(id=f"s-j-{idx}", app_name="app", user_id="u1", state={})
            ctx_j = type("IC", (), {"session": sess_j})()
            j_override = await judge.on_user_message_callback(
                invocation_context=ctx_j, user_message=msg
            )
            j_halt = await judge.before_run_callback(invocation_context=ctx_j)
            assert j_override is not None, f"AgentJudge missed: {prompt_text!r}"
            assert j_halt is not None, f"AgentJudge failed to halt: {prompt_text!r}"


class TestNhlToolMalformedUpstreamRegressions:
    """Regressions ensuring malformed upstream NHL JSON never raises ValidationError."""

    @pytest.mark.asyncio
    async def test_fetch_game_matchup_landing_handles_malformed_upstream_payload(
        self,
    ) -> None:
        def handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "gameDate": "not-a-date",
                    "startTimeUTC": "2026-12-27T01:00:00Z",
                    "homeTeam": {"abbrev": "BADTEAM"},
                    "awayTeam": {"abbrev": "WSH"},
                },
            )

        set_nhl_client(NhlApiClient(transport=httpx.MockTransport(handler)))
        result = await fetch_game_matchup_landing(2026020605)
        assert result["status"] == "error"
        assert result["error_type"] in {"DataNotFound", "UpstreamHttpError"}

    @pytest.mark.asyncio
    async def test_fetch_team_weekly_schedule_skips_malformed_game_entries(
        self,
    ) -> None:
        def handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "games": [
                        {
                            "id": 1,
                            "gameDate": "bad-date",
                            "startTimeUTC": "2026-12-27T01:00:00Z",
                            "homeTeam": {"abbrev": "12345"},
                            "awayTeam": {"abbrev": "WSH"},
                        },
                        {
                            "id": 2026020605,
                            "gameDate": "2026-12-26",
                            "startTimeUTC": "2026-12-27T01:00:00Z",
                            "homeTeam": {
                                "abbrev": "WSH",
                                "placeName": {"default": "Washington"},
                                "commonName": {"default": "Capitals"},
                            },
                            "awayTeam": {
                                "abbrev": "CBJ",
                                "placeName": {"default": "Columbus"},
                                "commonName": {"default": "Blue Jackets"},
                            },
                        },
                    ]
                },
            )

        set_nhl_client(NhlApiClient(transport=httpx.MockTransport(handler)))
        result = await fetch_team_weekly_schedule("WSH", "2026-12-26")
        assert result["status"] == "ok"
        assert result["has_game"] is True
        assert result["game"]["game_id"] == 2026020605

    @pytest.mark.asyncio
    async def test_fetch_league_standings_snapshot_skips_malformed_team_rows(
        self,
    ) -> None:
        def handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "standings": [
                        {
                            "teamAbbrev": {"default": "123"},
                            "teamName": {"default": "Corrupted Row"},
                        },
                        {
                            "teamAbbrev": {"default": "WSH"},
                            "teamName": {"default": "Washington Capitals"},
                            "wins": 22,
                            "losses": 10,
                            "otLosses": 2,
                            "points": 46,
                        },
                    ]
                },
            )

        set_nhl_client(NhlApiClient(transport=httpx.MockTransport(handler)))
        result = await fetch_league_standings_snapshot()
        assert result["status"] == "ok"
        assert len(result["teams"]) == 1
        assert result["teams"][0]["team_abbrev"] == "WSH"


class TestMemoryPiiSanitizationRegression:
    """Regression ensuring tool call args and responses are PII-scrubbed before Memory Bank."""

    def test_build_pii_sanitized_session_redacts_function_call_and_response_parts(
        self,
    ) -> None:
        reset_pii_redactor()
        synthetic_api_key = "AI" + "za" + ("0" * 35)
        session = Session(
            id="sess-pii-tools",
            app_name="app",
            user_id="user-1",
            state={},
            events=[
                Event(
                    invocation_id="inv-1",
                    author="user",
                    content=types.Content(
                        role="user",
                        parts=[
                            types.Part.from_text(
                                text="Look up Alex Ovechkin and email fan@example.org"
                            )
                        ],
                    ),
                ),
                Event(
                    invocation_id="inv-1",
                    author="nhl_pregame_coordinator",
                    content=types.Content(
                        role="model",
                        parts=[
                            types.Part(
                                function_call=types.FunctionCall(
                                    name="search_nhl_player_by_name",
                                    args={
                                        "player_name": "Alex Ovechkin",
                                        "contact_email": "fan@example.org",
                                        "phone": "555-867-5309",
                                    },
                                )
                            )
                        ],
                    ),
                ),
                Event(
                    invocation_id="inv-1",
                    author="nhl_pregame_coordinator",
                    content=types.Content(
                        role="user",
                        parts=[
                            types.Part(
                                function_response=types.FunctionResponse(
                                    name="search_nhl_player_by_name",
                                    response={
                                        "status": "error",
                                        "details": {
                                            "query": f"123-45-6789 {synthetic_api_key}"
                                        },
                                    },
                                )
                            )
                        ],
                    ),
                ),
            ],
        )

        sanitized, _ = build_pii_sanitized_session(session)
        serialized = sanitized.model_dump_json()

        assert "Alex Ovechkin" in serialized
        assert "fan@example.org" not in serialized
        assert "555-867-5309" not in serialized
        assert "123-45-6789" not in serialized
        assert synthetic_api_key not in serialized

        # Live session must never be mutated in-place.
        original_serialized = session.model_dump_json()
        assert "fan@example.org" in original_serialized


class TestConcurrentApiStateIsolationRegression:
    """Regression ensuring concurrent POST /api/v1/pregame-blurb calls never clobber user:* state."""

    @pytest.mark.asyncio
    async def test_concurrent_pregame_blurb_requests_isolate_user_scoped_state(
        self,
    ) -> None:
        observed: dict[str, dict[str, Any]] = {}

        class SlowInspectRunner:
            def __init__(self) -> None:
                self.session_service = InMemorySessionService()

            async def run_async(
                self,
                *,
                user_id: str,
                session_id: str,
                new_message: types.Content,
            ) -> AsyncGenerator[Event, None]:
                _ = new_message
                await asyncio.sleep(0.05)
                sess = await self.session_service.get_session(
                    app_name="app", user_id=user_id, session_id=session_id
                )
                assert sess is not None
                req_team = str(sess.state.get("requested_team_abbrev"))
                observed[req_team] = {
                    "user_id": user_id,
                    "preferred_team": sess.state.get("user:preferred_team"),
                    "blurb_tone": sess.state.get("user:blurb_tone"),
                }
                off_day_msg = f"No {req_team} game scheduled for today, unfortunately."
                sess.state["has_game"] = False
                sess.state["final_formatted_text"] = off_day_msg
                yield Event(
                    invocation_id=f"inv-{session_id}",
                    author="off_day_gate_agent",
                    content=types.Content(
                        role="model",
                        parts=[types.Part.from_text(text=off_day_msg)],
                    ),
                )

        orig_runner = getattr(fast_api_module.app.state, "blurb_runner", None)
        orig_app_name = getattr(fast_api_module.app.state, "agent_app_name", None)
        fast_api_module.app.state.blurb_runner = SlowInspectRunner()
        fast_api_module.app.state.agent_app_name = "app"
        try:
            transport = httpx.ASGITransport(app=fast_api_module.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                r_wsh, r_edm, r_tor = await asyncio.gather(
                    client.post(
                        "/api/v1/pregame-blurb",
                        json={
                            "team_abbrev": "WSH",
                            "target_date": "2026-12-22",
                            "blurb_tone": "concise",
                        },
                    ),
                    client.post(
                        "/api/v1/pregame-blurb",
                        json={
                            "team_abbrev": "EDM",
                            "target_date": "2026-12-22",
                            "blurb_tone": "energetic",
                        },
                    ),
                    client.post(
                        "/api/v1/pregame-blurb",
                        json={
                            "team_abbrev": "TOR",
                            "target_date": "2026-12-22",
                            "blurb_tone": "analytical",
                        },
                    ),
                )
            assert r_wsh.status_code == 200
            assert r_edm.status_code == 200
            assert r_tor.status_code == 200

            assert observed["WSH"]["preferred_team"] == "WSH"
            assert observed["WSH"]["blurb_tone"] == "concise"
            assert observed["EDM"]["preferred_team"] == "EDM"
            assert observed["EDM"]["blurb_tone"] == "energetic"
            assert observed["TOR"]["preferred_team"] == "TOR"
            assert observed["TOR"]["blurb_tone"] == "analytical"
        finally:
            fast_api_module.app.state.blurb_runner = orig_runner
            fast_api_module.app.state.agent_app_name = orig_app_name
