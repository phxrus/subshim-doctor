"""Subshim candidate discovery via read-only ``search3`` per ADR-0003."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import cast

from .http import HttpTransport, RateLimiter, RequestFailure, get_with_retries
from .identifiers import normalize_isrc, normalize_mbid, provider_prefix
from .subsonic import (
    SubsonicAuthError,
    SubsonicError,
    SubsonicProtocolError,
    parse_subsonic_response,
    subsonic_params,
)

_SEARCH_SONG_COUNT = 10
_SEARCH_SONG_OFFSET = 0


class SubshimError(Exception):
    """A per-track Subshim search failure (isolated, not fatal)."""

    def __init__(self, message: str, *, category: str = "subshim error") -> None:
        super().__init__(message)
        self.category = category


class SubshimAuthError(SubshimError):
    """Authentication failure against Subshim (fatal for the run)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, category="authentication error")


@dataclass(frozen=True)
class Candidate:
    subshim_id: str
    provider: str
    isrc: str | None
    music_brainz_id: str | None
    suffix_hint: str | None
    content_type_hint: str | None
    bitrate_kbps_hint: float | None
    sample_rate_hz_hint: int | None
    bit_depth_hint: int | None


def _field(obj: Mapping[str, object], *names: str) -> object:
    for name in names:
        if name in obj:
            return obj[name]
    return None


def _optional_str(obj: Mapping[str, object], *names: str) -> str | None:
    value = _field(obj, *names)
    if isinstance(value, str):
        return value
    return None


def _normalized_hint(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    return normalized or None


def _positive_number(value: object) -> float | None:
    number: float
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _bitrate_kbps_hint(value: object) -> float | None:
    bps = _positive_number(value)
    if bps is None:
        return None
    return bps / 1000.0


def _positive_int(value: object) -> int | None:
    number = _positive_number(value)
    if number is None:
        return None
    rounded = round(number)
    if rounded <= 0:
        return None
    if abs(number - rounded) > 1e-6:
        return None
    return int(rounded)


def _parse_candidate(raw: object) -> Candidate:
    if not isinstance(raw, dict):
        raise SubshimError(
            "search3: song entry is not an object", category="protocol error"
        )
    song = cast(dict[str, object], raw)
    song_id = _optional_str(song, "id", "Id")
    if song_id is None or not song_id.strip():
        raise SubshimError("search3: song entry has no id", category="protocol error")
    return Candidate(
        subshim_id=song_id,
        provider=provider_prefix(song_id),
        isrc=normalize_isrc(_field(song, "isrc", "ISRC", "Isrc")),
        music_brainz_id=normalize_mbid(
            _field(
                song,
                "musicBrainzId",
                "MusicBrainzId",
                "musicbrainzId",
                "musicbrainzid",
            )
        ),
        suffix_hint=_normalized_hint(_field(song, "suffix", "Suffix")),
        content_type_hint=_normalized_hint(_field(song, "contentType", "ContentType")),
        bitrate_kbps_hint=_bitrate_kbps_hint(_field(song, "bitRate", "BitRate")),
        sample_rate_hz_hint=_positive_int(_field(song, "samplingRate", "SamplingRate")),
        bit_depth_hint=_positive_int(_field(song, "bitDepth", "BitDepth")),
    )


class SubshimClient:
    def __init__(
        self,
        *,
        base_url: str,
        username: str,
        password: str,
        transport: HttpTransport,
        limiter: RateLimiter,
        timeout: float,
        sleep: Callable[[float], None],
    ) -> None:
        self._base_url = base_url
        self._username = username
        self._password = password
        self._transport = transport
        self._limiter = limiter
        self._timeout = timeout
        self._sleep = sleep

    def search3(self, query: str) -> list[Candidate]:
        """Return candidate songs from one fixed-size ``search3`` page."""

        url = f"{self._base_url}/rest/search3"
        params = subsonic_params(
            self._username,
            self._password,
            {
                "query": query,
                "songCount": str(_SEARCH_SONG_COUNT),
                "songOffset": str(_SEARCH_SONG_OFFSET),
            },
        )
        try:
            response = get_with_retries(
                self._transport,
                self._limiter,
                url,
                params,
                self._timeout,
                sleep=self._sleep,
            )
        except RequestFailure as exc:
            raise SubshimError(
                f"search3 request failed: {exc}", category=exc.category
            ) from exc
        try:
            envelope = parse_subsonic_response(response, "search3")
        except SubsonicAuthError as exc:
            raise SubshimAuthError(f"search3 authentication failed: {exc}") from exc
        except SubsonicProtocolError as exc:
            raise SubshimError(str(exc), category=exc.category) from exc
        except SubsonicError as exc:
            raise SubshimError(str(exc), category=exc.category) from exc
        raw_container = envelope.get("searchResult3")
        if raw_container is None:
            return []
        if not isinstance(raw_container, dict):
            raise SubshimError(
                "search3: searchResult3 is not an object", category="protocol error"
            )
        container = cast(dict[str, object], raw_container)
        raw_songs = container.get("song")
        if raw_songs is None:
            return []
        if not isinstance(raw_songs, list):
            raise SubshimError(
                "search3: searchResult3.song is not a list", category="protocol error"
            )
        return [_parse_candidate(raw) for raw in cast(list[object], raw_songs)]
