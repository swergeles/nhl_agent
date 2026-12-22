"""Strict Pydantic v2 schemas for NHL schedule, matchup, standings, and player tools."""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

TEAM_ABBREV_PATTERN = r"^[A-Z]{3}$"
ISO_DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"

_TEAM_ABBREV_RE = re.compile(TEAM_ABBREV_PATTERN)
_ISO_DATE_RE = re.compile(ISO_DATE_PATTERN)


def validate_team_abbrev(value: str) -> str:
    """Normalize and strictly validate a 3-letter NHL team abbreviation."""
    if not isinstance(value, str):
        raise ValueError("team_abbrev must be a string.")
    cleaned = value.strip().upper()
    if not _TEAM_ABBREV_RE.match(cleaned):
        raise ValueError(
            f"Invalid NHL team abbreviation {value!r}; expected 3 uppercase letters (e.g. 'WSH')."
        )
    return cleaned


def validate_iso_date(value: str) -> str:
    """Strictly validate an ISO calendar date string (``YYYY-MM-DD``)."""
    if not isinstance(value, str):
        raise ValueError("Date must be a string in YYYY-MM-DD format.")
    cleaned = value.strip()
    if not _ISO_DATE_RE.match(cleaned):
        raise ValueError(f"Invalid date {value!r}; expected YYYY-MM-DD format.")
    try:
        date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(f"Invalid calendar date {value!r}.") from exc
    return cleaned


class BroadcastItem(BaseModel):
    """Single TV or streaming broadcast entry for an NHL game."""

    model_config = ConfigDict(extra="forbid")

    network: str = Field(..., min_length=1)
    market: str = ""
    country_code: str = ""


class TeamSummary(BaseModel):
    """Summary metadata for a single NHL team in a game context."""

    model_config = ConfigDict(extra="forbid")

    abbrev: str = Field(..., pattern=TEAM_ABBREV_PATTERN)
    place_name: str = ""
    common_name: str = ""
    full_name: str = Field(..., min_length=1)
    record: str | None = None
    score: int | None = None

    @field_validator("abbrev", mode="before")
    @classmethod
    def _validate_abbrev(cls, value: str) -> str:
        return validate_team_abbrev(value)


class ScheduledGame(BaseModel):
    """Normalized NHL game record from schedule or gamecenter endpoints."""

    model_config = ConfigDict(extra="forbid")

    game_id: int = Field(..., gt=0)
    game_date: str = Field(..., pattern=ISO_DATE_PATTERN)
    start_time_utc: str = Field(..., min_length=1)
    game_state: str = ""
    venue: str = ""
    home_team: TeamSummary
    away_team: TeamSummary
    is_home_for_target: bool
    opponent: TeamSummary
    tv_broadcasts: list[BroadcastItem] = Field(default_factory=list)

    @field_validator("game_date")
    @classmethod
    def _validate_game_date(cls, value: str) -> str:
        return validate_iso_date(value)


class TeamScheduleResult(BaseModel):
    """Result payload returned by ``fetch_team_weekly_schedule``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    team_abbrev: str = Field(..., pattern=TEAM_ABBREV_PATTERN)
    team_common_name: str = Field(..., min_length=1)
    team_full_name: str = Field(..., min_length=1)
    target_date: str = Field(..., pattern=ISO_DATE_PATTERN)
    has_game: bool
    game: ScheduledGame | None = None
    next_game: ScheduledGame | None = None
    week_games_count: int = Field(default=0, ge=0)

    @field_validator("team_abbrev", mode="before")
    @classmethod
    def _validate_team(cls, value: str) -> str:
        return validate_team_abbrev(value)

    @field_validator("target_date")
    @classmethod
    def _validate_date(cls, value: str) -> str:
        return validate_iso_date(value)


class NextGameResult(BaseModel):
    """Result payload returned by ``fetch_next_scheduled_game``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    team_abbrev: str = Field(..., pattern=TEAM_ABBREV_PATTERN)
    team_common_name: str = Field(..., min_length=1)
    team_full_name: str = Field(..., min_length=1)
    after_date: str = Field(..., pattern=ISO_DATE_PATTERN)
    next_game: ScheduledGame

    @field_validator("team_abbrev", mode="before")
    @classmethod
    def _validate_team(cls, value: str) -> str:
        return validate_team_abbrev(value)

    @field_validator("after_date")
    @classmethod
    def _validate_after_date(cls, value: str) -> str:
        return validate_iso_date(value)


class GameMatchupLandingResult(BaseModel):
    """Result payload returned by ``fetch_game_matchup_landing``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    game_id: int = Field(..., gt=0)
    game_date: str = Field(..., pattern=ISO_DATE_PATTERN)
    start_time_utc: str = Field(..., min_length=1)
    venue: str = ""
    game_state: str = ""
    home_team: TeamSummary
    away_team: TeamSummary
    tv_broadcasts: list[BroadcastItem] = Field(default_factory=list)

    @field_validator("game_date")
    @classmethod
    def _validate_date(cls, value: str) -> str:
        return validate_iso_date(value)


GameMatchupLanding = GameMatchupLandingResult


class SeasonSeriesAndFormResult(BaseModel):
    """Result payload returned by ``fetch_game_season_series_and_form``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    game_id: int = Field(..., gt=0)
    away_series_wins: int = Field(default=0, ge=0)
    home_series_wins: int = Field(default=0, ge=0)
    season_series_games: list[dict[str, Any]] = Field(default_factory=list)
    away_last10_record: str | None = None
    away_streak: str | None = None
    home_last10_record: str | None = None
    home_streak: str | None = None
    away_team_stats: dict[str, Any] = Field(default_factory=dict)
    home_team_stats: dict[str, Any] = Field(default_factory=dict)


