"""Unit tests for strict Pydantic v2 schemas across tools, agents, and FastAPI."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas import (
    ALL_TOOL_ERROR_TYPES,
    BroadcastItem,
    GameBlurbOutput,
    PlayerProfileStats,
    PregameBlurbRequest,
    PregameBlurbResponse,
    RosterGoalieStats,
    ScheduledGame,
    SelfEvalVerdict,
    TeamScheduleResult,
    TeamSummary,
    ToolErrorResult,
    UserPreferences,
)

EXPECTED_ERROR_TYPES = (
    "PlayerNotFound",
    "AmbiguousPlayerMatch",
    "NoGameScheduled",
    "NoActiveSeasonStats",
    "DataNotFound",
    "InvalidInput",
    "RateLimited",
    "NetworkTimeout",
    "UpstreamHttpError",
)


class TestToolErrorResult:
    """Verify all 9 ToolErrorType literals, alias support, and extra='forbid'."""

    def test_all_nine_error_types_registered(self) -> None:
        assert ALL_TOOL_ERROR_TYPES == EXPECTED_ERROR_TYPES
        assert len(ALL_TOOL_ERROR_TYPES) == 9

    @pytest.mark.parametrize("error_type", EXPECTED_ERROR_TYPES)
    def test_every_error_type_validates(self, error_type: str) -> None:
        result = ToolErrorResult(
            error_type=error_type,  # type: ignore[arg-type]
            message=f"Simulated {error_type}",
            recovery_guidance="Adjust parameters and retry.",
            retryable=error_type in {"RateLimited", "NetworkTimeout"},
        )
        dumped = result.model_dump(mode="json")
        assert dumped["status"] == "error"
        assert dumped["ok"] is False
        assert dumped["error_type"] == error_type
        assert result.guidance == "Adjust parameters and retry."

    def test_error_type_rejects_unknown_literal_and_extra_fields(self) -> None:
        with pytest.raises(ValidationError):
            ToolErrorResult(
                error_type="UnknownError",  # type: ignore[arg-type]
                message="Bad type",
                recovery_guidance="Fix it",
            )
        with pytest.raises(ValidationError):
            ToolErrorResult(
                error_type="InvalidInput",
                message="Bad input",
                recovery_guidance="Fix it",
                unexpected_field=True,  # type: ignore[call-arg]
            )

    def test_ambiguous_candidates_and_guidance_alias(self) -> None:
        err = ToolErrorResult(
            error_type="AmbiguousPlayerMatch",
            message="Multiple players matched 'Smith'.",
            guidance="Ask user to pick one candidate.",  # type: ignore[call-arg]
            details={"candidates": [{"player_id": 1, "name": "Cole Smith"}]},
        )
        assert err.recovery_guidance == "Ask user to pick one candidate."
        assert err.candidates == [{"player_id": 1, "name": "Cole Smith"}]


class TestNhlAndPlayerSchemas:
    """Verify team abbreviation, ISO date, extra='forbid', and skater/goalie profiles."""

    @pytest.mark.parametrize("bad_team", ["", "WS", "WSHH", "123", "W1H"])
    def test_invalid_team_abbrev_rejected(self, bad_team: str) -> None:
        with pytest.raises(ValidationError):
            TeamSummary(abbrev=bad_team, full_name="Washington Capitals")

    @pytest.mark.parametrize(
        "bad_date",
        ["2026-13-01", "2026-02-30", "12/21/2026", "2026-1-5", "not-a-date"],
    )
    def test_invalid_iso_date_rejected(self, bad_date: str) -> None:
        wsh = TeamSummary(abbrev="wsh", full_name="Washington Capitals")
        tor = TeamSummary(abbrev="tor", full_name="Toronto Maple Leafs")
        with pytest.raises(ValidationError):
            ScheduledGame(
                game_id=2026020585,
                game_date=bad_date,
                start_time_utc="2026-12-21T19:00:00Z",
                home_team=tor,
                away_team=wsh,
                is_home_for_target=False,
                opponent=tor,
            )

    def test_team_schedule_result_normalizes_and_forbids_extra(self) -> None:
        wsh = TeamSummary(
            abbrev="wsh", common_name="Capitals", full_name="Washington Capitals"
        )
        tor = TeamSummary(
            abbrev="tor", common_name="Maple Leafs", full_name="Toronto Maple Leafs"
        )
        game = ScheduledGame(
            game_id=2026020585,
            game_date="2026-12-21",
            start_time_utc="2026-12-21T19:00:00Z",
            home_team=tor,
            away_team=wsh,
            is_home_for_target=False,
            opponent=tor,
            tv_broadcasts=[
                BroadcastItem(network="MNMT", market="A", country_code="US")
            ],
        )
        schedule = TeamScheduleResult(
            team_abbrev="wsh",
            team_common_name="Capitals",
            team_full_name="Washington Capitals",
            target_date="2026-12-21",
            has_game=True,
            game=game,
            week_games_count=3,
        )
        assert schedule.team_abbrev == "WSH"
        assert schedule.game is not None
        assert schedule.game.away_team.abbrev == "WSH"

        with pytest.raises(ValidationError):
            TeamScheduleResult(
                team_abbrev="WSH",
                team_common_name="Capitals",
                team_full_name="Washington Capitals",
                target_date="2026-12-21",
                has_game=False,
                extra_key="forbidden",  # type: ignore[call-arg]
            )

    def test_player_profile_stats_skater_and_goalie(self) -> None:
        skater = PlayerProfileStats(
            player_id=8471214,
            name="Alex Ovechkin",
            team_abbrev="wsh",
            position="L",
            is_goalie=False,
            sweater_number=8,
            skater_stats={
                "gamesPlayed": 30,
                "goals": 18,
                "assists": 14,
                "points": 32,
                "plusMinus": 9,
                "shots": 110,
                "powerPlayGoals": 6,
            },
        )
        assert skater.team_abbrev == "WSH"
        assert skater.is_goalie is False
        assert skater.skater_stats is not None
        assert skater.goalie_stats is None

        goalie = PlayerProfileStats(
            player_id=8479292,
            name="Charlie Lindgren",
            team_abbrev="WSH",
            position="G",
            is_goalie=True,
            sweater_number=79,
            goalie_stats={
                "gamesPlayed": 20,
                "wins": 12,
                "losses": 6,
                "otLosses": 2,
                "goalsAgainstAvg": 2.45,
                "savePctg": 0.921,
                "shutouts": 2,
            },
        )
        assert goalie.is_goalie is True
        assert goalie.goalie_stats is not None
        assert goalie.goalie_stats["savePctg"] == 0.921

        with pytest.raises(ValidationError):
            RosterGoalieStats(
                player_id=8479292,
                name="Charlie Lindgren",
                games_played=20,
                wins=12,
                losses=6,
                ot_losses=2,
                goals_against_avg=2.45,
                save_pctg=1.25,
                shutouts=2,
            )


class TestBlurbAndApiSchemas:
    """Verify GameBlurbOutput, SelfEvalVerdict, UserPreferences, and FastAPI models."""

    def test_game_blurb_output_valid_and_constraints(self) -> None:
        blurb_text = (
            "Washington visits Toronto riding a strong 7-2-1 stretch over its last ten games. "
            "Alex Ovechkin enters with 18 goals while Charlie Lindgren carries a .921 save percentage. "
            "Watch special teams closely after both clubs traded power-play goals earlier this month."
        )
        output = GameBlurbOutput(
            blurb=blurb_text,
            key_facts_cited=["WSH L10 7-2-1", "Ovechkin 18G", "Lindgren .921 SV%"],
            angles_used=["recent_form", "special_teams"],
        )
        assert output.blurb == blurb_text
        assert len(output.key_facts_cited) == 3

        with pytest.raises(ValidationError):
            GameBlurbOutput(blurb="Too short.", key_facts_cited=["one"])
        with pytest.raises(ValidationError):
            GameBlurbOutput(blurb=blurb_text, key_facts_cited=[])
        with pytest.raises(ValidationError):
            GameBlurbOutput(
                blurb=blurb_text,
                key_facts_cited=["WSH L10 7-2-1"],
                extra_field="nope",  # type: ignore[call-arg]
            )

    def test_self_eval_verdict_and_aliases(self) -> None:
        verdict = SelfEvalVerdict(
            approved=True,
            sentence_count_reported=4,
            grounded_in_tool_data=True,
            contains_forbidden_content=False,
            recycles_prior_angles=False,
        )
        assert verdict.grounded is True
        assert verdict.sentence_count == 4

        aliased = SelfEvalVerdict(
            approved=False,
            sentence_count=2,  # type: ignore[call-arg]
            grounded=False,  # type: ignore[call-arg]
            issues=["Only 2 sentences found."],
            revision_instructions="Expand to 3-5 sentences using verified stats.",
        )
        assert aliased.sentence_count_reported == 2
        assert aliased.grounded_in_tool_data is False

        with pytest.raises(ValidationError):
            SelfEvalVerdict(
                approved=True,
                sentence_count_reported=25,
                grounded_in_tool_data=True,
            )

    def test_pregame_blurb_request_and_response_game_day_and_off_day(self) -> None:
        default_req = PregameBlurbRequest()
        assert default_req.team_abbrev == "WSH"
        assert default_req.target_date is None
        assert default_req.blurb_tone == "concise"

        normalized_req = PregameBlurbRequest(
            team_abbrev="tor",
            target_date="  ",
            blurb_tone="analytical",
        )
        assert normalized_req.team_abbrev == "TOR"
        assert normalized_req.target_date is None

        with pytest.raises(ValidationError):
            PregameBlurbRequest(team_abbrev="BADTEAM")
        with pytest.raises(ValidationError):
            PregameBlurbRequest(target_date="2026-02-31")
        with pytest.raises(ValidationError):
            PregameBlurbRequest(extra="nope")  # type: ignore[call-arg]

        game_day = PregameBlurbResponse(
            game_date="2026-12-21",
            team_abbrev="wsh",
            has_game=True,
            game_id=2026020585,
            formatted_text="Today's Capitals Game:\nMon. Dec. 21\n ...",
            blurb="Sentence one. Sentence two. Sentence three.",
            archive_filename="2026-12-21_WSH.txt",
            session_id="sess-123",
            trace_id="0" * 32,
        )
        assert game_day.team_abbrev == "WSH"
        assert game_day.has_game is True
        assert game_day.archive_filename == "2026-12-21_WSH.txt"

        off_day = PregameBlurbResponse(
            game_date="2026-12-22",
            team_abbrev="WSH",
            has_game=False,
            game_id=None,
            formatted_text="No Washington Capitals game scheduled for today, unfortunately.",
            blurb="",
            archive_filename=None,
            session_id="sess-456",
            trace_id="a" * 32,
        )
        assert off_day.has_game is False
        assert off_day.game_id is None
        assert off_day.archive_filename is None

        prefs = UserPreferences(preferred_team="edm", blurb_tone="energetic")
        assert prefs.preferred_team == "EDM"
