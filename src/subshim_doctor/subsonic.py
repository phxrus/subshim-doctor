"""Shared Subsonic-compatible request and envelope helpers."""

from __future__ import annotations

import json
from typing import cast

from .http import HttpResponse

CLIENT_NAME = "subshim-doctor"
API_VERSION = "1.16.1"


class SubsonicError(Exception):
    """A Subsonic response failed or is malformed."""

    def __init__(self, message: str, *, category: str = "subsonic error") -> None:
        super().__init__(message)
        self.category = category


class SubsonicAuthError(SubsonicError):
    def __init__(self, message: str) -> None:
        super().__init__(message, category="authentication error")


class SubsonicProtocolError(SubsonicError):
    def __init__(self, message: str) -> None:
        super().__init__(message, category="protocol error")


def subsonic_params(
    username: str, password: str, extra: dict[str, str] | None = None
) -> dict[str, str]:
    params: dict[str, str] = {
        "u": username,
        "p": password,
        "v": API_VERSION,
        "c": CLIENT_NAME,
        "f": "json",
    }
    if extra:
        params.update(extra)
    return params


def parse_subsonic_response(response: HttpResponse, context: str) -> dict[str, object]:
    try:
        decoded = response.body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SubsonicProtocolError(f"{context}: response is not valid UTF-8") from exc
    try:
        payload: object = json.loads(decoded)
    except json.JSONDecodeError as exc:
        raise SubsonicProtocolError(f"{context}: response is not valid JSON") from exc
    if not isinstance(payload, dict):
        raise SubsonicProtocolError(f"{context}: response JSON is not an object")
    raw_envelope = payload.get("subsonic-response")
    if not isinstance(raw_envelope, dict):
        raise SubsonicProtocolError(f"{context}: missing subsonic-response envelope")
    envelope = cast(dict[str, object], raw_envelope)
    status = envelope.get("status")
    if status == "ok":
        return envelope
    if status == "failed":
        raw_error = envelope.get("error")
        code: object = None
        message = ""
        if isinstance(raw_error, dict):
            error_dict = cast(dict[str, object], raw_error)
            code = error_dict.get("code")
            raw_message = error_dict.get("message")
            if isinstance(raw_message, str):
                message = raw_message
        if code in (40, 41):
            raise SubsonicAuthError(f"{context}: authentication failed (code {code})")
        description = f"{context}: Subsonic error code {code}"
        if message:
            description = f"{description}: {message}"
        raise SubsonicError(description, category=f"subsonic error {code}")
    raise SubsonicProtocolError(f"{context}: unexpected Subsonic status")
