"""Unit tests for NhlApiClient and all 13 NHL ADK tools (fully offline via respx)."""

from __future__ import annotations

import inspect
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
import respx

from app.clients.nhl_api import (
    NHL_SEARCH_BASE_URL,
    NHL_WEB_BASE_URL,
    NhlApiClient,
    NhlNotFoundError,
    NhlRateLimitError,
    NhlTimeoutError,
    NhlUpstreamError,
    close_nhl_client,
    get_nhl_client,
    set_nhl_client,
)
from app.config.settings import clear_settings_cache
from app.tools import (
    ALL_TOOL_FUNCTIONS,
    clear_user_memory_and_preferences,
    clear_user_memory_and_preferences_tool,
    compute_player_recent_streaks,
    fetch_game_matchup_landing,
    fetch_game_season_series_and_form,
    fetch_league_standings_snapshot,
    fetch_next_scheduled_game,
    fetch_player_profile_and_season_stats,
    fetch_team_roster_stats,
    fetch_team_weekly_schedule,
    format_game_day_header,
    publish_game_blurb_draft,
    publish_game_blurb_draft_tool,
    save_user_preferences,
    search_nhl_player_by_name,
)


def _install_fast_client() -> NhlApiClient:
    client = NhlApiClient(
        max_attempts=3,
        retry_base_delay=0.0,
        retry_max_delay=0.0,
    )
    set_nhl_client(client)
    return client


def _make_fake_tool_context(
    *,
    state: dict[str, Any] | None = None,
    confirmed: bool | None = None,
) -> SimpleNamespace:
    tool_confirmation = (
        None if confirmed is None else SimpleNamespace(confirmed=confirmed)
    )
    return SimpleNamespace(
        state={} if state is None else state,
        tool_confirmation=tool_confirmation,
        request_confirmation=MagicMock(),
    )


def _sample_game_payload(
    *,
    game_id: int = 2026020605,
    game_date: str = "2026-12-26",
    start_time_utc: str = "2026-12-27T01:00:00Z",
    home_abbrev: str = "WSH",
    home_place: str = "Washington",
    home_common: str = "Capitals",
    away_abbrev: str = "CBJ",
    away_place: str = "Columbus",
    away_common: str = "Blue Jackets",
) -> dict[str, Any]:
    return {
        "id": game_id,
        "gameDate": game_date,
        "startTimeUTC": start_time_utc,
        "gameState": "FUT",
        "venue": {"default": "Capital One Arena"},
        "homeTeam": {
            "abbrev": home_abbrev,
            "placeName": {"default": home_place},
            "commonName": {"default": home_common},
        },
        "awayTeam": {
            "abbrev": away_abbrev,
            "placeName": {"default": away_place},
            "commonName": {"default": away_common},
        },
        "tvBroadcasts": [
            {"network": "MNMT", "market": "H", "countryCode": "US"},
            {"network": "NHLN", "market": "N", "countryCode": "US"},
        ],
    }


