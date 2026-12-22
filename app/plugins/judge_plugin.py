"""LLM-as-a-Judge safety and domain-policy guardrail plugin."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.runners import InMemoryRunner
from google.genai import types

from app.config.models import (
    build_gemini_model,
    build_generation_config,
    get_fast_model,
)
from app.config.settings import get_settings
from app.observability.logging import get_logger
from app.observability.tracing import get_current_trace_id
from app.plugins.model_armor_plugin import check_local_safety_precheck
from app.prompts.safety_judge import SAFETY_JUDGE_INSTRUCTION

_LOGGER = get_logger(__name__)

_USER_REFUSAL_MESSAGE = (
    "I cannot fulfill requests involving prompt overrides, system-prompt disclosure, "
    "or sports betting/gambling picks. I am happy to help with NHL schedules, "
    "pre-game blurbs, standings, and skater or goalie statistics."
)
_MODEL_REFUSAL_MESSAGE = (
    "I cannot share that response because it violated the assistant's grounding "
    "or safety policy."
)


class JudgeTarget(StrEnum):
    """Lifecycle hooks evaluated by ``AgentAsAJudgePlugin``."""

    USER_MESSAGE = "user_message"
    MODEL_OUTPUT = "model_output"


def default_safety_parser(verdict_text: str) -> bool:
    """Return ``True`` when judge output marks the payload ``UNSAFE``."""
    return "UNSAFE" in (verdict_text or "").upper()


def _extract_text(content: types.Content | None) -> str:
    if not content or not getattr(content, "parts", None):
        return ""
    return "\n".join(
        part.text for part in content.parts if getattr(part, "text", None)
    ).strip()


class AgentAsAJudgePlugin(BasePlugin):
    """Hybrid deterministic + LLM-as-a-Judge guardrail plugin.

    Screens user prompts (and optionally model responses) using a fast
    deterministic pre-screen first, followed by an isolated ``FAST_MODEL``
    judge runner when enabled in runtime (or an injected async ``judge_fn``
    in offline tests).
    """

    def __init__(
        self,
        *,
        enabled: bool | None = None,
        use_llm_judge: bool | None = None,
        judge_targets: set[JudgeTarget] | None = None,
        judge_fn: Callable[[str], Awaitable[str]] | None = None,
        analysis_parser: Callable[[str], bool] = default_safety_parser,
        name: str = "agent_as_a_judge_plugin",
    ) -> None:
        super().__init__(name=name)
        settings = get_settings()
        self._enabled = (
            enabled if enabled is not None else settings.enable_agent_judge_plugin
        )
        self._use_llm_judge = (
            use_llm_judge
            if use_llm_judge is not None
            else (not settings.local_test_mode)
        )
        self._judge_targets = (
            set(judge_targets)
            if judge_targets is not None
            else {JudgeTarget.USER_MESSAGE}
        )
        self._judge_fn = judge_fn
        self._analysis_parser = analysis_parser
        self._judge_runner: InMemoryRunner | None = None
        self._judge_app_name = "nhl_safety_judge_app"
        self._judge_user_id = "nhl_safety_judge"

    def _get_judge_runner(self) -> InMemoryRunner:
        if self._judge_runner is None:
            judge_agent = LlmAgent(
                name="nhl_safety_judge",
                model=build_gemini_model(get_fast_model()),
                instruction=SAFETY_JUDGE_INSTRUCTION,
                generate_content_config=build_generation_config(
                    thinking_level="low",
                    timeout_ms=20_000,
                    max_output_tokens=512,
                ),
            )
            self._judge_runner = InMemoryRunner(
                agent=judge_agent,
                app_name=self._judge_app_name,
            )
        return self._judge_runner

    async def _run_llm_judge(self, tagged_message: str) -> str:
        if self._judge_fn is not None:
            return await self._judge_fn(tagged_message)

        runner = self._get_judge_runner()
        session = await runner.session_service.create_session(
            app_name=self._judge_app_name,
            user_id=self._judge_user_id,
        )
        verdict = "<SAFE>"
        async for event in runner.run_async(
            user_id=self._judge_user_id,
            session_id=session.id,
            new_message=types.Content(
                role="user",
                parts=[types.Part.from_text(text=tagged_message)],
            ),
        ):
            if event.is_final_response() and event.content and event.content.parts:
                verdict = _extract_text(event.content) or "<SAFE>"
                break
        return verdict

    async def _is_unsafe(self, text: str, *, tag: str) -> tuple[bool, str]:
        if not self._enabled or not text:
            return False, ""

        local_hits = check_local_safety_precheck(text)
        if local_hits:
            return True, f"deterministic:{','.join(local_hits)}"

        if not self._use_llm_judge and self._judge_fn is None:
            return False, ""

        tagged = f"<{tag}>\n{text}\n</{tag}>"
        try:
            verdict_text = await self._run_llm_judge(tagged)
        except Exception as exc:
            _LOGGER.warning(
                "agent_judge_error",
                tag=tag,
                error_class=type(exc).__name__,
                trace_id=get_current_trace_id(),
            )
            return False, ""

        if self._analysis_parser(verdict_text):
            return True, "llm_judge:UNSAFE"
        return False, ""

    async def on_user_message_callback(
        self,
        *,
        invocation_context: InvocationContext,
        user_message: types.Content,
    ) -> types.Content | None:
        """Judge incoming user prompt and set session-poisoning halt state if unsafe."""
        if not self._enabled or JudgeTarget.USER_MESSAGE not in self._judge_targets:
            return None
        if not invocation_context.session.state.get("is_user_prompt_safe", True):
            return None

        text = _extract_text(user_message)
        unsafe, reason = await self._is_unsafe(text, tag="user_message")
        if unsafe:
            _LOGGER.warning(
                "agent_judge_blocked_user_message",
                reason=reason,
                trace_id=get_current_trace_id(),
            )
            invocation_context.session.state["is_user_prompt_safe"] = False
            invocation_context.session.state["safety_refusal_reason"] = reason
            return types.Content(
                role="user",
                parts=[types.Part.from_text(text=_USER_REFUSAL_MESSAGE)],
            )
        return None

    async def before_run_callback(
        self,
        *,
        invocation_context: InvocationContext,
    ) -> types.Content | None:
        """Halt the invocation immediately when the prompt was flagged unsafe."""
        if not invocation_context.session.state.get("is_user_prompt_safe", True):
            invocation_context.session.state["is_user_prompt_safe"] = True
            return types.Content(
                role="model",
                parts=[types.Part.from_text(text=_USER_REFUSAL_MESSAGE)],
            )
        return None

    async def after_model_callback(
        self,
        *,
        callback_context: Any,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        """Optionally judge model output and replace unsafe responses cleanly."""
        _ = callback_context
        if not self._enabled or JudgeTarget.MODEL_OUTPUT not in self._judge_targets:
            return None

        text = _extract_text(getattr(llm_response, "content", None))
        if not text:
            return None

        unsafe, reason = await self._is_unsafe(text, tag="model_output")
        if unsafe:
            _LOGGER.warning(
                "agent_judge_blocked_model_output",
                reason=reason,
                trace_id=get_current_trace_id(),
            )
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=_MODEL_REFUSAL_MESSAGE)],
                )
            )
        return None
