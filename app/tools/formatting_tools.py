"""Deterministic game-day header and off-day notice formatting tool."""

from __future__ import annotations

from typing import Any

from google.adk.tools import ToolContext

from app.formatting.broadcasts import format_broadcasts
from app.formatting.templates import (
    build_location_str,
    format_next_game_summary,
    get_output_filenames,
    render_game_day_header,
    render_off_day_text,
    resolve_team_names,
)
from app.formatting.timezone import format_et_date, format_et_time, parse_utc_to_et
from app.schemas.blurb import FormattedHeaderResult
from app.schemas.nhl import validate_iso_date, validate_team_abbrev
from app.tools._helpers import make_tool_error


def format_game_day_header(
    team_abbrev: str,
    game_date: str,
    has_game: bool = True,
    start_time_utc: str | None = None,
    tv_broadcasts: list[str] | None = None,
    home_team_abbrev: str | None = None,
    home_team_name: str | None = None,
    away_team_abbrev: str | None = None,
    away_team_name: str | None = None,
    is_home: bool | None = None,
    opponent_full_name: str | None = None,
    team_common_name: str | None = None,
    team_full_name: str | None = None,
    next_game_start_time_utc: str | None = None,
    next_game_is_home: bool | None = None,
    next_game_opponent_full_name: str | None = None,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Deterministically format the exact NHL game-day header or off-day notice.

    Purpose:
        Converts verified NHL schedule metadata into the exact required
        ``America/New_York`` header block (with TV broadcast priority rules and
        single-space indented metadata lines) or the exact off-day message,
        along with canonical primary and archive filenames.

    When to call / skip:
        Call this tool whenever formatting a game-day header or off-day message
        for ``pregame_blurb_pipeline`` or publishing a blurb. Do NOT manually
        reformat timestamps or TV channel lines in free-form prose. Skip this
        tool for standalone player stats queries that do not render a game card.

    Args:
        team_abbrev: 3-letter uppercase NHL team code (e.g. ``"WSH"``, ``"EDM"``).
        game_date: Calendar date in ``YYYY-MM-DD`` format (``America/New_York``),
            e.g. ``"2026-12-26"``.
        has_game: ``True`` if the team plays on ``game_date``, ``False`` for an
            off-day. Defaults to ``True``.
        start_time_utc: ISO-8601 UTC start timestamp required when ``has_game``
            is ``True`` (e.g. ``"2026-12-27T01:00:00Z"``).
        tv_broadcasts: List of raw NHL TV/streaming network codes from schedule
            data (e.g. ``["MNMT", "NHLN", "ESPN+"]``).
        home_team_abbrev: Optional 3-letter home team code used to derive
            ``is_home`` and opponent when ``is_home``/``opponent_full_name`` are
            omitted (e.g. ``"WSH"``).
        home_team_name: Optional full home team name (e.g. ``"Washington Capitals"``).
        away_team_abbrev: Optional 3-letter away team code (e.g. ``"CBJ"``).
        away_team_name: Optional full away team name (e.g. ``"Columbus Blue Jackets"``).
        is_home: Optional boolean indicating whether ``team_abbrev`` is home.
        opponent_full_name: Optional full name of the opponent (e.g.
            ``"Toronto Maple Leafs"``).
        team_common_name: Optional team common name (e.g. ``"Capitals"``);
            auto-resolved from the 32-team NHL directory when omitted.
        team_full_name: Optional team full name (e.g. ``"Washington Capitals"``);
            auto-resolved when omitted.
        next_game_start_time_utc: Optional ISO-8601 UTC timestamp for the next
            scheduled game on off-days.
        next_game_is_home: Optional home/away flag for the next scheduled game.
        next_game_opponent_full_name: Optional full opponent name for the next
            scheduled game.

    Returns:
        A validated ``FormattedHeaderResult`` dict with ``status="ok"``,
        ``header_text``, ``formatted_date``, ``formatted_time``, ``tv_line``,
        ``location_str``, ``primary_filename``, and ``archive_filename`` (or a
        ``ToolErrorResult`` dict on invalid inputs).

    Error Types:
        - ``InvalidInput``: Malformed ``team_abbrev``, invalid ``game_date``,
          missing ``start_time_utc``/opponent metadata on a game day, or
          unparseable UTC timestamp.
    """
    try:
        normalized_team = validate_team_abbrev(team_abbrev)
        normalized_date = validate_iso_date(game_date)
    except ValueError as exc:
        return make_tool_error(
            "InvalidInput",
            str(exc),
            "Provide a valid 3-letter NHL team abbreviation (e.g. 'WSH') and YYYY-MM-DD date.",
        )

    fallback_common, fallback_full = resolve_team_names(normalized_team)
    resolved_common = (team_common_name or "").strip() or fallback_common
    resolved_full = (team_full_name or "").strip() or fallback_full
    primary_filename, archive_filename = get_output_filenames(
        normalized_team, normalized_date, has_game
    )

    if not has_game:
        next_summary: str | None = None
        if (
            next_game_start_time_utc
            and next_game_is_home is not None
            and next_game_opponent_full_name
        ):
            try:
                next_summary = format_next_game_summary(
                    next_game_start_time_utc,
                    next_game_is_home,
                    next_game_opponent_full_name,
                )
            except ValueError as exc:
                return make_tool_error(
                    "InvalidInput",
                    f"Invalid next_game_start_time_utc timestamp: {exc}",
                    "Pass an ISO-8601 UTC timestamp such as '2026-12-27T01:00:00Z'.",
                )
        off_day_text = render_off_day_text(resolved_full, next_summary)
        result = FormattedHeaderResult(
            team_abbrev=normalized_team,
            team_common_name=resolved_common,
            team_full_name=resolved_full,
            game_date=normalized_date,
            has_game=False,
            header_text=off_day_text,
            primary_filename=primary_filename,
            archive_filename=archive_filename,
        ).model_dump(mode="json")
        if tool_context is not None:
            tool_context.state["formatted_header"] = result
        return result

    if not start_time_utc or not start_time_utc.strip():
        return make_tool_error(
            "InvalidInput",
            "start_time_utc is required when has_game is True.",
            "Pass the game's startTimeUTC from fetch_team_weekly_schedule.",
        )

    try:
        dt_et = parse_utc_to_et(start_time_utc)
    except ValueError as exc:
        return make_tool_error(
            "InvalidInput",
            f"Could not parse start_time_utc={start_time_utc!r}: {exc}",
            "Pass an ISO-8601 UTC timestamp such as '2026-12-27T01:00:00Z'.",
        )

    resolved_is_home = is_home
    resolved_opponent = (opponent_full_name or "").strip()

    if resolved_is_home is None or not resolved_opponent:
        if home_team_abbrev and away_team_abbrev:
            try:
                home_code = validate_team_abbrev(home_team_abbrev)
                away_code = validate_team_abbrev(away_team_abbrev)
            except ValueError as exc:
                return make_tool_error(
                    "InvalidInput",
                    str(exc),
                    "Provide valid 3-letter home_team_abbrev and away_team_abbrev codes.",
                )
            derived_is_home = home_code == normalized_team
            if resolved_is_home is None:
                resolved_is_home = derived_is_home
            if not resolved_opponent:
                if resolved_is_home:
                    resolved_opponent = (
                        away_team_name or ""
                    ).strip() or resolve_team_names(away_code)[1]
                else:
                    resolved_opponent = (
                        home_team_name or ""
                    ).strip() or resolve_team_names(home_code)[1]

    if resolved_is_home is None or not resolved_opponent:
        return make_tool_error(
            "InvalidInput",
            "Either (is_home, opponent_full_name) or (home_team_abbrev, home_team_name, away_team_abbrev, away_team_name) must be provided.",
            "Pass home/away team details returned by fetch_team_weekly_schedule.",
        )

    formatted_date = format_et_date(dt_et)
    formatted_time = format_et_time(dt_et)
    tv_line = format_broadcasts(tv_broadcasts or [], team_abbrev=normalized_team)
    location_str = build_location_str(resolved_is_home, resolved_opponent)
    header_text = render_game_day_header(
        team_common_name=resolved_common,
        formatted_date=formatted_date,
        tv_line=tv_line,
        formatted_time=formatted_time,
        location_str=location_str,
    )

    result = FormattedHeaderResult(
        team_abbrev=normalized_team,
        team_common_name=resolved_common,
        team_full_name=resolved_full,
        game_date=normalized_date,
        has_game=True,
        formatted_date=formatted_date,
        formatted_time=formatted_time,
        tv_line=tv_line,
        location_str=location_str,
        header_text=header_text,
        primary_filename=primary_filename,
        archive_filename=archive_filename,
    ).model_dump(mode="json")

    if tool_context is not None:
        tool_context.state["formatted_header"] = result
    return result
