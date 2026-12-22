"""Global pytest bootstrap ensuring offline, GCP-free test isolation.

Repo-root `.env` remains strictly production-safe for `agents-cli deploy`.
This module injects local-test environment flags before any `app.*` module
imports so `load_dotenv()` never leaks live GCP configuration into `pytest`.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator

import pytest

_TEST_ENV_DEFAULTS: dict[str, str] = {
    "LOCAL_TEST_MODE": "true",
    "USE_IN_MEMORY_SESSION": "true",
    "ENABLE_CLOUD_DLP": "false",
    "ENABLE_MODEL_ARMOR": "false",
    "ENABLE_GCP_TRACE": "false",
    "GOOGLE_CLOUD_PROJECT": "test-project",
    "GOOGLE_CLOUD_LOCATION": "global",
    "GOOGLE_CLOUD_AGENT_ENGINE_LOCATION": "us-central1",
    "FAST_MODEL": "gemini-4-hydrogen",
    "REASONING_MODEL": "gemini-4-neon",
}

for _key, _val in _TEST_ENV_DEFAULTS.items():
    os.environ[_key] = _val


_CLEANUP_TASKS: set[asyncio.Task[object]] = set()


def _reset_app_caches() -> None:
    """Clear optional module-level caches and clients between tests."""
    try:
        from app.config.settings import clear_settings_cache

        clear_settings_cache()
    except ImportError:
        pass

    try:
        from app.app_utils import services

        if hasattr(services, "get_session_service") and hasattr(
            services.get_session_service, "cache_clear"
        ):
            services.get_session_service.cache_clear()
        if hasattr(services, "get_artifact_service") and hasattr(
            services.get_artifact_service, "cache_clear"
        ):
            services.get_artifact_service.cache_clear()
        if hasattr(services, "get_memory_service") and hasattr(
            services.get_memory_service, "cache_clear"
        ):
            services.get_memory_service.cache_clear()
    except ImportError:
        pass

    try:
        from app.clients import nhl_api

        if hasattr(nhl_api, "close_nhl_client"):
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                asyncio.run(nhl_api.close_nhl_client())
            else:
                task = loop.create_task(nhl_api.close_nhl_client())
                _CLEANUP_TASKS.add(task)
                task.add_done_callback(_CLEANUP_TASKS.discard)
        if hasattr(nhl_api, "set_nhl_client"):
            nhl_api.set_nhl_client(None)
    except ImportError:
        pass


@pytest.fixture(autouse=True)
def isolate_test_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Enforce deterministic offline test environment for every test case."""
    for key, val in _TEST_ENV_DEFAULTS.items():
        monkeypatch.setenv(key, val)
    monkeypatch.delenv("NHL_AGENT_RUNTIME_CONFIG", raising=False)
    monkeypatch.delenv("LOGS_BUCKET_NAME", raising=False)
    _reset_app_caches()
    yield
    _reset_app_caches()
