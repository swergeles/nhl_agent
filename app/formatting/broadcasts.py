"""Deterministic NHL TV and streaming broadcast bucketing and formatting."""

from __future__ import annotations

from collections.abc import Sequence

LOCAL_WSH: frozenset[str] = frozenset({"MNMT", "MNMT2"})
REGIONAL_OPPONENTS: frozenset[str] = frozenset(
    {"MSG", "MSG+", "MSG-B", "MSGSN", "NESN", "NESN+"}
)
NATIONAL_NETWORKS: frozenset[str] = frozenset(
    {"TNT", "ESPN", "ABC", "NHLN", "NHL Network", "HBO MAX"}
)
STREAMING_PLATFORMS: frozenset[str] = frozenset({"ESPN+", "Hulu"})

DISPLAY_NAMES: dict[str, str] = {
    "NHLN": "NHL Network",
    "MNMT": "Monumental",
    "MNMT2": "Monumental",
    "MSGSN": "MSG",
    "MSG+": "MSG",
    "MSG-B": "MSG",
    "NESN+": "NESN",
}

_MONUMENTAL_DISPLAY = "ESPN+/Hulu (Monumental)"


def _dedupe_preserving_order(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        cleaned = item.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned)
    return result


def format_broadcasts(networks: Sequence[str], *, team_abbrev: str = "WSH") -> str:
    """Format NHL TV/streaming networks using exact bucket priority and prefixes.

    Priority order (deduplicated by display name):
      1. ``LOCAL_WSH`` (``MNMT``/``MNMT2``) -> ``"ESPN+/Hulu (Monumental)"`` once.
      2. ``REGIONAL_OPPONENTS`` -> mapped display name.
      3. ``NATIONAL_NETWORKS`` -> mapped display name.
      4. ``STREAMING_PLATFORMS`` -> mapped display name.

    Prefix rules:
      - National only -> ``National TV: <channels>``
      - Streaming only -> ``Streaming only: <channels>``
      - Any other bucket match -> ``TV: <channels>``
      - Unbucketed networks -> ``TV: <mapped unique networks>``
      - Empty input -> ``TV: Check local listings``
    """
    _ = team_abbrev  # Reserved for caller clarity; bucket rules follow global spec.
    unique_inputs = _dedupe_preserving_order(networks)
    if not unique_inputs:
        return "TV: Check local listings"

    out_channels: list[str] = []
    seen_display: set[str] = set()

    has_local = False
    has_regional = False
    has_national = False
    has_streaming = False

    def _append_unique(label: str) -> None:
        if label not in seen_display:
            seen_display.add(label)
            out_channels.append(label)

    # Bucket 1: Local Washington broadcast (Monumental)
    for net in unique_inputs:
        if net in LOCAL_WSH:
            has_local = True
            _append_unique(_MONUMENTAL_DISPLAY)

    # Bucket 2: Regional opponent broadcasts
    for net in unique_inputs:
        if net in REGIONAL_OPPONENTS:
            has_regional = True
            _append_unique(DISPLAY_NAMES.get(net, net))

    # Bucket 3: National networks
    for net in unique_inputs:
        if net in NATIONAL_NETWORKS:
            has_national = True
            _append_unique(DISPLAY_NAMES.get(net, net))

    # Bucket 4: Streaming platforms
    for net in unique_inputs:
        if net in STREAMING_PLATFORMS:
            has_streaming = True
            _append_unique(DISPLAY_NAMES.get(net, net))

    if out_channels:
        channels_joined = ", ".join(out_channels)
        if has_national and not (has_local or has_regional or has_streaming):
            return f"National TV: {channels_joined}"
        if has_streaming and not (has_local or has_regional or has_national):
            return f"Streaming only: {channels_joined}"
        return f"TV: {channels_joined}"

    fallback_unique = _dedupe_preserving_order(
        [DISPLAY_NAMES.get(net, net) for net in unique_inputs]
    )
    return f"TV: {', '.join(fallback_unique)}"
