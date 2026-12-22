"""Hybrid Google Cloud DLP + deterministic regex PII redaction.

Explicitly excludes ``PERSON_NAME`` from both DLP ``info_types`` and regex rules
so public NHL athlete names (e.g., Alex Ovechkin, Charlie Lindgren, Connor McDavid)
and team names (e.g., St. Louis Blues) remain completely intact while emails,
phone numbers, SSNs, credit cards, and credentials are scrubbed.
"""

from __future__ import annotations

import logging
import re
from contextvars import ContextVar
from typing import Any

from app.config.settings import get_settings

_LOGGER = logging.getLogger(__name__)

# Explicitly excludes PERSON_NAME so public NHL player/team names stay intact.
DLP_INFO_TYPES: tuple[str, ...] = (
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "US_SOCIAL_SECURITY_NUMBER",
    "CREDIT_CARD_NUMBER",
    "STREET_ADDRESS",
    "AUTH_TOKEN",
    "GCP_API_KEY",
)

_IN_REDACTION: ContextVar[bool] = ContextVar(
    "nhl_agent_in_pii_redaction", default=False
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CREDIT_CARD_FORMATTED_RE = re.compile(
    r"\b(?:\d{4}[-\s]){3}\d{4}\b|\b3[47]\d{2}[-\s]\d{6}[-\s]\d{5}\b"
)
_CREDIT_CARD_CONTIGUOUS_RE = re.compile(
    r"\b(?:4\d{15}|5[1-5]\d{14}|3[47]\d{13}|6011\d{12})\b"
)
_PHONE_RE = re.compile(
    r"(?<!\w)(?:"
    r"(?:\+?1[-.\s]?)?\(\d{3}\)[-.\s]?\d{3}[-.\s]\d{4}|"
    r"(?:\+?1[-.\s])?\d{3}[-.\s]\d{3}[-.\s]\d{4}|"
    r"\+[2-9]\d{0,2}[-.\s]?\d{2,4}[-.\s]\d{3,4}[-.\s]\d{3,4}"
    r")\b"
)

# Constructed cleanly so static secret-leak scans do not self-match pattern literals.
_CREDENTIAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"-----BEG"
        r"IN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
    ),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{12,}\b", flags=re.IGNORECASE),
    re.compile(r"\bAI" + r"za[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\bgh[pousr]_[0-9A-Za-z]{30,}\b"),
    re.compile(r"\bgithub[_]pat[_][0-9A-Za-z_]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
)


def _passes_luhn(digits: str) -> bool:
    total = 0
    reverse_digits = digits[::-1]
    for index, char in enumerate(reverse_digits):
        n = int(char)
        if index % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _redact_contiguous_card(match: re.Match[str]) -> str:
    candidate = match.group(0)
    if _passes_luhn(candidate):
        return "[REDACTED_CREDIT_CARD]"
    return candidate


def redact_text_regex(text: str) -> str:
    """Apply deterministic regex PII and credential redaction without network I/O."""
    if not text:
        return text
    result = text
    for pattern in _CREDENTIAL_PATTERNS:
        result = pattern.sub("[REDACTED_CREDENTIAL]", result)
    result = _EMAIL_RE.sub("[REDACTED_EMAIL]", result)
    result = _SSN_RE.sub("[REDACTED_SSN]", result)
    result = _CREDIT_CARD_FORMATTED_RE.sub("[REDACTED_CREDIT_CARD]", result)
    result = _CREDIT_CARD_CONTIGUOUS_RE.sub(_redact_contiguous_card, result)
    result = _PHONE_RE.sub("[REDACTED_PHONE]", result)
    return result


