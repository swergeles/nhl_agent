"""Unit tests for model registry, runtime settings, and Secret Manager access."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from app.config.models import (
    DEFAULT_FAST_MODEL,
    DEFAULT_REASONING_MODEL,
    FAST_MODEL,
    REASONING_MODEL,
    build_gemini_model,
    build_generation_config,
    get_fast_model,
    get_model_telemetry_metadata,
    get_model_tier,
    get_reasoning_model,
)
from app.config.secrets import (
    RuntimeSecretConfig,
    SecretManagerAccessor,
    get_runtime_config,
    get_secret,
    reset_secrets_cache,
)
from app.config.settings import Settings, clear_settings_cache, get_settings


class TestModelRegistry:
    """Verify Gemini 4 model defaults, overrides, thinking config, and tier telemetry."""

    def test_model_defaults(self) -> None:
        assert DEFAULT_FAST_MODEL == "gemini-4-hydrogen"
        assert DEFAULT_REASONING_MODEL == "gemini-4-neon"
        assert FAST_MODEL == "gemini-4-hydrogen"
        assert REASONING_MODEL == "gemini-4-neon"
        assert get_fast_model() == "gemini-4-hydrogen"
        assert get_reasoning_model() == "gemini-4-neon"

    def test_model_env_var_overrides(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FAST_MODEL", "gemini-3.5-flash-lite")
        monkeypatch.setenv("REASONING_MODEL", "gemini-4-pro-preview")
        assert get_fast_model() == "gemini-3.5-flash-lite"
        assert get_reasoning_model() == "gemini-4-pro-preview"

    def test_build_gemini_model_valid_and_invalid(self) -> None:
        model = build_gemini_model("gemini-4-hydrogen", retry_attempts=4)
        assert model.model == "gemini-4-hydrogen"
        assert model.retry_options is not None
        assert model.retry_options.attempts == 4

        with pytest.raises(ValueError, match="non-empty"):
            build_gemini_model("   ")
        with pytest.raises(ValueError, match="retry_attempts"):
            build_gemini_model("gemini-4-neon", retry_attempts=0)

    @pytest.mark.parametrize("level", ["low", "medium", "high"])
    def test_build_generation_config_allowed_thinking_levels(self, level: str) -> None:
        cfg = build_generation_config(
            thinking_level=level,  # type: ignore[arg-type]
            timeout_ms=45_000,
            max_output_tokens=1024,
            temperature=0.2,
        )
        assert cfg.thinking_config is not None
        assert str(cfg.thinking_config.thinking_level).lower().endswith(level)
        assert cfg.thinking_config.thinking_budget is None
        assert cfg.http_options is not None
        assert cfg.http_options.timeout == 45_000
        assert cfg.max_output_tokens == 1024
        assert cfg.temperature == 0.2

    @pytest.mark.parametrize("bad_level", ["minimal", "none", "off", "ultra"])
    def test_build_generation_config_rejects_invalid_thinking_levels(
        self, bad_level: str
    ) -> None:
        with pytest.raises(ValueError, match="Unsupported thinking_level"):
            build_generation_config(thinking_level=bad_level)  # type: ignore[arg-type]

    def test_build_generation_config_rejects_non_positive_limits(self) -> None:
        with pytest.raises(ValueError, match="timeout_ms"):
            build_generation_config(timeout_ms=0)
        with pytest.raises(ValueError, match="max_output_tokens"):
            build_generation_config(max_output_tokens=0)

    @pytest.mark.parametrize(
        ("model_name", "expected_tier"),
        [
            ("gemini-4-hydrogen", "fast"),
            ("gemini-3.5-flash-lite", "fast"),
            ("gemini-4-neon", "reasoning"),
            ("gemini-2.5-pro", "reasoning"),
            ("custom-local-model", "custom"),
        ],
    )
    def test_model_tier_and_telemetry_metadata(
        self, model_name: str, expected_tier: str
    ) -> None:
        assert get_model_tier(model_name) == expected_tier
        meta = get_model_telemetry_metadata(model_name)
        assert meta["tier"] == expected_tier
        assert meta["model_name"] == model_name
        assert "purpose" in meta
        assert "default_model" in meta


class TestRegionalSettings:
    """Verify global LLM vs regional GCP service split and strict settings validation."""

    def test_regional_split_defaults(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "global")
        monkeypatch.setenv("GOOGLE_CLOUD_AGENT_ENGINE_LOCATION", "us-central1")
        monkeypatch.setenv("MODEL_ARMOR_LOCATION", "us-central1")
        monkeypatch.setenv("CLOUD_RUN_REGION", "us-central1")
        clear_settings_cache()

        settings = get_settings()
        assert settings.google_cloud_location == "global"
        assert settings.agent_engine_location == "us-central1"
        assert settings.model_armor_location == "us-central1"
        assert settings.cloud_run_region == "us-central1"

    def test_regional_services_coerce_global_to_us_central1(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "global")
        monkeypatch.setenv("GOOGLE_CLOUD_AGENT_ENGINE_LOCATION", "global")
        monkeypatch.setenv("MODEL_ARMOR_LOCATION", "global")
        monkeypatch.setenv("CLOUD_RUN_REGION", "global")
        clear_settings_cache()

        settings = get_settings()
        assert settings.google_cloud_location == "global"
        assert settings.agent_engine_location == "us-central1"
        assert settings.model_armor_location == "us-central1"
        assert settings.cloud_run_region == "us-central1"

    def test_production_defaults_when_not_in_local_test_mode(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCAL_TEST_MODE", "false")
        monkeypatch.delenv("USE_IN_MEMORY_SESSION", raising=False)
        monkeypatch.delenv("ENABLE_CLOUD_DLP", raising=False)
        monkeypatch.delenv("ENABLE_MODEL_ARMOR", raising=False)
        monkeypatch.delenv("ENABLE_GCP_TRACE", raising=False)
        monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "demo-project")
        monkeypatch.setenv("MODEL_ARMOR_TEMPLATE_ID", "nhl-pregame-blurb-guard")
        clear_settings_cache()

        settings = get_settings()
        assert settings.local_test_mode is False
        assert settings.use_in_memory_session is False
        assert settings.enable_cloud_dlp is True
        assert settings.enable_model_armor is True
        assert settings.enable_gcp_trace is True

    def test_settings_strict_validation(self) -> None:
        valid = Settings(default_team_abbrev="tor")
        assert valid.default_team_abbrev == "TOR"

        with pytest.raises(ValidationError):
            Settings(default_team_abbrev="CAPS")
        with pytest.raises(ValidationError):
            Settings(unknown_field="nope")  # type: ignore[call-arg]


class TestSecretManagerAccessor:
    """Verify env-mount precedence, Secret Manager mocking/caching, fallback, and zero secret leaks."""

    def test_env_mount_precedence_skips_secret_manager_api(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        synthetic_payload = json.dumps(
            {
                "default_team_abbrev": "EDM",
                "nhl_api_user_agent": "custom-nhl-ua/2.0",
                "blurb_contact_tag": "demo-tag-99",
            }
        )
        monkeypatch.setenv("NHL_AGENT_RUNTIME_CONFIG", synthetic_payload)
        mock_client = MagicMock()
        accessor = SecretManagerAccessor(
            project_id="demo-project",
            local_test_mode=False,
            client=mock_client,
        )

        with caplog.at_level(logging.DEBUG, logger="app.config.secrets"):
            raw = accessor.get_secret(
                "nhl-pregame-blurb-config",
                env_var="NHL_AGENT_RUNTIME_CONFIG",
            )
            cfg = accessor.get_runtime_config()

        assert raw == synthetic_payload
        assert cfg == RuntimeSecretConfig(
            default_team_abbrev="EDM",
            nhl_api_user_agent="custom-nhl-ua/2.0",
            blurb_contact_tag="demo-tag-99",
        )
        mock_client.access_secret_version.assert_not_called()
        for record in caplog.records:
            assert "demo-tag-99" not in record.getMessage()
            assert "custom-nhl-ua/2.0" not in record.getMessage()

    def test_secret_manager_api_fetch_caching_and_reset(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        secret_token = "synthetic-runtime-secret-" + "x" * 16
        mock_client = MagicMock()
        mock_client.access_secret_version.return_value = SimpleNamespace(
            payload=SimpleNamespace(data=secret_token.encode("utf-8"))
        )
        accessor = SecretManagerAccessor(
            project_id="demo-project",
            local_test_mode=False,
            client=mock_client,
        )

        with caplog.at_level(logging.DEBUG, logger="app.config.secrets"):
            first = accessor.get_secret("nhl-pregame-blurb-config")
            second = accessor.get_secret("nhl-pregame-blurb-config")

        assert first == secret_token
        assert second == secret_token
        mock_client.access_secret_version.assert_called_once_with(
            request={
                "name": "projects/demo-project/secrets/nhl-pregame-blurb-config/versions/latest"
            }
        )

        accessor.clear_cache()
        third = accessor.get_secret("nhl-pregame-blurb-config")
        assert third == secret_token
        assert mock_client.access_secret_version.call_count == 2

        for record in caplog.records:
            assert secret_token not in record.getMessage()
            assert secret_token not in str(record.__dict__)

    def test_graceful_fallback_on_api_failure_and_local_mode(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        mock_client = MagicMock()
        mock_client.access_secret_version.side_effect = RuntimeError(
            "permission denied"
        )
        accessor = SecretManagerAccessor(
            project_id="demo-project",
            local_test_mode=False,
            client=mock_client,
        )

        with caplog.at_level(logging.WARNING, logger="app.config.secrets"):
            assert accessor.get_secret("nhl-pregame-blurb-config") is None
            cfg = accessor.get_runtime_config()

        assert cfg.default_team_abbrev == "WSH"
        assert any("lookup failed" in rec.getMessage() for rec in caplog.records)

        local_accessor = SecretManagerAccessor(
            project_id="demo-project",
            local_test_mode=True,
            client=mock_client,
        )
        mock_client.reset_mock()
        assert local_accessor.get_secret("nhl-pregame-blurb-config") is None
        mock_client.access_secret_version.assert_not_called()

    @pytest.mark.parametrize("bad_json", ["not-valid-json", '["a", "list"]'])
    def test_runtime_config_handles_invalid_json(
        self, monkeypatch: pytest.MonkeyPatch, bad_json: str
    ) -> None:
        monkeypatch.setenv("NHL_AGENT_RUNTIME_CONFIG", bad_json)
        reset_secrets_cache()
        cfg = get_runtime_config()
        assert cfg.default_team_abbrev == "WSH"
        assert cfg.nhl_api_user_agent is None

    def test_module_level_helpers_and_cache_reset(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reset_secrets_cache()
        assert get_secret("nhl-pregame-blurb-config") is None

        monkeypatch.setenv(
            "NHL_AGENT_RUNTIME_CONFIG",
            json.dumps({"default_team_abbrev": "TOR"}),
        )
        assert (
            get_secret(
                "nhl-pregame-blurb-config",
                env_var="NHL_AGENT_RUNTIME_CONFIG",
            )
            == '{"default_team_abbrev": "TOR"}'
        )
        assert get_runtime_config().default_team_abbrev == "TOR"
        reset_secrets_cache()
