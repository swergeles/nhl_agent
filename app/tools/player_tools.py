"""NHL player search, profile/season stats, and deterministic streak tools."""

from __future__ import annotations

from typing import Any

from app.clients.nhl_api import get_nhl_client
from app.schemas.nhl import (
    PlayerCandidate,
    PlayerProfileStatsResult,
    PlayerSearchResult,
    PlayerStreakResult,
    validate_team_abbrev,
)
from app.tools._helpers import (
    extract_localized_str,
    make_tool_error,
    map_nhl_api_error,
    validate_positive_int,
)
from app.tools.matchup_tools import fetch_team_roster_stats

__all__ = [
    "compute_player_recent_streaks",
    "fetch_player_profile_and_season_stats",
    "fetch_team_roster_stats",
    "search_nhl_player_by_name",
]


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


def _parse_search_candidate(raw: dict[str, Any]) -> PlayerCandidate | None:
    raw_id = raw.get("playerId")
    try:
        pid = int(raw_id) if raw_id is not None and not isinstance(raw_id, bool) else 0
    except (TypeError, ValueError):
        pid = 0
    if pid <= 0:
        return None
    name = str(raw.get("name") or "").strip()
    if not name:
        return None
    team_raw = raw.get("teamAbbrev")
    team_abbrev: str | None = None
    if (
        isinstance(team_raw, str)
        and len(team_raw.strip()) == 3
        and team_raw.strip().isalpha()
    ):
        team_abbrev = team_raw.strip().upper()
    position_raw = raw.get("positionCode")
    position = str(position_raw).strip() if position_raw else None
    sweater_raw = raw.get("sweaterNumber")
    sweater: int | None = None
    if sweater_raw is not None and not isinstance(sweater_raw, bool):
        try:
            num = int(sweater_raw)
            if 0 <= num <= 99:
                sweater = num
        except (TypeError, ValueError):
            sweater = None
    active = bool(raw.get("active", True))
    return PlayerCandidate(
        player_id=pid,
        name=name,
        team_abbrev=team_abbrev,
        position=position,
        sweater_number=sweater,
        active=active,
    )


