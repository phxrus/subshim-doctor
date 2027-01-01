"""Configuration loading and validation per ADR-0001.

Precedence is built-in defaults -> YAML config file -> ``SUBSHIM_DOCTOR_*``
environment -> CLI. Secrets are environment-only. A small strict YAML subset
is parsed so the project needs no runtime dependencies.
"""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

from .redact import redact_text

_ENV_PREFIX = "SUBSHIM_DOCTOR_"
_SECRET_PATHS = frozenset({"navidrome.password", "subshim.password"})

# Leaf values are None; nested mappings are dict[str, object].
_SCHEMA: dict[str, object] = {
    "navidrome": {"url": None, "username": None, "password": None},
    "subshim": {"url": None, "username": None, "password": None},
    "library": {"root": None},
    "state": {"path": None, "ttl_days": None},
    "dry_run": None,
    "trash": {"retention_days": None},
    "runtime": {
        "concurrency": None,
        "max_requests_per_second": None,
        "request_timeout_seconds": None,
    },
}

_DEFAULTS: dict[str, object] = {
    "state": {"ttl_days": 30},
    "dry_run": True,
    "trash": {"retention_days": 30},
    "runtime": {
        "concurrency": 1,
        "max_requests_per_second": 4.0,
        "request_timeout_seconds": 30.0,
    },
}

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?$")


class ConfigError(ValueError):
    """Configuration is invalid; the run must stop before any I/O action."""


@dataclass(frozen=True)
class NavidromeConfig:
    url: str
    username: str
    password: str = field(repr=False)


@dataclass(frozen=True)
class SubshimConfig:
    url: str
    username: str
    password: str = field(repr=False)


@dataclass(frozen=True)
class LibraryConfig:
    root: Path


@dataclass(frozen=True)
class StateConfig:
    path: Path
    ttl_days: int


@dataclass(frozen=True)
class TrashConfig:
    retention_days: int


@dataclass(frozen=True)
class RuntimeConfig:
    concurrency: int
    max_requests_per_second: float
    request_timeout_seconds: float


@dataclass(frozen=True)
class Settings:
    navidrome: NavidromeConfig
    subshim: SubshimConfig
    library: LibraryConfig
    state: StateConfig
    dry_run: bool
    trash: TrashConfig
    runtime: RuntimeConfig

    def secrets(self) -> tuple[str, ...]:
        return (self.navidrome.password, self.subshim.password)

    def redact(self, text: str) -> str:
        return redact_text(text, self.secrets())


@dataclass(frozen=True)
class _YamlLine:
    indent: int
    content: str
    lineno: int


def _strip_yaml_comment(line: str) -> str:
    out: list[str] = []
    quote: str | None = None
    index = 0
    while index < len(line):
        char = line[index]
        if quote is not None:
            out.append(char)
            if char == quote:
                if quote == "'" and index + 1 < len(line) and line[index + 1] == "'":
                    out.append(line[index + 1])
                    index += 2
                    continue
                quote = None
            elif char == "\\" and quote == '"' and index + 1 < len(line):
                out.append(line[index + 1])
                index += 2
                continue
            index += 1
            continue
        if char in ("'", '"'):
            quote = char
            out.append(char)
            index += 1
            continue
        if char == "#" and (index == 0 or line[index - 1].isspace()):
            break
        out.append(char)
        index += 1
    return "".join(out)


def _split_key_value(content: str, lineno: int) -> tuple[str, str]:
    quote: str | None = None
    index = 0
    colon_index: int | None = None
    while index < len(content):
        char = content[index]
        if quote is not None:
            if char == quote:
                if (
                    quote == "'"
                    and index + 1 < len(content)
                    and content[index + 1] == "'"
                ):
                    index += 2
                    continue
                quote = None
            elif char == "\\" and quote == '"' and index + 1 < len(content):
                index += 2
                continue
            index += 1
            continue
        if char in ("'", '"'):
            quote = char
        elif char == ":":
            colon_index = index
            break
        index += 1
    if colon_index is None:
        raise ConfigError(f"line {lineno}: expected 'key: value'")
    key_text = content[:colon_index].strip()
    value_text = content[colon_index + 1 :].strip()
    if not key_text:
        raise ConfigError(f"line {lineno}: empty mapping key")
    if key_text[0] in ("'", '"'):
        parsed_key = _parse_yaml_scalar(key_text, lineno)
        if not isinstance(parsed_key, str) or not parsed_key:
            raise ConfigError(f"line {lineno}: mapping key must be a non-empty string")
        key = parsed_key
    else:
        key = key_text
    return key, value_text


