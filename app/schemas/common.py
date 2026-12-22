"""Shared structured tool error schemas for guided agent recovery."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ToolErrorType = Literal[
    "PlayerNotFound",
    "AmbiguousPlayerMatch",
    "NoGameScheduled",
    "NoActiveSeasonStats",
    "DataNotFound",
    "InvalidInput",
    "RateLimited",
    "NetworkTimeout",
    "UpstreamHttpError",
]

ALL_TOOL_ERROR_TYPES: tuple[str, ...] = (
    "PlayerNotFound",
    "AmbiguousPlayerMatch",
    "NoGameScheduled",
    "NoActiveSeasonStats",
    "DataNotFound",
    "InvalidInput",
    "RateLimited",
    "NetworkTimeout",
    "UpstreamHttpError",
)


class ToolErrorResult(BaseModel):
    """Structured non-raising tool error payload guiding LLM recovery."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["error"] = "error"
    ok: Literal[False] = False
    error_type: ToolErrorType
    message: str = Field(..., min_length=1)
    recovery_guidance: str = Field(..., min_length=1)
    retryable: bool = False
    candidates: list[dict[str, Any]] | None = None
    details: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        if "guidance" in normalized and "recovery_guidance" not in normalized:
            normalized["recovery_guidance"] = normalized.pop("guidance")
        if (
            normalized.get("candidates") is None
            and isinstance(normalized.get("details"), dict)
            and isinstance(normalized["details"].get("candidates"), list)
        ):
            normalized["candidates"] = normalized["details"]["candidates"]
        return normalized

    @property
    def guidance(self) -> str:
        """Alias for ``recovery_guidance``."""
        return self.recovery_guidance