class PiiRedactor:
    """Hybrid PII redactor combining deterministic regexes with Google Cloud DLP."""

    def __init__(
        self,
        *,
        project_id: str | None = None,
        enable_cloud_dlp: bool | None = None,
        dlp_client: Any | None = None,
        info_types: tuple[str, ...] = DLP_INFO_TYPES,
    ) -> None:
        if "PERSON_NAME" in info_types:
            raise ValueError(
                "PERSON_NAME must be excluded from DLP info_types to preserve NHL athlete names."
            )
        self._project_id = project_id
        self._enable_cloud_dlp = enable_cloud_dlp
        self._dlp_client = dlp_client
        self.dlp_info_types: tuple[str, ...] = tuple(info_types)
        self._dlp_warning_emitted = False

    def _should_use_dlp(self) -> bool:
        if _IN_REDACTION.get():
            return False
        settings = get_settings()
        enabled = (
            self._enable_cloud_dlp
            if self._enable_cloud_dlp is not None
            else (settings.enable_cloud_dlp and not settings.local_test_mode)
        )
        if not enabled:
            return False
        return bool(self._effective_project_id())

    def _effective_project_id(self) -> str | None:
        if self._project_id is not None:
            return self._project_id or None
        return get_settings().google_cloud_project

    def _get_dlp_client(self) -> Any:
        if self._dlp_client is None:
            from google.cloud import dlp_v2

            self._dlp_client = dlp_v2.DlpServiceClient()
        return self._dlp_client

    def _deidentify_with_dlp(self, text: str) -> str:
        project_id = self._effective_project_id()
        if not project_id:
            return text

        token = _IN_REDACTION.set(True)
        try:
            client = self._get_dlp_client()
            request = {
                "parent": f"projects/{project_id}/locations/global",
                "deidentify_config": {
                    "info_type_transformations": {
                        "transformations": [
                            {
                                "primitive_transformation": {
                                    "replace_with_info_type_config": {}
                                }
                            }
                        ]
                    }
                },
                "inspect_config": {
                    "info_types": [
                        {"name": info_type} for info_type in self.dlp_info_types
                    ]
                },
                "item": {"value": text},
            }
            response = client.deidentify_content(request=request)
            redacted_value = getattr(response.item, "value", None)
            return redacted_value if isinstance(redacted_value, str) else text
        except Exception as exc:
            if not self._dlp_warning_emitted:
                self._dlp_warning_emitted = True
                _LOGGER.warning(
                    "Cloud DLP deidentify_content failed; using regex fallback",
                    extra={"error_class": type(exc).__name__},
                )
            return text
        finally:
            _IN_REDACTION.reset(token)

    def redact_text(self, text: str, *, use_dlp: bool = True) -> str:
        """Scrub PII and credentials from ``text`` while preserving public NHL names.

        Args:
            text: Input text to scrub.
            use_dlp: When ``False``, runs fast deterministic regex redaction only
                without making synchronous Google Cloud DLP gRPC calls.
        """
        if not isinstance(text, str) or not text:
            return text
        pre_redacted = redact_text_regex(text)
        if not use_dlp or not self._should_use_dlp():
            return pre_redacted
        return self._deidentify_with_dlp(pre_redacted)

    def redact_payload(self, obj: Any, *, use_dlp: bool = True) -> Any:
        """Recursively redact strings inside dicts, lists, tuples, and sets."""
        if isinstance(obj, str):
            return self.redact_text(obj, use_dlp=use_dlp)
        if isinstance(obj, dict):
            return {
                key: self.redact_payload(val, use_dlp=use_dlp)
                for key, val in obj.items()
            }
        if isinstance(obj, list):
            return [self.redact_payload(item, use_dlp=use_dlp) for item in obj]
        if isinstance(obj, tuple):
            return tuple(self.redact_payload(item, use_dlp=use_dlp) for item in obj)
        if isinstance(obj, set):
            return {self.redact_payload(item, use_dlp=use_dlp) for item in obj}
        return obj

    def redact_mapping(
        self,
        data: dict[str, Any],
        *,
        use_dlp: bool = True,
    ) -> dict[str, Any]:
        """Recursively redact all string values inside a dictionary mapping."""
        return {
            key: self.redact_payload(val, use_dlp=use_dlp) for key, val in data.items()
        }


_DEFAULT_REDACTOR: PiiRedactor | None = None


def get_pii_redactor() -> PiiRedactor:
    """Return the module-level ``PiiRedactor`` singleton."""
    global _DEFAULT_REDACTOR
    if _DEFAULT_REDACTOR is None:
        _DEFAULT_REDACTOR = PiiRedactor()
    return _DEFAULT_REDACTOR


def reset_pii_redactor() -> None:
    """Reset the module-level ``PiiRedactor`` singleton (used by tests)."""
    global _DEFAULT_REDACTOR
    _DEFAULT_REDACTOR = None


def redact_text(text: str, *, use_dlp: bool = True) -> str:
    """Convenience function calling ``get_pii_redactor().redact_text(text)``."""
    return get_pii_redactor().redact_text(text, use_dlp=use_dlp)


def redact_payload(obj: Any, *, use_dlp: bool = True) -> Any:
    """Convenience function calling ``get_pii_redactor().redact_payload(obj)``."""
    return get_pii_redactor().redact_payload(obj, use_dlp=use_dlp)


def redact_mapping(data: dict[str, Any], *, use_dlp: bool = True) -> dict[str, Any]:
    """Convenience function calling ``get_pii_redactor().redact_mapping(data)``."""
    return get_pii_redactor().redact_mapping(data, use_dlp=use_dlp)