async def search_nhl_player_by_name(
    player_name: str,
    team_abbrev: str | None = None,
) -> dict[str, Any]:
    """Search active NHL players by name with ambiguity detection.

    Purpose:
        Queries ``https://search.d3.nhle.com/api/v1/search/player`` for active
        NHL players matching ``player_name`` (optionally disambiguated by
        ``team_abbrev``). Returns a single resolved player when unambiguous or
        an ``AmbiguousPlayerMatch`` guided error listing candidates instead of
        blindly choosing ``results[0]``.

    When to call / skip:
        Call whenever the user mentions a player by name and you do not already
        have their numeric ``player_id``. Skip if you already have the exact
        ``player_id`` from ``fetch_team_roster_stats``.

    Args:
        player_name: Full or partial player name (e.g. ``"Alex Ovechkin"``,
            ``"Charlie Lindgren"``, ``"Smith"``).
        team_abbrev: Optional 3-letter uppercase NHL team code to filter
            candidates (e.g. ``"WSH"``).

    Returns:
        A validated ``PlayerSearchResult`` dict with ``status="ok"``,
        ``query``, ``player`` (``player_id``, ``name``, ``team_abbrev``,
        ``position``, ``sweater_number``), and ``candidates_count``.

    Error Types:
        - ``InvalidInput``: Empty ``player_name`` or malformed ``team_abbrev``.
        - ``PlayerNotFound``: Zero active NHL players matched ``player_name``
          (and optional ``team_abbrev``).
        - ``AmbiguousPlayerMatch``: Multiple active NHL players matched without
          a unique exact full-name match; includes ``candidates`` list so the
          assistant can ask the user to clarify.
        - ``RateLimited``: NHL search API returned HTTP 429 after retries.
        - ``NetworkTimeout``: NHL search API timed out after retries.
        - ``UpstreamHttpError``: Other NHL API server or transport failure.
    """
    cleaned_name = (player_name or "").strip()
    if not cleaned_name:
        return make_tool_error(
            "InvalidInput",
            "player_name must be a non-empty string.",
            "Ask the user for the NHL player's name before searching.",
        )

    normalized_team: str | None = None
    if team_abbrev is not None and team_abbrev.strip():
        try:
            normalized_team = validate_team_abbrev(team_abbrev)
        except ValueError as exc:
            return make_tool_error(
                "InvalidInput",
                str(exc),
                "Provide a valid 3-letter NHL team abbreviation (e.g. 'WSH') or omit team_abbrev.",
            )

    try:
        raw_results = await get_nhl_client().search_players(cleaned_name, limit=20)
    except Exception as exc:
        return map_nhl_api_error(
            exc, context=f"searching NHL players for query={cleaned_name!r}"
        )

    candidates: list[PlayerCandidate] = []
    seen_ids: set[int] = set()
    for item in raw_results:
        parsed = _parse_search_candidate(item)
        if parsed is None or parsed.player_id in seen_ids:
            continue
        seen_ids.add(parsed.player_id)
        candidates.append(parsed)

    if normalized_team is not None:
        team_filtered = [c for c in candidates if c.team_abbrev == normalized_team]
        if team_filtered:
            candidates = team_filtered
        else:
            return make_tool_error(
                "PlayerNotFound",
                f"No active NHL player matching '{cleaned_name}' found on team {normalized_team}.",
                "Verify the spelling or try searching without team_abbrev in case the player changed teams.",
                details={"query": cleaned_name, "team_abbrev": normalized_team},
            )

    if not candidates:
        return make_tool_error(
            "PlayerNotFound",
            f"No active NHL player found matching '{cleaned_name}'.",
            "Inform the user that no active NHL player matched that name and ask them to double-check the spelling.",
            details={"query": cleaned_name},
        )

    if len(candidates) == 1:
        return PlayerSearchResult(
            query=cleaned_name,
            player=candidates[0],
            candidates_count=1,
        ).model_dump(mode="json")

    exact_matches = [
        c for c in candidates if c.name.casefold() == cleaned_name.casefold()
    ]
    if len(exact_matches) == 1:
        return PlayerSearchResult(
            query=cleaned_name,
            player=exact_matches[0],
            candidates_count=len(candidates),
        ).model_dump(mode="json")

    top_candidates = [c.model_dump(mode="json") for c in candidates[:10]]
    return make_tool_error(
        "AmbiguousPlayerMatch",
        f"Found {len(candidates)} active NHL players matching '{cleaned_name}'.",
        "List the top matching candidates (name, team, position, player_id) and ask the user which player they mean.",
        candidates=top_candidates,
        details={
            "query": cleaned_name,
            "total_matches": len(candidates),
            "candidates": top_candidates,
        },
    )


