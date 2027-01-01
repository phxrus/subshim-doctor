"""Platform-neutral path validation and real-path resolution tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from subshim_doctor.paths import (
    UnsafePathError,
    check_path_within_library_pure,
    is_windows_style_path,
    resolve_library_path,
)


def test_posix_pure_path_accepts_inside_and_normalizes() -> None:
    result = check_path_within_library_pure(
        "/music/Artist/../Artist/01 Track.FLAC", "/music", windows=False
    )
    assert result.normalized_parts == ("/", "music", "Artist", "01 Track.FLAC")
    assert result.suffix == ".flac"


def test_posix_pure_path_rejects_outside_relative_escape() -> None:
    with pytest.raises(UnsafePathError, match="outside"):
        check_path_within_library_pure("/music2/a.flac", "/music", windows=False)
    with pytest.raises(UnsafePathError, match="outside"):
        check_path_within_library_pure("/music/../etc/a.flac", "/music", windows=False)
    with pytest.raises(UnsafePathError, match="not absolute"):
        check_path_within_library_pure("music/a.flac", "/music", windows=False)
    with pytest.raises(UnsafePathError, match="empty"):
        check_path_within_library_pure("  ", "/music", windows=False)
    with pytest.raises(UnsafePathError, match="escapes"):
        check_path_within_library_pure("/../a.flac", "/music", windows=False)


def test_windows_pure_path_accepts_case_insensitive_inside() -> None:
    assert is_windows_style_path("C:\\Music\\a.flac")
    assert is_windows_style_path("\\\\server\\share\\Music\\a.flac")
    result = check_path_within_library_pure(
        "c:\\MUSIC\\Artist\\01.FLAC", "C:\\Music", windows=True
    )
    assert result.normalized_parts == (
        "c:\\",
        "MUSIC",
        "Artist",
        "01.FLAC",
    )
    assert result.suffix == ".flac"


def test_windows_pure_path_rejects_outside_escape_and_relative() -> None:
    with pytest.raises(UnsafePathError, match="outside"):
        check_path_within_library_pure("C:\\Music2\\a.flac", "C:\\Music", windows=True)
    with pytest.raises(UnsafePathError, match="outside"):
        check_path_within_library_pure("D:\\Music\\a.flac", "C:\\Music", windows=True)
    with pytest.raises(UnsafePathError, match="outside"):
        check_path_within_library_pure(
            "C:\\Music\\..\\Windows\\a.flac", "C:\\Music", windows=True
        )
    with pytest.raises(UnsafePathError, match="not absolute"):
        check_path_within_library_pure("Music\\a.flac", "C:\\Music", windows=True)
    with pytest.raises(UnsafePathError, match="not absolute"):
        check_path_within_library_pure("/music/a.flac", "C:\\Music", windows=True)


def test_windows_unc_path_case_insensitive() -> None:
    result = check_path_within_library_pure(
        "\\\\SERVER\\Share\\Music\\Artist\\a.flac",
        "\\\\server\\share\\music",
        windows=True,
    )
    assert result.suffix == ".flac"
    with pytest.raises(UnsafePathError, match="outside"):
        check_path_within_library_pure(
            "\\\\server\\other\\music\\a.flac",
            "\\\\server\\share\\music",
            windows=True,
        )


def test_windows_style_detection() -> None:
    assert not is_windows_style_path("/music/a.flac")
    assert not is_windows_style_path("relative/a.flac")
    assert is_windows_style_path("c:/Music/a.flac")


def test_real_path_resolution_success(tmp_path: Path) -> None:
    music = tmp_path / "music"
    track = music / "Artist" / "Album" / "01 Track.flac"
    track.parent.mkdir(parents=True)
    track.write_bytes(b"data")
    validated = resolve_library_path(str(track), music)
    assert validated.raw_path == str(track)
    assert validated.path == track.resolve()
    assert validated.suffix == ".flac"
    assert validated.size == 4
    assert validated.mtime_ns == track.stat().st_mtime_ns
    assert validated.path_key() == str(track.resolve())


def test_real_path_resolution_fail_closed(tmp_path: Path) -> None:
    music = tmp_path / "music"
    music.mkdir()
    outside = tmp_path / "outside.flac"
    outside.write_bytes(b"outside")
    with pytest.raises(UnsafePathError, match="outside"):
        resolve_library_path(str(outside), music)
    with pytest.raises(UnsafePathError, match="not absolute"):
        resolve_library_path("fake/01.flac", music)
    with pytest.raises(UnsafePathError, match="does not exist"):
        resolve_library_path(str(music / "missing.flac"), music)
    directory = music / "dir.flac"
    directory.mkdir()
    with pytest.raises(UnsafePathError, match="not a regular file"):
        resolve_library_path(str(directory), music)
    with pytest.raises(UnsafePathError):
        resolve_library_path("C:\\Music\\a.flac", music)


def test_symlink_escape_rejected(tmp_path: Path) -> None:
    music = tmp_path / "music"
    music.mkdir()
    outside = tmp_path / "outside.flac"
    outside.write_bytes(b"outside")
    link = music / "link.flac"
    try:
        link.symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")
    with pytest.raises(UnsafePathError, match="escapes|outside"):
        resolve_library_path(str(link), music)