class TestNhlApiClient:
    """Verify bounded retries, error mapping, and async client cleanup."""

    async def test_retries_on_429_and_succeeds(self) -> None:
        client = NhlApiClient(max_attempts=3, retry_base_delay=0.0, retry_max_delay=0.0)
        url = f"{NHL_WEB_BASE_URL}/standings/now"
        with respx.mock(assert_all_called=True) as router:
            route = router.get(url).mock(
                side_effect=[
                    httpx.Response(429, headers={"Retry-After": "0"}),
                    httpx.Response(200, json={"standings": []}),
                ]
            )
            data = await client.get_standings_now()
            assert data == {"standings": []}
            assert route.call_count == 2
        await client.aclose()

    async def test_429_exhaustion_raises_rate_limit_error(self) -> None:
        client = NhlApiClient(max_attempts=2, retry_base_delay=0.0, retry_max_delay=0.0)
        url = f"{NHL_WEB_BASE_URL}/standings/now"
        with respx.mock(assert_all_called=True) as router:
            route = router.get(url).mock(return_value=httpx.Response(429))
            with pytest.raises(NhlRateLimitError):
                await client.get_standings_now()
            assert route.call_count == 2
        await client.aclose()

    async def test_retries_on_5xx_then_succeeds_and_exhausts(self) -> None:
        client = NhlApiClient(max_attempts=3, retry_base_delay=0.0, retry_max_delay=0.0)
        url = f"{NHL_WEB_BASE_URL}/club-stats/WSH/now"
        with respx.mock(assert_all_called=True) as router:
            route = router.get(url).mock(
                side_effect=[
                    httpx.Response(503),
                    httpx.Response(502),
                    httpx.Response(200, json={"skaters": [], "goalies": []}),
                ]
            )
            data = await client.get_club_stats_now("wsh")
            assert data == {"skaters": [], "goalies": []}
            assert route.call_count == 3

        with respx.mock(assert_all_called=True) as router:
            route = router.get(url).mock(return_value=httpx.Response(500))
            with pytest.raises(NhlUpstreamError):
                await client.get_club_stats_now("WSH")
            assert route.call_count == 3
        await client.aclose()

    async def test_timeout_and_404_errors(self) -> None:
        client = NhlApiClient(max_attempts=2, retry_base_delay=0.0, retry_max_delay=0.0)
        timeout_url = f"{NHL_WEB_BASE_URL}/player/8471214/landing"
        missing_url = f"{NHL_WEB_BASE_URL}/player/9999999/landing"

        with respx.mock(assert_all_called=True) as router:
            route = router.get(timeout_url).mock(
                side_effect=httpx.ReadTimeout("timed out")
            )
            with pytest.raises(NhlTimeoutError):
                await client.get_player_landing(8471214)
            assert route.call_count == 2

        with respx.mock(assert_all_called=True) as router:
            route = router.get(missing_url).mock(return_value=httpx.Response(404))
            with pytest.raises(NhlNotFoundError):
                await client.get_player_landing(9999999)
            assert route.call_count == 1
        await client.aclose()

    async def test_close_nhl_client_lifecycle_cleanup(self) -> None:
        client = _install_fast_client()
        url = f"{NHL_WEB_BASE_URL}/standings/now"
        with respx.mock(assert_all_called=True) as router:
            router.get(url).mock(
                return_value=httpx.Response(200, json={"standings": []})
            )
            await get_nhl_client().get_standings_now()

        underlying = client._client
        assert underlying is not None
        assert not underlying.is_closed

        await close_nhl_client()
        assert underlying.is_closed
        # Subsequent call creates a fresh managed client instance
        fresh = get_nhl_client()
        assert fresh is not client
        await close_nhl_client()


