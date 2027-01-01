"""End-to-end dry-run scan tests using fake transports and temp fixtures."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from subshim_doctor.config import Settings
from subshim_doctor.http import HttpResponse
from subshim_doctor.paths import UnsafePathError
from subshim_doctor.scan import ScanReport, run_scan
from subshim_doctor.subshim import SubshimAuthError
from tests.conftest import (
    FakeTransport,
    failed_envelope,
    json_response,
    make_library_handler,
    make_settings,
    song_payload,
    write_flac,
    write_mp4_audio,
)

NOW = datetime(2027, 2, 1, 12, 0, tzinfo=UTC)


def run(
    settings: Settings,
    transport: FakeTransport,
    *,
    now: datetime = NOW,
) -> ScanReport:
    return run_scan(
        settings,
        transport=transport,
        now=now,
        sleep=lambda _seconds: None,
        clock=lambda: 0.0,
    )


def library(*songs: dict[str, object]) -> Mapping[str, list[dict[str, object]]]:
    return {"album-1": list(songs)}


def candidate_payload(
    subshim_id: str,
    *,
    isrc: str | None = None,
    mbid: str | None = None,
    suffix: str | None = None,
    content_type: str | None = None,
    bitrate_bps: int | None = None,
    sampling_rate: int | None = None,
    bit_depth: int | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {"id": subshim_id}
    if isrc is not None:
        payload["isrc"] = isrc
    if mbid is not None:
        payload["musicBrainzId"] = mbid
    if suffix is not None:
        payload["suffix"] = suffix
    if content_type is not None:
        payload["contentType"] = content_type
    if bitrate_bps is not None:
        payload["bitRate"] = bitrate_bps
    if sampling_rate is not None:
        payload["samplingRate"] = sampling_rate
    if bit_depth is not None:
        payload["bitDepth"] = bit_depth
    return payload


def test_zero_identifiers_no_queries_exact_summary_and_no_writes(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path)
    write_flac(settings.library.root / "a.flac")
    (settings.library.root / "garbage.flac").write_bytes(b"not audio")
    transport = FakeTransport(
        make_library_handler(
            library(
                song_payload("song-1", settings.library.root / "a.flac"),
                song_payload("song-2", settings.library.root / "garbage.flac"),
            )
        )
    )
    before = {
        path.relative_to(tmp_path): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(tmp_path.rglob("*"))
        if path.is_file()
    }

    report = run(settings, transport)

    assert len(report.tracks) == 2
    assert report.matched == 0
    assert report.summary_line() == (
        "2 tracks, 0 matched (no ISRC/MBID), 0 would be replaced"
    )
    assert transport.search3_queries() == []
    assert any(url.endswith("/rest/getAlbumList2") for url in transport.urls())
    for outcome in report.tracks:
        assert outcome.status == "skipped"
        assert outcome.reasons == (
            "no identifier (isrc)",
            "no identifier (mbid)",
        )
    rendered = report.render(settings.redact)
    assert "coverage: 0/2 (0%) local isrc" in rendered
    assert "coverage: 0/2 (0%) local mbid" in rendered
    assert "matched: 0" in rendered
    assert "would_replace: 0" in rendered
    assert "  none" in rendered
    assert not settings.state.path.exists()
    assert not (settings.library.root / ".trash").exists()

    after = {
        path.relative_to(tmp_path): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(tmp_path.rglob("*"))
        if path.is_file()
    }
    assert after == before


def test_identifierless_track_path_is_still_validated(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    outside = tmp_path / "outside.flac"
    write_flac(outside)
    transport = FakeTransport(
        make_library_handler(library(song_payload("song-1", outside)))
    )
    with pytest.raises(UnsafePathError, match="outside"):
        run(settings, transport)
    assert transport.search3_queries() == []


def test_mbid_only_queries_and_reports_mbid_deferred(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    track = write_flac(settings.library.root / "a.flac")
    transport = FakeTransport(
        make_library_handler(
            library(
                song_payload(
                    "song-1",
                    track,
                    title="Song A",
                    artist="Artist",
                    mbid="ABCDEF01-2345-6789-ABCD-EF0123456789",
                )
            ),
            search={"Artist Song A": []},
        )
    )
    report = run(settings, transport)
    assert transport.search3_queries() == ["Artist Song A"]
    outcome = report.tracks[0]
    assert outcome.status == "skipped"
    assert "mbid deferred" in outcome.reasons
    assert "no identifier (isrc)" in outcome.reasons
    assert "no identifier (mbid)" not in outcome.reasons
    assert "no ISRC match" in outcome.reasons
    assert report.local_isrc_coverage == (0, 1)
    assert report.local_mbid_coverage == (1, 1)
    rendered = report.render()
    assert "coverage: 0/1 (0%) local isrc" in rendered
    assert "coverage: 1/1 (100%) local mbid" in rendered


def test_isrc_local_candidates_missing_identifiers_coverage(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    track = write_flac(settings.library.root / "a.flac")
    transport = FakeTransport(
        make_library_handler(
            library(
                song_payload(
                    "song-1",
                    track,
                    title="Song A",
                    artist="Artist",
                    isrc="USABC1200001",
                )
            ),
            search={
                "Artist Song A": [
                    candidate_payload(
                        "yandex:track:1",
                        suffix="flac",
                        content_type="audio/flac",
                        sampling_rate=96000,
                        bit_depth=24,
                    )
                ]
            },
        )
    )
    report = run(settings, transport)
    outcome = report.tracks[0]
    assert outcome.status == "skipped"
    assert "no ISRC match" in outcome.reasons
    assert "mbid deferred" in outcome.reasons
    assert "no identifier (mbid)" in outcome.reasons
    assert report.local_isrc_coverage == (1, 1)
    assert report.local_mbid_coverage == (0, 1)
    provider = report.provider_coverage["yandex"]
    assert (provider.total, provider.with_isrc, provider.with_mbid) == (1, 0, 0)
    rendered = report.render()
    assert "coverage: 1/1 (100%) local isrc" in rendered
    assert "coverage: 0/1 (0%) local mbid" in rendered
    assert "coverage: 0/1 (0%) provider=yandex isrc" in rendered
    assert "coverage: 0/1 (0%) provider=yandex mbid" in rendered
    assert not any(url.endswith("/stream") for url in transport.urls())


def test_conflicting_isrc_reported_as_veto(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    track = write_flac(settings.library.root / "a.flac")
    transport = FakeTransport(
        make_library_handler(
            library(
                song_payload(
                    "song-1",
                    track,
                    isrc="USABC1200001",
                    mbid="abcdef01-2345-6789-abcd-ef0123456789",
                )
            ),
            search={
                "Artist Title": [
                    candidate_payload("yandex:track:1", isrc="USABC1200002")
                ]
            },
        )
    )
    report = run(settings, transport)
    outcome = report.tracks[0]
    assert outcome.status == "skipped"
    assert "conflicting ISRC" in outcome.reasons
    assert "conflicting ISRC candidate(s) vetoed" in outcome.detail
    assert "mbid deferred" in outcome.reasons
    assert "no identifier (mbid)" not in outcome.reasons
    assert "conflicting ISRC: 1" in report.render()


def test_matching_candidate_accepted_without_track_conflict_reason(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path)
    track = write_flac(settings.library.root / "a.flac")
    transport = FakeTransport(
        make_library_handler(
            library(
                song_payload(
                    "song-1",
                    track,
                    isrc="USABC1200001",
                    mbid="abcdef01-2345-6789-abcd-ef0123456789",
                )
            ),
            search={
                "Artist Title": [
                    candidate_payload(
                        "yandex:track:conflict",
                        isrc="USABC1200002",
                        suffix="flac",
                        content_type="audio/flac",
                        sampling_rate=96000,
                        bit_depth=24,
                    ),
                    candidate_payload(
                        "yandex:track:match",
                        isrc="USABC1200001",
                        suffix="flac",
                        content_type="audio/flac",
                        sampling_rate=96000,
                        bit_depth=24,
                    ),
                ]
            },
        )
    )
    report = run(settings, transport)
    outcome = report.tracks[0]
    assert outcome.status == "matched"
    assert report.matched == 1
    assert report.would_replace == 1
    assert outcome.matched_candidate is not None
    assert outcome.matched_candidate.subshim_id == "yandex:track:match"
    assert "conflicting ISRC" not in outcome.reasons
    assert "conflicting ISRC" not in outcome.detail
    assert report.counters["conflicting ISRC"] == 0
    assert report.counters["non-matching ISRC candidates rejected"] == 1
    assert outcome.conflicting_candidates_rejected == 1
    assert (
        "1 candidate(s) rejected for non-matching ISRC (candidate-level veto)"
        in outcome.detail
    )
    rendered = report.render()
    assert "conflicting ISRC: 0" in rendered
    assert "non-matching ISRC candidates rejected: 1" in rendered


def test_local_mp4_missing_bit_depth_is_unknown_quality(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    track = write_mp4_audio(
        settings.library.root / "a.m4a",
        codec="alac",
        sample_rate=48000,
        bit_depth=None,
        channels=2,
    )
    transport = FakeTransport(
        make_library_handler(
            library(
                song_payload(
                    "song-1",
                    track,
                    isrc="USABC1200001",
                    mbid="abcdef01-2345-6789-abcd-ef0123456789",
                )
            ),
            search={
                "Artist Title": [
                    candidate_payload(
                        "yandex:track:1",
                        isrc="USABC1200001",
                        suffix="flac",
                        content_type="audio/mp4",
                        sampling_rate=96000,
                        bit_depth=24,
                    )
                ]
            },
        )
    )
    report = run(settings, transport)
    outcome = report.tracks[0]
    assert outcome.status == "skipped"
    assert outcome.reasons == ("unknown quality",)
    assert "local lossless sample rate or bit depth is unknown" in outcome.detail


def test_matched_exact_isrc_better_lossless_reports_planned_unverified(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path)
    track = write_flac(
        settings.library.root / "a.flac", sample_rate=44100, bit_depth=16
    )
    candidate = candidate_payload(
        "yandex:track:7",
        isrc="USABC1200001",
        mbid="abcdef01-2345-6789-abcd-ef0123456789",
        suffix="flac",
        content_type="audio/flac",
        bitrate_bps=1411000,
        sampling_rate=96000,
        bit_depth=24,
    )
    transport = FakeTransport(
        make_library_handler(
            library(
                song_payload(
                    "song-1",
                    track,
                    title="Title",
                    artist="Artist",
                    isrc="USABC1200001",
                )
            ),
            search={"Artist Title": [candidate]},
        )
    )
    report = run(settings, transport)
    assert report.matched == 1
    assert report.would_replace == 1
    assert report.summary_line() == (
        "1 tracks, 1 matched (exact ISRC), 1 would be replaced (planned, unverified)"
    )
    outcome = report.tracks[0]
    assert outcome.status == "matched"
    assert outcome.matched_candidate is not None
    assert outcome.matched_candidate.subshim_id == "yandex:track:7"
    assert outcome.matched_candidate.provider == "yandex"
    assert outcome.matched_candidate.match_kind == "isrc"
    assert outcome.matched_candidate.match_value == "USABC1200001"
    assert outcome.matched_candidate.unverified is True
    assert outcome.matched_candidate.reported.sample_rate_hz == 96000
    assert outcome.matched_candidate.reported.bit_depth == 24
    assert outcome.matched_candidate.reported.bitrate_kbps == pytest.approx(1411.0)
    assert outcome.reasons == ()
    rendered = report.render(settings.redact)
    assert "planned: would replace (unverified, dry run only)" in rendered
    assert "  matched: 1" in rendered
    assert "  would_replace: 1" in rendered
    assert "coverage: 1/1 (100%) provider=yandex isrc" in rendered
    assert "coverage: 1/1 (100%) provider=yandex mbid" in rendered


def test_matched_exact_isrc_quality_not_better_is_skipped(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    track = write_flac(
        settings.library.root / "a.flac", sample_rate=96000, bit_depth=24
    )
    transport = FakeTransport(
        make_library_handler(
            library(
                song_payload(
                    "song-1",
                    track,
                    isrc="USABC1200001",
                    mbid="abcdef01-2345-6789-abcd-ef0123456789",
                )
            ),
            search={
                "Artist Title": [
                    candidate_payload(
                        "yandex:track:1",
                        isrc="USABC1200001",
                        suffix="flac",
                        sampling_rate=96000,
                        bit_depth=24,
                    )
                ]
            },
        )
    )
    report = run(settings, transport)
    assert report.matched == 0
    outcome = report.tracks[0]
    assert outcome.status == "skipped"
    assert outcome.reasons == ("quality not better",)
    assert "quality not better: 1" in report.render()


def test_all_exact_candidates_filtered_by_reported_hint(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    track = write_flac(settings.library.root / "a.flac")
    transport = FakeTransport(
        make_library_handler(
            library(
                song_payload(
                    "song-1",
                    track,
                    isrc="USABC1200001",
                    mbid="abcdef01-2345-6789-abcd-ef0123456789",
                )
            ),
            search={
                "Artist Title": [
                    candidate_payload(
                        "yandex:track:1",
                        isrc="USABC1200001",
                        suffix="mp3",
                        content_type="audio/mpeg",
                    )
                ]
            },
        )
    )
    report = run(settings, transport)
    assert report.matched == 0
    outcome = report.tracks[0]
    assert outcome.status == "skipped"
    assert outcome.reasons == ("container mismatch (reported hint)",)
    assert "all 1 exact ISRC candidate(s) filtered" in outcome.detail
    rendered = report.render()
    assert "container mismatch (reported hint): 1" in rendered
    assert "provider=yandex" in rendered


def test_local_mp3_with_flac_bytes_container_mismatch_no_query(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path)
    track = settings.library.root / "fake.mp3"
    write_flac(track)
    transport = FakeTransport(
        make_library_handler(
            library(song_payload("song-1", track, isrc="USABC1200001", mbid="abc"))
        )
    )
    report = run(settings, transport)
    assert transport.search3_queries() == []
    outcome = report.tracks[0]
    assert outcome.status == "skipped"
    assert outcome.reasons == ("container mismatch",)


def test_garbage_flac_with_isrc_skips_unknown_quality_no_query(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path)
    track = settings.library.root / "broken.flac"
    track.write_bytes(b"garbage data")
    transport = FakeTransport(
        make_library_handler(
            library(song_payload("song-1", track, isrc="USABC1200001", mbid="abc"))
        )
    )
    report = run(settings, transport)
    assert transport.search3_queries() == []
    outcome = report.tracks[0]
    assert outcome.status == "skipped"
    assert outcome.reasons == ("unknown quality",)
    assert "could not be probed" in outcome.detail


def test_failure_isolation_and_partial_coverage(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    a = write_flac(settings.library.root / "a.flac")
    b = write_flac(settings.library.root / "b.flac")
    c = write_flac(settings.library.root / "c.flac")

    def search(query: str) -> HttpResponse:
        if query == "Artist A":
            return json_response({"error": "server down"}, status=500)
        if query == "Artist B":
            return json_response(
                {
                    "subsonic-response": {
                        "status": "ok",
                        "version": "1.16.1",
                        "type": "subshim-doctor",
                        "searchResult3": {
                            "song": [
                                candidate_payload(
                                    "yandex:track:2",
                                    isrc="USABC1200002",
                                    suffix="flac",
                                    sampling_rate=96000,
                                    bit_depth=24,
                                )
                            ]
                        },
                    }
                }
            )
        return json_response(
            {
                "subsonic-response": {
                    "status": "ok",
                    "version": "1.16.1",
                    "type": "subshim-doctor",
                    "searchResult3": {"song": []},
                }
            }
        )

    transport = FakeTransport(
        make_library_handler(
            library(
                song_payload(
                    "song-a",
                    a,
                    title="A",
                    artist="Artist",
                    isrc="USABC1200001",
                    mbid="m1",
                ),
                song_payload(
                    "song-b",
                    b,
                    title="B",
                    artist="Artist",
                    isrc="USABC1200002",
                    mbid="m2",
                ),
                song_payload(
                    "song-c",
                    c,
                    title="C",
                    artist="Artist",
                    isrc="USABC1200003",
                    mbid="m3",
                ),
            ),
            search=search,
        )
    )
    report = run(settings, transport)
    assert report.summary_line() == (
        "3 tracks, 1 matched (exact ISRC), 1 would be replaced (planned, unverified)"
    )
    by_id = {outcome.song_id: outcome for outcome in report.tracks}
    assert by_id["song-a"].status == "failed"
    assert by_id["song-a"].reasons == ("failed",)
    assert by_id["song-a"].failure_category == "http 500"
    assert by_id["song-b"].status == "matched"
    assert by_id["song-c"].status == "skipped"
    assert "no ISRC match" in by_id["song-c"].reasons
    assert report.failure_categories == {"http 500": 1}
    rendered = report.render()
    assert "  http 500: 1" in rendered
    assert "failure_category: http 500" in rendered
    assert "  failed: 1" in rendered
    assert "  no ISRC match: 1" in rendered
    # 3 attempts for the failing search and one each for the other tracks
    assert len(transport.search3_queries()) == 5


def test_subshim_auth_failure_is_fatal(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    track = write_flac(settings.library.root / "a.flac")
    transport = FakeTransport(
        make_library_handler(
            library(song_payload("song-1", track, isrc="USABC1200001", mbid="mb")),
            search=lambda query: failed_envelope(41, "bad credentials"),
        )
    )
    with pytest.raises(SubshimAuthError):
        run(settings, transport)


def _state_entry(
    *,
    song_id: str,
    path: Path,
    now: datetime,
    best_candidate: dict[str, object] | None,
    apply: dict[str, object] | None = None,
    suffix: str = ".flac",
) -> dict[str, object]:
    stat = path.stat()
    entry: dict[str, object] = {
        "song_id": song_id,
        "path": str(path),
        "suffix": suffix,
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "checked_at": (now - timedelta(days=1)).isoformat().replace("+00:00", "Z"),
        "best_candidate": best_candidate,
    }
    if apply is not None:
        entry["apply"] = apply
    return entry


def test_fresh_state_skips_queries_and_leaves_state_unchanged(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path)
    a = write_flac(settings.library.root / "a.flac")
    b = write_flac(settings.library.root / "b.flac")
    state_payload = {
        "schema_version": 1,
        "tracks": {
            "song-a": _state_entry(
                song_id="song-a",
                path=a,
                now=NOW,
                best_candidate={
                    "match_kind": "isrc",
                    "match_value": "USABC1200001",
                    "subshim_id": "yandex:track:1",
                    "provider": "yandex",
                    "reported": {
                        "suffix": "flac",
                        "content_type": "audio/flac",
                        "bitrate_kbps": 1411.0,
                        "sample_rate_hz": 96000,
                        "bit_depth": 24,
                        "size": 123,
                    },
                },
                apply={"status": "applied"},
            ),
            "song-b": _state_entry(
                song_id="song-b",
                path=b,
                now=NOW,
                best_candidate=None,
                apply={"status": "skipped"},
            ),
        },
    }
    settings.state.path.write_text(json.dumps(state_payload), encoding="utf-8")
    before_bytes = settings.state.path.read_bytes()
    before_mtime = settings.state.path.stat().st_mtime_ns
    before_files = {p.relative_to(tmp_path) for p in tmp_path.rglob("*") if p.is_file()}
    transport = FakeTransport(
        make_library_handler(
            library(
                song_payload("song-a", a, isrc="USABC1200001", mbid="mb1"),
                song_payload("song-b", b, isrc="USABC1200002", mbid="mb2"),
            )
        )
    )
    report = run(settings, transport)
    assert transport.search3_queries() == []
    by_id = {outcome.song_id: outcome for outcome in report.tracks}
    assert by_id["song-a"].status == "matched"
    assert by_id["song-a"].reasons == ("fresh state",)
    assert by_id["song-a"].matched_candidate is not None
    assert by_id["song-a"].matched_candidate.subshim_id == "yandex:track:1"
    assert by_id["song-a"].matched_candidate.unverified is True
    assert by_id["song-a"].matched_candidate.reported.size == 123
    assert by_id["song-b"].status == "skipped"
    assert by_id["song-b"].reasons == ("fresh state",)
    assert report.matched == 1
    assert settings.state.path.read_bytes() == before_bytes
    assert settings.state.path.stat().st_mtime_ns == before_mtime
    after_files = {p.relative_to(tmp_path) for p in tmp_path.rglob("*") if p.is_file()}
    assert after_files == before_files


def test_repeated_runs_with_empty_state_requery_providers(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    track = write_flac(settings.library.root / "a.flac")
    transport = FakeTransport(
        make_library_handler(
            library(song_payload("song-1", track, isrc="USABC1200001", mbid="mb1")),
            search={"Artist Title": []},
        )
    )
    report = run(settings, transport)
    assert transport.search3_queries() == ["Artist Title"]
    assert not settings.state.path.exists()
    assert report.tracks[0].status == "skipped"
    run(settings, transport)
    assert transport.search3_queries() == ["Artist Title", "Artist Title"]
    assert not settings.state.path.exists()


def test_publishing_state_reports_recovery_and_skips_provider_work(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path)
    track = write_flac(settings.library.root / "a.flac")
    settings.state.path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "tracks": {
                    "song-1": _state_entry(
                        song_id="song-1",
                        path=track,
                        now=NOW,
                        best_candidate=None,
                        apply={
                            "status": "publishing",
                            "temp_path": str(settings.library.root / ".tmp"),
                            "trash_path": str(settings.library.root / ".trash" / "a"),
                        },
                    )
                },
            }
        ),
        encoding="utf-8",
    )
    before = settings.state.path.read_bytes()
    transport = FakeTransport(
        make_library_handler(
            library(song_payload("song-1", track, isrc="USABC1200001", mbid="mb1"))
        )
    )
    report = run(settings, transport)
    assert transport.search3_queries() == []
    outcome = report.tracks[0]
    assert outcome.status == "skipped"
    assert outcome.reasons == ("recovery required",)
    rendered = report.render()
    assert "recovery-required intents:" in rendered
    assert "recovery required: song_id=song-1" in rendered
    assert "temp_path=" in rendered
    assert "trash_path=" in rendered
    assert "  recovery required: 1" in rendered
    assert settings.state.path.read_bytes() == before


def test_concurrency_preserves_track_order(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, concurrency=3)
    a = write_flac(settings.library.root / "a.flac")
    b = write_flac(settings.library.root / "b.flac")
    c = write_flac(settings.library.root / "c.flac")
    transport = FakeTransport(
        make_library_handler(
            library(
                song_payload("song-a", a),
                song_payload("song-b", b),
                song_payload("song-c", c),
            )
        )
    )
    report = run(settings, transport)
    assert [outcome.song_id for outcome in report.tracks] == [
        "song-a",
        "song-b",
        "song-c",
    ]


def test_report_redacts_secrets_echoed_by_provider(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    track = write_flac(settings.library.root / "a.flac")
    transport = FakeTransport(
        make_library_handler(
            library(song_payload("song-1", track, isrc="USABC1200001", mbid="mb1")),
            search=lambda query: failed_envelope(
                50, f"failed for {settings.subshim.password}"
            ),
        )
    )
    report = run(settings, transport)
    assert settings.subshim.password in report.tracks[0].detail
    rendered = report.render(settings.redact)
    assert settings.subshim.password not in rendered
    assert settings.navidrome.password not in rendered
    assert "***" in rendered
