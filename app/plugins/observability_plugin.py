"""Runner-wide observability, telemetry, and read-only enforcement plugin."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from app.config.models import get_model_tier
from app.observability.logging import get_logger
from app.observability.tracing import get_current_trace_id
from app.schemas.common import ToolErrorResult
from app.security.pii_redactor import get_pii_redactor

_LOGGER = get_logger(__name__)

READ_ONLY_BLOCKED_TOOLS: frozenset[str] = frozenset(
    {
        "publish_game_blurb_draft",
        "clear_user_memory_and_preferences",
    }
)

_MAX_TRACKED_TIMERS = 1024
_PREVIEW_CHARS = 240


def _truncate_preview(value: Any, *, max_chars: int = _PREVIEW_CHARS) -> str:
    text = str(value) if value is not None else ""
    redacted = get_pii_redactor().redact_text(text)
    if len(redacted) <= max_chars:
        return redacted
    return f"{redacted[:max_chars]}..."


async def _truncate_preview_async(
    value: Any, *, max_chars: int = _PREVIEW_CHARS
) -> str:
    return await asyncio.to_thread(_truncate_preview, value, max_chars=max_chars)


def _extract_llm_request_raw_text(llm_request: LlmRequest) -> str:
    contents = getattr(llm_request, "contents", None)
    if not contents:
        return ""
    last_content = contents[-1]
    parts = getattr(last_content, "parts", None) or []
    texts = [part.text for part in parts if getattr(part, "text", None)]
    return " ".join(texts)


def _extract_llm_response_raw_text(llm_response: LlmResponse) -> str:
    content = getattr(llm_response, "content", None)
    parts = getattr(content, "parts", None) or []
    texts = [part.text for part in parts if getattr(part, "text", None)]
    return " ".join(texts)


async def _extract_llm_request_preview(llm_request: LlmRequest) -> str:
    raw = _extract_llm_request_raw_text(llm_request)
    if not raw:
        return ""
    return await _truncate_preview_async(raw)


async def _extract_llm_response_preview(llm_response: LlmResponse) -> str:
    raw = _extract_llm_response_raw_text(llm_response)
    if not raw:
        return ""
    return await _truncate_preview_async(raw)


class ObservabilityPlugin(BasePlugin):
    """Paired tool intent/outcome logging, model routing telemetry, and read-only guard.

    Attaches to the ADK ``App`` so every agent, tool, and model call emits
    PII-redacted structured JSON telemetry correlated with OpenTelemetry traces.
    Also enforces ``read_only_mode`` in ``before_tool_callback`` before
    ``FunctionTool(require_confirmation=True)`` can trigger a HITL pause.
    """

    def __init__(self, *, name: str = "nhl_observability_plugin") -> None:
        super().__init__(name=name)
        self._tool_starts: dict[tuple[str, str], float] = {}
        self._model_starts: dict[tuple[str, str], tuple[float, str]] = {}

    def _prune_if_needed(self, store: dict[Any, Any]) -> None:
        if len(store) > _MAX_TRACKED_TIMERS:
            oldest_key = next(iter(store))
            store.pop(oldest_key, None)

    def _tool_timer_key(
        self, tool: BaseTool, tool_context: ToolContext
    ) -> tuple[str, str]:
        inv_id = getattr(tool_context, "invocation_id", "") or "unknown"
        call_id = getattr(tool_context, "function_call_id", None) or tool.name
        return (str(inv_id), str(call_id))

    def _model_timer_key(self, callback_context: Any) -> tuple[str, str]:
        inv_id = getattr(callback_context, "invocation_id", "") or "unknown"
        agent_name = getattr(callback_context, "agent_name", "") or "unknown"
        return (str(inv_id), str(agent_name))

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        """Enforce ``read_only_mode`` and log paired ``tool_intent`` telemetry."""
        agent_name = getattr(tool_context, "agent_name", "unknown")
        session_id = getattr(getattr(tool_context, "session", None), "id", None)
        trace_id = get_current_trace_id()
        redacted_args = await asyncio.to_thread(
            get_pii_redactor().redact_payload, dict(tool_args or {})
        )

        state = getattr(tool_context, "state", None)
        if (
            tool.name in READ_ONLY_BLOCKED_TOOLS
            and state is not None
            and bool(state.get("read_only_mode", False))
        ):
            _LOGGER.warning(
                "tool_blocked_read_only",
                agent_name=agent_name,
                tool_name=tool.name,
                session_id=session_id,
                trace_id=trace_id,
            )
            return ToolErrorResult(
                error_type="InvalidInput",
                message=(
                    f"Tool '{tool.name}' is disabled while running in read_only_mode."
                ),
                recovery_guidance=(
                    "Return the formatted pre-game blurb directly without mutating "
                    "disk files or persisted user state."
                ),
                retryable=False,
                details={"tool_name": tool.name, "read_only_mode": True},
            ).model_dump(mode="json")

        key = self._tool_timer_key(tool, tool_context)
        self._prune_if_needed(self._tool_starts)
        self._tool_starts[key] = time.perf_counter()

        _LOGGER.info(
            "tool_intent",
            agent_name=agent_name,
            tool_name=tool.name,
            tool_args=redacted_args,
            session_id=session_id,
            trace_id=trace_id,
        )
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Log paired ``tool_outcome`` telemetry and capture typed schedule/header state."""
        _ = tool_args
        key = self._tool_timer_key(tool, tool_context)
        start = self._tool_starts.pop(key, None)
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2) if start else None

        agent_name = getattr(tool_context, "agent_name", "unknown")
        session_id = getattr(getattr(tool_context, "session", None), "id", None)
        trace_id = get_current_trace_id()

        status = "ok"
        error_type: str | None = None
        if isinstance(result, dict):
            if result.get("status") == "error" or "error" in result:
                status = "error"
                error_type = str(result.get("error_type") or "ToolError")
            elif isinstance(result.get("status"), str):
                status = str(result["status"])

            # Belt-and-suspenders typed state capture for deterministic pipeline gates.
            state = getattr(tool_context, "state", None)
            if state is not None and result.get("status") == "ok":
                if tool.name == "fetch_team_weekly_schedule":
                    state["resolved_schedule"] = result
                elif tool.name == "format_game_day_header":
                    state["formatted_header"] = result

        result_summary = await _truncate_preview_async(result)
        _LOGGER.info(
            "tool_outcome",
            agent_name=agent_name,
            tool_name=tool.name,
            status=status,
            error_type=error_type,
            latency_ms=latency_ms,
            result_summary=result_summary,
            session_id=session_id,
            trace_id=trace_id,
        )
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> dict[str, Any] | None:
        """Log ``tool_error`` and return a guided ``ToolErrorResult`` fallback."""
        _ = tool_args
        key = self._tool_timer_key(tool, tool_context)
        start = self._tool_starts.pop(key, None)
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2) if start else None

        agent_name = getattr(tool_context, "agent_name", "unknown")
        session_id = getattr(getattr(tool_context, "session", None), "id", None)
        trace_id = get_current_trace_id()

        redacted_error = await asyncio.to_thread(
            get_pii_redactor().redact_text, str(error)
        )
        _LOGGER.error(
            "tool_error",
            agent_name=agent_name,
            tool_name=tool.name,
            error_class=type(error).__name__,
            error_message=redacted_error,
            latency_ms=latency_ms,
            session_id=session_id,
            trace_id=trace_id,
        )
        return ToolErrorResult(
            error_type="UpstreamHttpError",
            message=(
                f"Tool '{tool.name}' encountered an unexpected {type(error).__name__}."
            ),
            recovery_guidance=(
                "Verify tool parameters and retry once, or inform the user that "
                "live NHL data could not be retrieved right now."
            ),
            retryable=True,
            details={"tool_name": tool.name, "error_class": type(error).__name__},
        ).model_dump(mode="json")

    async def before_model_callback(
        self,
        *,
        callback_context: Any,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        """Log ``model_request`` with strategic model tier metadata."""
        model_name = str(getattr(llm_request, "model", "") or "unknown")
        model_tier = get_model_tier(model_name)
        agent_name = getattr(callback_context, "agent_name", "unknown")
        session_id = getattr(getattr(callback_context, "session", None), "id", None)
        trace_id = get_current_trace_id()

        key = self._model_timer_key(callback_context)
        self._prune_if_needed(self._model_starts)
        self._model_starts[key] = (time.perf_counter(), model_name)

        prompt_preview = await _extract_llm_request_preview(llm_request)
        _LOGGER.info(
            "model_request",
            agent_name=agent_name,
            model_name=model_name,
            model_tier=model_tier,
            prompt_preview=prompt_preview,
            session_id=session_id,
            trace_id=trace_id,
        )
        return None

    async def after_model_callback(
        self,
        *,
        callback_context: Any,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        """Log ``model_response`` with latency, model tier, and token usage."""
        key = self._model_timer_key(callback_context)
        start_entry = self._model_starts.pop(key, None)
        latency_ms = (
            round((time.perf_counter() - start_entry[0]) * 1000.0, 2)
            if start_entry
            else None
        )
        model_name = start_entry[1] if start_entry else "unknown"
        model_tier = get_model_tier(model_name)

        agent_name = getattr(callback_context, "agent_name", "unknown")
        session_id = getattr(getattr(callback_context, "session", None), "id", None)
        trace_id = get_current_trace_id()

        usage = getattr(llm_response, "usage_metadata", None)
        response_preview = await _extract_llm_response_preview(llm_response)
        _LOGGER.info(
            "model_response",
            agent_name=agent_name,
            model_name=model_name,
            model_tier=model_tier,
            latency_ms=latency_ms,
            prompt_token_count=getattr(usage, "prompt_token_count", None),
            candidates_token_count=getattr(usage, "candidates_token_count", None),
            thoughts_token_count=getattr(usage, "thoughts_token_count", None),
            total_token_count=getattr(usage, "total_token_count", None),
            response_preview=response_preview,
            session_id=session_id,
            trace_id=trace_id,
        )
        return None

    async def on_model_error_callback(
        self,
        *,
        callback_context: Any,
        llm_request: LlmRequest,
        error: Exception,
    ) -> LlmResponse | None:
        """Log ``model_error`` with latency and redacted error metadata."""
        key = self._model_timer_key(callback_context)
        start_entry = self._model_starts.pop(key, None)
        latency_ms = (
            round((time.perf_counter() - start_entry[0]) * 1000.0, 2)
            if start_entry
            else None
        )
        model_name = str(getattr(llm_request, "model", "") or "") or (
            start_entry[1] if start_entry else "unknown"
        )
        redacted_error = await asyncio.to_thread(
            get_pii_redactor().redact_text, str(error)
        )
        _LOGGER.error(
            "model_error",
            agent_name=getattr(callback_context, "agent_name", "unknown"),
            model_name=model_name,
            model_tier=get_model_tier(model_name),
            error_class=type(error).__name__,
            error_message=redacted_error,
            latency_ms=latency_ms,
            trace_id=get_current_trace_id(),
        )
        return None
