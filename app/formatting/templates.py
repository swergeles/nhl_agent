"""Exact game-day header, off-day message, team lookup, and output path helpers."""

from __future__ import annotations

from pathlib import Path

from app.formatting.timezone import format_et_date, format_et_time, parse_utc_to_et

# Static 32-team active NHL lookup: abbrev -> (common_name, full_name)
NHL_TEAMS: dict[str, tuple[str, str]] = {
    "ANA": ("Ducks", "Anaheim Ducks"),
    "BOS": ("Bruins", "Boston Bruins"),
    "BUF": ("Sabres", "Buffalo Sabres"),
    "CAR": ("Hurricanes", "Carolina Hurricanes"),
    "CBJ": ("Blue Jackets", "Columbus Blue Jackets"),
    "CGY": ("Flames", "Calgary Flames"),
    "CHI": ("Blackhawks", "Chicago Blackhawks"),
    "COL": ("Avalanche", "Colorado Avalanche"),
    "DAL": ("Stars", "Dallas Stars"),
    "DET": ("Red Wings", "Detroit Red Wings"),
    "EDM": ("Oilers", "Edmonton Oilers"),
    "FLA": ("Panthers", "Florida Panthers"),
    "LAK": ("Kings", "Los Angeles Kings"),
    "MIN": ("Wild", "Minnesota Wild"),
    "MTL": ("Canadiens", "Montreal Canadiens"),
    "NJD": ("Devils", "New Jersey Devils"),
    "NSH": ("Predators", "Nashville Predators"),
    "NYI": ("Islanders", "New York Islanders"),
    "NYR": ("Rangers", "New York Rangers"),
    "OTT": ("Senators", "Ottawa Senators"),
    "PHI": ("Flyers", "Philadelphia Flyers"),
    "PIT": ("Penguins", "Pittsburgh Penguins"),
    "SEA": ("Kraken", "Seattle Kraken"),
    "SJS": ("Sharks", "San Jose Sharks"),
    "STL": ("Blues", "St. Louis Blues"),
    "TBL": ("Lightning", "Tampa Bay Lightning"),
    "TOR": ("Maple Leafs", "Toronto Maple Leafs"),
    "UTA": ("Mammoth", "Utah Mammoth"),
    "VAN": ("Canucks", "Vancouver Canucks"),
    "VGK": ("Golden Knights", "Vegas Golden Knights"),
    "WPG": ("Jets", "Winnipeg Jets"),
    "WSH": ("Capitals", "Washington Capitals"),
}


def build_team_full_name(
    place_name: str | None,
    common_name: str | None,
    abbrev: str,
) -> str:
    """Build full team name from NHL API ``placeName`` + ``commonName`` with fallbacks."""
    code = (abbrev or "").strip().upper()
    place = (place_name or "").strip()
    common = (common_name or "").strip()

    if place and common:
        if common.lower().startswith(place.lower()):
            return common
        return f"{place} {common}"
    if common:
        if code in NHL_TEAMS and NHL_TEAMS[code][0].lower() == common.lower():
            return NHL_TEAMS[code][1]
        return common
    if code in NHL_TEAMS:
        return NHL_TEAMS[code][1]
    return code


def resolve_team_names(
    abbrev: str,
    place_name: str | None = None,
    common_name: str | None = None,
) -> tuple[str, str]:
    """Return ``(common_name, full_name)`` preferring live NHL API fields over static lookup."""
    code = (abbrev or "").strip().upper()
    cleaned_common = (common_name or "").strip()
    cleaned_place = (place_name or "").strip()

    if cleaned_common:
        resolved_common = cleaned_common
        resolved_full = build_team_full_name(cleaned_place, cleaned_common, code)
        return resolved_common, resolved_full

    if code in NHL_TEAMS:
        return NHL_TEAMS[code]

    fallback = cleaned_place or code
    return fallback, fallback


def build_location_str(is_home: bool, opponent_full_name: str) -> str:
    """Return ``Home vs <opponent>`` or ``Away @ <opponent>``."""
    opponent = opponent_full_name.strip()
    return f"Home vs {opponent}" if is_home else f"Away @ {opponent}"


def format_next_game_summary(
    start_time_utc: str,
    is_home: bool,
    opponent_full_name: str,
) -> str:
    """Format a next-game summary like ``Sat. Dec. 26 at 8:00 PM ET (Home vs Columbus Blue Jackets)``."""
    dt_et = parse_utc_to_et(start_time_utc)
    date_str = format_et_date(dt_et)
    time_str = format_et_time(dt_et)
    location = build_location_str(is_home, opponent_full_name)
    return f"{date_str} at {time_str} ({location})"


def render_game_day_header(
    team_common_name: str,
    formatted_date: str,
    tv_line: str,
    formatted_time: str,
    location_str: str,
) -> str:
    """Render the exact game-day header block with single-space indented metadata lines."""
    return (
        f"Today's {team_common_name.strip()} Game:\n"
        f"{formatted_date.strip()}\n"
        f" {tv_line.strip()}\n"
        f" Time: {formatted_time.strip()}\n"
        f" {location_str.strip()}"
    )


def render_game_day_full(header_text: str, blurb: str) -> str:
    """Combine the formatted game-day header and approved 3-5 sentence blurb."""
    return f"{header_text.rstrip()}\n\n{blurb.strip()}"


def render_off_day_text(
    team_full_name: str,
    next_game_summary: str | None = None,
) -> str:
    """Render the exact off-day message, omitting ``Next game:`` when none exists."""
    base = f"No {team_full_name.strip()} game scheduled for today, unfortunately."
    if next_game_summary and next_game_summary.strip():
        return f"{base}\nNext game: {next_game_summary.strip()}"
    return base


def get_output_filenames(
    team_abbrev: str,
    game_date: str,
    has_game: bool,
) -> tuple[str, str | None]:
    """Return ``(primary_filename, archive_filename)`` for a team and date."""
    code = team_abbrev.strip().upper()
    primary = (
        "todays_caps_game.txt" if code == "WSH" else f"todays_{code.lower()}_game.txt"
    )
    archive = f"{game_date.strip()}_{code}.txt" if has_game else None
    return primary, archive


def get_output_paths(
    team_abbrev: str,
    game_date: str,
    has_game: bool,
    *,
    base_dir: Path | str = Path("games_texts"),
) -> tuple[Path, Path | None]:
    """Return ``(primary_path, archive_path)`` under ``base_dir``."""
    root = Path(base_dir)
    primary_name, archive_name = get_output_filenames(team_abbrev, game_date, has_game)
    primary_path = root / primary_name
    archive_path = root / "archive" / archive_name if archive_name else None
    return primary_path, archive_path
