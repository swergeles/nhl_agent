"""Process-wide ADK session, artifact, and memory services shared across all surfaces.

Registered under ``shared://`` on ADK's ``ServiceRegistry`` so ADK web routes,
the A2A path, and custom FastAPI endpoints share the exact same
``VertexAiSessionService`` and ``VertexAiMemoryBankService`` instances in
production, while cleanly falling back to ``InMemorySessionService`` and
``InMemoryMemoryService`` when ``LOCAL_TEST_MODE=true`` or
``USE_IN_MEMORY_SESSION=true``.
"""

from __future__ import annotations

import functools
import os
import re
from typing import Any

from google.adk.artifacts import GcsArtifactService, InMemoryArtifactService
from google.adk.cli.service_registry import get_service_registry
from google.adk.cli.utils.service_factory import (
    create_memory_service_from_options,
    create_session_service_from_options,
)
from google.adk.memory import InMemoryMemoryService, VertexAiMemoryBankService
from google.adk.sessions.in_memory_session_service import InMemorySessionService

from app.app_utils.memory_config import build_agent_runtime_config
from app.observability.logging import get_logger

_LOGGER = get_logger(__name__)

SESSION_SERVICE_URI = "shared://session"
ARTIFACT_SERVICE_URI = "shared://artifact"
MEMORY_SERVICE_URI = "shared://memory"

DEFAULT_AGENT_RUNTIME_NAME = "nhl-pregame-blurb-agent"
DEFAULT_AGENT_RUNTIME_LOCATION = "us-central1"

_AGENT_DIR = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)

_TRUTHY_ENV = frozenset({"1", "true", "yes", "on"})
_RESOURCE_RE = re.compile(
    r"^projects/(?P<project>[^/]+)/locations/(?P<location>[^/]+)/[^/]+/(?P<engine_id>[^/]+)$"
)


def _is_in_memory_mode() -> bool:
    for env_name in ("LOCAL_TEST_MODE", "USE_IN_MEMORY_SESSION"):
        if os.environ.get(env_name, "").strip().lower() in _TRUTHY_ENV:
            return True
    return False


def agent_runtime_location() -> str:
    """Return the regional location for Agent Engine / Memory Bank (never ``global``)."""
    if location := os.environ.get("GOOGLE_CLOUD_AGENT_ENGINE_LOCATION", "").strip():
        if location.lower() != "global":
            return location
    location = os.environ.get("GOOGLE_CLOUD_LOCATION", "").strip()
    if location and location.lower() != "global":
        return location
    return DEFAULT_AGENT_RUNTIME_LOCATION


def _parse_runtime_resource(resource_name: str) -> tuple[str | None, str, str | None]:
    match = _RESOURCE_RE.match(resource_name.strip())
    if match:
        return (
            match.group("project"),
            match.group("location"),
            match.group("engine_id"),
        )
    parts = [part for part in resource_name.strip().split("/") if part]
    engine_id = parts[-1] if parts else None
    project_id = os.environ.get("GOOGLE_CLOUD_PROJECT") or None
    return project_id, agent_runtime_location(), engine_id


@functools.cache
def _get_or_create_agent_runtime() -> Any:
    """Find or create the regional Agent Runtime resource configured with Memory Bank."""
    import agentplatform

    agent_name = (
        os.environ.get("AGENT_ENGINE_SESSION_NAME", DEFAULT_AGENT_RUNTIME_NAME).strip()
        or DEFAULT_AGENT_RUNTIME_NAME
    )
    location = agent_runtime_location()
    client = agentplatform.Client(location=location)
    existing_agents = list(
        client.runtimes.list(config={"filter": f"display_name={agent_name}"})
    )
    if existing_agents:
        return existing_agents[0]

    _LOGGER.info(
        "creating_agent_runtime_with_memory_bank",
        display_name=agent_name,
        location=location,
    )
    return client.runtimes.create(config=build_agent_runtime_config(agent_name))


def create_session_service() -> Any:
    """Construct the ADK session service (Vertex AI in Cloud Run, InMemory locally)."""
    if _is_in_memory_mode():
        return InMemorySessionService()

    runtime = _get_or_create_agent_runtime()
    return create_session_service_from_options(
        base_dir=_AGENT_DIR,
        session_service_uri=f"agentengine://{runtime.api_resource.name}",
    )


def create_memory_service() -> Any:
    """Construct the ADK memory service (VertexAiMemoryBankService in Cloud Run, InMemory locally)."""
    if _is_in_memory_mode():
        return InMemoryMemoryService()

    runtime = _get_or_create_agent_runtime()
    resource_name = str(runtime.api_resource.name)
    project_id, location, engine_id = _parse_runtime_resource(resource_name)
    if project_id and engine_id:
        return VertexAiMemoryBankService(
            project=project_id,
            location=location,
            agent_engine_id=engine_id,
        )
    return create_memory_service_from_options(
        base_dir=_AGENT_DIR,
        memory_service_uri=f"agentengine://{resource_name}",
    )


@functools.cache
def get_session_service() -> Any:
    """Process-wide session service shared across every serving surface."""
    return create_session_service()


@functools.cache
def get_memory_service() -> Any:
    """Process-wide memory service shared across every serving surface."""
    return create_memory_service()


@functools.cache
def get_artifact_service() -> Any:
    """Process-wide artifact service: GCS when ``LOGS_BUCKET_NAME`` is set, else in-memory."""
    if not _is_in_memory_mode() and (bucket := os.environ.get("LOGS_BUCKET_NAME")):
        return GcsArtifactService(bucket_name=bucket)
    return InMemoryArtifactService()


def register_services() -> None:
    """Register ``shared://`` factories on the ADK ``ServiceRegistry``."""
    registry = get_service_registry()
    registry.register_session_service("shared", lambda uri, **kw: get_session_service())
    registry.register_artifact_service(
        "shared", lambda uri, **kw: get_artifact_service()
    )
    registry.register_memory_service("shared", lambda uri, **kw: get_memory_service())


def clear_service_caches() -> None:
    """Clear all cached service instances (used by tests)."""
    _get_or_create_agent_runtime.cache_clear()
    get_session_service.cache_clear()
    get_memory_service.cache_clear()
    get_artifact_service.cache_clear()


register_services()
