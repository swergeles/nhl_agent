"""Strict FastAPI request and response schemas for ``POST /api/v1/pregame-blurb``."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.blurb import BlurbTone
from app.schemas.nhl import (
    ISO_DATE_PATTERN,
    TEAM_ABBREV_PATTERN,
    validate_iso_date,
    validate_team_abbrev,
)


class PregameBlurbRequest(BaseModel):
    """Request payload for the read-only pre-game blurb dispatch endpoint."""

    model_config = ConfigDict(extra="forbid")

    team_abbrev: str = Field(
        default="WSH",
        min_length=3,
        max_length=3,
        description="3-letter NHL team abbreviation (default 'WSH').",
    )
    target_date: str | None = Field(
        default=None,
        description="Optional target date in YYYY-MM-DD (America/New_York); defaults to today.",
    )
    blurb_tone: BlurbTone = Field(
        default="concise",
        description="Preferred editorial tone ('concise', 'analytical', or 'energetic').",
    )

    @field_validator("team_abbrev", mode="before")
    @classmethod
    def _validate_team(cls, value: str) -> str:
        return validate_team_abbrev(value)

    @field_validator("target_date", mode="before")
    @classmethod
    def _validate_optional_date(cls, value: str | None) -> str | None:
        if value is None or (isinstance(value, str) and value.strip() == ""):
            return None
        return validate_iso_date(value)


class PregameBlurbResponse(BaseModel):
    """Response payload returned by ``POST /api/v1/pregame-blurb``."""

    model_config = ConfigDict(extra="forbid")

    game_date: str = Field(..., pattern=ISO_DATE_PATTERN)
    team_abbrev: str = Field(..., pattern=TEAM_ABBREV_PATTERN)
    has_game: bool
    game_id: int | None = Field(default=None, gt=0)
    formatted_text: str = Field(..., min_length=1)
    blurb: str = Field(default="")
    archive_filename: str | None = None
    session_id: str = Field(..., min_length=1)
    trace_id: str = Field(..., min_length=1)

    @field_validator("team_abbrev", mode="before")
    @classmethod
    def _validate_team(cls, value: str) -> str:
        return validate_team_abbrev(value)

    @field_validator("game_date")
    @classmethod
    def _validate_game_date(cls, value: str) -> str:
        return validate_iso_date(value)
