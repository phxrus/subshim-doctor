"""Read-only state loading and freshness checks per ADR-0001."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

_ALLOWED_APPLY_STATUSES = frozenset(
    {"publishing", "applied", "rolled_back", "failed", "skipped"}
)


class StateError(Exception):
    """State file is unreadable, invalid, or an unsupported version (fatal)."""


@dataclass(frozen=True)
class RecoveryIntent:
    song_id: str
    path: str | None
    temp_path: str | None
    trash_path: str | None


@dataclass(frozen=True)
class StateEntry:
    song_id: str
    path: str | None
    suffix: str | None
    size: int | None
    mtime_ns: int | None
    checked_at: datetime | None
    best_candidate: dict[str, object] | None
    apply_status: str | None


@dataclass(frozen=True)
class StateData:
    tracks: dict[str, StateEntry]
    recovery_intents: tuple[RecoveryIntent, ...]


def _parse_datetime(value: str, *, state_path: Path, context: str) -> datetime:
    text = value.strip()
    if not text:
        raise StateError(f"state file {state_path}: {context} is empty")
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise StateError(
            f"state file {state_path}: {context} is not valid ISO 8601"
        ) from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _optional_str_field(
    mapping: dict[str, object], key: str, *, state_path: Path, context: str
) -> str | None:
    value = mapping.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise StateError(
            f"state file {state_path}: {context}.{key} must be a string or null"
        )
    return value


def _optional_int_field(
    mapping: dict[str, object], key: str, *, state_path: Path, context: str
) -> int | None:
    value = mapping.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise StateError(
            f"state file {state_path}: {context}.{key} must be an integer or null"
        )
    return value


def _validate_best_candidate(
    raw: object, *, state_path: Path, context: str
) -> dict[str, object] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise StateError(
            f"state file {state_path}: {context}.best_candidate "
            "must be an object or null"
        )
    best = cast(dict[str, object], raw)
    subshim_id = best.get("subshim_id")
    if not isinstance(subshim_id, str) or not subshim_id.strip():
        raise StateError(
            f"state file {state_path}: {context}.best_candidate.subshim_id "
            "must be a non-empty string"
        )
    reported = best.get("reported")
    if reported is not None and not isinstance(reported, dict):
        raise StateError(
            f"state file {state_path}: {context}.best_candidate.reported "
            "must be an object or null"
        )
    matched_values = best.get("matched_values")
    if matched_values is not None and not isinstance(matched_values, dict):
        raise StateError(
            f"state file {state_path}: {context}.best_candidate.matched_values "
            "must be an object or null"
        )
    return best


def _validate_apply(
    raw: object, *, state_path: Path, context: str, song_id: str, path: str | None
) -> tuple[str | None, RecoveryIntent | None]:
    if raw is None:
        return None, None
    if not isinstance(raw, dict):
        raise StateError(
            f"state file {state_path}: {context}.apply must be an object or null"
        )
    apply = cast(dict[str, object], raw)
    status = apply.get("status")
    if not isinstance(status, str) or status not in _ALLOWED_APPLY_STATUSES:
        raise StateError(
            f"state file {state_path}: {context}.apply.status "
            "is not a supported apply status"
        )
    temp_path = _optional_str_field(
        apply, "temp_path", state_path=state_path, context=f"{context}.apply"
    )
    trash_path = _optional_str_field(
        apply, "trash_path", state_path=state_path, context=f"{context}.apply"
    )
    if status == "publishing":
        return status, RecoveryIntent(
            song_id=song_id,
            path=path,
            temp_path=temp_path,
            trash_path=trash_path,
        )
    return status, None


def load_state(path: Path) -> StateData:
    """Read state if present; reject unreadable/invalid/wrong-version files."""

    if not path.exists():
        if path.is_symlink():
            raise StateError(f"state file {path} is unreadable: broken symbolic link")
        return StateData(tracks={}, recovery_intents=())
    if not path.is_file():
        raise StateError(f"state file {path} is not a regular file")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        message = getattr(exc, "strerror", None) or "cannot be read"
        raise StateError(f"state file {path} is unreadable: {message}") from exc
    try:
        payload: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise StateError(
            f"state file {path} is invalid JSON (line {exc.lineno}, column {exc.colno})"
        ) from exc
    if not isinstance(payload, dict):
        raise StateError(f"state file {path} is invalid: top level must be an object")
    data = cast(dict[str, object], payload)
    version = data.get("schema_version")
    if isinstance(version, bool) or version != 1:
        raise StateError(f"state file {path}: unsupported schema_version {version!r}")
    raw_tracks = data.get("tracks")
    if not isinstance(raw_tracks, dict):
        raise StateError(f"state file {path} is invalid: tracks must be an object")
    tracks: dict[str, StateEntry] = {}
    recovery: list[RecoveryIntent] = []
    for raw_song_id, raw_entry in cast(dict[object, object], raw_tracks).items():
        if not isinstance(raw_song_id, str) or not raw_song_id:
            raise StateError(
                f"state file {path} is invalid: track keys must be non-empty strings"
            )
        song_id = raw_song_id
        context = f"tracks.{song_id}"
        if not isinstance(raw_entry, dict):
            raise StateError(f"state file {path}: {context} must be an object")
        entry_dict = cast(dict[str, object], raw_entry)
        stored_song_id = _optional_str_field(
            entry_dict, "song_id", state_path=path, context=context
        )
        if stored_song_id is not None and stored_song_id != song_id:
            raise StateError(
                f"state file {path}: {context}.song_id does not match its track key"
            )
        entry_path = _optional_str_field(
            entry_dict, "path", state_path=path, context=context
        )
        suffix = _optional_str_field(
            entry_dict, "suffix", state_path=path, context=context
        )
        size = _optional_int_field(entry_dict, "size", state_path=path, context=context)
        mtime_ns = _optional_int_field(
            entry_dict, "mtime_ns", state_path=path, context=context
        )
        raw_checked_at = _optional_str_field(
            entry_dict, "checked_at", state_path=path, context=context
        )
        checked_at = (
            _parse_datetime(
                raw_checked_at, state_path=path, context=f"{context}.checked_at"
            )
            if raw_checked_at is not None
            else None
        )
        best_candidate = _validate_best_candidate(
            entry_dict.get("best_candidate"), state_path=path, context=context
        )
        apply_status, recovery_intent = _validate_apply(
            entry_dict.get("apply"),
            state_path=path,
            context=context,
            song_id=song_id,
            path=entry_path,
        )
        if recovery_intent is not None:
            recovery.append(recovery_intent)
        tracks[song_id] = StateEntry(
            song_id=song_id,
            path=entry_path,
            suffix=suffix,
            size=size,
            mtime_ns=mtime_ns,
            checked_at=checked_at,
            best_candidate=best_candidate,
            apply_status=apply_status,
        )
    return StateData(tracks=tracks, recovery_intents=tuple(recovery))


def _path_key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _suffix_key(suffix: str) -> str:
    normalized = suffix.strip().lower()
    if normalized and not normalized.startswith("."):
        normalized = f".{normalized}"
    return normalized


def is_entry_fresh(
    entry: StateEntry,
    *,
    now: datetime,
    ttl_days: int,
    current_path_key: str,
    current_suffix: str,
    current_size: int,
    current_mtime_ns: int,
) -> bool:
    """Entry is fresh only if TTL holds and file snapshot still matches."""

    if entry.apply_status == "publishing":
        return False
    if entry.checked_at is None:
        return False
    if entry.checked_at < now - timedelta(days=ttl_days):
        return False
    if (
        entry.path is None
        or entry.suffix is None
        or entry.size is None
        or entry.mtime_ns is None
    ):
        return False
    if _path_key(entry.path) != _path_key(current_path_key):
        return False
    if _suffix_key(entry.suffix) != _suffix_key(current_suffix):
        return False
    if entry.size != current_size or entry.mtime_ns != current_mtime_ns:
        return False
    return True
