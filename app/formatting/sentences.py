"""Deterministic hockey-aware sentence splitter and blurb policy validator."""

from __future__ import annotations

import re

_DOT_PLACEHOLDER = "\u2400"

# Abbreviations whose trailing period should not split a sentence.
_ABBREV_PATTERN = re.compile(
    r"\b(?:"
    r"vs|v|st|jr|sr|dr|mr|mrs|ms|no|"
    r"mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun|"
    r"jan|feb|mar|apr|aug|sep|sept|oct|nov|dec"
    r")\.",
    flags=re.IGNORECASE,
)

# Abbreviations that may legally terminate a sentence when followed by a capitalized
# sentence starter (except timezone tokens after a.m./p.m.).
_TERMINAL_CAPABLE_ABBREV_PATTERN = re.compile(
    r"\b(?:a\.m\.|p\.m\.|u\.s\.|d\.c\.|o\.t\.|et\s+al\.)",
    flags=re.IGNORECASE,
)

_TIMEZONE_TOKENS: frozenset[str] = frozenset(
    {
        "ET",
        "EST",
        "EDT",
        "CT",
        "CST",
        "CDT",
        "MT",
        "MST",
        "MDT",
        "PT",
        "PST",
        "PDT",
        "UTC",
    }
)

_NEXT_TOKEN_PATTERN = re.compile(r"""["')\]]*\s+([A-Za-z]+)""")

# Multi-letter uppercase player initials (e.g. T.J., J.T., P.K.)
_INITIALS_PATTERN = re.compile(r"\b(?:[A-Z]\.){2,}")

# Mid-sentence ellipsis followed by whitespace and a lowercase continuation
_MID_SENTENCE_ELLIPSIS_PATTERN = re.compile(r"\.{3}(?=\s+[a-z])")

# Decimal numbers (2.45, 0.849) and leading-dot stats (.921)
_DECIMAL_PATTERN = re.compile(r"(?<=\d)\.(?=\d)|(?<!\w)\.(?=\d)")

_SENTENCE_SPLIT_PATTERN = re.compile(r"(?<=[.!?])(?:[\"')\]])*\s+")

# Forbidden gambling/betting/odds/unverified-rumor patterns
_FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "betting_or_gambling_content",
        re.compile(
            r"\b(?:"
            r"moneyline|money\s+line|puck\s+line|over\s*[/\-]\s*under|"
            r"o/u\s+\d+(?:\.\d+)?|parlay|"
            r"sportsbook|betting\s+odds|wager|place\s+a\s+bet|gamble|gambling|"
            r"fanduel|draftkings|betmgm|caesars\s+sportsbook|point\s+spread|"
            r"best\s+bet|lock\s+of\s+the\s+(?:day|night)"
            r")\b",
            flags=re.IGNORECASE,
        ),
    ),
    (
        "american_betting_odds",
        re.compile(r"(?<![\w$])[+-][1-9]\d{2,3}\b"),
    ),
    (
        "unverified_rumor_or_speculation",
        re.compile(
            r"\b(?:"
            r"trade\s+rumor|trade\s+rumors|rumored\s+to\s+be\s+traded|"
            r"insider\s+reports\s+a\s+trade|unconfirmed\s+injury"
            r")\b",
            flags=re.IGNORECASE,
        ),
    ),
)


def _protect_non_terminal_dots(text: str) -> str:
    def _replace_dots(match: re.Match[str]) -> str:
        return match.group(0).replace(".", _DOT_PLACEHOLDER)

    def _replace_terminal_capable(match: re.Match[str]) -> str:
        token = match.group(0)
        after = match.string[match.end() :]
        next_match = _NEXT_TOKEN_PATTERN.match(after)
        if next_match:
            next_word = next_match.group(1)
            is_am_pm = token.lower() in {"a.m.", "p.m."}
            if next_word[0].isupper() and not (
                is_am_pm and next_word.upper() in _TIMEZONE_TOKENS
            ):
                # Protect internal dots only; preserve trailing period as sentence end.
                return token[:-1].replace(".", _DOT_PLACEHOLDER) + "."
        return token.replace(".", _DOT_PLACEHOLDER)

    protected = _MID_SENTENCE_ELLIPSIS_PATTERN.sub(_DOT_PLACEHOLDER * 3, text)
    protected = _TERMINAL_CAPABLE_ABBREV_PATTERN.sub(
        _replace_terminal_capable, protected
    )
    protected = _INITIALS_PATTERN.sub(_replace_dots, protected)
    protected = _DECIMAL_PATTERN.sub(_DOT_PLACEHOLDER, protected)
    protected = _ABBREV_PATTERN.sub(_replace_dots, protected)
    return protected


def split_sentences(text: str) -> list[str]:
    """Deterministically split prose into sentences while preserving hockey abbreviations and decimals."""
    if not text or not text.strip():
        return []
    collapsed = " ".join(text.strip().split())
    protected = _protect_non_terminal_dots(collapsed)
    raw_parts = _SENTENCE_SPLIT_PATTERN.split(protected)
    sentences = [
        part.replace(_DOT_PLACEHOLDER, ".").strip()
        for part in raw_parts
        if part.strip()
    ]
    return sentences


def count_sentences(text: str) -> int:
    """Return the deterministic sentence count of ``text``."""
    return len(split_sentences(text))


def detect_forbidden_content(text: str) -> list[str]:
    """Return a list of forbidden-policy categories detected in ``text``."""
    if not text:
        return []
    findings: list[str] = []
    for label, pattern in _FORBIDDEN_PATTERNS:
        match = pattern.search(text)
        if match:
            findings.append(f"{label}: matched {match.group(0)!r}")
    return findings


def has_forbidden_content(text: str) -> bool:
    """Return ``True`` if any forbidden betting/rumor pattern is found."""
    return bool(detect_forbidden_content(text))


def validate_blurb_constraints(
    blurb: str,
    *,
    min_sentences: int = 3,
    max_sentences: int = 5,
) -> list[str]:
    """Validate blurb sentence count (3-5) and absence of forbidden content.

    Returns an empty list when valid, or concrete violation descriptions.
    """
    violations: list[str] = []
    cleaned = (blurb or "").strip()
    if not cleaned:
        return ["Blurb text is empty."]

    sentence_count = count_sentences(cleaned)
    if sentence_count < min_sentences or sentence_count > max_sentences:
        violations.append(
            f"Blurb must contain between {min_sentences} and {max_sentences} sentences "
            f"(found {sentence_count})."
        )

    violations.extend(detect_forbidden_content(cleaned))
    return violations


validate_blurb_format = validate_blurb_constraints