def _parse_yaml_scalar(text: str, lineno: int) -> object:
    text = text.strip()
    if not text:
        return None
    if text[0] in ("'", '"'):
        quote = text[0]
        if len(text) < 2 or text[-1] != quote:
            raise ConfigError(f"line {lineno}: unterminated quoted string")
        inner = text[1:-1]
        if quote == "'":
            return inner.replace("''", "'")
        try:
            parsed: object = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"line {lineno}: invalid quoted string") from exc
        if not isinstance(parsed, str):
            raise ConfigError(f"line {lineno}: invalid quoted string")
        return parsed
    if text[0] in ("[", "{", "&", "*", "!", "|", ">", "%", "@", "`"):
        raise ConfigError(f"line {lineno}: unsupported YAML construct")
    lower = text.lower()
    if lower in ("true", "false"):
        return lower == "true"
    if text in ("null", "Null", "NULL", "~"):
        return None
    if _INT_RE.fullmatch(text):
        try:
            return int(text)
        except ValueError as exc:
            raise ConfigError(f"line {lineno}: invalid integer") from exc
    if _FLOAT_RE.fullmatch(text):
        try:
            value = float(text)
        except ValueError as exc:
            raise ConfigError(f"line {lineno}: invalid number") from exc
        if not math.isfinite(value):
            raise ConfigError(f"line {lineno}: invalid number")
        return value
    return text


def _parse_yaml_block(
    lines: list[_YamlLine], index: int, indent: int
) -> tuple[dict[str, object], int]:
    result: dict[str, object] = {}
    while index < len(lines):
        line = lines[index]
        if line.indent < indent:
            break
        if line.indent > indent:
            raise ConfigError(f"line {line.lineno}: unexpected indentation")
        key, value_text = _split_key_value(line.content, line.lineno)
        if key in result:
            raise ConfigError(f"line {line.lineno}: duplicate key '{key}'")
        index += 1
        if value_text == "":
            if index < len(lines) and lines[index].indent > indent:
                child_indent = lines[index].indent
                child, index = _parse_yaml_block(lines, index, child_indent)
                result[key] = child
            else:
                result[key] = None
        else:
            result[key] = _parse_yaml_scalar(value_text, line.lineno)
            if index < len(lines) and lines[index].indent > indent:
                raise ConfigError(
                    f"line {lines[index].lineno}: unexpected indentation "
                    "after scalar value"
                )
    return result, index


def parse_yaml_mapping(text: str) -> dict[str, object]:
    """Parse a small strict YAML subset: nested block mappings and scalars."""

    text = text.lstrip("\ufeff")
    lines: list[_YamlLine] = []
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        stripped = _strip_yaml_comment(raw_line).rstrip()
        if not stripped.strip():
            continue
        leading = stripped[: len(stripped) - len(stripped.lstrip(" \t"))]
        if "\t" in leading:
            raise ConfigError(f"line {lineno}: tabs are not allowed for indentation")
        indent = len(leading)
        content = stripped[indent:]
        if content in ("---", "...") or content.startswith("--- "):
            raise ConfigError(f"line {lineno}: multi-document YAML is not supported")
        if content == "-" or content.startswith("- "):
            raise ConfigError(f"line {lineno}: YAML sequences are not supported")
        lines.append(_YamlLine(indent=indent, content=content, lineno=lineno))
    if not lines:
        return {}
    if lines[0].indent != 0:
        raise ConfigError("top-level mapping must start at column 0")
    parsed, next_index = _parse_yaml_block(lines, 0, 0)
    if next_index != len(lines):
        raise ConfigError(f"line {lines[next_index].lineno}: unexpected content")
    return parsed


def _env_name_for_path(path: str) -> str:
    return f"{_ENV_PREFIX}{path.replace('.', '__').upper()}"


