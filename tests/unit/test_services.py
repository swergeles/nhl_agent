"""Unit tests for ADK session/memory/artifact services and Memory Bank configuration."""

from __future__ import annotations

import pytest
from agentplatform._genai.types import (
    AgentRuntimeConfig,
    ManagedTopicEnum,
    ReasoningEngineContextSpecMemoryBankConfig,
)
from google.adk.artifacts import InMemoryArtifactService
from google.adk.cli.service_registry import get_service_registry
from google.adk.memory import InMemoryMemoryService
from google.adk.sessions.in_memory_session_service import InMemorySessionService

from app.app_utils.memory_config import (
    build_agent_runtime_config,
    build_memory_bank_config,
)
from app.app_utils.services import (
    ARTIFACT_SERVICE_URI,
    DEFAULT_AGENT_RUNTIME_LOCATION,
    MEMORY_SERVICE_URI,
    SESSION_SERVICE_URI,
    agent_runtime_location,
    clear_service_caches,
    get_artifact_service,
    get_memory_service,
    get_session_service,
    register_services,
)


class TestAgentRuntimeLocation:
    """Verify regional location selection never returns 'global'."""

    def test_defaults_to_us_central1_and_never_global(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("GOOGLE_CLOUD_AGENT_ENGINE_LOCATION", raising=False)
        monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "global")
        assert DEFAULT_AGENT_RUNTIME_LOCATION == "us-central1"
        assert agent_runtime_location() == "us-central1"

        monkeypatch.setenv("GOOGLE_CLOUD_AGENT_ENGINE_LOCATION", "global")
        assert agent_runtime_location() == "us-central1"

        monkeypatch.setenv("GOOGLE_CLOUD_AGENT_ENGINE_LOCATION", "us-central1")
        assert agent_runtime_location() == "us-central1"


class TestLocalInMemoryServicesAndRegistry:
    """Verify LOCAL_TEST_MODE in-memory services and shared:// ServiceRegistry wiring."""

    def test_local_test_mode_returns_in_memory_services(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCAL_TEST_MODE", "true")
        monkeypatch.setenv("USE_IN_MEMORY_SESSION", "true")
        clear_service_caches()

        session_svc = get_session_service()
        memory_svc = get_memory_service()
        artifact_svc = get_artifact_service()

        assert isinstance(session_svc, InMemorySessionService)
        assert isinstance(memory_svc, InMemoryMemoryService)
        assert isinstance(artifact_svc, InMemoryArtifactService)

        # Cached singleton identity across repeated lookups
        assert get_session_service() is session_svc
        assert get_memory_service() is memory_svc

    def test_register_services_wires_shared_uri_factories(self) -> None:
        clear_service_caches()
        register_services()
        registry = get_service_registry()

        resolved_session = registry.create_session_service(SESSION_SERVICE_URI)
        resolved_memory = registry.create_memory_service(MEMORY_SERVICE_URI)
        resolved_artifact = registry.create_artifact_service(ARTIFACT_SERVICE_URI)

        assert resolved_session is get_session_service()
        assert resolved_memory is get_memory_service()
        assert resolved_artifact is get_artifact_service()


class TestMemoryBankConfig:
    """Verify Vertex AI Memory Bank customization config and topics."""

    def test_build_memory_bank_and_agent_runtime_config(self) -> None:
        mb_cfg = build_memory_bank_config()
        assert isinstance(mb_cfg, ReasoningEngineContextSpecMemoryBankConfig)
        assert mb_cfg.customization_configs is not None
        assert len(mb_cfg.customization_configs) == 1

        topics = mb_cfg.customization_configs[0].memory_topics
        assert topics is not None
        managed_enums = {
            t.managed_memory_topic.managed_topic_enum
            for t in topics
            if t.managed_memory_topic is not None
        }
        custom_labels = {
            t.custom_memory_topic.label
            for t in topics
            if t.custom_memory_topic is not None
        }

        assert ManagedTopicEnum.USER_PREFERENCES in managed_enums
        assert ManagedTopicEnum.EXPLICIT_INSTRUCTIONS in managed_enums
        assert "nhl_blurb_angles" in custom_labels

        runtime_cfg = build_agent_runtime_config("nhl-pregame-blurb-agent")
        assert isinstance(runtime_cfg, AgentRuntimeConfig)
        assert runtime_cfg.display_name == "nhl-pregame-blurb-agent"
        assert runtime_cfg.context_spec is not None
        assert runtime_cfg.context_spec.memory_bank_config is not None
