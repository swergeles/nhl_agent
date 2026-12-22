"""Async HTTP client for public NHL REST APIs with bounded timeouts and retries.

Wraps ``httpx.AsyncClient`` with event-loop-safe lifecycle management, a polite
``User-Agent`` header, bounded connect/read/write/pool timeouts, and bounded
exponential-backoff retries on HTTP 429, 5xx, and transient transport/timeout
errors.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app.config.secrets import get_runtime_config
from app.config.settings import get_settings
from app.observability.logging import get_logger

_LOGGER = get_logger(__name__)

NHL_WEB_BASE_URL = "https://api-web.nhle.com/v1"
NHL_SEARCH_BASE_URL = "https://search.d3.nhle.com/api/v1"

DEFAULT_TIMEOUT = httpx.Timeout(connect=3.05, read=10.0, write=5.0, pool=5.0)
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_RETRY_BASE_DELAY = 0.25
DEFAULT_RETRY_MAX_DELAY = 2.0


class NhlApiError(Exception):
    """Base exception for NHL REST API client failures."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        url: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.url = url


class NhlNotFoundError(NhlApiError):
    """Raised when an NHL API resource returns HTTP 404."""


class NhlRateLimitError(NhlApiError):
    """Raised when NHL API requests remain rate-limited (HTTP 429) after retries."""


class NhlTimeoutError(NhlApiError):
    """Raised when an NHL API request times out after all retry attempts."""


class NhlUpstreamError(NhlApiError):
    """Raised on non-404/429 HTTP errors, transport errors, or invalid JSON."""


# Alias for callers referencing SPEC naming.
NhlUpstreamHttpError = NhlUpstreamError


def _resolve_user_agent(explicit_user_agent: str | None = None) -> str:
    if explicit_user_agent and explicit_user_agent.strip():
        return explicit_user_agent.strip()
    try:
        runtime_cfg = get_runtime_config()
        if runtime_cfg.nhl_api_user_agent:
            return runtime_cfg.nhl_api_user_agent.strip()
    except Exception:
        pass
    return get_settings().nhl_api_user_agent


