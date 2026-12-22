"""Unified facade re-exporting NHL timezone, broadcast, and template formatting helpers."""

from app.formatting.broadcasts import (
    DISPLAY_NAMES,
    LOCAL_WSH,
    NATIONAL_NETWORKS,
    REGIONAL_OPPONENTS,
    STREAMING_PLATFORMS,
    format_broadcasts,
)
from app.formatting.templates import (
    NHL_TEAMS,
    build_location_str,
    build_team_full_name,
    format_next_game_summary,
    get_output_filenames,
    get_output_paths,
    render_game_day_full,
    render_game_day_header,
    render_off_day_text,
    resolve_team_names,
)
from app.formatting.timezone import (
    EASTERN_TZ,
    format_et_date,
    format_et_time,
    parse_utc_to_et,
    today_et,
)

__all__ = [
    "DISPLAY_NAMES",
    "EASTERN_TZ",
    "LOCAL_WSH",
    "NATIONAL_NETWORKS",
    "NHL_TEAMS",
    "REGIONAL_OPPONENTS",
    "STREAMING_PLATFORMS",
    "build_location_str",
    "build_team_full_name",
    "format_broadcasts",
    "format_et_date",
    "format_et_time",
    "format_next_game_summary",
    "get_output_filenames",
    "get_output_paths",
    "parse_utc_to_et",
    "render_game_day_full",
    "render_game_day_header",
    "render_off_day_text",
    "resolve_team_names",
    "today_et",
]
