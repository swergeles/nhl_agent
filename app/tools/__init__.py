"""Public exports for all 13 NHL ADK tools and confirmation-gated FunctionTools."""

from app.tools.formatting_tools import format_game_day_header
from app.tools.matchup_tools import (
    fetch_game_matchup_landing,
    fetch_game_season_series_and_form,
    fetch_league_standings_snapshot,
    fetch_team_roster_stats,
)
from app.tools.player_tools import (
    compute_player_recent_streaks,
    fetch_player_profile_and_season_stats,
    search_nhl_player_by_name,
)
from app.tools.schedule_tools import (
    fetch_next_scheduled_game,
    fetch_team_weekly_schedule,
)
from app.tools.user_state_tools import (
    clear_user_memory_and_preferences,
    clear_user_memory_and_preferences_tool,
    publish_game_blurb_draft,
    publish_game_blurb_draft_tool,
    save_user_preferences,
)

ALL_TOOL_FUNCTIONS = (
    fetch_team_weekly_schedule,
    fetch_next_scheduled_game,
    format_game_day_header,
    fetch_game_matchup_landing,
    fetch_game_season_series_and_form,
    fetch_league_standings_snapshot,
    fetch_team_roster_stats,
    search_nhl_player_by_name,
    fetch_player_profile_and_season_stats,
    compute_player_recent_streaks,
    save_user_preferences,
    publish_game_blurb_draft,
    clear_user_memory_and_preferences,
)

__all__ = [
    "ALL_TOOL_FUNCTIONS",
    "clear_user_memory_and_preferences",
    "clear_user_memory_and_preferences_tool",
    "compute_player_recent_streaks",
    "fetch_game_matchup_landing",
    "fetch_game_season_series_and_form",
    "fetch_league_standings_snapshot",
    "fetch_next_scheduled_game",
    "fetch_player_profile_and_season_stats",
    "fetch_team_roster_stats",
    "fetch_team_weekly_schedule",
    "format_game_day_header",
    "publish_game_blurb_draft",
    "publish_game_blurb_draft_tool",
    "save_user_preferences",
    "search_nhl_player_by_name",
]