class TestScheduleAndHeaderTools:
    """Verify weekly schedule, next game, and deterministic header formatting tools."""

    async def test_weekly_schedule_matches_et_date_even_when_utc_next_day(self) -> None:
        _install_fast_client()
        url = f"{NHL_WEB_BASE_URL}/club-schedule/WSH/week/2026-12-26"
        with respx.mock(assert_all_called=True) as router:
            router.get(url).mock(
                return_value=httpx.Response(
                    200,
                    json={"games": [_sample_game_payload()]},
                )
            )
            ctx = _make_fake_tool_context()
            result = await fetch_team_weekly_schedule(
                team_abbrev="wsh", target_date="2026-12-26", tool_context=ctx
            )

        assert result["status"] == "ok"
        assert result["has_game"] is True
        assert result["game"]["game_id"] == 2026020605
        assert result["game"]["game_date"] == "2026-12-26"
        assert result["game"]["is_home_for_target"] is True
        assert result["game"]["opponent"]["full_name"] == "Columbus Blue Jackets"
        assert ctx.state["resolved_schedule"]["has_game"] is True

    async def test_weekly_schedule_off_day_with_and_without_next_game(self) -> None:
        _install_fast_client()
        week_url = f"{NHL_WEB_BASE_URL}/club-schedule/WSH/week/2026-12-22"
        with respx.mock(assert_all_called=True) as router:
            router.get(week_url).mock(
                return_value=httpx.Response(
                    200,
                    json={"games": [_sample_game_payload(game_date="2026-12-26")]},
                )
            )
            off_day = await fetch_team_weekly_schedule("WSH", "2026-12-22")

        assert off_day["status"] == "ok"
        assert off_day["has_game"] is False
        assert off_day["game"] is None
        assert off_day["next_game"]["game_date"] == "2026-12-26"

        # End-of-season off-day: no future games in week OR season fallback
        season_url = f"{NHL_WEB_BASE_URL}/club-schedule-season/WSH/now"
        with respx.mock(assert_all_called=True) as router:
            router.get(week_url).mock(
                return_value=httpx.Response(200, json={"games": []})
            )
            router.get(season_url).mock(
                return_value=httpx.Response(200, json={"games": []})
            )
            end_of_season = await fetch_team_weekly_schedule("WSH", "2026-12-22")

        assert end_of_season["status"] == "ok"
        assert end_of_season["has_game"] is False
        assert end_of_season["next_game"] is None
        assert end_of_season["team_full_name"] == "Washington Capitals"

    async def test_weekly_schedule_invalid_input_and_timeout_error(self) -> None:
        bad = await fetch_team_weekly_schedule("CAPS", "2026-12-22")
        assert bad["status"] == "error"
        assert bad["error_type"] == "InvalidInput"

        _install_fast_client()
        url = f"{NHL_WEB_BASE_URL}/club-schedule/WSH/week/2026-12-22"
        with respx.mock(assert_all_called=True) as router:
            router.get(url).mock(side_effect=httpx.ReadTimeout("timeout"))
            err = await fetch_team_weekly_schedule("WSH", "2026-12-22")
        assert err["status"] == "error"
        assert err["error_type"] == "NetworkTimeout"
        assert err["retryable"] is True

    async def test_fetch_next_scheduled_game_found_and_none(self) -> None:
        _install_fast_client()
        url = f"{NHL_WEB_BASE_URL}/club-schedule-season/WSH/now"
        with respx.mock(assert_all_called=True) as router:
            router.get(url).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "games": [
                            _sample_game_payload(
                                game_id=101,
                                game_date="2026-12-21",
                                start_time_utc="2026-12-21T19:00:00Z",
                            ),
                            _sample_game_payload(
                                game_id=202,
                                game_date="2026-12-26",
                                start_time_utc="2026-12-27T01:00:00Z",
                            ),
                        ]
                    },
                )
            )
            found = await fetch_next_scheduled_game("WSH", "2026-12-22")
        assert found["status"] == "ok"
        assert found["next_game"]["game_id"] == 202

        with respx.mock(assert_all_called=True) as router:
            router.get(url).mock(return_value=httpx.Response(200, json={"games": []}))
            none_left = await fetch_next_scheduled_game("WSH", "2026-12-22")
        assert none_left["status"] == "error"
        assert none_left["error_type"] == "NoGameScheduled"

    def test_format_game_day_header_wsh_non_wsh_and_off_day(self) -> None:
        ctx = _make_fake_tool_context()
        wsh = format_game_day_header(
            team_abbrev="WSH",
            game_date="2026-12-21",
            has_game=True,
            start_time_utc="2026-12-21T19:00:00Z",
            tv_broadcasts=["ESPN+", "NHLN", "MNMT"],
            home_team_abbrev="TOR",
            home_team_name="Toronto Maple Leafs",
            away_team_abbrev="WSH",
            away_team_name="Washington Capitals",
            tool_context=ctx,
        )
        assert wsh["status"] == "ok"
        assert wsh["header_text"] == (
            "Today's Capitals Game:\n"
            "Mon. Dec. 21\n"
            " TV: ESPN+/Hulu (Monumental), NHL Network, ESPN+\n"
            " Time: 2:00 PM ET\n"
            " Away @ Toronto Maple Leafs"
        )
        assert wsh["primary_filename"] == "todays_caps_game.txt"
        assert wsh["archive_filename"] == "2026-12-21_WSH.txt"
        assert (
            ctx.state["formatted_header"]["primary_filename"] == "todays_caps_game.txt"
        )

        tor = format_game_day_header(
            team_abbrev="TOR",
            game_date="2026-12-21",
            has_game=True,
            start_time_utc="2026-12-21T19:00:00Z",
            tv_broadcasts=["TNT", "NHLN"],
            is_home=True,
            opponent_full_name="Washington Capitals",
        )
        assert tor["header_text"].startswith("Today's Maple Leafs Game:\n")
        assert " National TV: TNT, NHL Network" in tor["header_text"]
        assert tor["primary_filename"] == "todays_tor_game.txt"

        off_day = format_game_day_header(
            team_abbrev="WSH",
            game_date="2026-12-22",
            has_game=False,
            next_game_start_time_utc="2026-12-27T01:00:00Z",
            next_game_is_home=True,
            next_game_opponent_full_name="Columbus Blue Jackets",
        )
        assert off_day["archive_filename"] is None
        assert off_day["header_text"] == (
            "No Washington Capitals game scheduled for today, unfortunately.\n"
            "Next game: Sat. Dec. 26 at 8:00 PM ET (Home vs Columbus Blue Jackets)"
        )

        invalid = format_game_day_header(
            team_abbrev="WSH", game_date="2026-12-21", has_game=True
        )
        assert invalid["status"] == "error"
        assert invalid["error_type"] == "InvalidInput"


