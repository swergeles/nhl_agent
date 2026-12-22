"""Cloud Logging-compatible structured JSON logging with OTel trace correlation & PII scrubbing."""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog
from structlog.typing import EventDict, WrappedLogger

from app.config.settings import get_settings
from app.observability.tracing import ZERO_TRACE_ID, get_current_trace_context
from app.security.pii_redactor import get_pii_redactor

_LOGGING_CONFIGURED = False

_SEVERITY_MAP: dict[str, str] = {
    "debug": "DEBUG",
    "info": "INFO",
    "warning": "WARNING",
    "warn": "WARNING",
    "error": "ERROR",
    "critical": "CRITICAL",
    "exception": "ERROR",
}


def add_cloud_logging_fields(
    _logger: WrappedLogger,
    method_name: str,
    event_dict: EventDict,
) -> EventDict:
    """Normalize log fields for Google Cloud Logging ingestion."""
    level = str(event_dict.pop("level", method_name)).lower()
    event_dict["severity"] = _SEVERITY_MAP.get(level, level.upper())
    event_value = event_dict.get("event", "")
    event_dict.setdefault("message", str(event_value))
    return event_dict


def inject_otel_trace_context(
    _logger: WrappedLogger,
    _method_name: str,
    event_dict: EventDict,
) -> EventDict:
    """Attach active OpenTelemetry ``trace_id``, ``span_id``, and Cloud Logging trace keys."""
    trace_id, span_id = get_current_trace_context()
    if trace_id != ZERO_TRACE_ID:
        event_dict.setdefault("trace_id", trace_id)
        event_dict.setdefault("span_id", span_id)
        project_id = get_settings().google_cloud_project
        trace_resource = (
            f"projects/{project_id}/traces/{trace_id}" if project_id else trace_id
        )
        event_dict["logging.googleapis.com/trace"] = trace_resource
        event_dict["logging.googleapis.com/spanId"] = span_id
    return event_dict


def redact_pii_processor(
    _logger: WrappedLogger,
    _method_name: str,
    event_dict: EventDict,
) -> EventDict:
    """Scrub PII and credentials from every structured log event prior to serialization.

    Uses fast deterministic regex scrubbing (``use_dlp=False``) inside the synchronous
    logging processor so telemetry never blocks the asyncio event loop on per-field
    Cloud DLP gRPC calls.
    """
    redactor = get_pii_redactor()
    return redactor.redact_mapping(dict(event_dict), use_dlp=False)


def _shared_processors() -> list[Any]:
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        add_cloud_logging_fields,
        inject_otel_trace_context,
        redact_pii_processor,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]


def configure_logging(level: str | None = None, *, force: bool = False) -> None:
    """Configure ``structlog`` and stdlib logging to emit Cloud Logging JSON lines."""
    global _LOGGING_CONFIGURED
    if _LOGGING_CONFIGURED and not force:
        return

    resolved_level_name = (level or get_settings().log_level or "INFO").upper()
    numeric_level = getattr(logging, resolved_level_name, logging.INFO)

    shared = _shared_processors()
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
        ],
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(numeric_level)

    structlog.configure(
        processors=[
            *shared,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
    _LOGGING_CONFIGURED = True


def get_logger(name: str, **initial_values: Any) -> structlog.stdlib.BoundLogger:
    """Return a structured logger bound to ``name`` (auto-configuring if needed)."""
    if not _LOGGING_CONFIGURED:
        configure_logging()
    logger: structlog.stdlib.BoundLogger = structlog.stdlib.get_logger(name)
    if initial_values:
        return logger.bind(**initial_values)
    return logger
