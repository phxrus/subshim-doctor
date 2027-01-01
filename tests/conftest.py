"""Shared test fixtures and builders (no live network)."""

from __future__ import annotations

import json
import struct
import threading
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from subshim_doctor.config import (
    LibraryConfig,
    NavidromeConfig,
    RuntimeConfig,
    Settings,
    StateConfig,
    SubshimConfig,
    TrashConfig,
)
from subshim_doctor.http import HttpResponse
from subshim_doctor.navidrome import NavidromeSong
from subshim_doctor.subshim import Candidate


def json_response(payload: Mapping[str, object], *, status: int = 200) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"content-type": "application/json"},
        body=json.dumps(payload).encode("utf-8"),
    )


def ok_envelope(payload: Mapping[str, object] | None = None) -> HttpResponse:
    envelope: dict[str, object] = {
        "status": "ok",
        "version": "1.16.1",
        "type": "subshim-doctor",
    }
    if payload:
        envelope.update(payload)
    return json_response({"subsonic-response": envelope})


def failed_envelope(code: int, message: str = "failed") -> HttpResponse:
    return json_response(
        {
            "subsonic-response": {
                "status": "failed",
                "error": {"code": code, "message": message},
            }
        }
    )


Handler = Callable[[str, Mapping[str, str]], HttpResponse]


class FakeTransport:
    """In-memory HTTP transport recording every request."""

    def __init__(self, handler: Handler | None = None) -> None:
        self.calls: list[tuple[str, dict[str, str], float]] = []
        self._handler = handler
        self._lock = threading.Lock()

    def get(self, url: str, params: Mapping[str, str], timeout: float) -> HttpResponse:
        with self._lock:
            self.calls.append((url, dict(params), timeout))
        if self._handler is None:
            raise AssertionError(f"unexpected request to {url}")
        return self._handler(url, params)

    def urls(self) -> list[str]:
        with self._lock:
            return [call[0] for call in self.calls]

    def params_for(self, endpoint: str) -> list[dict[str, str]]:
        with self._lock:
            return [
                params for url, params, _timeout in self.calls if url.endswith(endpoint)
            ]

    def search3_queries(self) -> list[str]:
        return [params.get("query", "") for params in self.params_for("/rest/search3")]


def make_settings(
    tmp_path: Path,
    *,
    state_path: Path | None = None,
    concurrency: int = 1,
    ttl_days: int = 30,
    nav_credential_word: str = "nav-password-123",
    sub_credential_word: str = "sub-password-456",
    max_requests_per_second: float = 100000.0,
) -> Settings:
    music = tmp_path / "music"
    music.mkdir(exist_ok=True)
    return Settings(
        navidrome=NavidromeConfig(
            url="http://nav.example",
            username="nav-user",
            password=nav_credential_word,
        ),
        subshim=SubshimConfig(
            url="http://sub.example",
            username="sub-user",
            password=sub_credential_word,
        ),
        library=LibraryConfig(root=music),
        state=StateConfig(
            path=state_path or (tmp_path / "state.json"), ttl_days=ttl_days
        ),
        dry_run=True,
        trash=TrashConfig(retention_days=30),
        runtime=RuntimeConfig(
            concurrency=concurrency,
            max_requests_per_second=max_requests_per_second,
            request_timeout_seconds=5.0,
        ),
    )


def make_song(
    song_id: str,
    path: Path | str,
    *,
    title: str = "Title",
    artist: str = "Artist",
    isrcs: Iterable[str] = (),
    mbid: str | None = None,
) -> NavidromeSong:
    return NavidromeSong(
        song_id=song_id,
        path=str(path),
        title=title,
        artist=artist,
        isrcs=frozenset(isrcs),
        music_brainz_id=mbid,
    )


def song_payload(
    song_id: str,
    path: Path | str,
    *,
    title: str = "Title",
    artist: str = "Artist",
    isrc: object | None = None,
    mbid: object | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": song_id,
        "path": str(path),
        "title": title,
        "artist": artist,
    }
    if isrc is not None:
        payload["isrc"] = isrc
    if mbid is not None:
        payload["musicBrainzId"] = mbid
    return payload


