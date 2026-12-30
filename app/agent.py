"""ADK application entry point exporting ``root_agent`` and ``app``.

Exports both ``root_agent`` (``nhl_pregame_coordinator``) and ``app``
(``App(name="app", ...)``) as required by ``agents-cli run``,
``agents-cli eval``, and Cloud Run FastAPI/A2A serving.
"""

from __future__ import annotations

from google.adk.agents import BaseAgent, LlmAgent
from google.adk.apps import App, ResumabilityConfig
from google.adk.apps.app import EventsCompactionConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.plugins.base_plugin import BasePlugin

from app.agents.coordinator import build_root_agent
from app.config.models import FAST_MODEL, build_gemini_model
from app.observability.logging import configure_logging
from app.observability.tracing import configure_tracing
from app.plugins import build_default_plugins

_TELEMETRY_INITIALIZED = False


def initialize_telemetry() -> None:
    """Initialize structured JSON logging and OpenTelemetry tracing once."""
    global _TELEMETRY_INITIALIZED
    if _TELEMETRY_INITIALIZED:
        return
    configure_logging()
    configure_tracing()
    _TELEMETRY_INITIALIZED = True


def build_events_compaction_config() -> EventsCompactionConfig:
    """Build ADK history compaction config using ``FAST_MODEL`` summarization."""
    return EventsCompactionConfig(
        token_threshold=32000,
        event_retention_size=6,
        summarizer=LlmEventSummarizer(llm=build_gemini_model(FAST_MODEL)),
    )


def build_app(
    *,
    root: BaseAgent | None = None,
    plugins: list[BasePlugin] | None = None,
    name: str = "app",
) -> App:
    """Construct an ADK ``App`` wired with compaction, resumability, and plugins.

    Note: ``ContextCacheConfig`` is intentionally omitted because Gemini 4
    models use automatic implicit caching.
    """
    return App(
        name=name,
        root_agent=root if root is not None else build_root_agent(),
        events_compaction_config=build_events_compaction_config(),
        resumability_config=ResumabilityConfig(is_resumable=True),
        plugins=plugins if plugins is not None else build_default_plugins(),
    )


# Configure structured JSON logging at import time, but defer OpenTelemetry
# TracerProvider setup to FastAPI startup/lifespan (or explicit
# ``initialize_telemetry()``) so ``get_fast_api_app(..., otel_to_cloud=True)``
# can register its Cloud Trace provider first.
configure_logging()

# Keep ``root_agent.name`` ("nhl_pregame_coordinator") in sync with
# ``create_params.root_agent_name`` in ``agents-cli-manifest.yaml``.
root_agent: LlmAgent = build_root_agent()
app: App = build_app(root=root_agent, name="app")

__all__ = [
    "app",
    "build_app",
    "build_events_compaction_config",
    "build_root_agent",
    "initialize_telemetry",
    "root_agent",
]