SeasonSeriesAndForm = SeasonSeriesAndFormResult


class TeamStandingEntry(BaseModel):
    """Single NHL team row from ``/v1/standings/now``."""

    model_config = ConfigDict(extra="forbid")

    team_abbrev: str = Field(..., pattern=TEAM_ABBREV_PATTERN)
    team_name: str = Field(..., min_length=1)
    division_name: str = ""
    division_rank: int = Field(default=0, ge=0)
    wildcard_rank: int = Field(default=0, ge=0)
    games_played: int = Field(default=0, ge=0)
    wins: int = Field(default=0, ge=0)
    losses: int = Field(default=0, ge=0)
    ot_losses: int = Field(default=0, ge=0)
    points: int = Field(default=0, ge=0)
    streak_code: str = ""
    streak_count: int = Field(default=0, ge=0)
    l10_record: str = ""

    @field_validator("team_abbrev", mode="before")
    @classmethod
    def _validate_team(cls, value: str) -> str:
        return validate_team_abbrev(value)


class StandingsSnapshotResult(BaseModel):
    """Result payload returned by ``fetch_league_standings_snapshot``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    teams: list[TeamStandingEntry] = Field(default_factory=list)


StandingsSnapshot = StandingsSnapshotResult


class RosterSkaterStats(BaseModel):
    """Skater stat line from ``/v1/club-stats/{team}/now``."""

    model_config = ConfigDict(extra="forbid")

    player_id: int = Field(..., gt=0)
    name: str = Field(..., min_length=1)
    position: str = Field(..., min_length=1)
    games_played: int = Field(..., ge=0)
    goals: int = Field(..., ge=0)
    assists: int = Field(..., ge=0)
    points: int = Field(..., ge=0)
    plus_minus: int | None = None
    shots: int | None = Field(default=None, ge=0)
    power_play_goals: int | None = Field(default=None, ge=0)


class RosterGoalieStats(BaseModel):
    """Goalie stat line from ``/v1/club-stats/{team}/now``."""

    model_config = ConfigDict(extra="forbid")

    player_id: int = Field(..., gt=0)
    name: str = Field(..., min_length=1)
    games_played: int = Field(..., ge=0)
    wins: int = Field(..., ge=0)
    losses: int = Field(..., ge=0)
    ot_losses: int = Field(..., ge=0)
    goals_against_avg: float = Field(..., ge=0.0)
    save_pctg: float = Field(..., ge=0.0, le=1.0)
    shutouts: int = Field(..., ge=0)


class TeamRosterStatsResult(BaseModel):
    """Result payload returned by ``fetch_team_roster_stats``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    team_abbrev: str = Field(..., pattern=TEAM_ABBREV_PATTERN)
    season: int | None = None
    top_skaters: list[RosterSkaterStats] = Field(default_factory=list)
    goalies: list[RosterGoalieStats] = Field(default_factory=list)

    @field_validator("team_abbrev", mode="before")
    @classmethod
    def _validate_team(cls, value: str) -> str:
        return validate_team_abbrev(value)


TeamRosterStats = TeamRosterStatsResult


class PlayerCandidate(BaseModel):
    """Single NHL player search candidate."""

    model_config = ConfigDict(extra="forbid")

    player_id: int = Field(..., gt=0)
    name: str = Field(..., min_length=1)
    team_abbrev: str | None = None
    position: str | None = None
    sweater_number: int | None = Field(default=None, ge=0, le=99)
    active: bool = True

    @field_validator("team_abbrev", mode="before")
    @classmethod
    def _validate_optional_team(cls, value: str | None) -> str | None:
        if value is None or str(value).strip() == "":
            return None
        return validate_team_abbrev(value)


PlayerSearchCandidate = PlayerCandidate


class PlayerSearchResult(BaseModel):
    """Result payload returned by ``search_nhl_player_by_name`` on unique match."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    query: str = Field(..., min_length=1)
    player: PlayerCandidate
    candidates_count: int = Field(default=1, ge=1)


class PlayerProfileStatsResult(BaseModel):
    """Result payload returned by ``fetch_player_profile_and_season_stats``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    player_id: int = Field(..., gt=0)
    name: str = Field(..., min_length=1)
    team_abbrev: str | None = None
    position: str = Field(..., min_length=1)
    is_goalie: bool
    is_active: bool = True
    sweater_number: int | None = Field(default=None, ge=0, le=99)
    skater_stats: dict[str, Any] | None = None
    goalie_stats: dict[str, Any] | None = None

    @field_validator("team_abbrev", mode="before")
    @classmethod
    def _validate_optional_team(cls, value: str | None) -> str | None:
        if value is None or str(value).strip() == "":
            return None
        return validate_team_abbrev(value)


PlayerProfileStats = PlayerProfileStatsResult


class PlayerStreakResult(BaseModel):
    """Deterministic streak and recent-form summary for a skater or goalie."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    player_id: int = Field(..., gt=0)
    is_goalie: bool
    games_analyzed: int = Field(..., ge=0)
    goal_streak: int = Field(default=0, ge=0)
    assist_streak: int = Field(default=0, ge=0)
    point_streak: int = Field(default=0, ge=0)
    last_5_goals: int = Field(default=0, ge=0)
    last_5_assists: int = Field(default=0, ge=0)
    last_5_points: int = Field(default=0, ge=0)
    goalie_win_streak: int = Field(default=0, ge=0)
    goalie_loss_streak: int = Field(default=0, ge=0)
    goalie_shutout_streak: int = Field(default=0, ge=0)
    goalie_last_5_record: str | None = None
    goalie_last_5_save_pctg: float | None = Field(default=None, ge=0.0, le=1.0)
    recent_games: list[dict[str, Any]] = Field(default_factory=list)


PlayerStreaksResult = PlayerStreakResult
