"""Strict Pydantic v2 schemas for blurb writing, critique, formatting, and HITL actions."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.nhl import (
    ISO_DATE_PATTERN,
    TEAM_ABBREV_PATTERN,
    validate_iso_date,
    validate_team_abbrev,
)

BlurbTone = Literal["concise", "analytical", "energetic"]


class GameBlurbOutput(BaseModel):
    """Structured output schema attached to ``blurb_writer_agent``."""

    model_config = ConfigDict(extra="forbid")

    blurb: str = Field(
        ...,
        min_length=40,
        max_length=1500,
        description="Exactly 3 to 5 sentences of grounded NHL pre-game analysis.",
    )
    key_facts_cited: list[str] = Field(
        ...,
        min_length=1,
        max_length=10,
        description="Specific tool-backed stats or storylines cited in the blurb.",
    )
    angles_used: list[str] = Field(
        default_factory=list,
        max_length=10,
        description="Short tags of storyline angles used so future turns avoid repetition.",
    )


class SelfEvalVerdict(BaseModel):
    """Structured output schema attached to ``blurb_critic_agent``."""

    model_config = ConfigDict(extra="forbid")

    approved: bool = Field(
        ...,
        description="True only when blurb is grounded, 3-5 sentences, and policy-compliant.",
    )
    sentence_count_reported: int = Field(
        ...,
        ge=0,
        le=20,
        description="Number of sentences identified by the critic in the draft blurb.",
    )
    grounded_in_tool_data: bool = Field(
        ...,
        description="True only when every stat and claim appears in verified tool output.",
    )
    contains_forbidden_content: bool = Field(
        default=False,
        description="True if draft invents injuries/starters/rumors or includes betting/odds.",
    )
    recycles_prior_angles: bool = Field(
        default=False,
        description="True if draft repeats identical talking points from recalled prior blurbs.",
    )
    issues: list[str] = Field(
        default_factory=list,
        description="Concrete factual, length, or policy issues found in the draft.",
    )
    revision_instructions: str = Field(
        default="",
        description="Actionable rewrite instructions when approved is False.",
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        if "grounded" in normalized and "grounded_in_tool_data" not in normalized:
            normalized["grounded_in_tool_data"] = normalized.pop("grounded")
        if (
            "sentence_count" in normalized
            and "sentence_count_reported" not in normalized
        ):
            normalized["sentence_count_reported"] = normalized.pop("sentence_count")
        return normalized

    @property
    def grounded(self) -> bool:
        """Alias for ``grounded_in_tool_data``."""
        return self.grounded_in_tool_data

    @property
    def sentence_count(self) -> int:
        """Alias for ``sentence_count_reported``."""
        return self.sentence_count_reported


class FormattedHeaderResult(BaseModel):
    """Deterministic formatted game-day header or off-day notice."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    team_abbrev: str = Field(..., pattern=TEAM_ABBREV_PATTERN)
    team_common_name: str = Field(..., min_length=1)
    team_full_name: str = Field(..., min_length=1)
    game_date: str = Field(..., pattern=ISO_DATE_PATTERN)
    has_game: bool
    formatted_date: str | None = None
    formatted_time: str | None = None
    tv_line: str | None = None
    location_str: str | None = None
    header_text: str = Field(..., min_length=1)
    primary_filename: str = Field(..., min_length=1)
    archive_filename: str | None = None

    @field_validator("team_abbrev", mode="before")
    @classmethod
    def _validate_team(cls, value: str) -> str:
        return validate_team_abbrev(value)

    @field_validator("game_date")
    @classmethod
    def _validate_date(cls, value: str) -> str:
        return validate_iso_date(value)


class UserPreferences(BaseModel):
    """Persisted user preferences stored in session/memory state."""

    model_config = ConfigDict(extra="forbid")

    preferred_team: str = Field(default="WSH", pattern=TEAM_ABBREV_PATTERN)
    blurb_tone: BlurbTone = "concise"

    @field_validator("preferred_team", mode="before")
    @classmethod
    def _validate_team(cls, value: str) -> str:
        return validate_team_abbrev(value)


class PublishBlurbResult(BaseModel):
    """Outcome payload returned by confirmation-gated ``publish_game_blurb_draft``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["published", "pending_confirmation", "cancelled", "error"]
    primary_path: str | None = None
    archive_path: str | None = None
    message: str = Field(..., min_length=1)


class ClearMemoryResult(BaseModel):
    """Outcome payload returned by confirmation-gated ``clear_user_memory_and_preferences``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["cleared", "pending_confirmation", "cancelled", "error"]
    cleared_keys: list[str] = Field(default_factory=list)
    message: str = Field(..., min_length=1)
