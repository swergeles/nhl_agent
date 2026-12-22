"""Unit tests for timezone conversion, TV broadcast bucketing, templates, paths, and sentence validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.formatting import (
    NHL_TEAMS,
    build_location_str,
    build_team_full_name,
    count_sentences,
    detect_forbidden_content,
    format_broadcasts,
    format_et_date,
    format_et_time,
    format_next_game_summary,
    get_output_filenames,
    get_output_paths,
    has_forbidden_content,
    parse_utc_to_et,
    render_game_day_full,
    render_game_day_header,
    render_off_day_text,
    resolve_team_names,
    split_sentences,
    validate_blurb_constraints,
)


class TestTimezoneFormatting:
    """Verify UTC -> America/New_York conversion across EST/EDT and date rollbacks."""

    @pytest.mark.parametrize(
        ("utc_iso", "expected_date", "expected_time", "expected_iso_day"),
        [
            # Winter (EST, UTC-5): afternoon game with single-digit hour (no leading zero)
            ("2026-12-21T19:00:00Z", "Mon. Dec. 21", "2:00 PM ET", "2026-12-21"),
            # Late-night UTC game that rolls back to previous calendar day in ET
            ("2026-12-27T01:00:00Z", "Sat. Dec. 26", "8:00 PM ET", "2026-12-26"),
            # Midnight UTC -> 7:00 PM ET previous day
            ("2026-12-29T00:00:00Z", "Mon. Dec. 28", "7:00 PM ET", "2026-12-28"),
            # Summer / playoffs (EDT, UTC-4) verifying DST offset
            ("2026-06-15T23:30:00Z", "Mon. Jun. 15", "7:30 PM ET", "2026-06-15"),
            # Before spring DST transition (2026-03-08 02:00 EST -> 03:00 EDT)
            ("2026-03-08T06:30:00Z", "Sun. Mar. 08", "1:30 AM ET", "2026-03-08"),
            # Immediately after spring DST transition (EDT, UTC-4)
            ("2026-03-08T07:30:00Z", "Sun. Mar. 08", "3:30 AM ET", "2026-03-08"),
        ],
    )
    def test_utc_to_et_date_and_time(
        self,
        utc_iso: str,
        expected_date: str,
        expected_time: str,
        expected_iso_day: str,
    ) -> None:
        dt_et = parse_utc_to_et(utc_iso)
        assert dt_et.strftime("%Y-%m-%d") == expected_iso_day
        assert format_et_date(dt_et) == expected_date
        assert format_et_time(dt_et) == expected_time
        assert not format_et_time(dt_et).startswith("0")


class TestBroadcastFormatting:
    """Verify every TV broadcast bucket, priority order, deduplication, and prefix rule."""

    @pytest.mark.parametrize(
        ("networks", "expected"),
        [
            # Local WSH deduplicated once even when both MNMT and MNMT2 appear
            (["MNMT"], "TV: ESPN+/Hulu (Monumental)"),
            (["MNMT", "MNMT2"], "TV: ESPN+/Hulu (Monumental)"),
            (["MNMT2", "MNMT", "MNMT"], "TV: ESPN+/Hulu (Monumental)"),
            # National-only -> National TV: prefix
            (["TNT", "NHLN"], "National TV: TNT, NHL Network"),
            (["NHLN", "NHL Network"], "National TV: NHL Network"),
            (["ESPN", "ABC", "HBO MAX"], "National TV: ESPN, ABC, HBO MAX"),
            # Streaming-only -> Streaming only: prefix
            (["ESPN+", "Hulu"], "Streaming only: ESPN+, Hulu"),
            (["ESPN+"], "Streaming only: ESPN+"),
            # Mixed local + national + streaming -> strict priority order 1 -> 3 -> 4
            (
                ["ESPN+", "NHLN", "MNMT"],
                "TV: ESPN+/Hulu (Monumental), NHL Network, ESPN+",
            ),
            # Regional opponents mapped & deduplicated cleanly
            (["MSGSN", "MSG+", "MSG-B"], "TV: MSG"),
            (["NESN+", "NESN"], "TV: NESN"),
            (
                ["ESPN+", "NESN+", "MNMT2", "NHLN", "MSGSN"],
                "TV: ESPN+/Hulu (Monumental), NESN, MSG, NHL Network, ESPN+",
            ),
            # Unbucketed fallback preserves unique order with TV: prefix
            (["SN+", "TVAS", "SN+"], "TV: SN+, TVAS"),
            # Empty or whitespace-only list
            ([], "TV: Check local listings"),
            (["", "   "], "TV: Check local listings"),
        ],
    )
    def test_format_broadcasts_matrix(self, networks: list[str], expected: str) -> None:
        assert format_broadcasts(networks) == expected


class TestTemplatesAndOutputPaths:
    """Verify exact game-day headers, off-day notices, 32-team fallback, and output paths."""

    def test_exact_wsh_game_day_header_and_full_format(self) -> None:
        header = render_game_day_header(
            team_common_name="Capitals",
            formatted_date="Mon. Dec. 21",
            tv_line="TV: ESPN+/Hulu (Monumental), NHL Network, ESPN+",
            formatted_time="2:00 PM ET",
            location_str=build_location_str(False, "Toronto Maple Leafs"),
        )
        expected_header = (
            "Today's Capitals Game:\n"
            "Mon. Dec. 21\n"
            " TV: ESPN+/Hulu (Monumental), NHL Network, ESPN+\n"
            " Time: 2:00 PM ET\n"
            " Away @ Toronto Maple Leafs"
        )
        assert header == expected_header

        blurb = (
            "Washington visits Toronto looking to extend its recent point streak. "
            "Alex Ovechkin leads the club in goals while Charlie Lindgren posts a .921 save percentage. "
            "Watch special teams closely in this afternoon matchup."
        )
        full = render_game_day_full(header, blurb)
        assert full == f"{expected_header}\n\n{blurb}"

    def test_non_wsh_game_day_header_home_format(self) -> None:
        header = render_game_day_header(
            team_common_name="Maple Leafs",
            formatted_date="Mon. Dec. 21",
            tv_line="National TV: TNT, NHL Network",
            formatted_time="7:00 PM ET",
            location_str=build_location_str(True, "Washington Capitals"),
        )
        expected = (
            "Today's Maple Leafs Game:\n"
            "Mon. Dec. 21\n"
            " National TV: TNT, NHL Network\n"
            " Time: 7:00 PM ET\n"
            " Home vs Washington Capitals"
        )
        assert header == expected

    def test_exact_off_day_format_with_and_without_next_game(self) -> None:
        next_summary = format_next_game_summary(
            start_time_utc="2026-12-27T01:00:00Z",
            is_home=True,
            opponent_full_name="Columbus Blue Jackets",
        )
        assert (
            next_summary == "Sat. Dec. 26 at 8:00 PM ET (Home vs Columbus Blue Jackets)"
        )

        with_next = render_off_day_text("Washington Capitals", next_summary)
        assert with_next == (
            "No Washington Capitals game scheduled for today, unfortunately.\n"
            "Next game: Sat. Dec. 26 at 8:00 PM ET (Home vs Columbus Blue Jackets)"
        )

        without_next = render_off_day_text("Washington Capitals", None)
        assert (
            without_next
            == "No Washington Capitals game scheduled for today, unfortunately."
        )
        assert "Next game:" not in without_next

    def test_32_team_lookup_and_name_resolution(self) -> None:
        assert len(NHL_TEAMS) == 32
        assert resolve_team_names("wsh") == ("Capitals", "Washington Capitals")
        assert resolve_team_names("TOR") == ("Maple Leafs", "Toronto Maple Leafs")
        assert resolve_team_names("UTA") == ("Mammoth", "Utah Mammoth")
        # Avoid duplicating placeName if commonName already starts with placeName
        assert (
            build_team_full_name("Toronto", "Toronto Maple Leafs", "TOR")
            == "Toronto Maple Leafs"
        )
        assert (
            build_team_full_name("Columbus", "Blue Jackets", "CBJ")
            == "Columbus Blue Jackets"
        )
        assert build_team_full_name(None, None, "WSH") == "Washington Capitals"

    def test_output_filenames_and_paths(self) -> None:
        assert get_output_filenames("WSH", "2026-12-21", True) == (
            "todays_caps_game.txt",
            "2026-12-21_WSH.txt",
        )
        assert get_output_filenames("WSH", "2026-12-22", False) == (
            "todays_caps_game.txt",
            None,
        )
        assert get_output_filenames("TOR", "2026-12-21", True) == (
            "todays_tor_game.txt",
            "2026-12-21_TOR.txt",
        )

        wsh_primary, wsh_archive = get_output_paths("WSH", "2026-12-21", True)
        assert wsh_primary == Path("games_texts/todays_caps_game.txt")
        assert wsh_archive == Path("games_texts/archive/2026-12-21_WSH.txt")

        tor_primary, tor_archive = get_output_paths("tor", "2026-12-21", False)
        assert tor_primary == Path("games_texts/todays_tor_game.txt")
        assert tor_archive is None


class TestSentenceSplitterAndBlurbConstraints:
    """Verify hockey-aware sentence splitting, 3-5 bounds, and forbidden content rules."""

    @pytest.mark.parametrize(
        ("text", "expected_count"),
        [
            (
                "Washington vs. St. Louis opens Dec. 21 at 7:00 p.m. in D.C. with No. 8 leading the way.",
                1,
            ),
            (
                "T.J. Oshie and teammates (Smith et al.) faced a goalie carrying a .921 save percentage and 2.45 GAA.",
                1,
            ),
            (
                "Washington visits St. Louis on Dec. 21 at 7:00 p.m. ET. "
                "Charlie Lindgren holds a .921 save percentage and 2.45 GAA across his last five starts. "
                "No. 8 Alex Ovechkin enters with goals in three straight games against Western opponents.",
                3,
            ),
            (
                "First sentence in D.C. vs. Toronto. "
                "Second sentence cites T.J. Miller et al. with a 2.45 mark. "
                "Third sentence highlights a .921 save rate. "
                "Fourth sentence previews 7:00 p.m. special teams.",
                4,
            ),
        ],
    )
    def test_sentence_splitter_handles_abbreviations_and_decimals(
        self, text: str, expected_count: int
    ) -> None:
        sentences = split_sentences(text)
        assert len(sentences) == expected_count
        assert count_sentences(text) == expected_count

    @pytest.mark.parametrize("num_sentences", [3, 4, 5])
    def test_three_to_five_sentences_passes(self, num_sentences: int) -> None:
        blurb = " ".join(
            f"Verified Capitals storyline number {idx} highlights a .921 save rate."
            for idx in range(1, num_sentences + 1)
        )
        assert validate_blurb_constraints(blurb) == []

    @pytest.mark.parametrize("num_sentences", [0, 1, 2, 6])
    def test_outside_three_to_five_sentences_fails(self, num_sentences: int) -> None:
        blurb = " ".join(
            f"Capitals note {idx} tracks recent five-on-five form."
            for idx in range(1, num_sentences + 1)
        )
        violations = validate_blurb_constraints(blurb)
        assert violations
        if num_sentences == 0:
            assert any("empty" in v.lower() for v in violations)
        else:
            assert any("between 3 and 5" in v for v in violations)

    @pytest.mark.parametrize(
        "forbidden_phrase",
        [
            "betting odds",
            "gambling",
            "moneyline",
            "over/under",
            "puck line",
            "sportsbook",
            "trade rumor",
            "unconfirmed injury",
        ],
    )
    def test_forbidden_content_detected(self, forbidden_phrase: str) -> None:
        blurb = (
            "Washington visits Toronto in a key Eastern Conference matchup. "
            f"Fans should avoid {forbidden_phrase} chatter before puck drop. "
            "Special teams and goaltending remain the main focus tonight."
        )
        assert has_forbidden_content(blurb) is True
        findings = detect_forbidden_content(blurb)
        assert len(findings) >= 1
        violations = validate_blurb_constraints(blurb)
        assert len(violations) >= 1

    def test_clean_hockey_prose_has_no_forbidden_content(self) -> None:
        blurb = (
            "Washington visits Toronto holding a 7-2-1 record over its last ten outings. "
            "Alex Ovechkin brings a four-game point streak while Charlie Lindgren sits at 2.45 GAA and .921 SV%. "
            "Watch whether the Capitals power play can solve Toronto's penalty kill early."
        )
        assert has_forbidden_content(blurb) is False
        assert validate_blurb_constraints(blurb) == []
