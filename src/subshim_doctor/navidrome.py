"""Navidrome read path per ADR-0003 section 2."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import cast

from .http import HttpTransport, RateLimiter, RequestFailure, get_with_retries
from .identifiers import normalize_isrc_values, normalize_mbid
from .subsonic import (
    SubsonicAuthError,
    SubsonicError,
    parse_subsonic_response,
    subsonic_params,
)

_PAGE_SIZE = 500
_MAX_ALBUMS = 1_000_000


class NavidromeError(Exception):
    """Navidrome request, authentication, or protocol failure (fatal)."""


@dataclass(frozen=True)
class NavidromeSong:
    song_id: str
    path: str
    title: str
    artist: str
    isrcs: frozenset[str]
    music_brainz_id: str | None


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


def _required_str(obj: Mapping[str, object], context: str, *names: str) -> str:
    value = _optional_str(obj, *names)
    if value is None or not value.strip():
        raise NavidromeError(f"{context}: missing required string field")
    return value


def _parse_song(raw: object, *, album_context: str) -> NavidromeSong:
    if not isinstance(raw, dict):
        raise NavidromeError(f"{album_context}: song entry is not an object")
    song = cast(dict[str, object], raw)
    song_id = _required_str(song, f"{album_context} song", "id", "Id")
    path = _optional_str(song, "path", "Path")
    if path is None:
        raise NavidromeError(f"Navidrome song {song_id} has no path")
    title = _optional_str(song, "title", "Title") or ""
    artist = _optional_str(song, "artist", "Artist") or ""
    raw_isrc = _field(song, "isrc", "ISRC", "Isrc")
    isrcs = normalize_isrc_values(raw_isrc)
    raw_mbid = _field(
        song,
        "musicBrainzId",
        "MusicBrainzId",
        "musicbrainzId",
        "musicbrainzid",
    )
    return NavidromeSong(
        song_id=song_id,
        path=path,
        title=title,
        artist=artist,
        isrcs=isrcs,
        music_brainz_id=normalize_mbid(raw_mbid),
    )


class NavidromeClient:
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

    def _get_envelope(self, endpoint: str, extra: dict[str, str]) -> dict[str, object]:
        url = f"{self._base_url}/rest/{endpoint}"
        params = subsonic_params(self._username, self._password, extra)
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
            raise NavidromeError(f"{endpoint} request failed: {exc}") from exc
        try:
            return parse_subsonic_response(response, endpoint)
        except SubsonicAuthError as exc:
            raise NavidromeError(str(exc)) from exc
        except SubsonicError as exc:
            raise NavidromeError(str(exc)) from exc

    def _fetch_album_ids(self) -> list[str]:
        album_ids: list[str] = []
        seen: set[str] = set()
        offset = 0
        while True:
            envelope = self._get_envelope(
                "getAlbumList2",
                {
                    "type": "alphabeticalByName",
                    "size": str(_PAGE_SIZE),
                    "offset": str(offset),
                },
            )
            raw_container = envelope.get("albumList2")
            if raw_container is None:
                break
            if not isinstance(raw_container, dict):
                raise NavidromeError("getAlbumList2: albumList2 is not an object")
            container = cast(dict[str, object], raw_container)
            raw_albums = container.get("album")
            if raw_albums is None:
                break
            if not isinstance(raw_albums, list):
                raise NavidromeError("getAlbumList2: albumList2.album is not a list")
            albums = cast(list[object], raw_albums)
            if not albums:
                break
            page_count = len(albums)
            new_count = 0
            for raw_album in albums:
                if not isinstance(raw_album, dict):
                    raise NavidromeError("getAlbumList2: album entry is not an object")
                album = cast(dict[str, object], raw_album)
                album_id = _required_str(album, "getAlbumList2 album", "id", "Id")
                if album_id in seen:
                    continue
                seen.add(album_id)
                album_ids.append(album_id)
                new_count += 1
            if new_count == 0:
                raise NavidromeError("getAlbumList2: album pagination did not advance")
            offset += page_count
            if offset > _MAX_ALBUMS:
                raise NavidromeError("getAlbumList2: album pagination limit exceeded")
            if page_count < _PAGE_SIZE:
                break
        return album_ids

    def _fetch_album_songs(self, album_id: str) -> list[NavidromeSong]:
        envelope = self._get_envelope("getAlbum", {"id": album_id})
        raw_album = envelope.get("album")
        if not isinstance(raw_album, dict):
            raise NavidromeError(f"getAlbum {album_id}: missing album object")
        album = cast(dict[str, object], raw_album)
        raw_songs = album.get("song")
        if raw_songs is None:
            return []
        if not isinstance(raw_songs, list):
            raise NavidromeError(f"getAlbum {album_id}: album.song is not a list")
        songs: list[NavidromeSong] = []
        for raw_song in cast(list[object], raw_songs):
            songs.append(_parse_song(raw_song, album_context=f"getAlbum {album_id}"))
        return songs

    def fetch_library(self) -> list[NavidromeSong]:
        """Fetch the library, deduplicating songs by Navidrome song Id."""

        songs: list[NavidromeSong] = []
        seen_song_ids: set[str] = set()
        for album_id in self._fetch_album_ids():
            for song in self._fetch_album_songs(album_id):
                if song.song_id in seen_song_ids:
                    continue
                seen_song_ids.add(song.song_id)
                songs.append(song)
        return songs