async def fetch_player_profile_and_season_stats(player_id: int) -> dict[str, Any]:
    """Fetch an NHL skater's or goalie's profile and current regular-season stats.

    Purpose:
        Queries ``/v1/player/{player_id}/landing`` and returns normalized bio
        fields plus either ``skater_stats`` (GP, G, A, PTS, +/-, shots, PPG,
        optional avgToi) or ``goalie_stats`` (GP, W, L, OTL, GAA, SV%, SO).

    When to call / skip:
        Call after obtaining a numeric ``player_id`` from
        ``search_nhl_player_by_name`` or ``fetch_team_roster_stats``. Skip if
        ``fetch_team_roster_stats`` already gave you everything needed for a
        brief team overview.

    Args:
        player_id: Positive integer NHL player ID (e.g. ``8471214`` for Alex
            Ovechkin or ``8479292`` for Charlie Lindgren).

    Returns:
        A validated ``PlayerProfileStatsResult`` dict with ``status="ok"``,
        ``player_id``, ``name``, ``team_abbrev``, ``position``, ``is_goalie``,
        ``is_active``, ``sweater_number``, and either ``skater_stats`` or
        ``goalie_stats``.

    Error Types:
        - ``InvalidInput``: ``player_id`` is not a positive integer.
        - ``DataNotFound``: Player ID does not exist (HTTP 404).
        - ``NoActiveSeasonStats``: Player exists, but ``featuredStats.regularSeason.subSeason``
          is missing or empty for the current season.
        - ``RateLimited``: NHL API returned HTTP 429 after retries.
        - ``NetworkTimeout``: NHL API timed out after retries.
        - ``UpstreamHttpError``: Other NHL API server or transport failure.
    """
    valid_id = validate_positive_int(player_id, field_name="player_id")
    if valid_id is None:
        return make_tool_error(
            "InvalidInput",
            f"Invalid player_id={player_id!r}; expected a positive integer.",
            "Pass a positive integer player_id from search_nhl_player_by_name or fetch_team_roster_stats.",
        )

    try:
        payload = await get_nhl_client().get_player_landing(valid_id)
    except Exception as exc:
        return map_nhl_api_error(
            exc, context=f"fetching player landing for player_id={valid_id}"
        )

    first = extract_localized_str(payload.get("firstName"))
    last = extract_localized_str(payload.get("lastName"))
    name = f"{first} {last}".strip() or f"Player {valid_id}"
    position = str(payload.get("position") or "F").strip().upper() or "F"
    is_goalie = position == "G"
    is_active = bool(payload.get("isActive", True))

    team_raw = payload.get("currentTeamAbbrev")
    team_abbrev = (
        str(team_raw).strip().upper()
        if isinstance(team_raw, str)
        and len(team_raw.strip()) == 3
        and team_raw.strip().isalpha()
        else None
    )
    sweater_raw = payload.get("sweaterNumber")
    sweater = (
        int(sweater_raw)
        if isinstance(sweater_raw, int)
        and not isinstance(sweater_raw, bool)
        and 0 <= sweater_raw <= 99
        else None
    )

    featured = payload.get("featuredStats")
    reg_season = featured.get("regularSeason") if isinstance(featured, dict) else None
    sub_season = reg_season.get("subSeason") if isinstance(reg_season, dict) else None
    if not isinstance(sub_season, dict) or not sub_season:
        return make_tool_error(
            "NoActiveSeasonStats",
            f"No current regular-season stats are available for {name} (player_id={valid_id}).",
            "Inform the user that the player has no recorded regular-season stats for the current NHL season rather than inventing numbers.",
            details={"player_id": valid_id, "name": name, "team_abbrev": team_abbrev},
        )

    skater_stats: dict[str, Any] | None = None
    goalie_stats: dict[str, Any] | None = None

    if is_goalie:
        ot_val = (
            sub_season.get("otLosses")
            if sub_season.get("otLosses") is not None
            else sub_season.get("overtimeLosses")
        )
        gaa_val = (
            sub_season.get("goalsAgainstAvg")
            if sub_season.get("goalsAgainstAvg") is not None
            else sub_season.get("goalsAgainstAverage")
        )
        sv_val = (
            sub_season.get("savePctg")
            if sub_season.get("savePctg") is not None
            else sub_season.get("savePercentage")
        )
        goalie_stats = {
            "games_played": max(0, _safe_int(sub_season.get("gamesPlayed"), 0)),
            "wins": max(0, _safe_int(sub_season.get("wins"), 0)),
            "losses": max(0, _safe_int(sub_season.get("losses"), 0)),
            "ot_losses": max(0, _safe_int(ot_val, 0)),
            "goals_against_avg": round(max(0.0, _safe_float(gaa_val, 0.0)), 3),
            "save_pctg": round(max(0.0, min(1.0, _safe_float(sv_val, 0.0))), 4),
            "shutouts": max(0, _safe_int(sub_season.get("shutouts"), 0)),
        }
    else:
        skater_stats = {
            "games_played": max(0, _safe_int(sub_season.get("gamesPlayed"), 0)),
            "goals": max(0, _safe_int(sub_season.get("goals"), 0)),
            "assists": max(0, _safe_int(sub_season.get("assists"), 0)),
            "points": max(0, _safe_int(sub_season.get("points"), 0)),
            "plus_minus": _safe_int(sub_season.get("plusMinus"), 0),
            "shots": max(0, _safe_int(sub_season.get("shots"), 0)),
            "power_play_goals": max(0, _safe_int(sub_season.get("powerPlayGoals"), 0)),
        }
        if sub_season.get("powerPlayPoints") is not None:
            skater_stats["power_play_points"] = max(
                0, _safe_int(sub_season.get("powerPlayPoints"), 0)
            )
        if sub_season.get("gameWinningGoals") is not None:
            skater_stats["game_winning_goals"] = max(
                0, _safe_int(sub_season.get("gameWinningGoals"), 0)
            )
        if sub_season.get("shootingPctg") is not None:
            skater_stats["shooting_pctg"] = round(
                _safe_float(sub_season.get("shootingPctg"), 0.0), 4
            )
        if sub_season.get("avgToi") is not None:
            skater_stats["avg_toi"] = str(sub_season.get("avgToi"))

    return PlayerProfileStatsResult(
        player_id=valid_id,
        name=name,
        team_abbrev=team_abbrev,
        position=position,
        is_goalie=is_goalie,
        is_active=is_active,
        sweater_number=sweater,
        skater_stats=skater_stats,
        goalie_stats=goalie_stats,
    ).model_dump(mode="json")