def _validate_shape(
    data: Mapping[str, object],
    schema: Mapping[str, object],
    prefix: str,
    *,
    allow_secrets: bool,
) -> None:
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else key
        if key not in schema:
            raise ConfigError(f"unknown configuration key: {path}")
        if not allow_secrets and path in _SECRET_PATHS:
            env_name = _env_name_for_path(path)
            raise ConfigError(
                f"secret configuration key '{path}' must be set via environment "
                f"variable {env_name}, not YAML"
            )
        node = schema[key]
        if isinstance(node, dict):
            if not isinstance(value, Mapping):
                raise ConfigError(f"configuration key '{path}' must be a mapping")
            child_schema = cast(dict[str, object], node)
            # Mapping is checked above; convert to a plain view for recursion.
            child_data: dict[str, object] = {}
            for child_key, child_value in value.items():
                if not isinstance(child_key, str):
                    raise ConfigError(
                        f"configuration key '{path}' must use string keys"
                    )
                child_data[child_key] = child_value
            _validate_shape(child_data, child_schema, path, allow_secrets=allow_secrets)
        elif isinstance(value, Mapping):
            raise ConfigError(f"configuration key '{path}' must be a scalar")


def _clone_mapping(mapping: Mapping[str, object]) -> dict[str, object]:
    clone: dict[str, object] = {}
    for key, value in mapping.items():
        if isinstance(value, Mapping):
            value_mapping: dict[str, object] = {}
            for child_key, child_value in value.items():
                if isinstance(child_key, str):
                    value_mapping[child_key] = child_value
            clone[key] = _clone_mapping(value_mapping)
        else:
            clone[key] = value
    return clone


def _deep_merge(base: dict[str, object], override: Mapping[str, object]) -> None:
    for key, value in override.items():
        if isinstance(value, Mapping):
            existing = base.get(key)
            if isinstance(existing, dict):
                target: dict[str, object] = cast(dict[str, object], existing)
            else:
                target = {}
                base[key] = target
            override_dict: dict[str, object] = {}
            for child_key, child_value in value.items():
                if isinstance(child_key, str):
                    override_dict[child_key] = child_value
            _deep_merge(target, override_dict)
        else:
            base[key] = value


def _parse_yaml_file(path: Path) -> dict[str, object]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        message = exc.strerror or "cannot be read"
        raise ConfigError(f"cannot read configuration file {path}: {message}") from exc
    try:
        return parse_yaml_mapping(text)
    except ConfigError as exc:
        raise ConfigError(f"invalid configuration file {path}: {exc}") from exc


def _load_file_config(config_path: str | Path | None, cwd: Path) -> dict[str, object]:
    explicit = config_path is not None
    if config_path is None:
        path = cwd / "config.yaml"
    else:
        candidate = Path(config_path)
        path = candidate if candidate.is_absolute() else cwd / candidate
    if not path.exists():
        if explicit:
            raise ConfigError(f"configuration file not found: {path}")
        return {}
    if not path.is_file():
        raise ConfigError(f"configuration path is not a file: {path}")
    data = _parse_yaml_file(path)
    _validate_shape(data, _SCHEMA, "", allow_secrets=False)
    return data


