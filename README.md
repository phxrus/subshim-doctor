# subshim-doctor

Safe, conservative library quality replacement for Navidrome using
[Subshim](https://github.com/phxrus/subshim).

## Status

Milestone 1.16.0 kickoff. This repository is a skeleton: there is no domain
logic yet, and the v1 design documents under `docs/adr/` are accepted.

## Purpose

`subshim-doctor` replaces lower-quality local library files in a Navidrome
library with better copies available from Subshim, while keeping the library
layout unchanged and failing closed when required data is unavailable.

## v1 scope

Owner decisions for v1:

- **In-place replacement only**: the replacement file keeps the same path and
  filename.
- **Exact match only**: match by ISRC; MusicBrainz recording ID (MBID)
  matching is deferred in v1 until recording vs release-track semantics are
  reconciled. No fuzzy matching.
- **Dry-run by default**: without an explicit apply mode, doctor reports
  planned actions and changes nothing.
- **Old file to `.trash`**: a replaced file is moved to `.trash` with 30-day
  retention.
- **State file with TTL**: check and replacement results live in a state file
  so tracks are not re-checked until the TTL expires.
- **No fuzzy matching**, **no renaming**, **no cover work**, **no deletion**,
  and **no rescan trigger in v1**.

## Non-goals (v1)

- Fuzzy or fallback matching (including title + artist + duration).
- Renaming, moving, or reorganizing files or directories.
- Cover art changes.
- Deleting library files.
- Triggering Navidrome rescans.
- Modifying Navidrome or Subshim server internals.

## Prerequisites

- **Navidrome v0.66.0+** is the target server.
- **Subshim core with ADR-0036 provider identifier exposure**:
  `subsonic.expose_provider_identifiers` must be enabled (default `true` in
  subshim >= 1.14.0) so search results expose provider-sourced `isrc` and
  `musicBrainzId` fields.
- **Navidrome real paths are required**: enable `ReportRealPath` for the
  doctor player (or set `Subsonic.DefaultReportRealPath=true` as the
  registration default), and ensure the player can see real paths
  (admin user, `EnableReportRealPaths`, or plugin context). Navidrome
  v0.66.0 has no per-request real-path parameter; doctor cannot enable it
  per request. Otherwise Navidrome reports simulated `fakePath` values
  and doctor fails closed instead of acting on them.
- **Identifier coverage may be absent**: provider ISRC/MBID coverage may be
  missing for some tracks or providers, and MBID is not supplied by current
  providers. Tracks or candidates without an exact identifier are not matched
  in v1.

## Development

Python 3.12+ and [uv](https://github.com/astral-sh/uv) are used for the
package and checks:

```sh
uv sync --all-extras
uv run ruff check .
uv run ruff format --check .
uv run mypy .
uv run pytest -q
```

## License

MIT; see `LICENSE`.
