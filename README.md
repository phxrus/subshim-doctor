# subshim-doctor

Safe, conservative library quality replacement for Navidrome using
[Subshim](https://github.com/phxrus/subshim).

## Status

Milestone 1.16.0 kickoff. The first read-only dry-run scan is implemented:
it reads Navidrome metadata, local audio headers, existing state, and Subshim
`search3` candidates, and prints a fail-closed report. Apply/replacement is
not implemented and remains gated on live provider identifier coverage
`N/700 > 0`. The v1 design documents under `docs/adr/` are accepted.

## Usage

Configuration follows `docs/adr/0001-config-and-state.md` and
`docs/config.schema.json` (YAML keys, `SUBSHIM_DOCTOR_*` environment
overrides; passwords are environment-only). The default config path is
`./config.yaml` when no `--config PATH` is given; a missing default file uses
defaults plus environment, while an explicitly requested missing file fails
startup.

```sh
subshim-doctor --config /path/to/config.yaml scan --dry-run
# or via Python module:
python -m subshim_doctor scan --dry-run
```

Dry run is read-only: it never writes or creates the state file, lock, temp
file, trash, or library files, and never requests candidate audio streams. It
may read fresh existing state entries to skip provider queries, and reports
planned replacements as unverified. Tracks with unresolved
`apply.status="publishing"` state entries are reported as recovery-required
and excluded from provider work.

`--apply` is not implemented in this milestone and exits with status 2
without reading configuration or contacting servers; apply/replacement may
only become meaningful once live provider identifier coverage `N/700 > 0`
(re-measured after core items 414/415). With current live coverage `0/700`
is the expected identifier coverage; skipped tracks with
`no identifier (isrc)` / `no identifier (mbid)` / `mbid deferred` are correct
fail-closed behavior. MBID matching is deferred in v1.

The scan report is printed to stdout and includes per-track status, reasons,
candidate hints marked unverified, local/provider identifier coverage, and
failure categories. Secrets are redacted from reports and errors. Any
configuration error exits 2; fatal runtime errors (invalid state, Navidrome
failure, unsafe library path, Subshim authentication failure) exit 1;
per-track Subshim failures are isolated and reported.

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
