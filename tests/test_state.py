"""Read-only state loading and freshness tests."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from subshim_doctor.state import (
    StateEntry,
    StateError,
    is_entry_fresh,
    load_state,
)


def write_state(path: Path, payload: dict[str, object]) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_missing_state_returns_empty_and_does_not_create_file(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    data = load_state(path)
    assert data.tracks == {}
    assert data.recovery_intents == ()
    assert not path.exists()
    assert list(tmp_path.iterdir()) == []


def test_valid_state_loads_tracks_and_recovery_intents(tmp_path: Path) -> None:
    path = write_state(
        tmp_path / "state.json",
        {
            "schema_version": 1,
            "updated_at": "2027-01-01T12:05:05Z",
            "tracks": {
                "song-1": {
                    "song_id": "song-1",
                    "path": "/music/a.flac",
                    "suffix": ".flac",
                    "size": 100,
                    "mtime_ns": 123,
                    "checked_at": "2027-01-01T11:00:00Z",
                    "best_candidate": {
                        "subshim_id": "yandex:track:1",
                        "reported": {"suffix": "flac"},
                        "matched_values": {"isrc": "USABC1200001"},
                    },
                    "apply": {"status": "applied"},
                },
                "song-2": {
                    "song_id": "song-2",
                    "path": "/music/b.flac",
                    "apply": {
                        "status": "publishing",
                        "temp_path": "/music/.tmp",
                        "trash_path": "/music/.trash/old",
                    },
                },
            },
        },
    )
    data = load_state(path)
    assert set(data.tracks) == {"song-1", "song-2"}
    entry = data.tracks["song-1"]
    assert entry.path == "/music/a.flac"
    assert entry.suffix == ".flac"
    assert entry.size == 100
    assert entry.mtime_ns == 123
    assert entry.checked_at == datetime(2027, 1, 1, 11, 0, tzinfo=UTC)
    assert entry.best_candidate == {
        "subshim_id": "yandex:track:1",
        "reported": {"suffix": "flac"},
        "matched_values": {"isrc": "USABC1200001"},
    }
    assert entry.apply_status == "applied"
    assert len(data.recovery_intents) == 1
    intent = data.recovery_intents[0]
    assert intent.song_id == "song-2"
    assert intent.path == "/music/b.flac"
    assert intent.temp_path == "/music/.tmp"
    assert intent.trash_path == "/music/.trash/old"


def test_state_read_does_not_modify_file(tmp_path: Path) -> None:
    path = write_state(tmp_path / "state.json", {"schema_version": 1, "tracks": {}})
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    load_state(path)
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert list(tmp_path.iterdir()) == [path]


def test_invalid_state_fails_closed_and_names_path(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(StateError, match="invalid JSON") as excinfo:
        load_state(path)
    assert str(path) in str(excinfo.value)

    write_state(path, {"schema_version": 1, "tracks": []})
    with pytest.raises(StateError, match="tracks must be an object"):
        load_state(path)

    path.write_text("[]", encoding="utf-8")
    with pytest.raises(StateError, match="top level must be an object"):
        load_state(path)

    write_state(path, {"schema_version": 2, "tracks": {}})
    with pytest.raises(StateError, match="unsupported schema_version"):
        load_state(path)

    write_state(path, {"schema_version": True, "tracks": {}})
    with pytest.raises(StateError, match="unsupported schema_version"):
        load_state(path)

    directory = tmp_path / "state-dir"
    directory.mkdir()
    with pytest.raises(StateError, match="not a regular file") as excinfo:
        load_state(directory)
    assert str(directory) in str(excinfo.value)


def test_invalid_track_entries_fail_closed(tmp_path: Path) -> None:
    path = tmp_path / "state.json"

    def assert_error(entry: object, match: str) -> None:
        write_state(path, {"schema_version": 1, "tracks": {"song-1": entry}})
        with pytest.raises(StateError, match=match) as excinfo:
            load_state(path)
        assert str(path) in str(excinfo.value)

    assert_error("bad", "must be an object")
    assert_error({"song_id": "other"}, "does not match its track key")
    assert_error({"song_id": "song-1", "apply": {"status": "bogus"}}, "apply.status")
    assert_error(
        {"song_id": "song-1", "best_candidate": {"subshim_id": ""}},
        "subshim_id",
    )
    assert_error(
        {"song_id": "song-1", "best_candidate": {"subshim_id": "x", "reported": 1}},
        "best_candidate.reported",
    )
    assert_error({"song_id": "song-1", "size": True}, "size must be an integer")
    assert_error({"song_id": "song-1", "checked_at": "not-a-date"}, "ISO 8601")
    assert_error(
        {"song_id": "song-1", "apply": {"status": "publishing", "temp_path": 1}},
        "temp_path",
    )


def _entry(
    *,
    checked_at: datetime | None = datetime(2027, 1, 1, 12, 0, tzinfo=UTC),
    suffix: str | None = ".flac",
    path: str | None = "/music/a.flac",
    apply_status: str | None = None,
) -> StateEntry:
    return StateEntry(
        song_id="song-1",
        path=path,
        suffix=suffix,
        size=100,
        mtime_ns=123,
        checked_at=checked_at,
        best_candidate=None,
        apply_status=apply_status,
    )


def test_freshness_ttl_boundary_and_snapshot_matches() -> None:
    now = datetime(2027, 1, 31, 12, 0, tzinfo=UTC)

    def fresh(
        entry: StateEntry,
        *,
        current_path_key: str = "/music/a.flac",
        current_suffix: str = ".flac",
        current_size: int = 100,
        current_mtime_ns: int = 123,
    ) -> bool:
        return is_entry_fresh(
            entry,
            now=now,
            ttl_days=30,
            current_path_key=current_path_key,
            current_suffix=current_suffix,
            current_size=current_size,
            current_mtime_ns=current_mtime_ns,
        )

    at_boundary = _entry(checked_at=now - timedelta(days=30))
    assert fresh(at_boundary) is True

    older = _entry(checked_at=now - timedelta(days=30, seconds=1))
    assert fresh(older) is False

    entry = _entry(checked_at=now)
    assert fresh(entry) is True
    assert fresh(entry, current_path_key=os.path.normpath("/m/../music/a.flac")) is True
    assert fresh(entry, current_path_key="/music/b.flac") is False
    assert fresh(entry, current_suffix="flac") is True
    assert fresh(entry, current_suffix=".mp3") is False
    assert fresh(entry, current_size=101) is False
    assert fresh(entry, current_mtime_ns=124) is False
    assert fresh(_entry(checked_at=now, suffix="FLAC")) is True
    assert fresh(_entry(checked_at=now, suffix=None)) is False
    assert fresh(_entry(checked_at=None)) is False
    assert fresh(_entry(checked_at=now, apply_status="publishing")) is False
