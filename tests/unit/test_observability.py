"""Unit tests for structured Cloud Logging, OTel trace correlation, and zero bare print()."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider as SDKTracerProvider

from app.observability.logging import configure_logging, get_logger
from app.observability.tracing import (
    ZERO_SPAN_ID,
    ZERO_TRACE_ID,
    configure_tracing,
    get_current_trace_context,
    get_current_trace_id,
    get_tracer,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_DIR = REPO_ROOT / "app"


def _synthetic_api_key() -> str:
    return "AI" + "za" + ("9" * 35)


class TestStructuredLoggingAndTracing:
    """Verify Cloud Logging JSON schema, OTel trace injection, and automatic PII redaction."""

    def test_json_log_contains_cloud_logging_and_otel_fields_in_active_span(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        configure_tracing(service_name="nhl-test-service", enable_gcp_export=False)
        configure_logging(level="INFO", force=True)
        logger = get_logger("tests.observability")
        tracer = get_tracer("tests.observability")

        with tracer.start_as_current_span("pregame_blurb_span"):
            active_trace_id, active_span_id = get_current_trace_context()
            assert active_trace_id != ZERO_TRACE_ID
            assert active_span_id != ZERO_SPAN_ID
            assert get_current_trace_id() == active_trace_id
            logger.info(
                "generated_pregame_blurb", team_abbrev="WSH", game_id=2026020585
            )

        out = capsys.readouterr().out.strip()
        lines = [line for line in out.splitlines() if line.strip()]
        assert lines, "Expected structured JSON log output on stdout"

        record = json.loads(lines[-1])
        assert record["severity"] == "INFO"
        assert record["message"] == "generated_pregame_blurb"
        assert "timestamp" in record
        assert record["trace_id"] == active_trace_id
        assert record["span_id"] == active_span_id
        assert (
            record["logging.googleapis.com/trace"]
            == f"projects/test-project/traces/{active_trace_id}"
        )
        assert record["logging.googleapis.com/spanId"] == active_span_id
        assert record["team_abbrev"] == "WSH"
        assert record["game_id"] == 2026020585

    def test_outside_span_returns_zero_trace_context(self) -> None:
        trace_id, span_id = get_current_trace_context()
        assert trace_id == ZERO_TRACE_ID
        assert span_id == ZERO_SPAN_ID

    def test_logger_redacts_pii_while_preserving_nhl_player_names(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        configure_logging(level="INFO", force=True)
        logger = get_logger("tests.observability.pii")
        synthetic_key = _synthetic_api_key()

        logger.info(
            "User fan@example.com asked about Alex Ovechkin",
            player="Charlie Lindgren",
            user_phone="(202) 555-0177",
            credential=synthetic_key,
        )

        raw_out = capsys.readouterr().out.strip()
        record = json.loads(raw_out.splitlines()[-1])

        assert "Alex Ovechkin" in record["message"]
        assert "fan@example.com" not in record["message"]
        assert "[REDACTED_EMAIL]" in record["message"]
        assert record["player"] == "Charlie Lindgren"
        assert "(202) 555-0177" not in record["user_phone"]
        assert "[REDACTED_PHONE]" in record["user_phone"]
        assert synthetic_key not in record["credential"]
        assert "[REDACTED_CREDENTIAL]" in record["credential"]

    def test_single_provider_guard_preserves_existing_sdk_tracer_provider(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        existing_provider = SDKTracerProvider()
        set_calls: list[object] = []

        monkeypatch.setattr(trace, "get_tracer_provider", lambda: existing_provider)
        monkeypatch.setattr(
            trace,
            "set_tracer_provider",
            lambda provider: set_calls.append(provider),
        )

        returned = configure_tracing(
            service_name="should-not-overwrite",
            enable_gcp_export=False,
        )
        assert returned is existing_provider
        assert set_calls == []


class TestNoBarePrintInApp:
    """AST static check enforcing structured logging (zero bare print() calls in app/)."""

    def test_zero_bare_print_calls_in_app_package(self) -> None:
        violations: list[str] = []
        py_files = sorted(APP_DIR.rglob("*.py"))
        assert py_files, f"No Python files found under {APP_DIR}"

        for py_file in py_files:
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(py_file))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "print"
                ):
                    rel_path = py_file.relative_to(REPO_ROOT)
                    violations.append(f"{rel_path}:{node.lineno}")

        assert violations == [], f"Bare print() calls found in app/: {violations}"
