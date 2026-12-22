"""Shared Vertex AI Memory Bank customization configuration for Agent Runtime."""

from __future__ import annotations

from agentplatform._genai.types import (
    AgentRuntimeConfig,
    ManagedTopicEnum,
    MemoryBankCustomizationConfig,
    MemoryBankCustomizationConfigMemoryTopic,
    MemoryBankCustomizationConfigMemoryTopicCustomMemoryTopic,
    MemoryBankCustomizationConfigMemoryTopicManagedMemoryTopic,
    ReasoningEngineContextSpec,
    ReasoningEngineContextSpecMemoryBankConfig,
)


def build_memory_bank_config() -> ReasoningEngineContextSpecMemoryBankConfig:
    """Build the Memory Bank topic extraction config for NHL preferences and blurb angles."""
    return ReasoningEngineContextSpecMemoryBankConfig(
        customization_configs=[
            MemoryBankCustomizationConfig(
                memory_topics=[
                    MemoryBankCustomizationConfigMemoryTopic(
                        managed_memory_topic=MemoryBankCustomizationConfigMemoryTopicManagedMemoryTopic(
                            managed_topic_enum=ManagedTopicEnum.USER_PREFERENCES,
                        ),
                    ),
                    MemoryBankCustomizationConfigMemoryTopic(
                        managed_memory_topic=MemoryBankCustomizationConfigMemoryTopicManagedMemoryTopic(
                            managed_topic_enum=ManagedTopicEnum.EXPLICIT_INSTRUCTIONS,
                        ),
                    ),
                    MemoryBankCustomizationConfigMemoryTopic(
                        custom_memory_topic=MemoryBankCustomizationConfigMemoryTopicCustomMemoryTopic(
                            label="nhl_blurb_angles",
                            description=(
                                "Previously highlighted NHL pre-game blurb storylines, "
                                "stat angles, and featured players so future blurbs "
                                "avoid recycling identical talking points."
                            ),
                        ),
                    ),
                ],
            ),
        ],
    )


memory_bank_config = build_memory_bank_config()


def build_agent_runtime_config(display_name: str) -> AgentRuntimeConfig:
    """Build an ``AgentRuntimeConfig`` with Memory Bank customization attached."""
    return AgentRuntimeConfig(
        display_name=display_name,
        context_spec=ReasoningEngineContextSpec(
            memory_bank_config=memory_bank_config,
        ),
    )
