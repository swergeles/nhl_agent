"""Deterministic pre-game blurb sentence-count and policy guardrail plugin."""

from __future__ import annotations

import json
from typing import Any

from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.genai import types

from app.formatting.sentences import (
    count_sentences,
    detect_forbidden_content,
    validate_blurb_constraints,
)
from app.observability.logging import get_logger
from app.observability.tracing import get_current_trace_id

_LOGGER = get_logger(__name__)

_FORBIDDEN_OUTPUT_REPLACEMENT = (
    "I cannot include betting odds, gambling picks, or unverified trade/injury "
    "rumors in an NHL pre-game preview."
)


def _extract_response_text(llm_response: LlmResponse) -> str:
    content = getattr(llm_response, "content", None)
    parts = getattr(content, "parts", None) or []
    return "\n".join(part.text for part in parts if getattr(part, "text", None)).strip()


def _extract_blurb_text(raw_text: str) -> str:
    """Extract the ``blurb`` field when ``blurb_writer_agent`` emits JSON."""
    cleaned = raw_text.strip()
    if cleaned.startswith("{"):
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict) and isinstance(parsed.get("blurb"), str):
                return parsed["blurb"].strip()
        except json.JSONDecodeError:
            pass
    return cleaned


class BlurbFormatGuardrail(BasePlugin):
    """Deterministic plugin validating 3-5 sentence blurbs and zero forbidden claims.

    Records structured violations into ``callback_context.state`` under both
    ``format_guardrail_issues`` and ``blurb_format_violations`` so
    ``blurb_critic_agent`` and ``critic_exit_gate_agent`` deterministically
    enforce exact formatting compliance.
    """

    def __init__(
        self,
        *,
        writer_agent_name: str = "blurb_writer_agent",
        publisher_agent_name: str = "blurb_publisher_agent",
        min_sentences: int = 3,
        max_sentences: int = 5,
        name: str = "blurb_format_guardrail",
    ) -> None:
        super().__init__(name=name)
        self._writer_agent_name = writer_agent_name
        self._publisher_agent_name = publisher_agent_name
        self._min_sentences = min_sentences
        self._max_sentences = max_sentences

    async def after_model_callback(
        self,
        *,
        callback_context: Any,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        """Validate ``blurb_writer_agent`` drafts and screen published responses."""
        agent_name = getattr(callback_context, "agent_name", "")
        raw_text = _extract_response_text(llm_response)
        if not raw_text:
            return None

        state = getattr(callback_context, "state", None)
        trace_id = get_current_trace_id()

        if agent_name == self._writer_agent_name:
            blurb_text = _extract_blurb_text(raw_text)
            violations = validate_blurb_constraints(
                blurb_text,
                min_sentences=self._min_sentences,
                max_sentences=self._max_sentences,
            )
            sentence_cnt = count_sentences(blurb_text)
            if state is not None:
                state["format_guardrail_issues"] = violations
                state["blurb_format_violations"] = violations
            _LOGGER.info(
                "blurb_format_guardrail_checked",
                agent_name=agent_name,
                sentence_count=sentence_cnt,
                violations_count=len(violations),
                violations=violations,
                trace_id=trace_id,
            )
            return None

        if agent_name == self._publisher_agent_name:
            forbidden = detect_forbidden_content(raw_text)
            if forbidden:
                if state is not None:
                    state["format_guardrail_issues"] = forbidden
                    state["blurb_format_violations"] = forbidden
                _LOGGER.warning(
                    "blurb_publisher_forbidden_content_blocked",
                    agent_name=agent_name,
                    violations=forbidden,
                    trace_id=trace_id,
                )
                return LlmResponse(
                    content=types.Content(
                        role="model",
                        parts=[
                            types.Part.from_text(text=_FORBIDDEN_OUTPUT_REPLACEMENT)
                        ],
                    )
                )

        return None
