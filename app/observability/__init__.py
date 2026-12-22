"""Structured Cloud Logging and OpenTelemetry distributed tracing package."""

from app.observability.logging import (
    add_cloud_logging_fields,
    configure_logging,
    get_logger,
    inject_otel_trace_context,
    redact_pii_processor,
)
from app.observability.tracing import (
    ZERO_SPAN_ID,
    ZERO_TRACE_ID,
    configure_tracing,
    get_current_trace_context,
    get_current_trace_id,
    get_tracer,
)

__all__ = [
    "ZERO_SPAN_ID",
    "ZERO_TRACE_ID",
    "add_cloud_logging_fields",
    "configure_logging",
    "configure_tracing",
    "get_current_trace_context",
    "get_current_trace_id",
    "get_logger",
    "get_tracer",
    "inject_otel_trace_context",
    "redact_pii_processor",
]
