"""Non-blocking async cross-session memory consolidation plugin with PII scrubbing."""

from __future__ import annotations

import asyncio
import copy
from typing import Any

from google.adk.agents.invocation_context import InvocationContext
from google.adk.events.event import Event
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.sessions.session import Session
from google.genai import types

from app.observability.logging import get_logger
from app.observability.tracing import get_current_trace_id
from app.security.pii_redactor import get_pii_redactor

_LOGGER = get_logger(__name__)


def _sanitize_content(content: types.Content | None) -> types.Content | None:
    if content is None:
        return None
    parts = getattr(content, "parts", None) or []
    redactor = get_pii_redactor()
    sanitized_parts: list[types.Part] = []
    for part in parts:
        updates: dict[str, Any] = {}
        text = getattr(part, "text", None)
        if text is not None:
            updates["text"] = redactor.redact_text(text)

        function_call = getattr(part, "function_call", None)
        if (
            function_call is not None
            and getattr(function_call, "args", None) is not None
        ):
            updates["function_call"] = function_call.model_copy(
                update={"args": redactor.redact_payload(function_call.args)},
                deep=True,
            )

        function_response = getattr(part, "function_response", None)
        if (
            function_response is not None
            and getattr(function_response, "response", None) is not None
        ):
            updates["function_response"] = function_response.model_copy(
                update={
                    "response": redactor.redact_payload(function_response.response)
                },
                deep=True,
            )

        if updates:
            sanitized_parts.append(part.model_copy(update=updates, deep=True))
        else:
            sanitized_parts.append(part.model_copy(deep=True))
    return types.Content(role=content.role, parts=sanitized_parts)


def _has_meaningful_text_events(session: Session) -> bool:
    for event in session.events or []:
        content = getattr(event, "content", None)
        parts = getattr(content, "parts", None) or []
        if any(getattr(part, "text", None) for part in parts):
            return True
    return False


def _snapshot_session(session: Session) -> Session:
    """Create a lightweight detached copy of ``session`` without running DLP."""
    return Session(
        id=session.id,
        app_name=session.app_name,
        user_id=session.user_id,
        state=copy.deepcopy(dict(session.state or {})),
        events=[event.model_copy(deep=True) for event in (session.events or [])],
        last_update_time=session.last_update_time,
    )


def build_pii_sanitized_session(session: Session) -> tuple[Session, int]:
    """Return a deep-sanitized copy of ``session`` with PII scrubbed from text & state.

    Never mutates the live ``session`` in-place. Also returns the count of
    meaningful text events so empty/health-check sessions can be skipped.
    """
    redactor = get_pii_redactor()
    sanitized_events: list[Event] = []
    text_event_count = 0

    for event in session.events or []:
        sanitized_content = _sanitize_content(event.content)
        if sanitized_content and sanitized_content.parts:
            if any(getattr(p, "text", None) for p in sanitized_content.parts):
                text_event_count += 1
        sanitized_event = event.model_copy(
            update={"content": sanitized_content},
            deep=True,
        )
        sanitized_events.append(sanitized_event)

    sanitized_state = redactor.redact_mapping(dict(session.state or {}))
    sanitized_session = Session(
        id=session.id,
        app_name=session.app_name,
        user_id=session.user_id,
        state=sanitized_state,
        events=sanitized_events,
        last_update_time=session.last_update_time,
    )
    return sanitized_session, text_event_count


class AsyncMemoryConsolidationPlugin(BasePlugin):
    """Schedules non-blocking PII-scrubbed memory consolidation after each run.

    Tracks all background ``asyncio.Task`` instances in ``_pending_tasks``,
    logs structured errors on failure, and exposes ``drain_pending_tasks()``
    (aliased as ``drain()``) for FastAPI lifespan graceful shutdown.
    """

    def __init__(
        self,
        *,
        skip_read_only_sessions: bool = True,
        name: str = "async_memory_consolidation_plugin",
    ) -> None:
        super().__init__(name=name)
        self._skip_read_only_sessions = skip_read_only_sessions
        self._pending_tasks: set[asyncio.Task[None]] = set()

    @property
    def pending_task_count(self) -> int:
        """Number of currently in-flight background consolidation tasks."""
        return len(self._pending_tasks)

    async def _consolidate(
        self,
        memory_service: Any,
        session_snapshot: Session,
        *,
        trace_id: str,
    ) -> None:
        try:
            sanitized_session, text_events = await asyncio.to_thread(
                build_pii_sanitized_session, session_snapshot
            )
            if text_events == 0:
                return
            await memory_service.add_session_to_memory(sanitized_session)
            _LOGGER.info(
                "memory_consolidation_completed",
                session_id=sanitized_session.id,
                user_id=sanitized_session.user_id,
                events_count=len(sanitized_session.events),
                trace_id=trace_id,
            )
        except Exception as exc:
            redacted_error = await asyncio.to_thread(
                get_pii_redactor().redact_text, str(exc)
            )
            _LOGGER.error(
                "memory_consolidation_failed",
                session_id=session_snapshot.id,
                user_id=session_snapshot.user_id,
                error_class=type(exc).__name__,
                error_message=redacted_error,
                trace_id=trace_id,
            )

    def _on_task_done(self, task: asyncio.Task[None]) -> None:
        self._pending_tasks.discard(task)
        if task.cancelled():
            _LOGGER.warning("memory_consolidation_task_cancelled")
            return
        exc = task.exception()
        if exc is not None:
            _LOGGER.error(
                "memory_consolidation_task_unhandled_error",
                error_class=type(exc).__name__,
            )

    async def after_run_callback(
        self,
        *,
        invocation_context: InvocationContext,
    ) -> None:
        """Spawn a non-blocking background task to consolidate PII-scrubbed session memory."""
        memory_service = getattr(invocation_context, "memory_service", None)
        session = getattr(invocation_context, "session", None)
        if memory_service is None or session is None:
            return

        if self._skip_read_only_sessions and bool(
            (session.state or {}).get("read_only_mode", False)
        ):
            return

        if not _has_meaningful_text_events(session):
            return

        session_snapshot = _snapshot_session(session)
        trace_id = get_current_trace_id()
        task = asyncio.create_task(
            self._consolidate(
                memory_service,
                session_snapshot,
                trace_id=trace_id,
            ),
            name=f"memory-consolidate-{session.id}",
        )
        self._pending_tasks.add(task)
        task.add_done_callback(self._on_task_done)

    async def drain_pending_tasks(self, timeout: float = 5.0) -> None:
        """Await all in-flight background memory consolidation tasks up to ``timeout``."""
        if not self._pending_tasks:
            return
        pending_snapshot = list(self._pending_tasks)
        done, still_pending = await asyncio.wait(pending_snapshot, timeout=timeout)
        _ = done
        for task in still_pending:
            task.cancel()
        if still_pending:
            await asyncio.gather(*still_pending, return_exceptions=True)
            _LOGGER.warning(
                "memory_consolidation_drain_timeout",
                cancelled_count=len(still_pending),
                timeout_seconds=timeout,
            )

    async def drain(self, timeout_seconds: float = 5.0) -> None:
        """Alias for ``drain_pending_tasks``."""
        await self.drain_pending_tasks(timeout=timeout_seconds)