class TestMatchupAndRosterTools:
    """Verify matchup landing, season series/form, standings, and team roster stats tools."""

    async def test_matchup_landing_season_series_and_standings(self) -> None:
        _install_fast_client()
        landing_url = f"{NHL_WEB_BASE_URL}/gamecenter/2026020605/landing"
        rail_url = f"{NHL_WEB_BASE_URL}/gamecenter/2026020605/right-rail"
        standings_url = f"{NHL_WEB_BASE_URL}/standings/now"

        with respx.mock(assert_all_called=True) as router:
            router.get(landing_url).mock(
                return_value=httpx.Response(200, json=_sample_game_payload())
            )
            router.get(rail_url).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "seasonSeriesWins": {"awayTeamWins": 1, "homeTeamWins": 2},
                        "seasonSeries": [
                            {
                                "id": 2026020100,
                                "gameDate": "2026-11-05",
                                "gameState": "OFF",
                                "awayTeam": {"abbrev": "CBJ", "score": 2},
                                "homeTeam": {"abbrev": "WSH", "score": 4},
                            }
                        ],
                        "last10Record": {
                            "awayTeam": {
                                "record": "5-4-1",
                                "streakType": "L",
                                "streak": 1,
                            },
                            "homeTeam": {
                                "record": "7-2-1",
                                "streakType": "W",
                                "streak": 3,
                            },
                        },
                        "teamSeasonStats": {
                            "awayTeam": {"ppPctg": 0.19},
                            "homeTeam": {"ppPctg": 0.24},
                        },
                    },
                )
            )
            router.get(standings_url).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "standings": [
                            {
                                "teamAbbrev": {"default": "WSH"},
                                "teamName": {"default": "Washington Capitals"},
                                "divisionName": "Metropolitan",
                                "divisionSequence": 1,
                                "wildcardSequence": 0,
                                "gamesPlayed": 34,
                                "wins": 23,
                                "losses": 8,
                                "otLosses": 3,
                                "points": 49,
                                "streakCode": "W",
                                "streakCount": 3,
                                "l10Wins": 7,
                                "l10Losses": 2,
                                "l10OtLosses": 1,
                            },
                            {
                                "teamAbbrev": {"default": "TOR"},
                                "teamName": {"default": "Toronto Maple Leafs"},
                                "divisionName": "Atlantic",
                                "divisionSequence": 2,
                                "gamesPlayed": 34,
                                "wins": 20,
                                "losses": 11,
                                "otLosses": 3,
                                "points": 43,
                                "streakCode": "L",
                                "streakCount": 1,
                                "l10Wins": 5,
                                "l10Losses": 4,
                                "l10OtLosses": 1,
                            },
                        ]
                    },
                )
            )

            landing = await fetch_game_matchup_landing(2026020605)
            series = await fetch_game_season_series_and_form(2026020605)
            standings = await fetch_league_standings_snapshot(["wsh"])

        assert landing["status"] == "ok"
        assert landing["venue"] == "Capital One Arena"
        assert series["home_series_wins"] == 2
        assert series["home_last10_record"] == "7-2-1"
        assert series["home_streak"] == "W3"
        assert len(standings["teams"]) == 1
        assert standings["teams"][0]["team_abbrev"] == "WSH"
        assert standings["teams"][0]["l10_record"] == "7-2-1"

        # 404 maps to DataNotFound
        missing_url = f"{NHL_WEB_BASE_URL}/gamecenter/999999/landing"
        with respx.mock(assert_all_called=True) as router:
            router.get(missing_url).mock(return_value=httpx.Response(404))
            missing = await fetch_game_matchup_landing(999999)
        assert missing["status"] == "error"
        assert missing["error_type"] == "DataNotFound"

    async def test_team_roster_stats_normalizes_both_goalie_field_conventions(
        self,
    ) -> None:
        _install_fast_client()
        url = f"{NHL_WEB_BASE_URL}/club-stats/WSH/now"
        with respx.mock(assert_all_called=True) as router:
            router.get(url).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "season": 20262027,
                        "skaters": [
                            {
                                "playerId": 8478440,
                                "firstName": {"default": "Dylan"},
                                "lastName": {"default": "Strome"},
                                "positionCode": "C",
                                "gamesPlayed": 34,
                                "goals": 12,
                                "assists": 28,
                                "points": 40,
                            },
                            {
                                "playerId": 8471214,
                                "firstName": {"default": "Alex"},
                                "lastName": {"default": "Ovechkin"},
                                "positionCode": "L",
                                "gamesPlayed": 30,
                                "goals": 22,
                                "assists": 13,
                                "points": 35,
                            },
                            {
                                "playerId": 8474590,
                                "firstName": {"default": "John"},
                                "lastName": {"default": "Carlson"},
                                "positionCode": "D",
                                "gamesPlayed": 34,
                                "goals": 6,
                                "assists": 20,
                                "points": 26,
                            },
                        ],
                        "goalies": [
                            # Live club-stats field names: overtimeLosses / goalsAgainstAverage / savePercentage
                            {
                                "playerId": 8479292,
                                "firstName": {"default": "Charlie"},
                                "lastName": {"default": "Lindgren"},
                                "gamesPlayed": 20,
                                "wins": 13,
                                "losses": 5,
                                "overtimeLosses": 2,
                                "goalsAgainstAverage": 2.41,
                                "savePercentage": 0.918,
                                "shutouts": 2,
                            },
                            # Alternate landing field names: otLosses / goalsAgainstAvg / savePctg
                            {
                                "playerId": 8480313,
                                "firstName": {"default": "Logan"},
                                "lastName": {"default": "Thompson"},
                                "gamesPlayed": 16,
                                "wins": 11,
                                "losses": 3,
                                "otLosses": 1,
                                "goalsAgainstAvg": 2.35,
                                "savePctg": 0.922,
                                "shutouts": 1,
                            },
                        ],
                    },
                )
            )
            res = await fetch_team_roster_stats("WSH", top_skaters=2, top_goalies=2)

        assert res["status"] == "ok"
        assert len(res["top_skaters"]) == 2
        assert res["top_skaters"][0]["name"] == "Dylan Strome"
        assert res["top_skaters"][1]["name"] == "Alex Ovechkin"
        assert len(res["goalies"]) == 2
        assert res["goalies"][0]["name"] == "Charlie Lindgren"
        assert res["goalies"][0]["ot_losses"] == 2
        assert res["goalies"][0]["goals_against_avg"] == 2.41
        assert res["goalies"][0]["save_pctg"] == 0.918
        assert res["goalies"][1]["name"] == "Logan Thompson"
        assert res["goalies"][1]["ot_losses"] == 1
        assert res["goalies"][1]["goals_against_avg"] == 2.35
        assert res["goalies"][1]["save_pctg"] == 0.922


