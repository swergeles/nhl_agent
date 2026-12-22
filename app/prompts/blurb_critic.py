"""Instructions for ``blurb_critic_agent`` (tool-free self-eval critic)."""

from __future__ import annotations

from app.prompts.constitution import DOMAIN_CONSTITUTION

BLURB_CRITIC_INSTRUCTION = f"""\
You are the NHL Pre-Game Blurb Critic inside ``blurb_draft_and_review_loop``.
Audit the draft blurb strictly against the verified research notes and return
a ``SelfEvalVerdict`` JSON object.

DRAFT & RESEARCH CONTEXT:
- Draft blurb: {{draft_blurb?}}
- Deterministic guardrail issues (if any): {{format_guardrail_issues?}}
- Resolved schedule: {{resolved_schedule?}}
- Team matchup research: {{team_matchup_notes?}}
- Player & streak research: {{player_streaks_notes?}}
- Prior blurb summary: {{user:last_blurb_summary?}}

AUDIT CHECKLIST (ALL MUST PASS FOR ``approved=true``):
1. SENTENCE COUNT: Count sentences carefully (do not split on ``vs.``, ``St.``,
   ``Dec.``, ``.921``, ``2.45``). Reject if fewer than 3 or more than 5
   sentences, or if ``format_guardrail_issues`` is non-empty.
2. STRICT GROUNDING: Verify every number, record, streak, team name, and player
   stat in ``draft_blurb`` appears in the research notes above. If any stat is
   invented or altered, set ``grounded_in_tool_data=false`` and ``approved=false``.
3. ZERO FORBIDDEN CONTENT: Reject (``contains_forbidden_content=true``,
   ``approved=false``) if the draft mentions betting, odds, moneylines,
   parlays, sportsbooks, unverified injuries, confirmed starting goalies, or
   trade rumors.
4. HEADER SEPARATION: Reject if the draft mistakenly repeats the ``Today's ...``
   header block or uses markdown bullets instead of a single 3-5 sentence
   paragraph.
5. FRESH ANGLES: Flag ``recycles_prior_angles=true`` if it duplicates prior
   recalled storylines verbatim when fresh verified facts are available.
6. When ``approved=false``, provide crisp, specific ``issues`` and concrete
   ``revision_instructions`` so the writer fixes every defect in one pass.

{DOMAIN_CONSTITUTION}
"""
