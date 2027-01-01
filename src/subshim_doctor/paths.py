"""Platform-neutral library path validation.

Path comparisons use :class:`pathlib.PurePosixPath` and
:class:`pathlib.PureWindowsPath` so POSIX-style and Windows-style path strings
are evaluated with their own rules regardless of the host OS. Filesystem
resolution is layered on top and only runs for the host platform's paths.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


class UnsafePathError(ValueError):
    """A library path is simulated, unsafe, or outside ``library.root``."""


def is_windows_style_path(text: str) -> bool:
    """Return whether *text* looks like a Windows absolute path string."""

    return bool(_WINDOWS_DRIVE_RE.match(text)) or text.startswith("\\\\")


def _pure_path(text: str, *, windows: bool) -> PurePath:
    if windows:
        return PureWindowsPath(text)
    return PurePosixPath(text)


def _normalized_absolute_parts(text: str, *, windows: bool) -> tuple[str, ...]:
    pure = _pure_path(text, windows=windows)
    if not pure.is_absolute():
        raise UnsafePathError("path is not absolute (simulated or fake path)")
    anchor = pure.anchor
    if not anchor:
        raise UnsafePathError("path has no filesystem anchor")
    stack: list[str] = []
    parts = pure.parts
    # The first part is the anchor (drive/UNC share/root) for absolute paths.
    for part in parts[1:]:
        if part in ("", "."):
            continue
        if part == "..":
            if not stack:
                raise UnsafePathError("path escapes above its filesystem root")
            stack.pop()
            continue
        stack.append(part)
    return (anchor, *stack)


def _part_key(part: str, *, windows: bool) -> str:
    return part.casefold() if windows else part


def _parts_within(
    candidate: tuple[str, ...], root: tuple[str, ...], *, windows: bool
) -> bool:
    if len(candidate) <= len(root):
        return False
    for candidate_part, root_part in zip(candidate[: len(root)], root, strict=True):
        if _part_key(candidate_part, windows=windows) != _part_key(
            root_part, windows=windows
        ):
            return False
    return True


@dataclass(frozen=True)
class PurePathCheck:
    """Result of the platform-neutral containment check."""

    normalized_parts: tuple[str, ...]
    suffix: str


def check_path_within_library_pure(
    raw_path: str, root: str, *, windows: bool | None = None
) -> PurePathCheck:
    """Validate *raw_path* against *root* using pure path semantics."""

    if not raw_path or not raw_path.strip():
        raise UnsafePathError("path is empty")
    use_windows = is_windows_style_path(root) if windows is None else windows
    root_parts = _normalized_absolute_parts(root, windows=use_windows)
    candidate_parts = _normalized_absolute_parts(raw_path, windows=use_windows)
    if not _parts_within(candidate_parts, root_parts, windows=use_windows):
        raise UnsafePathError("path is outside library.root")
    suffix = _pure_path(raw_path, windows=use_windows).suffix.lower()
    return PurePathCheck(normalized_parts=candidate_parts, suffix=suffix)


@dataclass(frozen=True)
class ValidatedLibraryPath:
    """A validated real library file with read-only facts."""

    raw_path: str
    path: Path
    suffix: str
    size: int
    mtime_ns: int

    def path_key(self) -> str:
        """Stable comparison key for the stored real path."""

        return str(self.path)


def _is_inside_fs(candidate: Path, root: Path) -> bool:
    root_key = os.path.normcase(str(root))
    candidate_key = os.path.normcase(str(candidate))
    try:
        common = os.path.commonpath([root_key, candidate_key])
    except ValueError:
        return False
    return common == root_key and candidate_key != root_key


def resolve_library_path(raw_path: str, root_path: Path) -> ValidatedLibraryPath:
    """Resolve *raw_path* inside *root_path* and fail closed on unsafe paths."""

    root_str = str(root_path)
    windows = os.name == "nt" or is_windows_style_path(root_str)
    pure_check = check_path_within_library_pure(raw_path, root_str, windows=windows)
    try:
        root_real = root_path.resolve(strict=True)
    except OSError as exc:
        raise UnsafePathError("library.root cannot be resolved") from exc
    if not root_real.is_dir():
        raise UnsafePathError("library.root is not a directory")
    try:
        candidate = Path(raw_path)
    except (TypeError, ValueError) as exc:
        raise UnsafePathError("path is not a valid filesystem path") from exc
    if not candidate.is_absolute():
        raise UnsafePathError("path is not absolute (simulated or fake path)")
    try:
        real = candidate.resolve(strict=True)
    except OSError as exc:
        message = exc.strerror or "cannot be resolved"
        raise UnsafePathError(
            f"path does not exist or cannot be resolved: {message}"
        ) from exc
    if not _is_inside_fs(real, root_real):
        raise UnsafePathError("resolved path escapes library.root")
    if not real.is_file():
        raise UnsafePathError("path is not a regular file")
    try:
        stat_result = real.stat()
    except OSError as exc:
        message = exc.strerror or "cannot be stat'ed"
        raise UnsafePathError(f"path cannot be read: {message}") from exc
    return ValidatedLibraryPath(
        raw_path=raw_path,
        path=real,
        suffix=pure_check.suffix,
        size=stat_result.st_size,
        mtime_ns=stat_result.st_mtime_ns,
    )