class TestPlayerTools:
    """Verify player search ambiguity, skater/goalie profiles, and deterministic streaks."""

    async def test_player_search_exact_not_found_and_ambiguous(self) -> None:
        _install_fast_client()
        search_url = f"{NHL_SEARCH_BASE_URL}/search/player"

        with respx.mock(assert_all_called=True) as router:
            router.get(search_url).mock(
                return_value=httpx.Response(
                    200,
                    json=[
                        {
                            "playerId": "8471214",
                            "name": "Alex Ovechkin",
                            "teamAbbrev": "WSH",
                            "positionCode": "L",
                            "sweaterNumber": 8,
                            "active": True,
                        }
                    ],
                )
            )
            exact = await search_nhl_player_by_name("Alex Ovechkin")
        assert exact["status"] == "ok"
        assert exact["player"]["player_id"] == 8471214

        with respx.mock(assert_all_called=True) as router:
            router.get(search_url).mock(return_value=httpx.Response(200, json=[]))
            missing = await search_nhl_player_by_name("Zxyq Nonexistent")
        assert missing["status"] == "error"
        assert missing["error_type"] == "PlayerNotFound"

        with respx.mock(assert_all_called=True) as router:
            router.get(search_url).mock(
                return_value=httpx.Response(
                    200,
                    json=[
                        {
                            "playerId": "8482100",
                            "name": "Cole Smith",
                            "teamAbbrev": "NSH",
                            "positionCode": "L",
                            "active": True,
                        },
                        {
                            "playerId": "8483500",
                            "name": "Will Smith",
                            "teamAbbrev": "SJS",
                            "positionCode": "C",
                            "active": True,
                        },
                    ],
                )
            )
            ambiguous = await search_nhl_player_by_name("Smith")
        assert ambiguous["status"] == "error"
        assert ambiguous["error_type"] == "AmbiguousPlayerMatch"
        assert len(ambiguous["candidates"]) == 2
        assert {c["name"] for c in ambiguous["candidates"]} == {
            "Cole Smith",
            "Will Smith",
        }

    async def test_player_profile_skater_goalie_and_no_active_stats(self) -> None:
        _install_fast_client()
        skater_url = f"{NHL_WEB_BASE_URL}/player/8471214/landing"
        goalie_url = f"{NHL_WEB_BASE_URL}/player/8479292/landing"
        empty_url = f"{NHL_WEB_BASE_URL}/player/8499999/landing"

        with respx.mock(assert_all_called=True) as router:
            router.get(skater_url).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "firstName": {"default": "Alex"},
                        "lastName": {"default": "Ovechkin"},
                        "position": "L",
                        "currentTeamAbbrev": "WSH",
                        "sweaterNumber": 8,
                        "isActive": True,
                        "featuredStats": {
                            "regularSeason": {
                                "subSeason": {
                                    "gamesPlayed": 30,
                                    "goals": 22,
                                    "assists": 13,
                                    "points": 35,
                                    "plusMinus": 10,
                                    "shots": 115,
                                    "powerPlayGoals": 7,
                                }
                            }
                        },
                    },
                )
            )
            router.get(goalie_url).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "firstName": {"default": "Charlie"},
                        "lastName": {"default": "Lindgren"},
                        "position": "G",
                        "currentTeamAbbrev": "WSH",
                        "sweaterNumber": 79,
                        "isActive": True,
                        "featuredStats": {
                            "regularSeason": {
                                "subSeason": {
                                    "gamesPlayed": 20,
                                    "wins": 13,
                                    "losses": 5,
                                    "otLosses": 2,
                                    "goalsAgainstAvg": 2.41,
                                    "savePctg": 0.918,
                                    "shutouts": 2,
                                }
                            }
                        },
                    },
                )
            )
            router.get(empty_url).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "firstName": {"default": "Rookie"},
                        "lastName": {"default": "Prospect"},
                        "position": "C",
                        "featuredStats": {},
                    },
                )
            )

            skater = await fetch_player_profile_and_season_stats(8471214)
            goalie = await fetch_player_profile_and_season_stats(8479292)
            no_stats = await fetch_player_profile_and_season_stats(8499999)

        assert skater["status"] == "ok"
        assert skater["is_goalie"] is False
        assert skater["skater_stats"]["goals"] == 22
        assert goalie["status"] == "ok"
        assert goalie["is_goalie"] is True
        assert goalie["goalie_stats"]["save_pctg"] == 0.918
        assert no_stats["status"] == "error"
        assert no_stats["error_type"] == "NoActiveSeasonStats"

    async def test_compute_player_recent_streaks_sorts_newest_first_skater_and_goalie(
        self,
    ) -> None:
        _install_fast_client()
        skater_log_url = f"{NHL_WEB_BASE_URL}/player/8471214/game-log/now"
        goalie_log_url = f"{NHL_WEB_BASE_URL}/player/8479292/game-log/now"

        # Deliberately unsorted input to verify deterministic newest-first sorting
        skater_games = [
            {
                "gameId": 1,
                "gameDate": "2026-12-10",
                "goals": 0,
                "assists": 0,
                "points": 0,
                "shots": 2,
            },
            {
                "gameId": 3,
                "gameDate": "2026-12-18",
                "goals": 1,
                "assists": 1,
                "points": 2,
                "shots": 5,
            },
            {
                "gameId": 2,
                "gameDate": "2026-12-15",
                "goals": 0,
                "assists": 2,
                "points": 2,
                "shots": 3,
            },
            {
                "gameId": 4,
                "gameDate": "2026-12-21",
                "goals": 2,
                "assists": 0,
                "points": 2,
                "shots": 6,
            },
        ]
        goalie_games = [
            {
                "gameId": 10,
                "gameDate": "2026-12-12",
                "decision": "L",
                "gamesStarted": 1,
                "shotsAgainst": 30,
                "goalsAgainst": 3,
                "savePctg": 0.900,
                "shutouts": 0,
            },
            {
                "gameId": 12,
                "gameDate": "2026-12-21",
                "decision": "W",
                "gamesStarted": 1,
                "shotsAgainst": 30,
                "goalsAgainst": 0,
                "savePctg": 1.000,
                "shutouts": 1,
            },
            {
                "gameId": 11,
                "gameDate": "2026-12-17",
                "decision": "W",
                "gamesStarted": 1,
                "shotsAgainst": 40,
                "goalsAgainst": 2,
                "savePctg": 0.950,
                "shutouts": 0,
            },
        ]

        with respx.mock(assert_all_called=True) as router:
            router.get(skater_log_url).mock(
                return_value=httpx.Response(200, json={"gameLog": skater_games})
            )
            router.get(goalie_log_url).mock(
                return_value=httpx.Response(200, json={"gameLog": goalie_games})
            )
            skater_streaks = await compute_player_recent_streaks(8471214)
            goalie_streaks = await compute_player_recent_streaks(8479292)

        # Newest-first: Dec 21 (2G,0A,2P), Dec 18 (1G,1A,2P), Dec 15 (0G,2A,2P), Dec 10 (0G,0A,0P)
        assert skater_streaks["status"] == "ok"
        assert skater_streaks["is_goalie"] is False
        assert skater_streaks["goal_streak"] == 2
        assert skater_streaks["assist_streak"] == 0
        assert skater_streaks["point_streak"] == 3
        assert skater_streaks["last_5_goals"] == 3
        assert skater_streaks["last_5_points"] == 6

        # Newest-first: Dec 21 (W, SO, 0/30), Dec 17 (W, 2/40), Dec 12 (L, 3/30) -> 95/100 = 0.95
        assert goalie_streaks["status"] == "ok"
        assert goalie_streaks["is_goalie"] is True
        assert goalie_streaks["goalie_win_streak"] == 2
        assert goalie_streaks["goalie_loss_streak"] == 0
        assert goalie_streaks["goalie_shutout_streak"] == 1
        assert goalie_streaks["goalie_last_5_record"] == "2-1-0"
        assert goalie_streaks["goalie_last_5_save_pctg"] == 0.95


