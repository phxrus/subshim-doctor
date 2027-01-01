"""CLI entry point tests."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from subshim_doctor.cli import main
from tests.conftest import (
    FakeTransport,
    failed_envelope,
    json_response,
    make_library_handler,
    song_payload,
    write_flac,
)


def write_config(tmp_path: Path, *, extra_lines: list[str] | None = None) -> Path:
    music = tmp_path / "music"
    music.mkdir(exist_ok=True)
    lines = [
        "navidrome:",
        f"  url: {json.dumps('http://nav.example')}",
        f"  username: {json.dumps('nav-user')}",
        "subshim:",
        f"  url: {json.dumps('http://sub.example')}",
        f"  username: {json.dumps('sub-user')}",
        "library:",
        f"  root: {json.dumps(str(music))}",
        "state:",
        f"  path: {json.dumps(str(tmp_path / 'state.json'))}",
    ]
    if extra_lines:
        lines.extend(extra_lines)
    config = tmp_path / "config.yaml"
    config.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return config


def set_clean_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    nav_default_value: str = "nav-secret-cli",
    sub_default_value: str = "sub-secret-cli",
    include_required: bool = True,
) -> None:
    for key in list(os.environ):
        if key.startswith("SUBSHIM_DOCTOR_"):
            monkeypatch.delenv(key, raising=False)
    if include_required:
        monkeypatch.setenv("SUBSHIM_DOCTOR_NAVIDROME__PASSWORD", nav_default_value)
        monkeypatch.setenv("SUBSHIM_DOCTOR_SUBSHIM__PASSWORD", sub_default_value)
    monkeypatch.setenv("SUBSHIM_DOCTOR_LIBRARY__ROOT", str(tmp_path / "music"))


def test_dry_run_cli_outputs_redacted_report_and_returns_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_config(tmp_path)
    set_clean_env(monkeypatch, tmp_path)
    track = write_flac(tmp_path / "music" / "a.flac")
    transport = FakeTransport(
        make_library_handler(
            {
                "album-1": [
                    song_payload(
                        "song-1",
                        track,
                        isrc="USABC1200001",
                        mbid="abcdef01-2345-6789-abcd-ef0123456789",
                    )
                ]
            },
            search={
                "Artist Title": [
                    {
                        "id": "yandex:track:1",
                        "isrc": "USABC1200001",
                        "suffix": "flac",
                        "contentType": "audio/flac",
                        "samplingRate": 96000,
                        "bitDepth": 24,
                    }
                ]
            },
        )
    )
    code = main(["scan", "--dry-run", "--config", str(config)], transport=transport)
    captured = capsys.readouterr()
    assert code == 0
    assert "subshim-doctor dry-run scan (read-only; no files written)" in captured.out
    assert (
        "1 tracks, 1 matched (exact ISRC), 1 would be replaced (planned, unverified)"
        in captured.out
    )
    assert "coverage: 1/1 (100%) local isrc" in captured.out
    assert "nav-secret-cli" not in captured.out
    assert "sub-secret-cli" not in captured.out
    assert captured.err == ""
    assert not (tmp_path / "state.json").exists()


def test_cli_default_mode_is_dry_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_config(tmp_path)
    set_clean_env(monkeypatch, tmp_path)
    track = write_flac(tmp_path / "music" / "a.flac")
    transport = FakeTransport(
        make_library_handler({"album-1": [song_payload("song-1", track)]})
    )
    code = main(["scan", "--config", str(config)], transport=transport)
    captured = capsys.readouterr()
    assert code == 0
    assert "0 matched (no ISRC/MBID)" in captured.out
    assert transport.search3_queries() == []


def test_cli_apply_is_gated_without_config_or_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    set_clean_env(monkeypatch, tmp_path, include_required=False)
    transport = FakeTransport(lambda url, params: json_response({}, status=500))
    code = main(
        ["scan", "--apply", "--config", str(tmp_path / "missing.yaml")],
        transport=transport,
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "apply mode is not implemented" in captured.err
    assert "N/700 is greater than 0" in captured.err
    assert "no files were changed" in captured.err
    assert captured.out == ""
    assert transport.calls == []


def test_cli_config_error_returns_two_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_config(tmp_path, extra_lines=["unknown_key: value"])
    set_clean_env(monkeypatch, tmp_path)
    transport = FakeTransport(lambda url, params: json_response({}, status=500))
    code = main(["scan", "--config", str(config)], transport=transport)
    captured = capsys.readouterr()
    assert code == 2
    assert "config error:" in captured.err
    assert "unknown configuration key" in captured.err
    assert captured.out == ""
    assert transport.calls == []

    code = main(
        ["scan", "--config", str(tmp_path / "missing.yaml")],
        transport=transport,
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "configuration file not found" in captured.err
    assert transport.calls == []


def test_cli_invalid_state_returns_one_and_names_path_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_config(tmp_path)
    set_clean_env(monkeypatch, tmp_path)
    state_path = tmp_path / "state.json"
    state_path.write_text("{broken", encoding="utf-8")
    transport = FakeTransport(lambda url, params: json_response({}, status=500))
    code = main(["scan", "--config", str(config)], transport=transport)
    captured = capsys.readouterr()
    assert code == 1
    assert str(state_path) in captured.err
    assert "invalid JSON" in captured.err
    assert captured.out == ""
    assert transport.calls == []


def test_cli_fatal_navidrome_error_redacts_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_config(tmp_path)
    secret = "nav-secret-echoed"
    set_clean_env(monkeypatch, tmp_path, nav_default_value=secret)
    transport = FakeTransport(
        lambda url, params: failed_envelope(
            50, f"server echoed {secret} u={params['u']}"
        )
    )
    code = main(["scan", "--config", str(config)], transport=transport)
    captured = capsys.readouterr()
    assert code == 1
    assert "error:" in captured.err
    assert secret not in captured.err
    assert "***" in captured.err
    assert captured.out == ""
