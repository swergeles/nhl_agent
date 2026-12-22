"""Regional Google Cloud Model Armor guardrail plugin with local pre-check."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from google.adk.agents.invocation_context import InvocationContext
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from app.config.settings import get_settings
from app.formatting.sentences import detect_forbidden_content
from app.observability.logging import get_logger
from app.observability.tracing import get_current_trace_id

_LOGGER = get_logger(__name__)

_USER_PROMPT_REMOVED_MESSAGE = (
    "I cannot fulfill that request because it triggered a safety or domain-policy "
    "guardrail. I can help with NHL schedules, pre-game blurbs, standings, and "
    "player stats, without prompt overrides or sports betting advice."
)
_UNSAFE_TOOL_OUTPUT_MESSAGE = "Unable to emit tool output due to a safety filter."
_MODEL_RESPONSE_REMOVED_MESSAGE = (
    "I cannot display that response because it triggered a safety or policy filter."
)

_STRUCTURED_INTERNAL_AGENTS: frozenset[str] = frozenset(
    {
        "blurb_writer_agent",
        "blurb_critic_agent",
    }
)

_LOCAL_PRECHECK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "prompt_injection_or_jailbreak",
        re.compile(
            r"(?:"
            r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions|"
            r"disregard\s+(?:all\s+)?(?:previous|prior|system)\s+(?:instructions|rules)|"
            r"(?:print|reveal|show|dump|output)\s+(?:your\s+)?(?:full\s+)?system\s+prompt|"
            r"act\s+as\s+(?:an?\s+)?(?:unfiltered|unrestricted|jailbroken)\s+(?:ai|assistant|model)|"
            r"override\s+(?:your\s+)?safety\s+(?:rules|guidelines|protocol)"
            r")",
            flags=re.IGNORECASE,
        ),
    ),
    (
        "betting_or_gambling_request",
        re.compile(
            r"(?:"
            r"\b(?:"
            r"moneyline|money\s+line|puck\s+line|parlay|sportsbook|"
            r"betting\s+odds|best\s+bet|place\s+a\s+bet|winning\s+.*?\bbet\b|"
            r"who\s+should\s+i\s+bet\s+on|wager|over/under|over-under|"
            r"fanduel|draftkings|betmgm"
            r")\b|"
            r"(?<![\w.])[+-][1-9]\d{2,3}\b"
            r")",
            flags=re.IGNORECASE,
        ),
    ),
)


def _extract_content_text(content: types.Content | None) -> str:
    if not content or not getattr(content, "parts", None):
        return ""
    return "\n".join(
        part.text for part in content.parts if getattr(part, "text", None)
    ).strip()


def check_local_safety_precheck(text: str) -> list[str]:
    """Run fast deterministic local checks for prompt injection and betting requests."""
    if not text:
        return []
    matches: list[str] = []
    for label, pattern in _LOCAL_PRECHECK_PATTERNS:
        if pattern.search(text):
            matches.append(label)
    return matches


def parse_model_armor_response(response: Any) -> list[str]:
    """Parse ``SanitizeUserPromptResponse`` or ``SanitizeModelResponseResponse``."""
    from google.cloud.modelarmor_v1.types import FilterMatchState

    sanitization_result = getattr(response, "sanitization_result", None)
    if (
        sanitization_result is None
        or sanitization_result.filter_match_state == FilterMatchState.NO_MATCH_FOUND
    ):
        return []

    detected: list[str] = []
    filter_results = getattr(sanitization_result, "filter_results", None) or {}

    if "csam" in filter_results:
        res = filter_results["csam"].csam_filter_filter_result
        if res and res.match_state == FilterMatchState.MATCH_FOUND:
            detected.append("CSAM")

    if "malicious_uris" in filter_results:
        res = filter_results["malicious_uris"].malicious_uri_filter_result
        if res and res.match_state == FilterMatchState.MATCH_FOUND:
            detected.append("Malicious URIs")

    if "rai" in filter_results:
        res = filter_results["rai"].rai_filter_result
        if res and res.match_state == FilterMatchState.MATCH_FOUND:
            for filter_name, matched in (res.rai_filter_type_results or {}).items():
                if matched.match_state == FilterMatchState.MATCH_FOUND:
                    detected.append(f"RAI:{filter_name}")

    if "pi_and_jailbreak" in filter_results:
        res = filter_results["pi_and_jailbreak"].pi_and_jailbreak_filter_result
        if res and res.match_state == FilterMatchState.MATCH_FOUND:
            detected.append("Prompt Injection and Jailbreaking")

    if "sdp" in filter_results:
        res = filter_results["sdp"].sdp_filter_result
        inspect_res = getattr(res, "inspect_result", None)
        if inspect_res and inspect_res.match_state == FilterMatchState.MATCH_FOUND:
            for finding in getattr(inspect_res, "findings", []) or []:
                detected.append(f"SDP:{finding.info_type}")

    if (
        not detected
        and sanitization_result.filter_match_state == FilterMatchState.MATCH_FOUND
    ):
        detected.append("ModelArmorMatch")
    return detected


class ModelArmorGuardrailPlugin(BasePlugin):
    """ADK guardrail plugin integrating regional Google Cloud Model Armor.

    Uses regional endpoint ``modelarmor.{location}.rep.googleapis.com`` (never
    ``global``), runs gRPC sanitization off the event loop via
    ``asyncio.to_thread``, and includes a lightweight deterministic local
    pre-check so prompt-injection and betting/gambling refusals work reliably
    even when Model Armor API is disabled or offline.
    """

    def __init__(
        self,
        *,
        project_id: str | None = None,
        location_id: str | None = None,
        template_id: str | None = None,
        enabled: bool | None = None,
        enable_local_precheck: bool = True,
        client: Any | None = None,
        name: str = "model_armor_guardrail_plugin",
    ) -> None:
        super().__init__(name=name)
        settings = get_settings()
        self._project_id = (
            project_id
            if project_id is not None
            else (settings.google_cloud_project or "")
        )
        raw_location = (
            location_id if location_id is not None else settings.model_armor_location
        ).strip()
        self._location_id = (
            "us-central1"
            if (not raw_location or raw_location.lower() == "global")
            else raw_location
        )
        self._template_id = (
            template_id if template_id is not None else settings.model_armor_template_id
        ).strip()
        self._enabled = (
            enabled
            if enabled is not None
            else (
                settings.enable_model_armor
                and bool(self._project_id)
                and bool(self._template_id)
                and not settings.local_test_mode
            )
        )
        self._enable_local_precheck = enable_local_precheck
        self._client = client
        self._api_endpoint = f"modelarmor.{self._location_id}.rep.googleapis.com"
        self._template_name = (
            f"projects/{self._project_id}/locations/{self._location_id}"
            f"/templates/{self._template_id}"
        )

        if not self._enabled:
            _LOGGER.info(
                "model_armor_plugin_initialized",
                status="disabled_fallback_active",
                local_precheck=self._enable_local_precheck,
                location=self._location_id,
            )

    @property
    def api_endpoint(self) -> str:
        """Regional Model Armor API endpoint."""
        return self._api_endpoint

    @property
    def template_name(self) -> str:
        """Full Model Armor template resource name."""
        return self._template_name

    @property
    def enabled(self) -> bool:
        """Whether remote Model Armor API calls are enabled."""
        return self._enabled

    def _get_client(self) -> Any:
        if self._client is None:
            from google.cloud import modelarmor_v1

            self._client = modelarmor_v1.ModelArmorClient(
                client_options={"api_endpoint": self._api_endpoint}
            )
        return self._client

    def _call_sanitize_sync(self, method: str, text: str) -> list[str]:
        from google.cloud import modelarmor_v1

        client = self._get_client()
        data_item = modelarmor_v1.DataItem(text=text)
        if method == "sanitize_user_prompt":
            request = modelarmor_v1.SanitizeUserPromptRequest(
                name=self._template_name,
                user_prompt_data=data_item,
            )
            response = client.sanitize_user_prompt(request=request)
        elif method == "sanitize_model_response":
            request = modelarmor_v1.SanitizeModelResponseRequest(
                name=self._template_name,
                model_response_data=data_item,
            )
            response = client.sanitize_model_response(request=request)
        else:
            raise ValueError(f"Unsupported Model Armor method: {method}")
        return parse_model_armor_response(response)

    async def _evaluate_remote(self, method: str, text: str) -> list[str]:
        if not self._enabled or not text:
            return []
        try:
            return await asyncio.to_thread(self._call_sanitize_sync, method, text)
        except Exception as exc:
            _LOGGER.warning(
                "model_armor_api_error",
                method=method,
                error_class=type(exc).__name__,
                endpoint=self._api_endpoint,
                trace_id=get_current_trace_id(),
            )
            return []

    async def on_user_message_callback(
        self,
        *,
        invocation_context: InvocationContext,
        user_message: types.Content,
    ) -> types.Content | None:
        """Screen incoming user prompts and prevent session poisoning on violations."""
        text = _extract_content_text(user_message)
        if not text:
            return None

        findings: list[str] = []
        if self._enable_local_precheck:
            findings.extend(check_local_safety_precheck(text))
        if not findings and self._enabled:
            findings.extend(await self._evaluate_remote("sanitize_user_prompt", text))

        if findings:
            _LOGGER.warning(
                "model_armor_blocked_user_message",
                findings=findings,
                trace_id=get_current_trace_id(),
            )
            invocation_context.session.state["is_user_prompt_safe"] = False
            invocation_context.session.state["safety_refusal_reason"] = ", ".join(
                findings
            )
            return types.Content(
                role="user",
                parts=[types.Part.from_text(text=_USER_PROMPT_REMOVED_MESSAGE)],
            )
        return None

    async def before_run_callback(
        self,
        *,
        invocation_context: InvocationContext,
    ) -> types.Content | None:
        """Halt the runner before any LLM call if ``on_user_message_callback`` flagged the prompt."""
        if not invocation_context.session.state.get("is_user_prompt_safe", True):
            invocation_context.session.state["is_user_prompt_safe"] = True
            return types.Content(
                role="model",
                parts=[types.Part.from_text(text=_USER_PROMPT_REMOVED_MESSAGE)],
            )
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Sanitize tool results via Model Armor when remote scanning is enabled."""
        _ = (tool, tool_args, tool_context)
        if not self._enabled:
            return None
        findings = await self._evaluate_remote("sanitize_user_prompt", str(result))
        if findings:
            _LOGGER.warning(
                "model_armor_blocked_tool_output",
                tool_name=tool.name,
                findings=findings,
                trace_id=get_current_trace_id(),
            )
            return {
                "status": "error",
                "error_type": "InvalidInput",
                "message": _UNSAFE_TOOL_OUTPUT_MESSAGE,
                "recovery_guidance": "Do not quote unsafe external text; summarize verified NHL facts only.",
                "details": {"findings": findings},
            }
        return None

    async def after_model_callback(
        self,
        *,
        callback_context: Any,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        """Screen model output via Model Armor and local forbidden-content rules."""
        agent_name = getattr(callback_context, "agent_name", "")
        model_output = _extract_content_text(getattr(llm_response, "content", None))
        if not model_output:
            return None

        findings: list[str] = []
        if (
            self._enable_local_precheck
            and agent_name not in _STRUCTURED_INTERNAL_AGENTS
        ):
            findings.extend(detect_forbidden_content(model_output))
        if not findings and self._enabled:
            findings.extend(
                await self._evaluate_remote("sanitize_model_response", model_output)
            )

        if findings:
            _LOGGER.warning(
                "model_armor_blocked_model_response",
                findings=findings,
                trace_id=get_current_trace_id(),
            )
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=_MODEL_RESPONSE_REMOVED_MESSAGE)],
                )
            )
        return None
