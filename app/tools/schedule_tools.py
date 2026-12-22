"""NHL team schedule lookup tools (weekly schedule, next game, header helper)."""

from __future__ import annotations

from typing import Any

from google.adk.tools import ToolContext

from app.clients.nhl_api import get_nhl_client
from app.formatting.templates import resolve_team_names
from app.formatting.timezone import today_et
from app.schemas.nhl import (
    NextGameResult,
    ScheduledGame,
    TeamScheduleResult,
    validate_iso_date,
    validate_team_abbrev,
)
from app.tools._helpers import (
    make_tool_error,
    map_nhl_api_error,
    parse_scheduled_game,
)
from app.tools.formatting_tools import format_game_day_header

__all__ = [
    "fetch_next_scheduled_game",
    "fetch_team_weekly_schedule",
    "format_game_day_header",
]


def _extract_team_names_from_games(
    team_abbrev: str, games: list[ScheduledGame]
) -> tuple[str, str]:
    for game in games:
        team = (
            game.home_team if game.home_team.abbrev == team_abbrev else game.away_team
        )
        if team.abbrev == team_abbrev:
            return team.common_name, team.full_name
    return resolve_team_names(team_abbrev)


async def _find_next_future_game(
    team_abbrev: str,
    after_date: str,
    weekly_games: list[ScheduledGame],
) -> ScheduledGame | None:
    future_in_week = sorted(
        (g for g in weekly_games if g.game_date > after_date),
        key=lambda g: (g.game_date, g.start_time_utc),
    )
    if future_in_week:
        return future_in_week[0]

    try:
        season_payload = await get_nhl_client().get_club_schedule_season(team_abbrev)
    except Exception:
        return None

    raw_season_games = season_payload.get("games")
    if not isinstance(raw_season_games, list):
        return None

    parsed_future: list[ScheduledGame] = []
    for raw_game in raw_season_games:
        if not isinstance(raw_game, dict):
            continue
        parsed = parse_scheduled_game(raw_game, target_team_abbrev=team_abbrev)
        if parsed is not None and parsed.game_date > after_date:
            parsed_future.append(parsed)
    parsed_future.sort(key=lambda g: (g.game_date, g.start_time_utc))
    return parsed_future[0] if parsed_future else None


