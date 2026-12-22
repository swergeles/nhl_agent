"""Modular constitution and agent instruction prompts for the NHL Pre-Game Blurb Agent."""

from app.prompts.blurb_critic import BLURB_CRITIC_INSTRUCTION
from app.prompts.blurb_publisher import BLURB_PUBLISHER_INSTRUCTION
from app.prompts.blurb_writer import BLURB_WRITER_INSTRUCTION
from app.prompts.constitution import DOMAIN_CONSTITUTION
from app.prompts.coordinator import COORDINATOR_INSTRUCTION
from app.prompts.matchup_research import (
    PLAYER_STREAKS_ANALYST_INSTRUCTION,
    TEAM_MATCHUP_ANALYST_INSTRUCTION,
)
from app.prompts.safety_judge import SAFETY_JUDGE_INSTRUCTION
from app.prompts.schedule_resolver import SCHEDULE_RESOLVER_INSTRUCTION

__all__ = [
    "BLURB_CRITIC_INSTRUCTION",
    "BLURB_PUBLISHER_INSTRUCTION",
    "BLURB_WRITER_INSTRUCTION",
    "COORDINATOR_INSTRUCTION",
    "DOMAIN_CONSTITUTION",
    "PLAYER_STREAKS_ANALYST_INSTRUCTION",
    "SAFETY_JUDGE_INSTRUCTION",
    "SCHEDULE_RESOLVER_INSTRUCTION",
    "TEAM_MATCHUP_ANALYST_INSTRUCTION",
]
