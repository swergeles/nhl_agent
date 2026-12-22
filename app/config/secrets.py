"""Runtime Secret Manager accessor with env-mount precedence and safe fallback.

Never logs raw secret payloads; emits only secret identifiers and resolution
source metadata (``env``, ``secret_manager``, ``cache``, or ``missing``).
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config.settings import get_settings

_LOGGER = logging.getLogger(__name__)


class RuntimeSecretConfig(BaseModel):
    """Non-sensitive runtime overrides optionally stored as JSON in Secret Manager."""

    model_config = ConfigDict(extra="ignore")

    nhl_api_user_agent: str | None = Field(default=None)
    default_team_abbrev: str = Field(default="WSH")
    blurb_contact_tag: str | None = Field(default=None)


class SecretManagerAccessor:
    """Fetches runtime secrets from mounted env vars or Google Cloud Secret Manager."""

    def __init__(
        self,
        *,
        project_id: str | None = None,
        local_test_mode: bool | None = None,
        client: Any | None = None,
    ) -> None:
        self._project_id = project_id
        self._local_test_mode = local_test_mode
        self._client = client
        self._cache: dict[tuple[str, str], str] = {}

    def _effective_project_id(self) -> str | None:
        if self._project_id is not None:
            return self._project_id or None
        return get_settings().google_cloud_project

    def _effective_local_test_mode(self) -> bool:
        if self._local_test_mode is not None:
            return self._local_test_mode
        return get_settings().local_test_mode

    def _get_client(self) -> Any:
        if self._client is None:
            from google.cloud import secretmanager

            self._client = secretmanager.SecretManagerServiceClient()
        return self._client

    def clear_cache(self) -> None:
        """Clear all in-memory cached secret payloads."""
        self._cache.clear()

    def get_secret(
        self,
        secret_id: str,
        *,
        env_var: str | None = None,
        version: str = "latest",
    ) -> str | None:
        """Resolve a secret by mounted env var first, then Secret Manager API.

        Args:
            secret_id: Secret Manager secret identifier (e.g. ``nhl-pregame-blurb-config``).
            env_var: Optional Cloud Run mounted environment variable name.
            version: Secret version to access when querying the API.

        Returns:
            Decoded secret string if available, or ``None`` when unavailable.
        """
        if env_var:
            env_value = os.environ.get(env_var)
            if env_value is not None and env_value != "":
                _LOGGER.debug(
                    "Resolved runtime secret from environment mount",
                    extra={"secret_id": secret_id, "source": "env"},
                )
                return env_value

        cache_key = (secret_id, version)
        if cache_key in self._cache:
            _LOGGER.debug(
                "Resolved runtime secret from in-memory cache",
                extra={"secret_id": secret_id, "source": "cache"},
            )
            return self._cache[cache_key]

        project_id = self._effective_project_id()
        if self._effective_local_test_mode() or not project_id:
            _LOGGER.debug(
                "Skipping Secret Manager lookup in local/unconfigured mode",
                extra={"secret_id": secret_id, "source": "missing"},
            )
            return None

        resource_name = f"projects/{project_id}/secrets/{secret_id}/versions/{version}"
        try:
            client = self._get_client()
            response = client.access_secret_version(request={"name": resource_name})
            payload_bytes: bytes = response.payload.data
            secret_value = payload_bytes.decode("utf-8")
        except Exception as exc:
            _LOGGER.warning(
                "Secret Manager lookup failed; continuing with fallback",
                extra={
                    "secret_id": secret_id,
                    "source": "missing",
                    "error_class": type(exc).__name__,
                },
            )
            return None

        self._cache[cache_key] = secret_value
        _LOGGER.info(
            "Resolved runtime secret from Secret Manager",
            extra={"secret_id": secret_id, "source": "secret_manager"},
        )
        return secret_value

    def get_runtime_config(self) -> RuntimeSecretConfig:
        """Parse ``RuntimeSecretConfig`` JSON from the configured secret/env var."""
        settings = get_settings()
        raw = self.get_secret(
            settings.runtime_config_secret_name,
            env_var=settings.runtime_config_env_var,
        )
        if not raw or not raw.strip():
            return RuntimeSecretConfig(default_team_abbrev=settings.default_team_abbrev)
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("Runtime config secret must be a JSON object.")
            return RuntimeSecretConfig.model_validate(parsed)
        except (json.JSONDecodeError, ValidationError, ValueError) as exc:
            _LOGGER.warning(
                "Runtime config secret could not be parsed; using defaults",
                extra={
                    "secret_id": settings.runtime_config_secret_name,
                    "error_class": type(exc).__name__,
                },
            )
            return RuntimeSecretConfig(default_team_abbrev=settings.default_team_abbrev)


_DEFAULT_ACCESSOR: SecretManagerAccessor | None = None


def get_secret_accessor() -> SecretManagerAccessor:
    """Return the module-level ``SecretManagerAccessor`` singleton."""
    global _DEFAULT_ACCESSOR
    if _DEFAULT_ACCESSOR is None:
        _DEFAULT_ACCESSOR = SecretManagerAccessor()
    return _DEFAULT_ACCESSOR


def get_secret(
    secret_id: str,
    *,
    env_var: str | None = None,
    version: str = "latest",
) -> str | None:
    """Convenience wrapper calling ``get_secret_accessor().get_secret(...)``."""
    return get_secret_accessor().get_secret(secret_id, env_var=env_var, version=version)


def get_runtime_config() -> RuntimeSecretConfig:
    """Convenience wrapper returning the parsed ``RuntimeSecretConfig``."""
    return get_secret_accessor().get_runtime_config()


def reset_secrets_cache() -> None:
    """Reset the module-level secret accessor and clear cached secrets."""
    global _DEFAULT_ACCESSOR
    if _DEFAULT_ACCESSOR is not None:
        _DEFAULT_ACCESSOR.clear_cache()
    _DEFAULT_ACCESSOR = None


clear_secrets_cache = reset_secrets_cache
