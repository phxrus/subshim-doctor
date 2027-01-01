"""Identifier normalization and secret redaction tests."""

from __future__ import annotations

from subshim_doctor.identifiers import (
    normalize_isrc,
    normalize_isrc_values,
    normalize_mbid,
    provider_prefix,
)
from subshim_doctor.redact import redact_mapping, redact_text


def test_isrc_normalization_and_absence() -> None:
    assert normalize_isrc("  usabc1200001 ") == "USABC1200001"
    assert normalize_isrc("") is None
    assert normalize_isrc("   ") is None
    assert normalize_isrc(None) is None
    assert normalize_isrc(123) is None
    assert normalize_isrc_values([" usabc1200001 ", "", None, "USABC1200001"]) == (
        frozenset({"USABC1200001"})
    )
    assert normalize_isrc_values("usabc1200001") == frozenset({"USABC1200001"})
    assert normalize_isrc_values([]) == frozenset()
    assert normalize_isrc_values(None) == frozenset()


def test_mbid_normalization_and_absence() -> None:
    assert normalize_mbid(" ABCDEF01-2345-6789-ABCD-EF0123456789 ") == (
        "abcdef01-2345-6789-abcd-ef0123456789"
    )
    assert normalize_mbid("") is None
    assert normalize_mbid("   ") is None
    assert normalize_mbid(None) is None


def test_provider_prefix() -> None:
    assert provider_prefix("yandex:track:789") == "yandex"
    assert provider_prefix("zvuk:track:1") == "zvuk"
    assert provider_prefix("noseparator") == "unknown"
    assert provider_prefix(":track:1") == "unknown"


def test_redact_text_removes_secrets_userinfo_and_auth_params() -> None:
    text = (
        "password=supersecret url=http://user:supersecret@host/x "
        "query?u=alice&p=supersecret&t=token123&s=salt99&ok=keep"
    )
    redacted = redact_text(text, ["supersecret"])
    assert "supersecret" not in redacted
    assert "alice" not in redacted
    assert "token123" not in redacted
    assert "salt99" not in redacted
    assert "ok=keep" in redacted
    assert "http://***@host/x" in redacted


def test_redact_mapping_masks_auth_keys_only() -> None:
    params = {"u": "alice", "p": "secret", "t": "tok", "s": "salt", "query": "keep"}
    assert redact_mapping(params) == {
        "u": "***",
        "p": "***",
        "t": "***",
        "s": "***",
        "query": "keep",
    }