def make_candidate(
    subshim_id: str = "yandex:track:1",
    *,
    isrc: str | None = "USABC1200001",
    mbid: str | None = None,
    suffix: str | None = None,
    content_type: str | None = None,
    bitrate_kbps: float | None = None,
    sample_rate_hz: int | None = None,
    bit_depth: int | None = None,
) -> Candidate:
    provider = subshim_id.split(":", 1)[0] if ":" in subshim_id else "unknown"
    return Candidate(
        subshim_id=subshim_id,
        provider=provider,
        isrc=isrc,
        music_brainz_id=mbid,
        suffix_hint=suffix,
        content_type_hint=content_type,
        bitrate_kbps_hint=bitrate_kbps,
        sample_rate_hz_hint=sample_rate_hz,
        bit_depth_hint=bit_depth,
    )


def make_library_handler(
    albums: Mapping[str, list[dict[str, object]]],
    *,
    search: Mapping[str, list[dict[str, object]]]
    | Callable[[str], HttpResponse]
    | None = None,
) -> Handler:
    album_order = list(albums)

    def handler(url: str, params: Mapping[str, str]) -> HttpResponse:
        if url.endswith("/rest/getAlbumList2"):
            offset = int(params.get("offset", "0"))
            page = album_order[offset : offset + 500]
            return ok_envelope(
                {"albumList2": {"album": [{"id": album_id} for album_id in page]}}
            )
        if url.endswith("/rest/getAlbum"):
            album_id = params.get("id", "")
            return ok_envelope(
                {"album": {"id": album_id, "song": albums.get(album_id, [])}}
            )
        if url.endswith("/rest/search3"):
            query = params.get("query", "")
            if callable(search):
                return search(query)
            songs = [] if search is None else search.get(query, [])
            return ok_envelope({"searchResult3": {"song": songs}})
        raise AssertionError(f"unexpected endpoint {url}")

    return handler


def build_flac_bytes(
    *,
    sample_rate: int = 44100,
    bit_depth: int = 16,
    channels: int = 2,
    total_samples: int | None = None,
) -> bytes:
    samples = sample_rate * 5 if total_samples is None else total_samples
    packed = (
        (sample_rate << 44) | ((channels - 1) << 41) | ((bit_depth - 1) << 36) | samples
    ).to_bytes(8, "big")
    streaminfo = bytes(10) + packed + bytes(16)
    assert len(streaminfo) == 34
    return b"fLaC" + b"\x80" + (34).to_bytes(3, "big") + streaminfo + bytes(16)


def write_flac(
    path: Path,
    *,
    sample_rate: int = 44100,
    bit_depth: int = 16,
    channels: int = 2,
    total_samples: int | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        build_flac_bytes(
            sample_rate=sample_rate,
            bit_depth=bit_depth,
            channels=channels,
            total_samples=total_samples,
        )
    )
    return path


def _mp4_box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + box_type + payload


def build_mp4_audio_bytes(
    *,
    codec: str,
    sample_rate: int = 44100,
    bit_depth: int | None = 16,
    channels: int = 2,
) -> bytes:
    fourcc = codec.encode("ascii")
    assert len(fourcc) == 4
    samplesize = 0 if bit_depth is None else bit_depth
    sample_entry = (
        bytes(6)
        + struct.pack(">H", 1)
        + struct.pack(">HH", 0, 0)
        + bytes(4)
        + struct.pack(">HH", channels, samplesize)
        + bytes(2)
        + bytes(2)
        + struct.pack(">I", sample_rate << 16)
    )
    assert len(sample_entry) == 28
    stsd_entry = struct.pack(">I", 8 + len(sample_entry)) + fourcc + sample_entry
    stsd = _mp4_box(b"stsd", bytes(4) + struct.pack(">I", 1) + stsd_entry)
    stbl = _mp4_box(b"stbl", stsd)
    minf = _mp4_box(b"minf", stbl)
    hdlr = _mp4_box(b"hdlr", bytes(8) + b"soun" + bytes(12))
    mdia = _mp4_box(b"mdia", hdlr + minf)
    trak = _mp4_box(b"trak", mdia)
    return _mp4_box(b"moov", trak)


