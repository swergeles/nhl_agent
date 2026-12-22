"""User preference persistence and confirmation-gated HITL state/publishing tools."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from google.adk.tools import ToolContext
from google.adk.tools.function_tool import FunctionTool

from app.config.settings import get_settings
from app.formatting.templates import get_output_paths
from app.observability.logging import get_logger
from app.schemas.blurb import ClearMemoryResult, PublishBlurbResult
from app.schemas.nhl import validate_iso_date, validate_team_abbrev
from app.tools._helpers import make_tool_error

_LOGGER = get_logger(__name__)

ALLOWED_BLURB_TONES: frozenset[str] = frozenset({"concise", "analytical", "energetic"})

CLEARABLE_STATE_KEYS: tuple[str, ...] = (
    "user:preferred_team",
    "user:blurb_tone",
    "user:last_blurb_summary",
    "user:recent_blurb_angles",
    "draft_blurb",
    "critic_verdict",
    "revision_feedback",
)


def _is_read_only_session(tool_context: ToolContext) -> bool:
    state = getattr(tool_context, "state", None)
    if state is None:
        return False
    return bool(state.get("read_only_mode", False))


def save_user_preferences(
    tool_context: ToolContext,
    preferred_team: str | None = None,
    blurb_tone: str | None = None,
) -> dict[str, Any]:
    """Persist the user's preferred NHL team and/or blurb tone in user session state.

    Purpose:
        Stores validated ``user:preferred_team`` and ``user:blurb_tone`` values
        in ADK user-scoped session state so future turns and sessions personalize
        pre-game blurbs automatically.

    When to call / skip:
        Call whenever the user states a favorite NHL team or preferred writing
        tone (``concise``, ``analytical``, or ``energetic``). Skip when neither
        preference was requested or updated.

    Args:
        preferred_team: Optional 3-letter uppercase NHL team abbreviation
            (e.g. ``"WSH"``, ``"EDM"``, ``"TOR"``).
        blurb_tone: Optional blurb writing style; must be one of
            ``"concise"``, ``"analytical"``, or ``"energetic"``.

    Returns:
        A dict with ``status="ok"``, ``preferred_team``, ``blurb_tone``, and
        ``updated_keys`` listing every persisted state key.

    Error Types:
        - ``InvalidInput``: Neither preference was supplied, ``preferred_team``
          is not a valid 3-letter NHL team code, or ``blurb_tone`` is outside
          the allowed set.
    """
    if preferred_team is None and blurb_tone is None:
        return make_tool_error(
            "InvalidInput",
            "At least one of preferred_team or blurb_tone must be provided.",
            "Ask the user which team abbreviation or blurb tone they want to save.",
        )

    updated_keys: list[str] = []
    resolved_team: str | None = None
    resolved_tone: str | None = None

    if preferred_team is not None:
        try:
            resolved_team = validate_team_abbrev(preferred_team)
        except ValueError as exc:
            return make_tool_error(
                "InvalidInput",
                str(exc),
                "Provide a valid 3-letter NHL team abbreviation such as 'WSH' or 'EDM'.",
            )

    if blurb_tone is not None:
        normalized_tone = str(blurb_tone).strip().lower()
        if normalized_tone not in ALLOWED_BLURB_TONES:
            return make_tool_error(
                "InvalidInput",
                f"Invalid blurb_tone={blurb_tone!r}; expected one of {sorted(ALLOWED_BLURB_TONES)}.",
                "Ask the user to choose 'concise', 'analytical', or 'energetic'.",
            )
        resolved_tone = normalized_tone

    if resolved_team is not None:
        tool_context.state["user:preferred_team"] = resolved_team
        updated_keys.append("user:preferred_team")
    if resolved_tone is not None:
        tool_context.state["user:blurb_tone"] = resolved_tone
        updated_keys.append("user:blurb_tone")

    current_team = tool_context.state.get("user:preferred_team")
    current_tone = tool_context.state.get("user:blurb_tone")

    return {
        "status": "ok",
        "preferred_team": current_team,
        "blurb_tone": current_tone,
        "updated_keys": updated_keys,
    }


def publish_game_blurb_draft(
    tool_context: ToolContext,
    team_abbrev: str,
    game_date: str,
    formatted_text: str,
    has_game: bool = True,
) -> dict[str, Any]:
    """Publish a formatted NHL pre-game blurb to disk after explicit human confirmation.

    Purpose:
        Writes the final formatted game-day blurb (or off-day notice) to
        ``games_texts/todays_caps_game.txt`` (or ``todays_{team}_game.txt``)
        and, on game days, archives a copy under
        ``games_texts/archive/{game_date}_{TEAM}.txt``. Enforces code-level
        human-in-the-loop confirmation (``require_confirmation=True``) and
        strictly blocks writes in ``read_only_mode``.

    When to call / skip:
        Call ONLY in interactive conversational mode when the user explicitly
        asks to save or publish a blurb to disk. NEVER call in read-only API
        dispatch mode (``POST /api/v1/pregame-blurb``).

    Args:
        team_abbrev: 3-letter uppercase NHL team code (e.g. ``"WSH"``).
        game_date: Calendar date in ``YYYY-MM-DD`` format (e.g. ``"2026-12-26"``).
        formatted_text: Complete formatted header + blurb text (or off-day text)
            to write to disk.
        has_game: ``True`` on game days (also writes the archive file);
            ``False`` on off-days (writes only the primary file).

    Returns:
        A validated ``PublishBlurbResult`` dict with ``status`` in
        ``{"published", "pending_confirmation", "cancelled", "error"}``,
        ``primary_path``, ``archive_path``, and ``message``.

    Error Types:
        - ``InvalidInput``: Session is in ``read_only_mode``, ``team_abbrev``
          or ``game_date`` is invalid, ``formatted_text`` is empty, or a path
          escapes the configured ``games_texts`` directory.
    """
    if _is_read_only_session(tool_context):
        return make_tool_error(
            "InvalidInput",
            "Publishing to disk is disabled in read-only API mode.",
            "Return the formatted pre-game blurb directly in the response without writing to disk.",
        )

    try:
        normalized_team = validate_team_abbrev(team_abbrev)
        normalized_date = validate_iso_date(game_date)
    except ValueError as exc:
        return make_tool_error(
            "InvalidInput",
            str(exc),
            "Provide a valid 3-letter NHL team abbreviation and YYYY-MM-DD date.",
        )

    cleaned_text = (formatted_text or "").strip()
    if not cleaned_text:
        return make_tool_error(
            "InvalidInput",
            "formatted_text must be non-empty before publishing.",
            "Generate and approve the formatted pre-game blurb before calling publish_game_blurb_draft.",
        )

    base_dir = get_settings().games_texts_dir.resolve()
    primary_path, archive_path = get_output_paths(
        normalized_team,
        normalized_date,
        has_game,
        base_dir=base_dir,
    )

    resolved_primary = primary_path.resolve()
    resolved_archive = archive_path.resolve() if archive_path is not None else None
    if not resolved_primary.is_relative_to(base_dir) or (
        resolved_archive is not None and not resolved_archive.is_relative_to(base_dir)
    ):
        return make_tool_error(
            "InvalidInput",
            "Refused to write outside the configured games_texts directory.",
            "Use a standard 3-letter NHL team code and YYYY-MM-DD date.",
        )

    confirmation = getattr(tool_context, "tool_confirmation", None)
    if confirmation is None:
        tool_context.request_confirmation(
            hint=(
                f"Confirm writing the {normalized_team} pre-game blurb for "
                f"{normalized_date} to {resolved_primary.name}"
                + (
                    f" and archive/{resolved_archive.name}"
                    if resolved_archive is not None
                    else ""
                )
                + "."
            ),
            payload={
                "team_abbrev": normalized_team,
                "game_date": normalized_date,
                "has_game": has_game,
                "primary_path": str(resolved_primary),
                "archive_path": str(resolved_archive) if resolved_archive else None,
            },
        )
        return PublishBlurbResult(
            status="pending_confirmation",
            primary_path=str(resolved_primary),
            archive_path=str(resolved_archive) if resolved_archive else None,
            message="Awaiting user confirmation before writing blurb files to disk.",
        ).model_dump(mode="json")

    if not confirmation.confirmed:
        return PublishBlurbResult(
            status="cancelled",
            primary_path=None,
            archive_path=None,
            message="Publish cancelled by user; no files were written.",
        ).model_dump(mode="json")

    try:
        resolved_primary.parent.mkdir(parents=True, exist_ok=True)
        resolved_primary.write_text(f"{cleaned_text}\n", encoding="utf-8")
        if resolved_archive is not None:
            resolved_archive.parent.mkdir(parents=True, exist_ok=True)
            resolved_archive.write_text(f"{cleaned_text}\n", encoding="utf-8")
    except OSError as exc:
        _LOGGER.error(
            "publish_blurb_write_failed",
            error_class=type(exc).__name__,
            primary_path=str(resolved_primary),
        )
        return PublishBlurbResult(
            status="error",
            primary_path=None,
            archive_path=None,
            message=f"Failed to write blurb file: {type(exc).__name__}",
        ).model_dump(mode="json")

    tool_context.state["user:last_blurb_summary"] = (
        f"{normalized_date} {normalized_team} ({'game' if has_game else 'off-day'})"
    )
    return PublishBlurbResult(
        status="published",
        primary_path=str(resolved_primary),
        archive_path=str(resolved_archive) if resolved_archive else None,
        message=(
            f"Published {normalized_team} blurb for {normalized_date} to "
            f"{Path(resolved_primary).name}."
        ),
    ).model_dump(mode="json")


def clear_user_memory_and_preferences(
    tool_context: ToolContext,
    confirm_reason: str = "User requested reset",
) -> dict[str, Any]:
    """Reset persisted user preferences and session draft state after human confirmation.

    Purpose:
        Clears user-scoped preference and blurb-history keys in ADK session
        state (by assigning ``None`` so ADK state deltas propagate cleanly)
        after explicit human-in-the-loop approval.

    When to call / skip:
        Call ONLY in interactive mode when the user explicitly asks to forget,
        reset, or clear their saved preferences or history. NEVER call in
        read-only API dispatch mode.

    Args:
        confirm_reason: Short human-readable explanation for resetting saved
            preferences (default ``"User requested reset"``).

    Returns:
        A validated ``ClearMemoryResult`` dict with ``status`` in
        ``{"cleared", "pending_confirmation", "cancelled", "error"}``,
        ``cleared_keys``, and ``message``.

    Error Types:
        - ``InvalidInput``: Session is in ``read_only_mode``.
    """
    if _is_read_only_session(tool_context):
        return make_tool_error(
            "InvalidInput",
            "Clearing user preferences is disabled in read-only API mode.",
            "Inform the caller that state mutations are disabled on read-only endpoints.",
        )

    cleaned_reason = (confirm_reason or "User requested reset").strip()
    confirmation = getattr(tool_context, "tool_confirmation", None)
    if confirmation is None:
        tool_context.request_confirmation(
            hint=(
                "Confirm clearing your saved NHL team preference, blurb tone, "
                f"and recent blurb summary ({cleaned_reason})."
            ),
            payload={
                "reason": cleaned_reason,
                "keys": list(CLEARABLE_STATE_KEYS),
            },
        )
        return ClearMemoryResult(
            status="pending_confirmation",
            cleared_keys=[],
            message="Awaiting user confirmation before clearing saved preferences.",
        ).model_dump(mode="json")

    if not confirmation.confirmed:
        return ClearMemoryResult(
            status="cancelled",
            cleared_keys=[],
            message="Reset cancelled by user; saved preferences were preserved.",
        ).model_dump(mode="json")

    # ADK State does not support __delitem__/pop; assign None to propagate deltas.
    for key in CLEARABLE_STATE_KEYS:
        tool_context.state[key] = None

    return ClearMemoryResult(
        status="cleared",
        cleared_keys=list(CLEARABLE_STATE_KEYS),
        message="Cleared saved user preferences and recent blurb summary.",
    ).model_dump(mode="json")


publish_game_blurb_draft_tool = FunctionTool(
    publish_game_blurb_draft,
    require_confirmation=True,
)

clear_user_memory_and_preferences_tool = FunctionTool(
    clear_user_memory_and_preferences,
    require_confirmation=True,
)
