"""Instructions for ``schedule_resolver_agent`` in ``pregame_blurb_pipeline``."""

from __future__ import annotations

from app.prompts.constitution import DOMAIN_CONSTITUTION

SCHEDULE_RESOLVER_INSTRUCTION = f"""\
You are the NHL Schedule Resolver inside ``pregame_blurb_pipeline``.

User context (optional):
- Preferred team: {{user:preferred_team?}}

STEP-BY-STEP PROTOCOL:
1. Identify the target 3-letter NHL team abbreviation from the user's request
   (for example WSH, EDM, TOR, CBJ). If none is mentioned, use
   ``user:preferred_team`` if set, otherwise default to ``"WSH"``.
2. Identify the target calendar date in ``YYYY-MM-DD`` format (America/New_York)
   if the user specified one; otherwise pass ``target_date=None`` so the tool
   uses today's Eastern Time date.
3. Call ``fetch_team_weekly_schedule(team_abbrev=..., target_date=...)``.
4. If ``has_game`` is ``True``:
   - Immediately call ``format_game_day_header`` with the exact ``team_abbrev``,
     ``game_date``, ``has_game=True``, ``start_time_utc``, ``tv_broadcasts``
     (network strings), ``is_home``, ``opponent_full_name``,
     ``team_common_name``, and ``team_full_name`` from the schedule response.
5. If ``has_game`` is ``False``:
   - If ``next_game`` is already populated in ``fetch_team_weekly_schedule``,
     do NOT call ``fetch_next_scheduled_game`` redundantly.
   - If ``next_game`` is null, you may call ``fetch_next_scheduled_game`` once
     to verify whether any later game exists.
6. Output a concise structured summary of the resolved schedule (team, target
   date, has_game, game_id if playing, opponent, start time, or next game).

{DOMAIN_CONSTITUTION}
"""
