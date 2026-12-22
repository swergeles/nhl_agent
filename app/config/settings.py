"""Typed runtime settings loader honoring regional GCP splits and test flags."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.config.models import DEFAULT_FAST_MODEL, DEFAULT_REASONING_MODEL

_TRUTHY_VALUES: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_FALSY_VALUES: frozenset[str] = frozenset({"0", "false", "no", "off"})


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    normalized = raw.strip().lower()
    if normalized in _TRUTHY_VALUES:
        return True
    if normalized in _FALSY_VALUES:
        return False
    return default


class Settings(BaseModel):
    """Typed application settings loaded from environment variables."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    google_cloud_project: str | None = Field(default=None)
    google_cloud_location: str = Field(default="global")
    agent_engine_location: str = Field(default="us-central1")
    cloud_run_region: str = Field(default="us-central1")
    agent_engine_session_name: str = Field(default="nhl-pregame-blurb-agent")

    fast_model: str = Field(default=DEFAULT_FAST_MODEL)
    reasoning_model: str = Field(default=DEFAULT_REASONING_MODEL)

    local_test_mode: bool = Field(default=False)
    use_in_memory_session: bool = Field(default=False)

    enable_cloud_dlp: bool = Field(default=False)
    enable_model_armor: bool = Field(default=False)
    model_armor_location: str = Field(default="us-central1")
    model_armor_template_id: str = Field(default="")
    enable_agent_judge_plugin: bool = Field(default=True)
    enable_gcp_trace: bool = Field(default=False)

    runtime_config_secret_name: str = Field(default="nhl-pregame-blurb-config")
    runtime_config_env_var: str = Field(default="NHL_AGENT_RUNTIME_CONFIG")

    default_team_abbrev: str = Field(default="WSH")
    nhl_api_user_agent: str = Field(
        default="nhl-pregame-blurb-agent/1.0 (https://github.com/swergeles/nhl_agent)"
    )
    games_texts_dir: Path = Field(default=Path("games_texts"))
    otel_service_name: str = Field(default="nhl-pregame-blurb-agent")
    log_level: str = Field(default="INFO")

    @field_validator("default_team_abbrev")
    @classmethod
    def _normalize_team_abbrev(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if len(cleaned) != 3 or not cleaned.isalpha():
            raise ValueError("default_team_abbrev must be a 3-letter NHL abbreviation.")
        return cleaned

    @field_validator(
        "agent_engine_location", "model_armor_location", "cloud_run_region"
    )
    @classmethod
    def _reject_global_regional_service(cls, value: str) -> str:
        cleaned = value.strip() or "us-central1"
        if cleaned.lower() == "global":
            return "us-central1"
        return cleaned


AppSettings = Settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load and cache runtime settings from environment variables."""
    project = os.getenv("GOOGLE_CLOUD_PROJECT") or None
    local_test_mode = _parse_bool_env("LOCAL_TEST_MODE", False)
    use_in_memory_session = _parse_bool_env("USE_IN_MEMORY_SESSION", local_test_mode)

    default_cloud_dlp = False if local_test_mode else bool(project)
    enable_cloud_dlp = _parse_bool_env("ENABLE_CLOUD_DLP", default_cloud_dlp)

    model_armor_template_id = os.getenv("MODEL_ARMOR_TEMPLATE_ID", "").strip()
    default_model_armor = bool(model_armor_template_id) and not local_test_mode
    enable_model_armor = _parse_bool_env("ENABLE_MODEL_ARMOR", default_model_armor)

    default_gcp_trace = False if local_test_mode else bool(project)
    enable_gcp_trace = _parse_bool_env("ENABLE_GCP_TRACE", default_gcp_trace)

    return Settings(
        google_cloud_project=project,
        google_cloud_location=os.getenv("GOOGLE_CLOUD_LOCATION", "global").strip()
        or "global",
        agent_engine_location=os.getenv(
            "GOOGLE_CLOUD_AGENT_ENGINE_LOCATION", "us-central1"
        ).strip()
        or "us-central1",
        cloud_run_region=os.getenv("CLOUD_RUN_REGION", "us-central1").strip()
        or "us-central1",
        agent_engine_session_name=os.getenv(
            "AGENT_ENGINE_SESSION_NAME", "nhl-pregame-blurb-agent"
        ).strip()
        or "nhl-pregame-blurb-agent",
        fast_model=os.getenv("FAST_MODEL", DEFAULT_FAST_MODEL).strip()
        or DEFAULT_FAST_MODEL,
        reasoning_model=os.getenv("REASONING_MODEL", DEFAULT_REASONING_MODEL).strip()
        or DEFAULT_REASONING_MODEL,
        local_test_mode=local_test_mode,
        use_in_memory_session=use_in_memory_session,
        enable_cloud_dlp=enable_cloud_dlp,
        enable_model_armor=enable_model_armor,
        model_armor_location=os.getenv("MODEL_ARMOR_LOCATION", "us-central1").strip()
        or "us-central1",
        model_armor_template_id=model_armor_template_id,
        enable_agent_judge_plugin=_parse_bool_env("ENABLE_AGENT_JUDGE_PLUGIN", True),
        enable_gcp_trace=enable_gcp_trace,
        runtime_config_secret_name=os.getenv(
            "RUNTIME_CONFIG_SECRET_NAME", "nhl-pregame-blurb-config"
        ).strip()
        or "nhl-pregame-blurb-config",
        runtime_config_env_var=os.getenv(
            "RUNTIME_CONFIG_ENV_VAR", "NHL_AGENT_RUNTIME_CONFIG"
        ).strip()
        or "NHL_AGENT_RUNTIME_CONFIG",
        default_team_abbrev=os.getenv("DEFAULT_TEAM_ABBREV", "WSH").strip() or "WSH",
        nhl_api_user_agent=os.getenv(
            "NHL_API_USER_AGENT",
            "nhl-pregame-blurb-agent/1.0 (https://github.com/swergeles/nhl_agent)",
        ).strip(),
        games_texts_dir=Path(os.getenv("GAMES_TEXTS_DIR", "games_texts")),
        otel_service_name=os.getenv(
            "OTEL_SERVICE_NAME", "nhl-pregame-blurb-agent"
        ).strip()
        or "nhl-pregame-blurb-agent",
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
    )


def clear_settings_cache() -> None:
    """Clear the cached ``Settings`` instance (used by tests)."""
    get_settings.cache_clear()


reset_settings_cache = clear_settings_cache
