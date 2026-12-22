"""Runner-wide ADK BasePlugin guardrails, observability, and async memory plugins."""

from __future__ import annotations

from google.adk.plugins.base_plugin import BasePlugin

from app.plugins.format_guardrail_plugin import BlurbFormatGuardrail
from app.plugins.judge_plugin import (
    AgentAsAJudgePlugin,
    JudgeTarget,
    default_safety_parser,
)
from app.plugins.memory_consolidation_plugin import (
    AsyncMemoryConsolidationPlugin,
    build_pii_sanitized_session,
)
from app.plugins.model_armor_plugin import (
    ModelArmorGuardrailPlugin,
    check_local_safety_precheck,
    parse_model_armor_response,
)
from app.plugins.observability_plugin import (
    READ_ONLY_BLOCKED_TOOLS,
    ObservabilityPlugin,
)


def build_default_plugins() -> list[BasePlugin]:
    """Construct the ordered default set of runner-wide ADK plugins."""
    return [
        ObservabilityPlugin(),
        ModelArmorGuardrailPlugin(),
        AgentAsAJudgePlugin(),
        BlurbFormatGuardrail(),
        AsyncMemoryConsolidationPlugin(),
    ]


__all__ = [
    "READ_ONLY_BLOCKED_TOOLS",
    "AgentAsAJudgePlugin",
    "AsyncMemoryConsolidationPlugin",
    "BlurbFormatGuardrail",
    "JudgeTarget",
    "ModelArmorGuardrailPlugin",
    "ObservabilityPlugin",
    "build_default_plugins",
    "build_pii_sanitized_session",
    "check_local_safety_precheck",
    "default_safety_parser",
    "parse_model_armor_response",
]