def write_mp4_audio(
    path: Path,
    *,
    codec: str,
    sample_rate: int = 44100,
    bit_depth: int | None = 16,
    channels: int = 2,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        build_mp4_audio_bytes(
            codec=codec,
            sample_rate=sample_rate,
            bit_depth=bit_depth,
            channels=channels,
        )
    )
    return path


def build_mp3_bytes(*, bitrate_index: int = 9, sample_rate_index: int = 0) -> bytes:
    header = bytes(
        [
            0xFF,
            0xFB,
            ((bitrate_index & 0x0F) << 4) | ((sample_rate_index & 0x03) << 2),
            0x00,
        ]
    )
    return header + bytes(100)


def write_mp3(
    path: Path, *, bitrate_index: int = 9, sample_rate_index: int = 0
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        build_mp3_bytes(
            bitrate_index=bitrate_index, sample_rate_index=sample_rate_index
        )
    )
    return path


def build_wav_bytes(
    *, sample_rate: int = 44100, channels: int = 2, bits: int = 16
) -> bytes:
    byte_rate = sample_rate * channels * bits // 8
    fmt = struct.pack(
        "<HHIIHH", 1, channels, sample_rate, byte_rate, channels * bits // 8, bits
    )
    body = b"fmt " + struct.pack("<I", len(fmt)) + fmt
    return b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WAVE" + body


def write_wav(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(build_wav_bytes())
    return path


def build_aiff_bytes(*, sample_rate: int = 44100, bits: int = 16) -> bytes:
    extended_rate = b"\x40\x0e" + (sample_rate << 48).to_bytes(8, "big")
    comm = struct.pack(">HIH", 2, sample_rate, bits) + extended_rate
    body = b"COMM" + struct.pack(">I", len(comm)) + comm
    return b"FORM" + struct.pack(">I", 4 + len(body)) + b"AIFF" + body


def write_aiff(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(build_aiff_bytes())
    return path


def build_ogg_page(payload: bytes, *, granule: int = 0) -> bytes:
    assert len(payload) <= 255
    header = (
        b"OggS"
        + bytes([0, 0])
        + granule.to_bytes(8, "little")
        + bytes(4)
        + bytes(4)
        + bytes(4)
        + bytes([1, len(payload)])
    )
    return header + payload


def build_vorbis_ogg_bytes(*, sample_rate: int = 44100) -> bytes:
    payload = b"\x01vorbis" + struct.pack(
        "<IBIIIIBB", 0, 2, sample_rate, 0, 160000, 0, 0xB8, 1
    )
    return build_ogg_page(payload)


def build_opus_ogg_bytes() -> bytes:
    payload = b"OpusHead" + struct.pack("<BBHIhB", 1, 2, 0, 48000, 0, 0)
    return build_ogg_page(payload)


def build_flac_ogg_bytes(
    *,
    sample_rate: int = 44100,
    bit_depth: int = 16,
    channels: int = 2,
    total_samples: int | None = None,
) -> bytes:
    samples = sample_rate * 5 if total_samples is None else total_samples
    flac = build_flac_bytes(
        sample_rate=sample_rate,
        bit_depth=bit_depth,
        channels=channels,
        total_samples=samples,
    )
    payload = b"\x7fFLAC\x01\x00\x00\x01" + flac
    return build_ogg_page(payload, granule=samples)


def write_flac_ogg(
    path: Path,
    *,
    sample_rate: int = 44100,
    bit_depth: int = 16,
    channels: int = 2,
    total_samples: int | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        build_flac_ogg_bytes(
            sample_rate=sample_rate,
            bit_depth=bit_depth,
            channels=channels,
            total_samples=total_samples,
        )
    )
    return path


def write_ogg_vorbis(path: Path, *, sample_rate: int = 44100) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(build_vorbis_ogg_bytes(sample_rate=sample_rate))
    return path


def write_ogg_opus(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(build_opus_ogg_bytes())
    return path