def _env_data(environ: Mapping[str, str]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, value in environ.items():
        if not name.startswith(_ENV_PREFIX):
            continue
        suffix = name[len(_ENV_PREFIX) :]
        if not suffix:
            raise ConfigError(f"invalid environment variable name: {name}")
        parts = suffix.lower().split("__")
        if any(not part for part in parts):
            raise ConfigError(f"invalid environment variable name: {name}")
        node: object = _SCHEMA
        for index, part in enumerate(parts):
            if not isinstance(node, dict):
                raise ConfigError(f"invalid environment configuration variable: {name}")
            schema_dict = cast(dict[str, object], node)
            if part not in schema_dict:
                raise ConfigError(f"unknown environment configuration key: {name}")
            node = schema_dict[part]
            if index < len(parts) - 1 and not isinstance(node, dict):
                raise ConfigError(f"invalid environment configuration variable: {name}")
        if isinstance(node, dict):
            raise ConfigError(f"environment variable targets a mapping section: {name}")
        target = result
        for part in parts[:-1]:
            existing = target.get(part)
            if existing is None:
                child: dict[str, object] = {}
                target[part] = child
                target = child
            elif isinstance(existing, dict):
                target = cast(dict[str, object], existing)
            else:
                raise ConfigError(
                    f"conflicting environment configuration variable: {name}"
                )
        last = parts[-1]
        if last in target:
            raise ConfigError(f"duplicate environment configuration variable: {name}")
        target[last] = value
    return result


def _raw_get(raw: Mapping[str, object], path: str) -> object:
    node: object = raw
    for part in path.split("."):
        if not isinstance(node, Mapping):
            return None
        mapping = cast(Mapping[str, object], node)
        if part not in mapping:
            return None
        node = mapping[part]
    return node


def _missing(path: str) -> ConfigError:
    env_name = _env_name_for_path(path)
    return ConfigError(f"missing required configuration value: {path} (env {env_name})")


def _raw_str(raw: Mapping[str, object], path: str, *, strip: bool = True) -> str:
    value = _raw_get(raw, path)
    if value is None:
        raise _missing(path)
    if not isinstance(value, str):
        raise ConfigError(f"invalid value for '{path}': expected a string")
    if strip:
        value = value.strip()
        if not value:
            raise _missing(path)
    elif value == "":
        raise _missing(path)
    return value


def _raw_int(raw: Mapping[str, object], path: str, *, min_value: int) -> int:
    value = _raw_get(raw, path)
    if value is None:
        raise _missing(path)
    if isinstance(value, bool):
        raise ConfigError(f"invalid value for '{path}': expected an integer")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and _INT_RE.fullmatch(value.strip()):
        number = int(value.strip())
    else:
        raise ConfigError(f"invalid value for '{path}': expected an integer")
    if number < min_value:
        raise ConfigError(f"invalid value for '{path}': must be >= {min_value}")
    return number


def _raw_float(raw: Mapping[str, object], path: str, *, positive: bool = True) -> float:
    value = _raw_get(raw, path)
    if value is None:
        raise _missing(path)
    if isinstance(value, bool):
        raise ConfigError(f"invalid value for '{path}': expected a number")
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str) and _FLOAT_RE.fullmatch(value.strip()):
        try:
            number = float(value.strip())
        except ValueError as exc:
            raise ConfigError(f"invalid value for '{path}': expected a number") from exc
    else:
        raise ConfigError(f"invalid value for '{path}': expected a number")
    if not math.isfinite(number):
        raise ConfigError(f"invalid value for '{path}': expected a finite number")
    if positive and number <= 0:
        raise ConfigError(f"invalid value for '{path}': must be > 0")
    return number


def _raw_bool(raw: Mapping[str, object], path: str) -> bool:
    value = _raw_get(raw, path)
    if value is None:
        raise _missing(path)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lower = value.strip().lower()
        if lower in ("true", "1"):
            return True
        if lower in ("false", "0"):
            return False
    raise ConfigError(f"invalid value for '{path}': expected true or false")


def _validate_url(value: str, path: str) -> str:
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError as exc:
        raise ConfigError(f"invalid URL for '{path}': malformed URL") from exc
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError(
            f"invalid URL for '{path}': expected an http or https URL with a host"
        )
    if parts.username is not None or parts.password is not None:
        raise ConfigError(f"invalid URL for '{path}': URL userinfo is not allowed")
    if parts.query or parts.fragment:
        raise ConfigError(
            f"invalid URL for '{path}': query and fragment are not allowed"
        )
    return value.strip().rstrip("/")


def _validate_library_root(value: str) -> Path:
    candidate = Path(value)
    if not candidate.is_absolute():
        raise ConfigError("invalid value for 'library.root': must be an absolute path")
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise ConfigError(
            "invalid value for 'library.root': directory does not exist"
        ) from exc
    if not resolved.is_dir():
        raise ConfigError("invalid value for 'library.root': must be a directory")
    return resolved


def _validate_state_path(value: str) -> Path:
    candidate = Path(value)
    if not candidate.is_absolute():
        raise ConfigError("invalid value for 'state.path': must be an absolute path")
    if ".." in candidate.parts:
        raise ConfigError("invalid value for 'state.path': must not contain '..'")
    if not candidate.name or candidate.name in (".", ".."):
        raise ConfigError("invalid value for 'state.path': must name a file")
    parent = candidate.parent
    if not parent.exists():
        raise ConfigError(
            "invalid value for 'state.path': parent directory does not exist"
        )
    if not parent.is_dir():
        raise ConfigError(
            "invalid value for 'state.path': parent path is not a directory"
        )
    try:
        parent_resolved = parent.resolve(strict=True)
    except OSError as exc:
        raise ConfigError(
            "invalid value for 'state.path': parent directory cannot be resolved"
        ) from exc
    if not os.access(parent_resolved, os.W_OK):
        raise ConfigError(
            "invalid value for 'state.path': parent directory is not writable"
        )
    if candidate.exists() and candidate.is_dir():
        raise ConfigError(
            "invalid value for 'state.path': path must not be a directory"
        )
    return parent_resolved / candidate.name


