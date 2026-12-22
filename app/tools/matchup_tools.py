"""NHL matchup, season-series, standings, and team roster stats tools."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.clients.nhl_api import get_nhl_client
from app.schemas.nhl import (
    GameMatchupLandingResult,
    RosterGoalieStats,
    RosterSkaterStats,
    SeasonSeriesAndFormResult,
    StandingsSnapshotResult,
    TeamRosterStatsResult,
    TeamStandingEntry,
    validate_team_abbrev,
)
from app.tools._helpers import (
    extract_localized_str,
    make_tool_error,
    map_nhl_api_error,
    parse_broadcasts,
    parse_team_summary,
    validate_positive_int,
)


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _parse_last10_team_block(raw_block: Any) -> tuple[str | None, str | None]:
    """Extract (record, streak) from right-rail last10Record team sub-objects."""
    if not isinstance(raw_block, dict):
        return None, None
    record_raw = raw_block.get("record")
    record = (
        str(record_raw).strip()
        if isinstance(record_raw, str) and record_raw.strip()
        else None
    )
    streak_type = str(raw_block.get("streakType") or "").strip()
    streak_count = raw_block.get("streak")
    streak: str | None = None
    if streak_type and isinstance(streak_count, int) and streak_count > 0:
        streak = f"{streak_type}{streak_count}"
    elif isinstance(raw_block.get("streak"), str) and raw_block["streak"].strip():
        streak = raw_block["streak"].strip()
    return record, streak


async def fetch_game_matchup_landing(game_id: int) -> dict[str, Any]:
    """Fetch gamecenter landing details (teams, records, venue, broadcasts) for a game.

    Purpose:
        Queries ``/v1/gamecenter/{game_id}/landing`` to retrieve authoritative
        game metadata including home/away team names, records, venue, start
        time, game state, and TV broadcasts.

    When to call / skip:
        Call during game-day matchup research after ``fetch_team_weekly_schedule``
        returns a valid ``game_id``. Skip on off-days or standalone player
        lookups.

    Args:
        game_id: Positive integer NHL game ID (e.g. ``2026020605``).

    Returns:
        A validated ``GameMatchupLandingResult`` dict with ``status="ok"``,
        ``game_id``, ``game_date``, ``start_time_utc``, ``venue``,
        ``game_state``, ``home_team``, ``away_team``, and ``tv_broadcasts``.

    Error Types:
        - ``InvalidInput``: ``game_id`` is not a positive integer.
        - ``DataNotFound``: Game ID does not exist (HTTP 404) or missing team data.
        - ``RateLimited``: NHL API returned HTTP 429 after retries.
        - ``NetworkTimeout``: NHL API timed out after retries.
        - ``UpstreamHttpError``: Other NHL API server or transport failure.
    """
    valid_id = validate_positive_int(game_id, field_name="game_id")
    if valid_id is None:
        return make_tool_error(
            "InvalidInput",
            f"Invalid game_id={game_id!r}; expected a positive integer.",
            "Pass the integer game_id returned by fetch_team_weekly_schedule.",
        )

    try:
        payload = await get_nhl_client().get_gamecenter_landing(valid_id)
    except Exception as exc:
        return map_nhl_api_error(
            exc, context=f"fetching gamecenter landing for game_id={valid_id}"
        )

    home_raw = payload.get("homeTeam")
    away_raw = payload.get("awayTeam")
    game_date = str(payload.get("gameDate") or "").strip()
    start_time_utc = str(payload.get("startTimeUTC") or "").strip()
    if (
        not isinstance(home_raw, dict)
        or not isinstance(away_raw, dict)
        or not game_date
        or not start_time_utc
    ):
        return make_tool_error(
            "DataNotFound",
            f"Gamecenter landing payload for game_id={valid_id} is missing required team or time fields.",
            "Verify game_id from fetch_team_weekly_schedule and retry.",
        )

    try:
        return GameMatchupLandingResult(
            game_id=valid_id,
            game_date=game_date,
            start_time_utc=start_time_utc,
            venue=extract_localized_str(payload.get("venue")),
            game_state=str(payload.get("gameState") or "").strip(),
            home_team=parse_team_summary(home_raw),
            away_team=parse_team_summary(away_raw),
            tv_broadcasts=parse_broadcasts(payload.get("tvBroadcasts")),
        ).model_dump(mode="json")
    except (ValidationError, ValueError) as exc:
        return make_tool_error(
            "UpstreamHttpError",
            f"Malformed gamecenter landing payload for game_id={valid_id}: {exc}",
            "Retry once or inform the user that live NHL gamecenter data could not be validated.",
            retryable=True,
            details={"game_id": valid_id, "error_class": type(exc).__name__},
        )


async def fetch_game_season_series_and_form(game_id: int) -> dict[str, Any]:
    """Fetch head-to-head season series, last-10 form, streaks, and team stats for a game.

    Purpose:
        Queries ``/v1/gamecenter/{game_id}/right-rail`` to retrieve season
        series win counts, previous meetings between the two teams, each team's
        last-10 record and streak, and team-level season statistical comparisons
        (PP%, PK%, GF/G, GA/G when provided).

    When to call / skip:
        Call during game-day research alongside ``fetch_game_matchup_landing``
        to ground storyline angles in head-to-head history and team form. Skip
        on off-days or standalone player lookups.

    Args:
        game_id: Positive integer NHL game ID (e.g. ``2026020605``).

    Returns:
        A validated ``SeasonSeriesAndFormResult`` dict with ``status="ok"``,
        ``away_series_wins``, ``home_series_wins``, ``season_series_games``,
        ``away_last10_record``, ``away_streak``, ``home_last10_record``,
        ``home_streak``, ``away_team_stats``, and ``home_team_stats``.

    Error Types:
        - ``InvalidInput``: ``game_id`` is not a positive integer.
        - ``DataNotFound``: Game ID not found (HTTP 404).
        - ``RateLimited``: NHL API returned HTTP 429 after retries.
        - ``NetworkTimeout``: NHL API timed out after retries.
        - ``UpstreamHttpError``: Other NHL API server or transport failure.
    """
    valid_id = validate_positive_int(game_id, field_name="game_id")
    if valid_id is None:
        return make_tool_error(
            "InvalidInput",
            f"Invalid game_id={game_id!r}; expected a positive integer.",
            "Pass the integer game_id returned by fetch_team_weekly_schedule.",
        )

    try:
        payload = await get_nhl_client().get_gamecenter_right_rail(valid_id)
    except Exception as exc:
        return map_nhl_api_error(
            exc, context=f"fetching season series and form for game_id={valid_id}"
        )

    series_wins = payload.get("seasonSeriesWins")
    if not isinstance(series_wins, dict):
        series_wins = {}
    away_series_wins = max(0, _safe_int(series_wins.get("awayTeamWins"), 0))
    home_series_wins = max(0, _safe_int(series_wins.get("homeTeamWins"), 0))

    raw_series = payload.get("seasonSeries")
    season_series_games: list[dict[str, Any]] = []
    if isinstance(raw_series, list):
        for entry in raw_series:
            if not isinstance(entry, dict):
                continue
            away_info = (
                entry.get("awayTeam") if isinstance(entry.get("awayTeam"), dict) else {}
            )
            home_info = (
                entry.get("homeTeam") if isinstance(entry.get("homeTeam"), dict) else {}
            )
            season_series_games.append(
                {
                    "game_id": entry.get("id"),
                    "game_date": str(entry.get("gameDate") or ""),
                    "game_state": str(entry.get("gameState") or ""),
                    "away_abbrev": extract_localized_str(
                        away_info.get("abbrev")
                    ).upper(),
                    "away_score": away_info.get("score"),
                    "home_abbrev": extract_localized_str(
                        home_info.get("abbrev")
                    ).upper(),
                    "home_score": home_info.get("score"),
                }
            )

    last10 = payload.get("last10Record")
    if not isinstance(last10, dict):
        last10 = {}
    away_l10, away_streak = _parse_last10_team_block(last10.get("awayTeam"))
    home_l10, home_streak = _parse_last10_team_block(last10.get("homeTeam"))

    team_season_stats = payload.get("teamSeasonStats")
    if not isinstance(team_season_stats, dict):
        team_season_stats = {}
    away_stats = team_season_stats.get("awayTeam")
    home_stats = team_season_stats.get("homeTeam")

    return SeasonSeriesAndFormResult(
        game_id=valid_id,
        away_series_wins=away_series_wins,
        home_series_wins=home_series_wins,
        season_series_games=season_series_games,
        away_last10_record=away_l10,
        away_streak=away_streak,
        home_last10_record=home_l10,
        home_streak=home_streak,
        away_team_stats=dict(away_stats) if isinstance(away_stats, dict) else {},
        home_team_stats=dict(home_stats) if isinstance(home_stats, dict) else {},
    ).model_dump(mode="json")


async def fetch_league_standings_snapshot(
    team_abbrevs: list[str] | None = None,
) -> dict[str, Any]:
    """Fetch current NHL standings, optionally filtered to specific teams.

    Purpose:
        Queries ``/v1/standings/now`` to retrieve division/wildcard ranks,
        W-L-OT records, points, active streaks, and last-10 records.

    When to call / skip:
        Call when comparing two teams' standings, division race context, or
        answering standings questions. Pass ``team_abbrevs`` (e.g.
        ``["WSH", "CBJ"]``) during pre-game research to keep context compact.
        Skip for individual player stat lookups that do not need standings.

    Args:
        team_abbrevs: Optional list of 3-letter NHL team codes to filter by
            (e.g. ``["WSH", "CBJ"]``). When omitted, returns all 32 teams.

    Returns:
        A validated ``StandingsSnapshotResult`` dict with ``status="ok"`` and
        ``teams`` list of ``TeamStandingEntry`` records.

    Error Types:
        - ``InvalidInput``: Any element in ``team_abbrevs`` is not a valid
          3-letter NHL team abbreviation.
        - ``DataNotFound``: None of the requested ``team_abbrevs`` appeared in
          current NHL standings.
        - ``RateLimited``: NHL API returned HTTP 429 after retries.
        - ``NetworkTimeout``: NHL API timed out after retries.
        - ``UpstreamHttpError``: Other NHL API server or transport failure.
    """
    filter_set: set[str] | None = None
    if team_abbrevs is not None:
        filter_set = set()
        for code in team_abbrevs:
            try:
                filter_set.add(validate_team_abbrev(code))
            except ValueError as exc:
                return make_tool_error(
                    "InvalidInput",
                    str(exc),
                    "Provide valid 3-letter NHL team abbreviations (e.g. ['WSH', 'CBJ']).",
                )

    try:
        payload = await get_nhl_client().get_standings_now()
    except Exception as exc:
        return map_nhl_api_error(exc, context="fetching NHL league standings")

    raw_rows = payload.get("standings")
    if not isinstance(raw_rows, list):
        return make_tool_error(
            "DataNotFound",
            "NHL standings response did not contain a standings list.",
            "Retry once or inform the user that standings are temporarily unavailable.",
        )

    teams: list[TeamStandingEntry] = []
    for row in raw_rows:
        if not isinstance(row, dict):
            continue
        abbrev = extract_localized_str(row.get("teamAbbrev")).upper()
        if not abbrev or len(abbrev) != 3 or not abbrev.isalpha():
            continue
        if filter_set is not None and abbrev not in filter_set:
            continue

        team_name = extract_localized_str(row.get("teamName")) or abbrev
        l10_w = max(0, _safe_int(row.get("l10Wins"), 0))
        l10_l = max(0, _safe_int(row.get("l10Losses"), 0))
        l10_ot = max(0, _safe_int(row.get("l10OtLosses"), 0))

        try:
            teams.append(
                TeamStandingEntry(
                    team_abbrev=abbrev,
                    team_name=team_name,
                    division_name=str(row.get("divisionName") or "").strip(),
                    division_rank=max(0, _safe_int(row.get("divisionSequence"), 0)),
                    wildcard_rank=max(0, _safe_int(row.get("wildcardSequence"), 0)),
                    games_played=max(0, _safe_int(row.get("gamesPlayed"), 0)),
                    wins=max(0, _safe_int(row.get("wins"), 0)),
                    losses=max(0, _safe_int(row.get("losses"), 0)),
                    ot_losses=max(0, _safe_int(row.get("otLosses"), 0)),
                    points=max(0, _safe_int(row.get("points"), 0)),
                    streak_code=str(row.get("streakCode") or "").strip(),
                    streak_count=max(0, _safe_int(row.get("streakCount"), 0)),
                    l10_record=f"{l10_w}-{l10_l}-{l10_ot}",
                )
            )
        except (ValidationError, ValueError):
            continue

    if filter_set is not None and not teams:
        return make_tool_error(
            "DataNotFound",
            f"No standings records found for team_abbrevs={sorted(filter_set)}.",
            "Verify the 3-letter NHL team abbreviations and retry.",
            details={"requested_teams": sorted(filter_set)},
        )

    return StandingsSnapshotResult(teams=teams).model_dump(mode="json")


async def fetch_team_roster_stats(
    team_abbrev: str,
    top_skaters: int = 6,
    top_goalies: int = 2,
) -> dict[str, Any]:
    """Fetch top skaters and goalies for an NHL team from current-season club stats.

    Purpose:
        Queries ``/v1/club-stats/{team_abbrev}/now``, sorts skaters by points
        descending (tie-breaking on goals descending) and goalies by games
        played descending, and normalizes NHL goalie field names
        (``overtimeLosses``/``otLosses``, ``goalsAgainstAverage``/``goalsAgainstAvg``,
        ``savePercentage``/``savePctg``).

    When to call / skip:
        Call during game-day player research to identify the top skaters and
        goalies for each team before fetching recent streaks. Skip when the
        user already asked about a single named player (use
        ``search_nhl_player_by_name`` instead).

    Args:
        team_abbrev: 3-letter uppercase NHL team code (e.g. ``"WSH"``).
        top_skaters: Maximum number of top point-scoring skaters to return
            (clamped to ``1..20``, default ``6``).
        top_goalies: Maximum number of top goalies by games played to return
            (clamped to ``1..4``, default ``2``).

    Returns:
        A validated ``TeamRosterStatsResult`` dict with ``status="ok"``,
        ``team_abbrev``, ``season``, ``top_skaters``, and ``goalies``.

    Error Types:
        - ``InvalidInput``: Invalid 3-letter ``team_abbrev``.
        - ``DataNotFound``: Team club-stats resource not found (HTTP 404).
        - ``NoActiveSeasonStats``: Club-stats returned zero skaters and zero goalies.
        - ``RateLimited``: NHL API returned HTTP 429 after retries.
        - ``NetworkTimeout``: NHL API timed out after retries.
        - ``UpstreamHttpError``: Other NHL API server or transport failure.
    """
    try:
        normalized_team = validate_team_abbrev(team_abbrev)
    except ValueError as exc:
        return make_tool_error(
            "InvalidInput",
            str(exc),
            "Provide a valid 3-letter NHL team abbreviation such as 'WSH'.",
        )

    skater_limit = max(1, min(_safe_int(top_skaters, 6), 20))
    goalie_limit = max(1, min(_safe_int(top_goalies, 2), 4))

    try:
        payload = await get_nhl_client().get_club_stats_now(normalized_team)
    except Exception as exc:
        return map_nhl_api_error(
            exc, context=f"fetching club roster stats for {normalized_team}"
        )

    raw_skaters = payload.get("skaters")
    raw_goalies = payload.get("goalies")
    skaters: list[RosterSkaterStats] = []
    goalies: list[RosterGoalieStats] = []

    if isinstance(raw_skaters, list):
        for entry in raw_skaters:
            if not isinstance(entry, dict):
                continue
            pid = validate_positive_int(entry.get("playerId"), field_name="playerId")
            if pid is None:
                continue
            first = extract_localized_str(entry.get("firstName"))
            last = extract_localized_str(entry.get("lastName"))
            name = f"{first} {last}".strip() or f"Player {pid}"
            position = str(entry.get("positionCode") or "F").strip() or "F"
            try:
                skaters.append(
                    RosterSkaterStats(
                        player_id=pid,
                        name=name,
                        position=position,
                        games_played=max(0, _safe_int(entry.get("gamesPlayed"), 0)),
                        goals=max(0, _safe_int(entry.get("goals"), 0)),
                        assists=max(0, _safe_int(entry.get("assists"), 0)),
                        points=max(0, _safe_int(entry.get("points"), 0)),
                        plus_minus=(
                            _safe_int(entry.get("plusMinus"))
                            if entry.get("plusMinus") is not None
                            else None
                        ),
                        shots=(
                            max(0, _safe_int(entry.get("shots"), 0))
                            if entry.get("shots") is not None
                            else None
                        ),
                        power_play_goals=(
                            max(0, _safe_int(entry.get("powerPlayGoals"), 0))
                            if entry.get("powerPlayGoals") is not None
                            else None
                        ),
                    )
                )
            except (ValidationError, ValueError):
                continue

    if isinstance(raw_goalies, list):
        for entry in raw_goalies:
            if not isinstance(entry, dict):
                continue
            pid = validate_positive_int(entry.get("playerId"), field_name="playerId")
            if pid is None:
                continue
            first = extract_localized_str(entry.get("firstName"))
            last = extract_localized_str(entry.get("lastName"))
            name = f"{first} {last}".strip() or f"Goalie {pid}"
            ot_raw = (
                entry.get("overtimeLosses")
                if entry.get("overtimeLosses") is not None
                else entry.get("otLosses")
            )
            gaa_raw = (
                entry.get("goalsAgainstAverage")
                if entry.get("goalsAgainstAverage") is not None
                else entry.get("goalsAgainstAvg")
            )
            sv_raw = (
                entry.get("savePercentage")
                if entry.get("savePercentage") is not None
                else entry.get("savePctg")
            )
            save_pctg = max(0.0, min(1.0, _safe_float(sv_raw, 0.0)))
            try:
                goalies.append(
                    RosterGoalieStats(
                        player_id=pid,
                        name=name,
                        games_played=max(0, _safe_int(entry.get("gamesPlayed"), 0)),
                        wins=max(0, _safe_int(entry.get("wins"), 0)),
                        losses=max(0, _safe_int(entry.get("losses"), 0)),
                        ot_losses=max(0, _safe_int(ot_raw, 0)),
                        goals_against_avg=max(0.0, round(_safe_float(gaa_raw, 0.0), 3)),
                        save_pctg=round(save_pctg, 4),
                        shutouts=max(0, _safe_int(entry.get("shutouts"), 0)),
                    )
                )
            except (ValidationError, ValueError):
                continue

    if not skaters and not goalies:
        return make_tool_error(
            "NoActiveSeasonStats",
            f"No current-season skater or goalie stats found for {normalized_team}.",
            "Inform the user that current-season roster stats are not yet populated for this team.",
            details={"team_abbrev": normalized_team},
        )

    skaters.sort(key=lambda s: (s.points, s.goals, s.games_played), reverse=True)
    goalies.sort(key=lambda g: (g.games_played, g.wins), reverse=True)

    season_raw = payload.get("season")
    season = _safe_int(season_raw) if season_raw is not None else None

    return TeamRosterStatsResult(
        team_abbrev=normalized_team,
        season=season,
        top_skaters=skaters[:skater_limit],
        goalies=goalies[:goalie_limit],
    ).model_dump(mode="json")
