"""Internal helpers for NHL API payload normalization and error mapping."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.clients.nhl_api import (
    NhlApiError,
    NhlNotFoundError,
    NhlRateLimitError,
    NhlTimeoutError,
)
from app.formatting.templates import build_team_full_name, resolve_team_names
from app.schemas.common import ToolErrorResult, ToolErrorType
from app.schemas.nhl import BroadcastItem, ScheduledGame, TeamSummary


def make_tool_error(
    error_type: ToolErrorType,
    message: str,
    recovery_guidance: str,
    *,
    retryable: bool = False,
    candidates: list[dict[str, Any]] | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a validated JSON-serializable ``ToolErrorResult`` dictionary."""
    payload = ToolErrorResult(
        error_type=error_type,
        message=message,
        recovery_guidance=recovery_guidance,
        retryable=retryable,
        candidates=candidates,
        details=details or {},
    )
    return payload.model_dump(mode="json")


def map_nhl_api_error(exc: Exception, *, context: str) -> dict[str, Any]:
    """Convert an ``NhlApiError`` (or unexpected error) into a guided tool error."""
    if isinstance(exc, NhlNotFoundError):
        return make_tool_error(
            "DataNotFound",
            f"NHL API data was not found while {context}.",
            "Verify the team abbreviation, game ID, player ID, or date and retry with a valid identifier.",
            retryable=False,
            details={"status_code": exc.status_code, "url": exc.url},
        )
    if isinstance(exc, NhlRateLimitError):
        return make_tool_error(
            "RateLimited",
            f"NHL API rate limit exceeded while {context}.",
            "Pause briefly and retry the request, or reduce parallel calls.",
            retryable=True,
            details={"status_code": exc.status_code, "url": exc.url},
        )
    if isinstance(exc, NhlTimeoutError):
        return make_tool_error(
            "NetworkTimeout",
            f"NHL API request timed out while {context}.",
            "Retry once; if the timeout persists, inform the user that NHL data is temporarily slow.",
            retryable=True,
            details={"url": exc.url},
        )
    if isinstance(exc, NhlApiError):
        return make_tool_error(
            "UpstreamHttpError",
            f"NHL API returned an upstream error while {context}: {exc}",
            "Retry once if transient; otherwise explain that live NHL API data is temporarily unavailable.",
            retryable=True,
            details={"status_code": exc.status_code, "url": exc.url},
        )
    return make_tool_error(
        "UpstreamHttpError",
        f"Unexpected error while {context}: {type(exc).__name__}",
        "Verify inputs and retry once, or inform the user that live data could not be retrieved.",
        retryable=False,
        details={"error_class": type(exc).__name__},
    )


def extract_localized_str(value: Any) -> str:
    """Extract a plain string from an NHL API localized dict (``{'default': ...}``) or str."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        default_val = value.get("default")
        if isinstance(default_val, str):
            return default_val.strip()
        for val in value.values():
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def parse_broadcasts(raw_broadcasts: Any) -> list[BroadcastItem]:
    """Parse ``tvBroadcasts`` entries from NHL schedule or gamecenter JSON."""
    if not isinstance(raw_broadcasts, list):
        return []
    items: list[BroadcastItem] = []
    for entry in raw_broadcasts:
        if not isinstance(entry, dict):
            continue
        network = str(entry.get("network") or "").strip()
        if not network:
            continue
        items.append(
            BroadcastItem(
                network=network,
                market=str(entry.get("market") or "").strip(),
                country_code=str(entry.get("countryCode") or "").strip(),
            )
        )
    return items


def parse_team_summary(raw_team: dict[str, Any]) -> TeamSummary:
    """Normalize an NHL ``homeTeam`` or ``awayTeam`` JSON object into ``TeamSummary``."""
    abbrev = extract_localized_str(raw_team.get("abbrev")).upper()
    place_name = extract_localized_str(raw_team.get("placeName"))
    common_name = extract_localized_str(raw_team.get("commonName"))
    resolved_common, fallback_full = resolve_team_names(
        abbrev, place_name=place_name, common_name=common_name
    )
    full_name = (
        build_team_full_name(place_name, common_name or resolved_common, abbrev)
        or fallback_full
    )
    score_val = raw_team.get("score")
    score = (
        int(score_val)
        if isinstance(score_val, int) and not isinstance(score_val, bool)
        else None
    )
    record_raw = raw_team.get("record")
    record = (
        str(record_raw).strip()
        if isinstance(record_raw, str) and record_raw.strip()
        else None
    )
    return TeamSummary(
        abbrev=abbrev,
        place_name=place_name,
        common_name=common_name or resolved_common,
        full_name=full_name,
        record=record,
        score=score,
    )


def parse_scheduled_game(
    raw_game: dict[str, Any], *, target_team_abbrev: str
) -> ScheduledGame | None:
    """Parse a raw NHL schedule game dict into a validated ``ScheduledGame``."""
    game_id_raw = raw_game.get("id")
    game_date_raw = str(raw_game.get("gameDate") or "").strip()
    start_time_utc = str(raw_game.get("startTimeUTC") or "").strip()
    home_raw = raw_game.get("homeTeam")
    away_raw = raw_game.get("awayTeam")
    if (
        not isinstance(game_id_raw, int)
        or isinstance(game_id_raw, bool)
        or game_id_raw <= 0
        or not game_date_raw
        or not start_time_utc
        or not isinstance(home_raw, dict)
        or not isinstance(away_raw, dict)
    ):
        return None

    try:
        home_team = parse_team_summary(home_raw)
        away_team = parse_team_summary(away_raw)
        target_code = target_team_abbrev.strip().upper()
        is_home = home_team.abbrev == target_code
        opponent = away_team if is_home else home_team

        return ScheduledGame(
            game_id=game_id_raw,
            game_date=game_date_raw,
            start_time_utc=start_time_utc,
            game_state=str(raw_game.get("gameState") or "").strip(),
            venue=extract_localized_str(raw_game.get("venue")),
            home_team=home_team,
            away_team=away_team,
            is_home_for_target=is_home,
            opponent=opponent,
            tv_broadcasts=parse_broadcasts(raw_game.get("tvBroadcasts")),
        )
    except (ValidationError, ValueError):
        return None


def validate_positive_int(value: Any, *, field_name: str) -> int | None:
    """Return a positive integer or ``None`` if invalid (rejecting booleans)."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value
