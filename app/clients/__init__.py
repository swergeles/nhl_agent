"""Public NHL REST API client package."""

from app.clients.nhl_api import (
    DEFAULT_MAX_ATTEMPTS,
    DEFAULT_TIMEOUT,
    NHL_SEARCH_BASE_URL,
    NHL_WEB_BASE_URL,
    NhlApiClient,
    NhlApiError,
    NhlNotFoundError,
    NhlRateLimitError,
    NhlTimeoutError,
    NhlUpstreamError,
    NhlUpstreamHttpError,
    close_nhl_client,
    get_nhl_client,
    set_nhl_client,
)

__all__ = [
    "DEFAULT_MAX_ATTEMPTS",
    "DEFAULT_TIMEOUT",
    "NHL_SEARCH_BASE_URL",
    "NHL_WEB_BASE_URL",
    "NhlApiClient",
    "NhlApiError",
    "NhlNotFoundError",
    "NhlRateLimitError",
    "NhlTimeoutError",
    "NhlUpstreamError",
    "NhlUpstreamHttpError",
    "close_nhl_client",
    "get_nhl_client",
    "set_nhl_client",
]