def _detect_goalie_log(entries: list[dict[str, Any]]) -> bool:
    for entry in entries[:5]:
        if any(
            key in entry
            for key in ("decision", "shotsAgainst", "goalsAgainst", "savePctg")
        ):
            return True
    return False


async def compute_player_recent_streaks(
    player_id: int,
    last_n_games: int = 10,
    is_goalie: bool | None = None,
) -> dict[str, Any]:
    """Compute deterministic consecutive streaks and last-5 form from a player's game log.

    Purpose:
        Queries ``/v1/player/{player_id}/game-log/now``, sorts entries
        deterministically newest-first by ``gameDate``, and computes consecutive
        goal/assist/point streaks (skaters) or recent win/loss/shutout streaks,
        last-5 record, and aggregate save percentage (goalies) purely in Python.

    When to call / skip:
        Call whenever highlighting recent hot/cold streaks for a key skater or
        goalie in a pre-game blurb or answering a player recent-form question.
        Skip for team-only standings or schedule lookups.

    Args:
        player_id: Positive integer NHL player ID (e.g. ``8471214``).
        last_n_games: Number of most recent games to inspect (clamped to
            ``1..30``, default ``10``).
        is_goalie: Optional explicit goalie flag. When omitted, automatically
            detected from the game-log fields.

    Returns:
        A validated ``PlayerStreakResult`` dict with ``status="ok"``,
        ``player_id``, ``is_goalie``, ``games_analyzed``, skater streak/last-5
        fields or goalie streak/record/SV% fields, and compact ``recent_games``.

    Error Types:
        - ``InvalidInput``: ``player_id`` is not a positive integer.
        - ``DataNotFound``: Player game log not found (HTTP 404).
        - ``NoActiveSeasonStats``: Game log is empty for the current season.
        - ``RateLimited``: NHL API returned HTTP 429 after retries.
        - ``NetworkTimeout``: NHL API timed out after retries.
        - ``UpstreamHttpError``: Other NHL API server or transport failure.
    """
    valid_id = validate_positive_int(player_id, field_name="player_id")
    if valid_id is None:
        return make_tool_error(
            "InvalidInput",
            f"Invalid player_id={player_id!r}; expected a positive integer.",
            "Pass a positive integer player_id from search_nhl_player_by_name or fetch_team_roster_stats.",
        )

    bounded_n = max(1, min(_safe_int(last_n_games, 10), 30))

    try:
        payload = await get_nhl_client().get_player_game_log_now(valid_id)
    except Exception as exc:
        return map_nhl_api_error(
            exc, context=f"fetching game log for player_id={valid_id}"
        )

    raw_log = payload.get("gameLog")
    entries = (
        [item for item in raw_log if isinstance(item, dict)]
        if isinstance(raw_log, list)
        else []
    )
    if not entries:
        return make_tool_error(
            "NoActiveSeasonStats",
            f"No current-season game log entries found for player_id={valid_id}.",
            "Explain that the player has no recorded games in the current NHL season.",
            details={"player_id": valid_id},
        )

    # Sort deterministically newest-first by gameDate descending, then gameId descending.
    sorted_entries = sorted(
        entries,
        key=lambda e: (str(e.get("gameDate") or ""), _safe_int(e.get("gameId"), 0)),
        reverse=True,
    )
    window = sorted_entries[:bounded_n]
    detected_goalie = is_goalie if is_goalie is not None else _detect_goalie_log(window)

    if detected_goalie:
        decision_games = [
            g
            for g in window
            if str(g.get("decision") or "").strip()
            or _safe_int(g.get("gamesStarted"), 0) == 1
        ]
        eval_games = decision_games if decision_games else window

        win_streak = 0
        for g in eval_games:
            if str(g.get("decision") or "").strip().upper() == "W":
                win_streak += 1
            else:
                break

        loss_streak = 0
        for g in eval_games:
            if str(g.get("decision") or "").strip().upper() in {"L", "O"}:
                loss_streak += 1
            else:
                break

        shutout_streak = 0
        for g in eval_games:
            if _safe_int(g.get("shutouts"), 0) > 0:
                shutout_streak += 1
            else:
                break

        last_5 = eval_games[:5]
        w_cnt = sum(
            1 for g in last_5 if str(g.get("decision") or "").strip().upper() == "W"
        )
        l_cnt = sum(
            1 for g in last_5 if str(g.get("decision") or "").strip().upper() == "L"
        )
        o_cnt = sum(
            1 for g in last_5 if str(g.get("decision") or "").strip().upper() == "O"
        )
        last_5_record = f"{w_cnt}-{l_cnt}-{o_cnt}"

        total_shots = sum(max(0, _safe_int(g.get("shotsAgainst"), 0)) for g in last_5)
        total_ga = sum(max(0, _safe_int(g.get("goalsAgainst"), 0)) for g in last_5)
        last_5_sv: float | None = None
        if total_shots > 0:
            raw_sv = (total_shots - total_ga) / total_shots
            last_5_sv = round(max(0.0, min(1.0, raw_sv)), 4)
        else:
            sv_vals = [
                _safe_float(g.get("savePctg"), -1.0)
                for g in last_5
                if g.get("savePctg") is not None
            ]
            valid_sv = [v for v in sv_vals if 0.0 <= v <= 1.0]
            if valid_sv:
                last_5_sv = round(sum(valid_sv) / len(valid_sv), 4)

        recent_summary = [
            {
                "game_date": str(g.get("gameDate") or ""),
                "opponent": str(g.get("opponentAbbrev") or ""),
                "decision": str(g.get("decision") or ""),
                "shots_against": _safe_int(g.get("shotsAgainst"), 0),
                "goals_against": _safe_int(g.get("goalsAgainst"), 0),
                "save_pctg": round(
                    max(0.0, min(1.0, _safe_float(g.get("savePctg"), 0.0))), 4
                ),
                "shutouts": _safe_int(g.get("shutouts"), 0),
            }
            for g in window[:5]
        ]

        return PlayerStreakResult(
            player_id=valid_id,
            is_goalie=True,
            games_analyzed=len(window),
            goalie_win_streak=win_streak,
            goalie_loss_streak=loss_streak,
            goalie_shutout_streak=shutout_streak,
            goalie_last_5_record=last_5_record,
            goalie_last_5_save_pctg=last_5_sv,
            recent_games=recent_summary,
        ).model_dump(mode="json")

    goal_streak = 0
    for g in window:
        if _safe_int(g.get("goals"), 0) > 0:
            goal_streak += 1
        else:
            break

    assist_streak = 0
    for g in window:
        if _safe_int(g.get("assists"), 0) > 0:
            assist_streak += 1
        else:
            break

    point_streak = 0
    for g in window:
        pts = _safe_int(g.get("points"), 0)
        if pts <= 0:
            pts = _safe_int(g.get("goals"), 0) + _safe_int(g.get("assists"), 0)
        if pts > 0:
            point_streak += 1
        else:
            break

    last_5 = window[:5]
    last_5_goals = sum(max(0, _safe_int(g.get("goals"), 0)) for g in last_5)
    last_5_assists = sum(max(0, _safe_int(g.get("assists"), 0)) for g in last_5)
    last_5_points = sum(
        max(
            0,
            _safe_int(
                g.get("points"),
                _safe_int(g.get("goals"), 0) + _safe_int(g.get("assists"), 0),
            ),
        )
        for g in last_5
    )

    recent_summary = [
        {
            "game_date": str(g.get("gameDate") or ""),
            "opponent": str(g.get("opponentAbbrev") or ""),
            "goals": _safe_int(g.get("goals"), 0),
            "assists": _safe_int(g.get("assists"), 0),
            "points": _safe_int(
                g.get("points"),
                _safe_int(g.get("goals"), 0) + _safe_int(g.get("assists"), 0),
            ),
            "shots": _safe_int(g.get("shots"), 0),
        }
        for g in window[:5]
    ]

    return PlayerStreakResult(
        player_id=valid_id,
        is_goalie=False,
        games_analyzed=len(window),
        goal_streak=goal_streak,
        assist_streak=assist_streak,
        point_streak=point_streak,
        last_5_goals=last_5_goals,
        last_5_assists=last_5_assists,
        last_5_points=last_5_points,
        recent_games=recent_summary,
    ).model_dump(mode="json")
