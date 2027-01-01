"""Command-line entry point for subshim-doctor."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from .config import ConfigError, load_settings
from .http import HttpTransport
from .navidrome import NavidromeError
from .paths import UnsafePathError
from .scan import run_scan
from .state import StateError
from .subshim import SubshimAuthError

_APPLY_GATE_MESSAGE = (
    "error: apply mode is not implemented in this milestone and is gated: "
    "--apply may only become meaningful once live provider identifier coverage "
    "N/700 is greater than 0 (currently expected 0/700); no files were changed."
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="subshim-doctor",
        description=(
            "Read-only Navidrome library quality checker using Subshim. "
            "Dry-run is the default; apply/replacement is not implemented."
        ),
    )
    parser.add_argument(
        "--config",
        dest="config",
        default=None,
        metavar="PATH",
        help="YAML config file (default: ./config.yaml if present)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    scan_parser = subparsers.add_parser(
        "scan",
        help="run a read-only dry-run scan (default) or the gated apply stub",
    )
    scan_parser.add_argument(
        "--config",
        dest="scan_config",
        default=None,
        metavar="PATH",
        help="YAML config file (overrides global --config)",
    )
    mode = scan_parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="read-only dry-run scan (default)",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="gated and not implemented in this milestone",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    transport: HttpTransport | None = None,
) -> int:
    """Run the CLI and return a process exit code."""

    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.apply:
        print(_APPLY_GATE_MESSAGE, file=sys.stderr)
        return 2
    config_path = args.scan_config if args.scan_config is not None else args.config
    try:
        settings = load_settings(
            Path(config_path) if config_path is not None else None,
            cli_dry_run=True if args.dry_run else None,
        )
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    try:
        report = run_scan(settings, transport=transport)
    except (StateError, NavidromeError, UnsafePathError, SubshimAuthError) as exc:
        print(settings.redact(f"error: {exc}"), file=sys.stderr)
        return 1
    print(settings.redact(report.render()))
    return 0
