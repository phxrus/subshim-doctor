"""Secret redaction helpers.

Reports, logs, and error messages must never contain credentials or Subsonic
auth parameters. This module centralizes that scrubbing.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

_URL_USERINFO_RE = re.compile(r"(?P<prefix>[A-Za-z][A-Za-z0-9+.-]*://)[^/\s@]+@")
_AUTH_QUERY_RE = re.compile(r"(?P<prefix>[?&](?:u|p|t|s)=)[^&\s]*")
_AUTH_PARAM_NAMES = ("u", "p", "t", "s")


def redact_text(text: str, secrets: Iterable[str] = ()) -> str:
    """Return *text* with known secrets and Subsonic auth material removed."""

    result = text
    for secret in secrets:
        if secret:
            result = result.replace(secret, "***")
    result = _URL_USERINFO_RE.sub(r"\g<prefix>***@", result)
    result = _AUTH_QUERY_RE.sub(r"\g<prefix>***", result)
    return result


def redact_mapping(params: dict[str, str]) -> dict[str, str]:
    """Return a copy of *params* with auth parameter values masked."""

    redacted: dict[str, str] = {}
    for key, value in params.items():
        redacted[key] = "***" if key.lower() in _AUTH_PARAM_NAMES else value
    return redacted
