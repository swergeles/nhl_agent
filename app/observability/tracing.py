"""OpenTelemetry distributed tracing setup with Cloud Trace and httpx instrumentation."""

from __future__ import annotations

import logging
import os

from opentelemetry import trace
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider as SDKTracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from app.config.settings import get_settings

_LOGGER = logging.getLogger(__name__)
_HTTPX_INSTRUMENTED = False

ZERO_TRACE_ID = "0" * 32
ZERO_SPAN_ID = "0" * 16


def configure_tracing(
    *,
    service_name: str | None = None,
    enable_gcp_export: bool | None = None,
    project_id: str | None = None,
) -> trace.TracerProvider:
    """Configure OpenTelemetry tracing with a single-provider guard.

    Preserves an already-configured ``SDKTracerProvider`` (for example, when ADK's
    ``get_fast_api_app(..., otel_to_cloud=True)`` has already registered one) and
    idempotently instruments ``httpx`` so outbound NHL API calls emit child spans.
    """
    global _HTTPX_INSTRUMENTED

    settings = get_settings()
    resolved_service = service_name or settings.otel_service_name
    resolved_project = (
        project_id if project_id is not None else settings.google_cloud_project
    )
    resolved_export = (
        enable_gcp_export
        if enable_gcp_export is not None
        else (settings.enable_gcp_trace and not settings.local_test_mode)
    )

    current_provider = trace.get_tracer_provider()
    if isinstance(current_provider, SDKTracerProvider):
        provider: trace.TracerProvider = current_provider
    else:
        resource = Resource.create(
            {
                "service.name": resolved_service,
                "service.version": os.getenv("COMMIT_SHA", "dev"),
            }
        )
        sdk_provider = SDKTracerProvider(resource=resource)
        if resolved_export and not settings.local_test_mode:
            try:
                from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

                exporter = CloudTraceSpanExporter(project_id=resolved_project)
                sdk_provider.add_span_processor(BatchSpanProcessor(exporter))
            except Exception as exc:
                _LOGGER.warning(
                    "CloudTraceSpanExporter initialization failed; tracing locally only",
                    extra={"error_class": type(exc).__name__},
                )
        trace.set_tracer_provider(sdk_provider)
        provider = sdk_provider

    if not _HTTPX_INSTRUMENTED:
        try:
            HTTPXClientInstrumentor().instrument()
            _HTTPX_INSTRUMENTED = True
        except Exception as exc:
            _LOGGER.warning(
                "HTTPXClientInstrumentor failed",
                extra={"error_class": type(exc).__name__},
            )

    return provider


def get_tracer(name: str) -> trace.Tracer:
    """Return an OpenTelemetry tracer scoped to ``name``."""
    return trace.get_tracer(name)


def get_current_trace_context() -> tuple[str, str]:
    """Return ``(trace_id, span_id)`` as 32-hex and 16-hex strings for the active span."""
    span = trace.get_current_span()
    if span is None:
        return ZERO_TRACE_ID, ZERO_SPAN_ID
    span_context = span.get_span_context()
    if span_context is None or not span_context.is_valid:
        return ZERO_TRACE_ID, ZERO_SPAN_ID
    return f"{span_context.trace_id:032x}", f"{span_context.span_id:016x}"


def get_current_trace_id() -> str:
    """Return the active 32-char hex ``trace_id``, or 32 zeros if no span is active."""
    trace_id, _ = get_current_trace_context()
    return trace_id
