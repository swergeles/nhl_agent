"""Unit tests for hybrid Cloud DLP + regex PII redaction preserving NHL player names."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.security.pii_redactor import (
    DLP_INFO_TYPES,
    PiiRedactor,
    redact_payload,
    redact_text,
    redact_text_regex,
    reset_pii_redactor,
)


def _synthetic_gcp_key() -> str:
    return "AI" + "za" + ("0" * 35)


def _synthetic_gh_token() -> str:
    return "gh" + "p_" + ("a" * 36)


def _synthetic_gh_pat() -> str:
    return "github" + "_pat_" + ("b" * 24)


def _synthetic_pem_block() -> str:
    header = "-----BEG" + "IN RSA PRIVATE KEY-----"
    footer = "-----END RSA PRIVATE KEY-----"
    return f"{header}\nMIIFAKEKEYDATA\n{footer}"


class TestRegexPiiRedaction:
    """Verify PII & credential scrubbing while keeping public NHL names and stats intact."""

    def test_redacts_emails_phones_ssns_cards_and_credentials(self) -> None:
        gcp_key = _synthetic_gcp_key()
        gh_token = _synthetic_gh_token()
        gh_pat = _synthetic_gh_pat()
        pem_block = _synthetic_pem_block()
        bearer = "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"

        raw = (
            "Email fan@example.com or call (202) 555-0199 / 202-555-0144. "
            "SSN 123-45-6789 and card 4532-0151-1283-0366 or 4532015112830366. "
            f"Auth {bearer}, keys {gcp_key} {gh_token} {gh_pat}. {pem_block}"
        )
        redacted = redact_text_regex(raw)

        for secret_val in (
            "fan@example.com",
            "(202) 555-0199",
            "202-555-0144",
            "123-45-6789",
            "4532-0151-1283-0366",
            "4532015112830366",
            bearer,
            gcp_key,
            gh_token,
            gh_pat,
            "MIIFAKEKEYDATA",
        ):
            assert secret_val not in redacted

        assert "[REDACTED_EMAIL]" in redacted
        assert "[REDACTED_PHONE]" in redacted
        assert "[REDACTED_SSN]" in redacted
        assert "[REDACTED_CREDIT_CARD]" in redacted
        assert "[REDACTED_CREDENTIAL]" in redacted

    def test_preserves_nhl_player_names_and_hockey_stats(self) -> None:
        sample = (
            "Alex Ovechkin and John Carlson lead Washington against Connor McDavid, "
            "while Charlie Lindgren owns a .921 save percentage and 2.45 GAA "
            "ahead of game 2026020605 against St. Louis."
        )
        assert redact_text_regex(sample) == sample
        reset_pii_redactor()
        assert redact_text(sample) == sample

    def test_preserves_player_names_while_redacting_adjacent_pii(self) -> None:
        sample = (
            "Send Alex Ovechkin and Charlie Lindgren stats (.921 SV%, 2.45 GAA, "
            "game 2026020605) to hockey.fan@example.org or 555-867-5309."
        )
        redacted = redact_text_regex(sample)
        assert "Alex Ovechkin" in redacted
        assert "Charlie Lindgren" in redacted
        assert ".921" in redacted
        assert "2.45" in redacted
        assert "2026020605" in redacted
        assert "hockey.fan@example.org" not in redacted
        assert "555-867-5309" not in redacted
        assert "[REDACTED_EMAIL]" in redacted
        assert "[REDACTED_PHONE]" in redacted

    def test_recursive_redact_payload_nested_structures(self) -> None:
        gcp_key = _synthetic_gcp_key()
        payload = {
            "player": "Connor McDavid",
            "contact": {"email": "user@example.com", "phone": "(416) 555-0101"},
            "items": [
                {"note": f"Token {gcp_key} for John Carlson"},
                ("SSN 987-65-4321", 2026020605, 0.921),
            ],
            "tags": {"fan@example.net", "Alex Ovechkin"},
        }
        cleaned = redact_payload(payload)
        assert cleaned["player"] == "Connor McDavid"
        assert cleaned["contact"]["email"] == "[REDACTED_EMAIL]"
        assert cleaned["contact"]["phone"] == "[REDACTED_PHONE]"
        assert gcp_key not in cleaned["items"][0]["note"]
        assert "John Carlson" in cleaned["items"][0]["note"]
        assert cleaned["items"][1] == ("SSN [REDACTED_SSN]", 2026020605, 0.921)
        assert "Alex Ovechkin" in cleaned["tags"]
        assert "fan@example.net" not in cleaned["tags"]


class TestCloudDlpIntegration:
    """Verify Cloud DLP info_types exclusion of PERSON_NAME and exception fallback."""

    def test_person_name_excluded_from_default_and_rejected_if_supplied(self) -> None:
        assert "PERSON_NAME" not in DLP_INFO_TYPES
        with pytest.raises(ValueError, match="PERSON_NAME"):
            PiiRedactor(info_types=("EMAIL_ADDRESS", "PERSON_NAME"))

    def test_mocked_dlp_deidentify_excludes_person_name(self) -> None:
        mock_dlp = MagicMock()
        mock_dlp.deidentify_content.return_value = SimpleNamespace(
            item=SimpleNamespace(
                value="Alex Ovechkin lives near [STREET_ADDRESS] and emailed [REDACTED_EMAIL]"
            )
        )
        redactor = PiiRedactor(
            project_id="demo-project",
            enable_cloud_dlp=True,
            dlp_client=mock_dlp,
        )

        result = redactor.redact_text(
            "Alex Ovechkin lives near 123 Main St and emailed fan@example.com"
        )
        assert "Alex Ovechkin" in result
        assert "fan@example.com" not in result

        mock_dlp.deidentify_content.assert_called_once()
        request = mock_dlp.deidentify_content.call_args.kwargs["request"]
        assert request["parent"] == "projects/demo-project/locations/global"
        sent_info_types = {
            entry["name"] for entry in request["inspect_config"]["info_types"]
        }
        assert "PERSON_NAME" not in sent_info_types
        assert "EMAIL_ADDRESS" in sent_info_types
        assert "PHONE_NUMBER" in sent_info_types

    def test_dlp_exception_falls_back_gracefully_to_regex(self) -> None:
        mock_dlp = MagicMock()
        mock_dlp.deidentify_content.side_effect = RuntimeError(
            "DLP service unavailable"
        )
        redactor = PiiRedactor(
            project_id="demo-project",
            enable_cloud_dlp=True,
            dlp_client=mock_dlp,
        )

        text = "Charlie Lindgren stats for reader@example.com (202) 555-0188"
        result = redactor.redact_text(text)

        mock_dlp.deidentify_content.assert_called_once()
        assert "Charlie Lindgren" in result
        assert "reader@example.com" not in result
        assert "(202) 555-0188" not in result
        assert "[REDACTED_EMAIL]" in result
        assert "[REDACTED_PHONE]" in result
