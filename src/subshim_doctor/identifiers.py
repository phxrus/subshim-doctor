"""Identifier normalization and provider prefix parsing per ADR-0002."""

from __future__ import annotations

from collections.abc import Iterable


def normalize_isrc(value: object) -> str | None:
    """Trim and uppercase a single ISRC; empty values become None."""

    if not isinstance(value, str):
        return None
    normalized = value.strip().upper()
    return normalized or None


def normalize_isrc_values(value: object) -> frozenset[str]:
    """Normalize a local ISRC array (or single string) into a set."""

    raw_values: Iterable[object]
    if value is None:
        return frozenset()
    if isinstance(value, str):
        raw_values = (value,)
    elif isinstance(value, (list, tuple, set, frozenset)):
        raw_values = value
    else:
        return frozenset()
    result: set[str] = set()
    for item in raw_values:
        normalized = normalize_isrc(item)
        if normalized is not None:
            result.add(normalized)
    return frozenset(result)


def normalize_mbid(value: object) -> str | None:
    """Trim and casefold a MusicBrainz recording ID; empty values become None."""

    if not isinstance(value, str):
        return None
    normalized = value.strip().casefold()
    return normalized or None


def provider_prefix(subshim_id: str) -> str:
    """Extract the provider prefix from ``<provider>:<kind>:<external>``."""

    prefix, separator, _rest = subshim_id.partition(":")
    cleaned = prefix.strip()
    if separator and cleaned:
        return cleaned
    return "unknown"