class NhlApiClient:
    """Async client for the 9 public NHL web and player-search REST endpoints."""

    def __init__(
        self,
        *,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        retry_base_delay: float = DEFAULT_RETRY_BASE_DELAY,
        retry_max_delay: float = DEFAULT_RETRY_MAX_DELAY,
        user_agent: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1.")
        self._timeout = timeout
        self._max_attempts = max_attempts
        self._retry_base_delay = max(0.0, retry_base_delay)
        self._retry_max_delay = max(0.0, retry_max_delay)
        self._user_agent = _resolve_user_agent(user_agent)
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None

    def _get_async_client(self) -> httpx.AsyncClient:
        """Return an open ``httpx.AsyncClient`` bound to the current event loop."""
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        needs_new = (
            self._client is None
            or self._client.is_closed
            or (
                running_loop is not None
                and self._client_loop is not None
                and self._client_loop is not running_loop
            )
            or (self._client_loop is not None and self._client_loop.is_closed())
        )
        if needs_new:
            headers = {
                "User-Agent": self._user_agent,
                "Accept": "application/json",
            }
            self._client = httpx.AsyncClient(
                timeout=self._timeout,
                headers=headers,
                follow_redirects=True,
                transport=self._transport,
            )
            self._client_loop = running_loop
        assert self._client is not None
        return self._client

    async def aclose(self) -> None:
        """Close the underlying ``httpx.AsyncClient`` cleanly across event loops."""
        client = self._client
        loop = self._client_loop
        self._client = None
        self._client_loop = None
        if client is None or client.is_closed:
            return
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if loop is not None and (
            loop.is_closed() or (running_loop is not None and loop is not running_loop)
        ):
            return
        try:
            await client.aclose()
        except RuntimeError:
            # Guard against teardown when pytest closes a previous event loop first.
            return

    def _compute_backoff(
        self, attempt: int, retry_after_header: str | None = None
    ) -> float:
        if retry_after_header:
            try:
                parsed = float(retry_after_header.strip())
                if parsed >= 0:
                    return min(parsed, self._retry_max_delay)
            except ValueError:
                pass
        delay = self._retry_base_delay * (2 ** max(0, attempt - 1))
        return min(delay, self._retry_max_delay)

    async def _get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> Any:
        """Execute a GET request with bounded retries and typed error mapping."""
        last_error: NhlApiError | None = None

        for attempt in range(1, self._max_attempts + 1):
            client = self._get_async_client()
            try:
                response = await client.get(url, params=params)
            except httpx.TimeoutException as exc:
                last_error = NhlTimeoutError(
                    f"NHL API request timed out for {url}: {exc}",
                    url=url,
                )
                if attempt < self._max_attempts:
                    delay = self._compute_backoff(attempt)
                    _LOGGER.warning(
                        "nhl_api_retry",
                        url=url,
                        attempt=attempt,
                        reason="timeout",
                        backoff_seconds=delay,
                    )
                    if delay > 0:
                        await asyncio.sleep(delay)
                    continue
                raise last_error from exc
            except httpx.TransportError as exc:
                last_error = NhlUpstreamError(
                    f"NHL API transport error for {url}: {exc}",
                    url=url,
                )
                if attempt < self._max_attempts:
                    delay = self._compute_backoff(attempt)
                    _LOGGER.warning(
                        "nhl_api_retry",
                        url=url,
                        attempt=attempt,
                        reason="transport_error",
                        backoff_seconds=delay,
                    )
                    if delay > 0:
                        await asyncio.sleep(delay)
                    continue
                raise last_error from exc

            status = response.status_code
            if status == 404:
                raise NhlNotFoundError(
                    f"NHL API resource not found (HTTP 404) for {url}.",
                    status_code=status,
                    url=url,
                )

            if status == 429:
                last_error = NhlRateLimitError(
                    f"NHL API rate limit exceeded (HTTP 429) for {url}.",
                    status_code=status,
                    url=url,
                )
                if attempt < self._max_attempts:
                    delay = self._compute_backoff(
                        attempt, response.headers.get("Retry-After")
                    )
                    _LOGGER.warning(
                        "nhl_api_retry",
                        url=url,
                        attempt=attempt,
                        status_code=status,
                        reason="rate_limited",
                        backoff_seconds=delay,
                    )
                    if delay > 0:
                        await asyncio.sleep(delay)
                    continue
                raise last_error

            if status >= 500:
                last_error = NhlUpstreamError(
                    f"NHL API upstream server error (HTTP {status}) for {url}.",
                    status_code=status,
                    url=url,
                )
                if attempt < self._max_attempts:
                    delay = self._compute_backoff(attempt)
                    _LOGGER.warning(
                        "nhl_api_retry",
                        url=url,
                        attempt=attempt,
                        status_code=status,
                        reason="server_error",
                        backoff_seconds=delay,
                    )
                    if delay > 0:
                        await asyncio.sleep(delay)
                    continue
                raise last_error

            if status >= 400:
                raise NhlUpstreamError(
                    f"NHL API returned unexpected HTTP {status} for {url}.",
                    status_code=status,
                    url=url,
                )

            try:
                return response.json()
            except ValueError as exc:
                raise NhlUpstreamError(
                    f"NHL API returned non-JSON payload for {url}.",
                    status_code=status,
                    url=url,
                ) from exc

        assert last_error is not None
        raise last_error

    async def get_club_schedule_week(
        self, team_abbrev: str, date_str: str
    ) -> dict[str, Any]:
        """Fetch the weekly schedule around ``date_str`` for ``team_abbrev``."""
        url = f"{NHL_WEB_BASE_URL}/club-schedule/{team_abbrev.upper()}/week/{date_str}"
        data = await self._get_json(url)
        if not isinstance(data, dict):
            raise NhlUpstreamError(
                "Unexpected weekly schedule payload format.", url=url
            )
        return data

    async def get_club_schedule_season(self, team_abbrev: str) -> dict[str, Any]:
        """Fetch the full current-season schedule for ``team_abbrev``."""
        url = f"{NHL_WEB_BASE_URL}/club-schedule-season/{team_abbrev.upper()}/now"
        data = await self._get_json(url)
        if not isinstance(data, dict):
            raise NhlUpstreamError(
                "Unexpected season schedule payload format.", url=url
            )
        return data

    async def get_gamecenter_landing(self, game_id: int) -> dict[str, Any]:
        """Fetch gamecenter landing metadata for ``game_id``."""
        url = f"{NHL_WEB_BASE_URL}/gamecenter/{game_id}/landing"
        data = await self._get_json(url)
        if not isinstance(data, dict):
            raise NhlUpstreamError("Unexpected gamecenter landing format.", url=url)
        return data

    async def get_gamecenter_right_rail(self, game_id: int) -> dict[str, Any]:
        """Fetch gamecenter right-rail season series and team form for ``game_id``."""
        url = f"{NHL_WEB_BASE_URL}/gamecenter/{game_id}/right-rail"
        data = await self._get_json(url)
        if not isinstance(data, dict):
            raise NhlUpstreamError("Unexpected gamecenter right-rail format.", url=url)
        return data

    async def get_standings_now(self) -> dict[str, Any]:
        """Fetch current NHL league standings."""
        url = f"{NHL_WEB_BASE_URL}/standings/now"
        data = await self._get_json(url)
        if not isinstance(data, dict):
            raise NhlUpstreamError("Unexpected standings payload format.", url=url)
        return data

    async def get_club_stats_now(self, team_abbrev: str) -> dict[str, Any]:
        """Fetch current-season skater and goalie stats for ``team_abbrev``."""
        url = f"{NHL_WEB_BASE_URL}/club-stats/{team_abbrev.upper()}/now"
        data = await self._get_json(url)
        if not isinstance(data, dict):
            raise NhlUpstreamError("Unexpected club-stats payload format.", url=url)
        return data

    async def search_players(
        self, query: str, *, limit: int = 20
    ) -> list[dict[str, Any]]:
        """Search active NHL players matching ``query``."""
        url = f"{NHL_SEARCH_BASE_URL}/search/player"
        bounded_limit = max(1, min(limit, 50))
        params = {
            "culture": "en-us",
            "limit": bounded_limit,
            "q": query,
            "active": "true",
        }
        data = await self._get_json(url, params=params)
        if not isinstance(data, list):
            raise NhlUpstreamError("Unexpected player search payload format.", url=url)
        return [item for item in data if isinstance(item, dict)]

    async def get_player_landing(self, player_id: int) -> dict[str, Any]:
        """Fetch player profile and current-season stats for ``player_id``."""
        url = f"{NHL_WEB_BASE_URL}/player/{player_id}/landing"
        data = await self._get_json(url)
        if not isinstance(data, dict):
            raise NhlUpstreamError("Unexpected player landing payload format.", url=url)
        return data

    async def get_player_game_log_now(self, player_id: int) -> dict[str, Any]:
        """Fetch current-season game log entries for ``player_id``."""
        url = f"{NHL_WEB_BASE_URL}/player/{player_id}/game-log/now"
        data = await self._get_json(url)
        if not isinstance(data, dict):
            raise NhlUpstreamError(
                "Unexpected player game-log payload format.", url=url
            )
        return data


_DEFAULT_CLIENT: NhlApiClient | None = None


def get_nhl_client() -> NhlApiClient:
    """Return the managed process-wide ``NhlApiClient`` instance."""
    global _DEFAULT_CLIENT
    if _DEFAULT_CLIENT is None:
        _DEFAULT_CLIENT = NhlApiClient()
    return _DEFAULT_CLIENT


def set_nhl_client(client: NhlApiClient | None) -> None:
    """Override or clear the process-wide ``NhlApiClient`` (used by tests)."""
    global _DEFAULT_CLIENT
    _DEFAULT_CLIENT = client


async def close_nhl_client() -> None:
    """Close and clear the managed process-wide ``NhlApiClient``."""
    global _DEFAULT_CLIENT
    client = _DEFAULT_CLIENT
    _DEFAULT_CLIENT = None
    if client is not None:
        await client.aclose()
