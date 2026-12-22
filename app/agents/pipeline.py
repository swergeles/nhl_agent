"""Multi-agent pre-game blurb Sequential/Parallel/Loop pipeline."""

from __future__ import annotations

from google.adk.agents import LlmAgent, LoopAgent, ParallelAgent, SequentialAgent
from google.adk.agents.callback_context import CallbackContext

from app.agents.gates import (
    ConditionalStageAgent,
    CriticExitGateAgent,
    OffDayGateAgent,
)
from app.config.models import (
    FAST_MODEL,
    REASONING_MODEL,
    build_gemini_model,
    build_generation_config,
)
from app.prompts import (
    BLURB_CRITIC_INSTRUCTION,
    BLURB_PUBLISHER_INSTRUCTION,
    BLURB_WRITER_INSTRUCTION,
    PLAYER_STREAKS_ANALYST_INSTRUCTION,
    SCHEDULE_RESOLVER_INSTRUCTION,
    TEAM_MATCHUP_ANALYST_INSTRUCTION,
)
from app.schemas.blurb import GameBlurbOutput, SelfEvalVerdict
from app.tools import (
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
    publish_game_blurb_draft_tool,
    search_nhl_player_by_name,
)

PIPELINE_RESET_DEFAULTS: dict[str, object] = {
    "skip_game_day_stages": False,
    "schedule_result": None,
    "resolved_schedule": None,
    "formatted_header": None,
    "team_matchup_notes": None,
    "player_streaks_notes": None,
    "draft_blurb": None,
    "critic_verdict": None,
    "revision_feedback": "",
    "format_guardrail_issues": [],
    "blurb_format_violations": [],
    "approved_blurb": None,
    "final_blurb": None,
    "final_output": None,
    "final_formatted_text": None,
    "has_game": None,
    "_critic_loop_iteration": 0,
    "critic_remaining_warnings": [],
}


def reset_pipeline_state_callback(callback_context: CallbackContext) -> None:
    """Reset per-run pipeline state keys on every ``pregame_blurb_pipeline`` run.

    Preserves ``user:*`` preferences and ``read_only_mode`` while ensuring an
    off-day Turn 1 can never poison a game-day Turn 2 in the same session.
    """
    state = callback_context.state
    for key, default_val in PIPELINE_RESET_DEFAULTS.items():
        if isinstance(default_val, list):
            state[key] = list(default_val)
        else:
            state[key] = default_val


def build_schedule_resolver_agent() -> LlmAgent:
    """Construct Stage 1 ``schedule_resolver_agent`` routed to ``FAST_MODEL``."""
    return LlmAgent(
        name="schedule_resolver_agent",
        model=build_gemini_model(FAST_MODEL),
        generate_content_config=build_generation_config(thinking_level="low"),
        description=(
            "Resolves the requested NHL team's weekly schedule for the target "
            "Eastern Time date and formats the deterministic game-day header."
        ),
        instruction=SCHEDULE_RESOLVER_INSTRUCTION,
        tools=[
            fetch_team_weekly_schedule,
            fetch_next_scheduled_game,
            format_game_day_header,
        ],
        output_key="schedule_result",
        disallow_transfer_to_parent=True,
        disallow_transfer_to_peers=True,
    )


def build_team_matchup_analyst() -> LlmAgent:
    """Construct the parallel ``team_matchup_analyst`` routed to ``FAST_MODEL``."""
    return LlmAgent(
        name="team_matchup_analyst",
        model=build_gemini_model(FAST_MODEL),
        generate_content_config=build_generation_config(thinking_level="low"),
        description=(
            "Researches head-to-head season series, last-10 form, team stats, "
            "and current NHL standings for both teams."
        ),
        instruction=TEAM_MATCHUP_ANALYST_INSTRUCTION,
        tools=[
            fetch_game_matchup_landing,
            fetch_game_season_series_and_form,
            fetch_league_standings_snapshot,
        ],
        output_key="team_matchup_notes",
        disallow_transfer_to_parent=True,
        disallow_transfer_to_peers=True,
    )


def build_player_streaks_analyst() -> LlmAgent:
    """Construct the parallel ``player_streaks_analyst`` routed to ``FAST_MODEL``."""
    return LlmAgent(
        name="player_streaks_analyst",
        model=build_gemini_model(FAST_MODEL),
        generate_content_config=build_generation_config(thinking_level="low"),
        description=(
            "Researches top skaters and goalies on both rosters and computes "
            "deterministic recent scoring and goaltending streaks."
        ),
        instruction=PLAYER_STREAKS_ANALYST_INSTRUCTION,
        tools=[
            fetch_team_roster_stats,
            search_nhl_player_by_name,
            fetch_player_profile_and_season_stats,
            compute_player_recent_streaks,
        ],
        output_key="player_streaks_notes",
        disallow_transfer_to_parent=True,
        disallow_transfer_to_peers=True,
    )


