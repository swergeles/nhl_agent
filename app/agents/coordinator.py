"""Root coordinator agent (``nhl_pregame_coordinator``) and factory."""

from __future__ import annotations

from google.adk.agents import LlmAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.tools.preload_memory_tool import PreloadMemoryTool

from app.agents.pipeline import build_pregame_blurb_pipeline
from app.config.models import (
    REASONING_MODEL,
    build_gemini_model,
    build_generation_config,
)
from app.prompts import COORDINATOR_INSTRUCTION
from app.tools import (
    clear_user_memory_and_preferences_tool,
    compute_player_recent_streaks,
    fetch_league_standings_snapshot,
    fetch_player_profile_and_season_stats,
    fetch_team_roster_stats,
    publish_game_blurb_draft_tool,
    save_user_preferences,
    search_nhl_player_by_name,
)


def initialize_coordinator_state_callback(callback_context: CallbackContext) -> None:
    """Ensure baseline session state keys exist without overwriting existing values."""
    state = callback_context.state
    if "read_only_mode" not in state:
        state["read_only_mode"] = False
    if "skip_game_day_stages" not in state:
        state["skip_game_day_stages"] = False


def build_root_agent() -> LlmAgent:
    """Construct an isolated ``nhl_pregame_coordinator`` root agent instance.

    The agent name ``nhl_pregame_coordinator`` matches
    ``create_params.root_agent_name`` in ``agents-cli-manifest.yaml``.
    """
    return LlmAgent(
        name="nhl_pregame_coordinator",
        model=build_gemini_model(REASONING_MODEL),
        generate_content_config=build_generation_config(thinking_level="low"),
        description=(
            "Root NHL Pre-Game Blurb Coordinator handling interactive hockey "
            "chat, skater and goalie stats lookups, user preferences, memory "
            "recall, confirmation-gated publishing/reset actions, and "
            "delegation to the multi-agent pregame_blurb_pipeline."
        ),
        instruction=COORDINATOR_INSTRUCTION,
        tools=[
            PreloadMemoryTool(),
            search_nhl_player_by_name,
            fetch_player_profile_and_season_stats,
            compute_player_recent_streaks,
            fetch_team_roster_stats,
            fetch_league_standings_snapshot,
            save_user_preferences,
            publish_game_blurb_draft_tool,
            clear_user_memory_and_preferences_tool,
        ],
        sub_agents=[build_pregame_blurb_pipeline()],
        before_agent_callback=initialize_coordinator_state_callback,
    )


create_nhl_pregame_coordinator = build_root_agent
