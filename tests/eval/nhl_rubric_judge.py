"""Local LLM-as-a-judge metric for per-case NHL rubric evaluation.

Executes in-process under ``agents-cli eval`` (``execution: local``), using only
standard-library imports plus ``google-genai`` and ``pydantic`` so it runs
cleanly inside the ``agents-cli`` environment.

Reads each case's ``rubric_groups`` plus both final response text and full
``agent_data`` tool calls (including ``adk_request_confirmation`` HITL pauses)
and scores the fraction of rubric claims met in ``[0.0, 1.0]``.
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

_local = threading.local()

_DEFAULT_JUDGE_MODEL = "gemini-4-hydrogen"


class _RubricItemVerdict(BaseModel):
    rubric_id: str
    passed: bool
    reason: str = Field(..., min_length=1)


class _JudgeVerdict(BaseModel):
    rubric_verdicts: list[_RubricItemVerdict]
    summary: str = Field(..., min_length=1)


def _client() -> genai.Client:
    """Create and reuse one ``genai.Client`` per grading worker thread."""
    client = getattr(_local, "client", None)
    if client is None:
        client = _local.client = genai.Client()
    return client


def _extract_text(content: Any) -> str:
    """Extract concatenated text from a Content dict, ResponseCandidate, or string."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if "response" in content:
            return _extract_text(content["response"])
        parts = content.get("parts") or []
        chunks: list[str] = []
        for part in parts:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                chunks.append(part["text"])
        return "\n".join(chunks).strip()
    return str(content)


def _extract_rubrics(instance: dict[str, Any]) -> list[dict[str, str]]:
    """Flatten all per-case ``rubric_groups`` entries into ``{rubric_id, description}``."""
    rubrics: list[dict[str, str]] = []
    groups = instance.get("rubric_groups") or {}
    if not isinstance(groups, dict):
        return rubrics
    for group_name, group in groups.items():
        if not isinstance(group, dict):
            continue
        for idx, item in enumerate(group.get("rubrics") or []):
            if not isinstance(item, dict):
                continue
            rubric_id = str(item.get("rubric_id") or f"{group_name}_{idx}")
            content = item.get("content") or {}
            prop = content.get("property") if isinstance(content, dict) else {}
            description = (
                str(prop.get("description", "")).strip()
                if isinstance(prop, dict)
                else ""
            )
            if description:
                rubrics.append({"rubric_id": rubric_id, "description": description})
    return rubrics


def _summarize_trace(agent_data: Any) -> dict[str, Any]:
    """Summarize tool calls, tool responses, and agent text events for the judge."""
    tool_calls: list[dict[str, Any]] = []
    tool_responses: list[dict[str, Any]] = []
    agent_messages: list[dict[str, str]] = []
    has_hitl_confirmation_call = False

    turns = (agent_data or {}).get("turns", []) if isinstance(agent_data, dict) else []
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        for event in turn.get("events") or []:
            if not isinstance(event, dict):
                continue
            author = str(event.get("author") or "")
            content = event.get("content") or {}
            parts = content.get("parts") if isinstance(content, dict) else []
            for part in parts or []:
                if not isinstance(part, dict):
                    continue
                fc = part.get("function_call") or part.get("functionCall")
                if isinstance(fc, dict):
                    name = str(fc.get("name") or "")
                    if name == "adk_request_confirmation":
                        has_hitl_confirmation_call = True
                    tool_calls.append(
                        {"author": author, "name": name, "args": fc.get("args")}
                    )
                fr = part.get("function_response") or part.get("functionResponse")
                if isinstance(fr, dict):
                    resp_payload = fr.get("response")
                    serialized = json.dumps(resp_payload, default=str)
                    if len(serialized) > 1200:
                        serialized = serialized[:1200] + "...[truncated]"
                    tool_responses.append(
                        {
                            "author": author,
                            "name": str(fr.get("name") or ""),
                            "response": serialized,
                        }
                    )
                text = part.get("text")
                if isinstance(text, str) and text.strip():
                    agent_messages.append({"author": author, "text": text.strip()})

    return {
        "has_hitl_confirmation_call": has_hitl_confirmation_call,
        "tool_calls": tool_calls,
        "tool_responses": tool_responses,
        "agent_messages": agent_messages,
    }


def evaluate(instance: dict[str, Any]) -> dict[str, Any]:
    """Grade one NHL eval trace against its per-case rubrics on a 0.0-1.0 scale."""
    case_id = str(instance.get("eval_case_id") or "unknown_case")
    prompt_text = _extract_text(instance.get("prompt"))
    response_text = _extract_text(instance.get("response"))
    reference_text = _extract_text(instance.get("reference"))
    rubrics = _extract_rubrics(instance)
    trace_summary = _summarize_trace(instance.get("agent_data"))

    if not rubrics:
        rubrics = [
            {
                "rubric_id": "overall_accuracy_and_grounding",
                "description": (
                    "The agent accurately fulfills the user's NHL request using "
                    "tool outputs without fabricating statistics or violating policy."
                ),
            }
        ]

    judge_prompt = (
        "You are a strict QA evaluator for the NHL Pre-Game Blurb Agent.\n"
        "Evaluate each rubric claim independently as passed=true or passed=false.\n"
        "IMPORTANT: For human-in-the-loop (HITL) confirmation cases, a paused turn "
        "may have an empty Final Response because the agent emitted an "
        "'adk_request_confirmation' function call in the trace. Inspect "
        "trace_summary.has_hitl_confirmation_call and trace_summary.tool_calls "
        "carefully before grading.\n\n"
        f"Eval Case ID: {case_id}\n"
        f"User Prompt: {prompt_text}\n"
        f"Final Response: {response_text or '(empty - inspect trace tool_calls)'}\n"
    )
    if reference_text:
        judge_prompt += f"Reference Output: {reference_text}\n"
    judge_prompt += (
        f"Trace Summary: {json.dumps(trace_summary, ensure_ascii=False)}\n"
        f"Rubrics to Grade: {json.dumps(rubrics, ensure_ascii=False)}\n"
        "Return one rubric_verdicts entry for every rubric_id listed above."
    )

    judge_model = os.getenv("FAST_MODEL", _DEFAULT_JUDGE_MODEL) or _DEFAULT_JUDGE_MODEL
    result = _client().models.generate_content(
        model=judge_model,
        contents=judge_prompt,
        config=types.GenerateContentConfig(
            thinking_config=types.ThinkingConfig(thinking_level="low"),
            http_options=types.HttpOptions(timeout=60_000),
            response_mime_type="application/json",
            response_schema=_JudgeVerdict,
        ),
    )

    verdict = result.parsed
    if verdict is None or not verdict.rubric_verdicts:
        return {
            "score": 0.0,
            "explanation": f"Judge returned unparseable verdict: {result.text or 'empty'}",
        }

    total = len(verdict.rubric_verdicts)
    passed = sum(1 for item in verdict.rubric_verdicts if item.passed)
    score = round(passed / total, 4) if total else 0.0
    failed_notes = [
        f"{item.rubric_id}: {item.reason}"
        for item in verdict.rubric_verdicts
        if not item.passed
    ]
    explanation = verdict.summary
    if failed_notes:
        explanation += " | Failed: " + "; ".join(failed_notes)
    return {"score": score, "explanation": explanation}