def _parse_settings(raw: Mapping[str, object]) -> Settings:
    navidrome_url = _validate_url(_raw_str(raw, "navidrome.url"), "navidrome.url")
    navidrome_username = _raw_str(raw, "navidrome.username")
    navidrome_password = _raw_str(raw, "navidrome.password", strip=False)
    subshim_url = _validate_url(_raw_str(raw, "subshim.url"), "subshim.url")
    subshim_username = _raw_str(raw, "subshim.username")
    subshim_password = _raw_str(raw, "subshim.password", strip=False)
    library_root = _validate_library_root(_raw_str(raw, "library.root"))
    state_path = _validate_state_path(_raw_str(raw, "state.path"))
    ttl_days = _raw_int(raw, "state.ttl_days", min_value=1)
    retention_days = _raw_int(raw, "trash.retention_days", min_value=0)
    concurrency = _raw_int(raw, "runtime.concurrency", min_value=1)
    max_rps = _raw_float(raw, "runtime.max_requests_per_second", positive=True)
    timeout = _raw_float(raw, "runtime.request_timeout_seconds", positive=True)
    dry_run = _raw_bool(raw, "dry_run")
    if not dry_run:
        raise ConfigError(
            "dry_run=false is not allowed in configuration or environment; "
            "apply mode is CLI-only and is not implemented in this milestone"
        )
    return Settings(
        navidrome=NavidromeConfig(
            url=navidrome_url, username=navidrome_username, password=navidrome_password
        ),
        subshim=SubshimConfig(
            url=subshim_url, username=subshim_username, password=subshim_password
        ),
        library=LibraryConfig(root=library_root),
        state=StateConfig(path=state_path, ttl_days=ttl_days),
        dry_run=dry_run,
        trash=TrashConfig(retention_days=retention_days),
        runtime=RuntimeConfig(
            concurrency=concurrency,
            max_requests_per_second=max_rps,
            request_timeout_seconds=timeout,
        ),
    )


def load_settings(
    config_path: str | Path | None = None,
    *,
    cli_dry_run: bool | None = None,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> Settings:
    """Load, merge, and validate settings without performing any writes."""

    base_dir = Path.cwd() if cwd is None else cwd
    env = os.environ if environ is None else environ
    yaml_data = _load_file_config(config_path, base_dir)
    env_data = _env_data(env)
    for source_name, source_data in (
        ("configuration file", yaml_data),
        ("environment", env_data),
    ):
        if "dry_run" in source_data:
            raw_dry_run = source_data["dry_run"]
            if isinstance(raw_dry_run, bool):
                if not raw_dry_run:
                    raise ConfigError(
                        f"dry_run=false in {source_name} is not allowed; "
                        "apply mode is CLI-only and is not implemented in "
                        "this milestone"
                    )
            elif not (
                isinstance(raw_dry_run, str)
                and raw_dry_run.strip().lower() in ("true", "1", "false", "0")
            ):
                raise ConfigError("invalid value for 'dry_run': expected true or false")
            elif raw_dry_run.strip().lower() in ("false", "0"):
                raise ConfigError(
                    f"dry_run=false in {source_name} is not allowed; "
                    "apply mode is CLI-only and is not implemented in "
                    "this milestone"
                )
    raw = _clone_mapping(_DEFAULTS)
    _deep_merge(raw, yaml_data)
    _deep_merge(raw, env_data)
    # Reject dry_run=false from file/env even if the CLI passed --dry-run.
    dry_run_from_sources = _raw_bool(raw, "dry_run")
    if not dry_run_from_sources:
        raise ConfigError(
            "dry_run=false is not allowed in configuration or environment; "
            "apply mode is CLI-only and is not implemented in this milestone"
        )
    if cli_dry_run is not None:
        if not isinstance(cli_dry_run, bool):
            raise ConfigError("invalid CLI dry_run value")
        raw["dry_run"] = cli_dry_run
    return _parse_settings(raw)