def build_matchup_research_fanout() -> ParallelAgent:
    """Construct Stage 3 ``matchup_research_fanout`` running both analysts in parallel."""
    return ParallelAgent(
        name="matchup_research_fanout",
        description=(
            "Runs team matchup analysis and player streak research concurrently "
            "for scheduled game days."
        ),
        sub_agents=[
            build_team_matchup_analyst(),
            build_player_streaks_analyst(),
        ],
    )


def build_blurb_writer_agent() -> LlmAgent:
    """Construct tool-free ``blurb_writer_agent`` routed to ``REASONING_MODEL``."""
    return LlmAgent(
        name="blurb_writer_agent",
        model=build_gemini_model(REASONING_MODEL),
        generate_content_config=build_generation_config(thinking_level="medium"),
        description=(
            "Synthesizes strictly grounded 3-5 sentence pre-game highlight blurbs "
            "matching the GameBlurbOutput schema."
        ),
        instruction=BLURB_WRITER_INSTRUCTION,
        output_schema=GameBlurbOutput,
        output_key="draft_blurb",
        disallow_transfer_to_parent=True,
        disallow_transfer_to_peers=True,
    )


def build_blurb_critic_agent() -> LlmAgent:
    """Construct tool-free ``blurb_critic_agent`` routed to ``REASONING_MODEL``."""
    return LlmAgent(
        name="blurb_critic_agent",
        model=build_gemini_model(REASONING_MODEL),
        generate_content_config=build_generation_config(thinking_level="low"),
        description=(
            "Audits draft blurbs for factual grounding, 3-5 sentence compliance, "
            "fresh angles, and zero forbidden content."
        ),
        instruction=BLURB_CRITIC_INSTRUCTION,
        output_schema=SelfEvalVerdict,
        output_key="critic_verdict",
        disallow_transfer_to_parent=True,
        disallow_transfer_to_peers=True,
    )


def build_blurb_draft_and_review_loop(*, max_iterations: int = 2) -> LoopAgent:
    """Construct Stage 4 ``blurb_draft_and_review_loop`` with deterministic exit gate."""
    return LoopAgent(
        name="blurb_draft_and_review_loop",
        description=(
            "Iteratively writes, critiques, and deterministically validates the "
            "3-5 sentence pre-game blurb up to max_iterations."
        ),
        max_iterations=max_iterations,
        sub_agents=[
            build_blurb_writer_agent(),
            build_blurb_critic_agent(),
            CriticExitGateAgent(max_iterations=max_iterations),
        ],
    )


def build_blurb_publisher_agent() -> LlmAgent:
    """Construct Stage 5 ``blurb_publisher_agent`` routed to ``FAST_MODEL``."""
    return LlmAgent(
        name="blurb_publisher_agent",
        model=build_gemini_model(FAST_MODEL),
        generate_content_config=build_generation_config(thinking_level="low"),
        description=(
            "Assembles the exact game-day header and approved blurb, invoking "
            "confirmation-gated write tools only when explicitly requested in "
            "interactive mode."
        ),
        instruction=BLURB_PUBLISHER_INSTRUCTION,
        tools=[
            format_game_day_header,
            publish_game_blurb_draft_tool,
            clear_user_memory_and_preferences_tool,
        ],
        output_key="final_output",
        disallow_transfer_to_parent=True,
        disallow_transfer_to_peers=True,
    )


def build_pregame_blurb_pipeline() -> SequentialAgent:
    """Construct a fresh 5-stage ``pregame_blurb_pipeline`` ``SequentialAgent``."""
    schedule_resolver = build_schedule_resolver_agent()
    off_day_gate = OffDayGateAgent()

    conditional_research = ConditionalStageAgent(
        name="conditional_matchup_research_fanout",
        description="Runs matchup_research_fanout only when a game is scheduled.",
        sub_agents=[build_matchup_research_fanout()],
    )
    conditional_loop = ConditionalStageAgent(
        name="conditional_blurb_draft_and_review_loop",
        description="Runs blurb_draft_and_review_loop only when a game is scheduled.",
        sub_agents=[build_blurb_draft_and_review_loop(max_iterations=2)],
    )
    conditional_publisher = ConditionalStageAgent(
        name="conditional_blurb_publisher_agent",
        description="Runs blurb_publisher_agent only when a game is scheduled.",
        sub_agents=[build_blurb_publisher_agent()],
    )

    return SequentialAgent(
        name="pregame_blurb_pipeline",
        description=(
            "5-stage NHL pre-game blurb workflow: schedule resolution, "
            "deterministic off-day short-circuit gate, parallel team/player "
            "research, writer/critic validation loop, and final publishing."
        ),
        sub_agents=[
            schedule_resolver,
            off_day_gate,
            conditional_research,
            conditional_loop,
            conditional_publisher,
        ],
        before_agent_callback=reset_pipeline_state_callback,
    )