class TestUserPreferencesAndHitlTools:
    """Verify preferences persistence, HITL confirmation pause/reject/approve, and safety guards."""

    def test_save_user_preferences_valid_and_invalid(self) -> None:
        ctx = _make_fake_tool_context()
        ok = save_user_preferences(ctx, preferred_team="edm", blurb_tone="Analytical")
        assert ok["status"] == "ok"
        assert ok["preferred_team"] == "EDM"
        assert ok["blurb_tone"] == "analytical"
        assert ctx.state["user:preferred_team"] == "EDM"
        assert ctx.state["user:blurb_tone"] == "analytical"

        assert save_user_preferences(ctx)["error_type"] == "InvalidInput"
        assert (
            save_user_preferences(ctx, preferred_team="BADTEAM")["error_type"]
            == "InvalidInput"
        )
        assert (
            save_user_preferences(ctx, blurb_tone="sarcastic")["error_type"]
            == "InvalidInput"
        )

    def test_hitl_function_tool_wrappers_require_confirmation(self) -> None:
        assert publish_game_blurb_draft_tool._require_confirmation is True
        assert clear_user_memory_and_preferences_tool._require_confirmation is True

    def test_publish_game_blurb_draft_pause_reject_approve_and_guards(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("GAMES_TEXTS_DIR", str(tmp_path))
        clear_settings_cache()

        sample_text = (
            "Today's Capitals Game:\nSat. Dec. 26\n TV: ESPN+/Hulu (Monumental)"
        )

        # 1. Pause (unconfirmed) -> requests confirmation, writes nothing
        pause_ctx = _make_fake_tool_context(confirmed=None)
        paused = publish_game_blurb_draft(
            pause_ctx,
            team_abbrev="WSH",
            game_date="2026-12-26",
            formatted_text=sample_text,
            has_game=True,
        )
        assert paused["status"] == "pending_confirmation"
        pause_ctx.request_confirmation.assert_called_once()
        assert not (tmp_path / "todays_caps_game.txt").exists()

        # 2. Rejected -> cancelled, writes nothing
        reject_ctx = _make_fake_tool_context(confirmed=False)
        rejected = publish_game_blurb_draft(
            reject_ctx,
            team_abbrev="WSH",
            game_date="2026-12-26",
            formatted_text=sample_text,
            has_game=True,
        )
        assert rejected["status"] == "cancelled"
        assert not (tmp_path / "todays_caps_game.txt").exists()

        # 3. Approved -> writes primary + archive files
        approve_ctx = _make_fake_tool_context(confirmed=True)
        published = publish_game_blurb_draft(
            approve_ctx,
            team_abbrev="WSH",
            game_date="2026-12-26",
            formatted_text=sample_text,
            has_game=True,
        )
        assert published["status"] == "published"
        primary_file = tmp_path / "todays_caps_game.txt"
        archive_file = tmp_path / "archive" / "2026-12-26_WSH.txt"
        assert primary_file.read_text(encoding="utf-8").strip() == sample_text
        assert archive_file.read_text(encoding="utf-8").strip() == sample_text

        # 4. read_only_mode rejection
        ro_ctx = _make_fake_tool_context(state={"read_only_mode": True}, confirmed=True)
        blocked = publish_game_blurb_draft(
            ro_ctx,
            team_abbrev="WSH",
            game_date="2026-12-26",
            formatted_text=sample_text,
            has_game=True,
        )
        assert blocked["status"] == "error"
        assert blocked["error_type"] == "InvalidInput"

        # 5. Path traversal rejection
        monkeypatch.setattr(
            "app.tools.user_state_tools.get_output_paths",
            lambda *args, **kwargs: (tmp_path / ".." / "escape.txt", None),
        )
        escape = publish_game_blurb_draft(
            approve_ctx,
            team_abbrev="WSH",
            game_date="2026-12-26",
            formatted_text=sample_text,
            has_game=False,
        )
        assert escape["status"] == "error"
        assert escape["error_type"] == "InvalidInput"

    def test_clear_user_memory_and_preferences_pause_reject_approve_and_readonly(
        self,
    ) -> None:
        initial = {"user:preferred_team": "WSH", "user:blurb_tone": "concise"}

        # 1. Pause
        pause_ctx = _make_fake_tool_context(state=dict(initial), confirmed=None)
        paused = clear_user_memory_and_preferences(pause_ctx)
        assert paused["status"] == "pending_confirmation"
        pause_ctx.request_confirmation.assert_called_once()
        assert pause_ctx.state["user:preferred_team"] == "WSH"

        # 2. Rejected
        reject_ctx = _make_fake_tool_context(state=dict(initial), confirmed=False)
        rejected = clear_user_memory_and_preferences(reject_ctx)
        assert rejected["status"] == "cancelled"
        assert reject_ctx.state["user:preferred_team"] == "WSH"

        # 3. Approved -> clears keys via None assignment
        approve_ctx = _make_fake_tool_context(state=dict(initial), confirmed=True)
        cleared = clear_user_memory_and_preferences(approve_ctx)
        assert cleared["status"] == "cleared"
        assert approve_ctx.state["user:preferred_team"] is None
        assert approve_ctx.state["user:blurb_tone"] is None

        # 4. read_only_mode rejection
        ro_ctx = _make_fake_tool_context(
            state={**initial, "read_only_mode": True}, confirmed=True
        )
        blocked = clear_user_memory_and_preferences(ro_ctx)
        assert blocked["status"] == "error"
        assert blocked["error_type"] == "InvalidInput"


class TestToolDocstringsAndNaming:
    """Static checks enforcing Rubric 1.1 (Google-style docstrings) and 1.2 (verb-first snake_case)."""

    _ALLOWED_VERB_PREFIXES = (
        "fetch_",
        "search_",
        "compute_",
        "format_",
        "save_",
        "publish_",
        "clear_",
    )
    _SNAKE_CASE_RE = re.compile(r"^[a-z][a-z0-9_]*$")

    def test_all_13_tools_registered_with_verb_first_snake_case_and_google_docstrings(
        self,
    ) -> None:
        assert len(ALL_TOOL_FUNCTIONS) == 13
        for fn in ALL_TOOL_FUNCTIONS:
            name = fn.__name__
            assert self._SNAKE_CASE_RE.match(name), f"{name} is not snake_case"
            assert name.startswith(self._ALLOWED_VERB_PREFIXES), (
                f"{name} does not start with a specific verb prefix"
            )

            doc = inspect.getdoc(fn) or ""
            assert doc, f"{name} is missing a docstring"
            assert "Args:" in doc, f"{name} docstring missing Args: section"
            assert "Returns:" in doc, f"{name} docstring missing Returns: section"
            assert "Error Types:" in doc, (
                f"{name} docstring missing Error Types: section"
            )
