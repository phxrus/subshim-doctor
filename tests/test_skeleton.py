"""Smoke tests for the repository skeleton."""

import json
from pathlib import Path

import subshim_doctor


def test_package_has_version() -> None:
    assert isinstance(subshim_doctor.__version__, str)
    assert subshim_doctor.__version__


def test_config_schema_stub_is_valid() -> None:
    schema_path = Path(__file__).resolve().parents[1] / "docs" / "config.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert schema["$schema"]
    assert schema["title"]
    assert schema["type"] == "object"
