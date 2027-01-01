"""Configuration loading, precedence, and validation tests."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from subshim_doctor.config import ConfigError, load_settings, parse_yaml_mapping


def base_env(tmp_path: Path) -> dict[str, str]:
    music = tmp_path / "music"
    music.mkdir(exist_ok=True)
    return {
        "SUBSHIM_DOCTOR_NAVIDROME__URL": "http://nav.example",
        "SUBSHIM_DOCTOR_NAVIDROME__USERNAME": "nav-user",
        "SUBSHIM_DOCTOR_NAVIDROME__PASSWORD": "nav-secret",
        "SUBSHIM_DOCTOR_SUBSHIM__URL": "http://sub.example",
        "SUBSHIM_DOCTOR_SUBSHIM__USERNAME": "sub-user",
        "SUBSHIM_DOCTOR_SUBSHIM__PASSWORD": "sub-secret",
        "SUBSHIM_DOCTOR_LIBRARY__ROOT": str(music),
        "SUBSHIM_DOCTOR_STATE__PATH": str(tmp_path / "state.json"),
    }


def write_yaml_config(
    path: Path,
    tmp_path: Path,
    *,
    extra_lines: list[str] | None = None,
) -> Path:
    music = tmp_path / "music"
    music.mkdir(exist_ok=True)
    lines = [
        "navidrome:",
        f"  url: {json.dumps('http://nav.example')}",
        f"  username: {json.dumps('yaml-nav-user')}",
        "subshim:",
        f"  url: {json.dumps('http://sub.example')}",
        f"  username: {json.dumps('yaml-sub-user')}",
        "library:",
        f"  root: {json.dumps(str(music))}",
        "state:",
        f"  path: {json.dumps(str(tmp_path / 'state.json'))}",
        "  ttl_days: 10",
    ]
    if extra_lines:
        lines.extend(extra_lines)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_defaults_and_env_configuration(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    settings = load_settings(environ=env, cwd=tmp_path)
    assert settings.navidrome.url == "http://nav.example"
    assert settings.navidrome.username == "nav-user"
    assert settings.navidrome.password == "nav-secret"
    assert settings.subshim.password == "sub-secret"
    assert settings.library.root == (tmp_path / "music").resolve()
    assert settings.state.path == (tmp_path / "state.json").resolve()
    assert settings.state.ttl_days == 30
    assert settings.dry_run is True
    assert settings.trash.retention_days == 30
    assert settings.runtime.concurrency == 1
    assert settings.runtime.max_requests_per_second == 4.0
    assert settings.runtime.request_timeout_seconds == 30.0
    assert not settings.state.path.exists()
    assert "nav-secret" not in repr(settings.navidrome)


def test_yaml_then_env_then_cli_precedence(tmp_path: Path) -> None:
    config = write_yaml_config(tmp_path / "config.yaml", tmp_path)
    env = base_env(tmp_path)
    env["SUBSHIM_DOCTOR_STATE__TTL_DAYS"] = "22"
    env["SUBSHIM_DOCTOR_NAVIDROME__URL"] = "https://env-nav.example/"
    del env["SUBSHIM_DOCTOR_NAVIDROME__USERNAME"]
    settings = load_settings(
        config,
        cli_dry_run=True,
        environ=env,
        cwd=tmp_path,
    )
    assert settings.navidrome.url == "https://env-nav.example"
    assert settings.navidrome.username == "yaml-nav-user"
    assert settings.state.ttl_days == 22
    assert settings.dry_run is True


def test_default_missing_config_ok_and_explicit_missing_fails(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    load_settings(environ=env, cwd=tmp_path)
    with pytest.raises(ConfigError, match="configuration file not found"):
        load_settings(tmp_path / "missing.yaml", environ=env, cwd=tmp_path)


def test_existing_default_config_is_loaded_and_invalid_fails(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    env["SUBSHIM_DOCTOR_NAVIDROME__USERNAME"] = "from-env"
    write_yaml_config(tmp_path / "config.yaml", tmp_path)
    settings = load_settings(environ=env, cwd=tmp_path)
    assert settings.navidrome.username == "from-env"
    (tmp_path / "config.yaml").write_text("navidrome: [bad\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid configuration file"):
        load_settings(environ=env, cwd=tmp_path)


def test_missing_required_values_name_key_and_env(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    del env["SUBSHIM_DOCTOR_NAVIDROME__URL"]
    with pytest.raises(
        ConfigError,
        match="missing required configuration value: navidrome.url "
        "\\(env SUBSHIM_DOCTOR_NAVIDROME__URL\\)",
    ):
        load_settings(environ=env, cwd=tmp_path)


def test_password_in_yaml_is_rejected(tmp_path: Path) -> None:
    config = write_yaml_config(tmp_path / "config.yaml", tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "navidrome:\n", "navidrome:\n  password: leaked\n", 1
        ),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="secret configuration key"):
        load_settings(config, environ=base_env(tmp_path), cwd=tmp_path)


def test_password_and_unknown_keys_in_yaml_rejected(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    config = tmp_path / "config.yaml"
    config.write_text("unknown_key: value\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown configuration key"):
        load_settings(config, environ=env, cwd=tmp_path)


def test_env_unknown_and_invalid_names_rejected(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    env["SUBSHIM_DOCTOR_UNKNOWN__KEY"] = "x"
    with pytest.raises(ConfigError, match="unknown environment configuration key"):
        load_settings(environ=env, cwd=tmp_path)

    env = base_env(tmp_path)
    env["SUBSHIM_DOCTOR_"] = "x"
    with pytest.raises(ConfigError, match="invalid environment variable name"):
        load_settings(environ=env, cwd=tmp_path)

    env = base_env(tmp_path)
    env["SUBSHIM_DOCTOR_NAVIDROME"] = "x"
    with pytest.raises(ConfigError, match="targets a mapping section"):
        load_settings(environ=env, cwd=tmp_path)


def test_dry_run_false_rejected_from_yaml_and_env(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    config = tmp_path / "config.yaml"
    config.write_text(
        "\n".join(
            [
                "navidrome:",
                "  url: http://nav.example",
                "  username: user",
                "subshim:",
                "  url: http://sub.example",
                "  username: user",
                "library:",
                f"  root: {json.dumps(str(tmp_path / 'music'))}",
                "state:",
                f"  path: {json.dumps(str(tmp_path / 'state.json'))}",
                "dry_run: false",
                "",
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="dry_run=false"):
        load_settings(config, cli_dry_run=True, environ=env, cwd=tmp_path)

    config.unlink()
    env_false = base_env(tmp_path)
    env_false["SUBSHIM_DOCTOR_DRY_RUN"] = "false"
    with pytest.raises(ConfigError, match="dry_run=false"):
        load_settings(cli_dry_run=True, environ=env_false, cwd=tmp_path)

    env_bad = base_env(tmp_path)
    env_bad["SUBSHIM_DOCTOR_DRY_RUN"] = "maybe"
    with pytest.raises(ConfigError, match="expected true or false"):
        load_settings(environ=env_bad, cwd=tmp_path)


def test_invalid_values_rejected(tmp_path: Path) -> None:
    cases = [
        ("SUBSHIM_DOCTOR_STATE__TTL_DAYS", "0", "state.ttl_days"),
        ("SUBSHIM_DOCTOR_STATE__TTL_DAYS", "abc", "state.ttl_days"),
        ("SUBSHIM_DOCTOR_TRASH__RETENTION_DAYS", "-1", "trash.retention_days"),
        ("SUBSHIM_DOCTOR_RUNTIME__CONCURRENCY", "0", "runtime.concurrency"),
        (
            "SUBSHIM_DOCTOR_RUNTIME__MAX_REQUESTS_PER_SECOND",
            "0",
            "runtime.max_requests_per_second",
        ),
        (
            "SUBSHIM_DOCTOR_RUNTIME__REQUEST_TIMEOUT_SECONDS",
            "nan",
            "runtime.request_timeout_seconds",
        ),
        ("SUBSHIM_DOCTOR_LIBRARY__ROOT", "relative/music", "library.root"),
        ("SUBSHIM_DOCTOR_STATE__PATH", "relative-state.json", "state.path"),
    ]
    for name, value, path in cases:
        env = base_env(tmp_path)
        env[name] = value
        with pytest.raises(ConfigError, match=path.replace(".", r"\.")):
            load_settings(environ=env, cwd=tmp_path)


def test_trash_retention_zero_allowed(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    env["SUBSHIM_DOCTOR_TRASH__RETENTION_DAYS"] = "0"
    settings = load_settings(environ=env, cwd=tmp_path)
    assert settings.trash.retention_days == 0


def test_library_root_and_state_path_validation(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    missing_root = tmp_path / "missing"
    env["SUBSHIM_DOCTOR_LIBRARY__ROOT"] = str(missing_root)
    with pytest.raises(ConfigError, match="library.root"):
        load_settings(environ=env, cwd=tmp_path)

    a_file = tmp_path / "file.txt"
    a_file.write_text("x", encoding="utf-8")
    env = base_env(tmp_path)
    env["SUBSHIM_DOCTOR_LIBRARY__ROOT"] = str(a_file)
    with pytest.raises(ConfigError, match="library.root"):
        load_settings(environ=env, cwd=tmp_path)

    env = base_env(tmp_path)
    env["SUBSHIM_DOCTOR_STATE__PATH"] = str(tmp_path / "missing-dir" / "state.json")
    with pytest.raises(ConfigError, match="parent directory does not exist"):
        load_settings(environ=env, cwd=tmp_path)

    env = base_env(tmp_path)
    env["SUBSHIM_DOCTOR_STATE__PATH"] = str(tmp_path / "a" / ".." / "state.json")
    with pytest.raises(ConfigError, match="must not contain"):
        load_settings(environ=env, cwd=tmp_path)

    state_dir = tmp_path / "state-dir"
    state_dir.mkdir()
    env = base_env(tmp_path)
    env["SUBSHIM_DOCTOR_STATE__PATH"] = str(state_dir)
    with pytest.raises(ConfigError, match="must not be a directory"):
        load_settings(environ=env, cwd=tmp_path)


def test_url_validation(tmp_path: Path) -> None:
    for bad_url in [
        "ftp://nav.example",
        "http://user:pass@nav.example",
        "http://nav.example?x=1",
        "http://nav.example#frag",
        "not a url",
    ]:
        env = base_env(tmp_path)
        env["SUBSHIM_DOCTOR_NAVIDROME__URL"] = bad_url
        with pytest.raises(ConfigError, match="navidrome.url"):
            load_settings(environ=env, cwd=tmp_path)


def test_dollar_braces_are_not_expanded(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    env["SUBSHIM_DOCTOR_NAVIDROME__USERNAME"] = "${HOME}"
    settings = load_settings(environ=env, cwd=tmp_path)
    assert settings.navidrome.username == "${HOME}"


def test_strict_yaml_subset_errors(tmp_path: Path) -> None:
    bad_documents = [
        "navidrome:\n\turl: x\n",
        "navidrome:\n  url: [a, b]\n",
        "navidrome:\n  url: |\n    text\n",
        "navidrome:\n  url: x\n  url: y\n",
        "---\na: b\n",
        "navidrome:\n  url: 'unterminated\n",
        "  indented: x\n",
        "navidrome:\n  - item\n",
    ]
    for document in bad_documents:
        with pytest.raises(ConfigError):
            parse_yaml_mapping(document)
    parsed = parse_yaml_mapping(
        "# comment\nnavidrome:\n  url: 'http://x' # trailing\n  count: 3\n"
    )
    assert parsed == {"navidrome": {"url": "http://x", "count": 3}}


def test_config_does_not_read_unrelated_environment(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    env["PATH"] = os.environ.get("PATH", "")
    settings = load_settings(environ=env, cwd=tmp_path)
    assert settings.library.root.is_dir()