async def fetch_team_weekly_schedule(
    team_abbrev: str = "WSH",
    target_date: str | None = None,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Fetch an NHL team's weekly schedule and resolve whether it plays on ``target_date``.

    Purpose:
        Queries ``/v1/club-schedule/{team_abbrev}/week/{date}`` and matches
        games strictly by ``game["gameDate"] == target_date`` in
        ``America/New_York`` (never UTC date). On an off-day, automatically
        looks up the next scheduled game from the weekly or season schedule.

    When to call / skip:
        Call this tool first whenever asked for a pre-game blurb, game schedule,
        broadcast info, or whether a team plays today/on a specific date. Skip
        for standalone player stats queries that do not depend on a game date.

    Args:
        team_abbrev: 3-letter uppercase NHL team code (default ``"WSH"``,
            e.g. ``"WSH"``, ``"EDM"``, ``"TOR"``).
        target_date: Optional calendar date in ``YYYY-MM-DD`` format
            (``America/New_York``), e.g. ``"2026-12-26"``. Defaults to today in
            ``America/New_York`` when omitted.

    Returns:
        A validated ``TeamScheduleResult`` dict containing ``status="ok"``,
        ``team_abbrev``, ``team_common_name``, ``team_full_name``,
        ``target_date``, ``has_game``, ``game`` (when ``has_game=True``),
        ``next_game`` (when ``has_game=False`` and an upcoming game exists),
        and ``week_games_count``.

    Error Types:
        - ``InvalidInput``: Invalid 3-letter ``team_abbrev`` or malformed
          ``target_date`` (must be ``YYYY-MM-DD``).
        - ``DataNotFound``: Team abbreviation not recognized by NHL API (HTTP 404).
        - ``RateLimited``: NHL API returned HTTP 429 after retries.
        - ``NetworkTimeout``: NHL API request timed out after retries.
        - ``UpstreamHttpError``: Other NHL API server or transport failure.
    """
    try:
        normalized_team = validate_team_abbrev(team_abbrev)
        resolved_date = (
            validate_iso_date(target_date)
            if target_date and target_date.strip()
            else today_et()
        )
    except ValueError as exc:
        return make_tool_error(
            "InvalidInput",
            str(exc),
            "Provide a valid 3-letter NHL team code (e.g. 'WSH') and optional YYYY-MM-DD date.",
        )

    try:
        payload = await get_nhl_client().get_club_schedule_week(
            normalized_team, resolved_date
        )
    except Exception as exc:
        return map_nhl_api_error(
            exc,
            context=f"fetching weekly schedule for {normalized_team} on {resolved_date}",
        )

    raw_games = payload.get("games")
    parsed_games: list[ScheduledGame] = []
    if isinstance(raw_games, list):
        for raw_game in raw_games:
            if not isinstance(raw_game, dict):
                continue
            parsed = parse_scheduled_game(raw_game, target_team_abbrev=normalized_team)
            if parsed is not None:
                parsed_games.append(parsed)

    matched_game: ScheduledGame | None = None
    for game in parsed_games:
        if game.game_date == resolved_date:
            matched_game = game
            break

    next_game: ScheduledGame | None = None
    if matched_game is None:
        next_game = await _find_next_future_game(
            normalized_team, resolved_date, parsed_games
        )

    games_for_names = [
        g for g in [matched_game, next_game, *parsed_games] if g is not None
    ]
    common_name, full_name = _extract_team_names_from_games(
        normalized_team, games_for_names
    )

    result = TeamScheduleResult(
        team_abbrev=normalized_team,
        team_common_name=common_name,
        team_full_name=full_name,
        target_date=resolved_date,
        has_game=matched_game is not None,
        game=matched_game,
        next_game=next_game,
        week_games_count=len(parsed_games),
    ).model_dump(mode="json")

    if tool_context is not None:
        tool_context.state["resolved_schedule"] = result
    return result


async def fetch_next_scheduled_game(
    team_abbrev: str = "WSH",
    after_date: str | None = None,
) -> dict[str, Any]:
    """Find an NHL team's next scheduled game strictly after ``after_date``.

    Purpose:
        Queries ``/v1/club-schedule-season/{team_abbrev}/now`` (with weekly
        schedule fallback) to identify the earliest scheduled game with
        ``gameDate > after_date`` in ``America/New_York``.

    When to call / skip:
        Call this tool when the user asks "when is the next game?" or when an
        off-day response needs an explicit upcoming game lookup. Skip if
        ``fetch_team_weekly_schedule`` already returned a populated ``next_game``.

    Args:
        team_abbrev: 3-letter uppercase NHL team code (default ``"WSH"``,
            e.g. ``"WSH"``, ``"BOS"``).
        after_date: Optional cutoff date in ``YYYY-MM-DD`` format
            (``America/New_York``), e.g. ``"2026-12-22"``. Defaults to today in
            ``America/New_York``.

    Returns:
        A validated ``NextGameResult`` dict with ``status="ok"``,
        ``team_abbrev``, ``team_common_name``, ``team_full_name``,
        ``after_date``, and ``next_game``.

    Error Types:
        - ``InvalidInput``: Invalid ``team_abbrev`` or ``after_date``.
        - ``NoGameScheduled``: No upcoming games exist after ``after_date`` in
          the current season schedule.
        - ``DataNotFound``: Team abbreviation not found (HTTP 404).
        - ``RateLimited``: NHL API returned HTTP 429 after retries.
        - ``NetworkTimeout``: NHL API request timed out after retries.
        - ``UpstreamHttpError``: Other NHL API server or transport failure.
    """
    try:
        normalized_team = validate_team_abbrev(team_abbrev)
        resolved_after = (
            validate_iso_date(after_date)
            if after_date and after_date.strip()
            else today_et()
        )
    except ValueError as exc:
        return make_tool_error(
            "InvalidInput",
            str(exc),
            "Provide a valid 3-letter NHL team abbreviation and optional YYYY-MM-DD date.",
        )

    try:
        payload = await get_nhl_client().get_club_schedule_season(normalized_team)
    except Exception as exc:
        return map_nhl_api_error(
            exc,
            context=f"fetching season schedule for {normalized_team} after {resolved_after}",
        )

    raw_games = payload.get("games")
    all_games: list[ScheduledGame] = []
    if isinstance(raw_games, list):
        for raw_game in raw_games:
            if not isinstance(raw_game, dict):
                continue
            parsed = parse_scheduled_game(raw_game, target_team_abbrev=normalized_team)
            if parsed is not None:
                all_games.append(parsed)

    future_games = sorted(
        (g for g in all_games if g.game_date > resolved_after),
        key=lambda g: (g.game_date, g.start_time_utc),
    )
    if not future_games:
        _, full_name = _extract_team_names_from_games(normalized_team, all_games)
        return make_tool_error(
            "NoGameScheduled",
            f"No upcoming games found for {full_name} ({normalized_team}) after {resolved_after}.",
            "Inform the user clearly that no further games are scheduled on the current NHL calendar.",
            retryable=False,
            details={"team_abbrev": normalized_team, "after_date": resolved_after},
        )

    next_game = future_games[0]
    common_name, full_name = _extract_team_names_from_games(
        normalized_team, [next_game]
    )
    return NextGameResult(
        team_abbrev=normalized_team,
        team_common_name=common_name,
        team_full_name=full_name,
        after_date=resolved_after,
        next_game=next_game,
    ).model_dump(mode="json")
