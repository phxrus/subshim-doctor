# ADR-0001: Configuration and state

Status: Proposed
Date: 2027-01-01
Deciders: owner (items 366, 372)
Related: README.md; docs/adr/0002-matching-and-replacement-safety.md;
docs/adr/0003-architecture-and-contract.md; subshim
docs/configuration.md; subshim
docs/adr/0038-library-quality-upgrade.md.

## Context

`subshim-doctor` is a separate command-line tool that reads a Navidrome
library, looks for better copies through Subshim, and replaces files in
place only when explicitly asked. Owner decisions for v1 fix the safe
defaults: dry-run by default, a persistent state file with TTL, a 30-day
`.trash` retention, exact identifier matching only, and no credentials in
logs or state.

The configuration surface must follow the existing Subshim conventions so
operators do not need a second mental model, while staying strictly inside
the doctor's own prefix. The state file must be readable by a later run,
never expose secrets, and survive an interrupted write.

## Decision

### 1. Configuration loading and precedence

Later sources override earlier ones, field by field:

1. built-in defaults;
2. YAML config file;
3. `SUBSHIM_DOCTOR_*` environment variables;
4. CLI flags.

`--config PATH` names the YAML file. If `--config` is explicitly given and
the file is missing or invalid, startup fails. Without `--config`, the
default path is `config.yaml`; a missing default file means "use defaults
plus environment", while an existing invalid file fails startup. Nested
keys map to environment variables with the Subshim `__` separator, e.g.
`navidrome.password` is `SUBSHIM_DOCTOR_NAVIDROME__PASSWORD`. `${VAR}`
substitution in YAML is not performed. Unknown keys and invalid values fail
startup before any network or filesystem write.

Secrets are accepted only from environment variables. A password key
present in YAML fails validation; this follows the documented Subshim rule
that secrets come only from the environment. Passwords, tokens, cookies,
`Authorization` headers, URL userinfo, and Subsonic auth parameters (`u`,
`p`, `t`, `s`) are redacted from logs, reports, and error messages.

| Key | Environment variable | Default | Meaning |
|---|---|---|---|
| `navidrome.url` | `SUBSHIM_DOCTOR_NAVIDROME__URL` | required | Navidrome base URL (HTTP/HTTPS). |
| `navidrome.username` | `SUBSHIM_DOCTOR_NAVIDROME__USERNAME` | required | Navidrome/Subsonic API user. |
| `navidrome.password` | `SUBSHIM_DOCTOR_NAVIDROME__PASSWORD` | required | Navidrome/Subsonic API password (env only). |
| `subshim.url` | `SUBSHIM_DOCTOR_SUBSHIM__URL` | required | Subshim base URL (HTTP/HTTPS). |
| `subshim.username` | `SUBSHIM_DOCTOR_SUBSHIM__USERNAME` | required | Subshim API user. |
| `subshim.password` | `SUBSHIM_DOCTOR_SUBSHIM__PASSWORD` | required | Subshim API password (env only). |
| `library.root` | `SUBSHIM_DOCTOR_LIBRARY__ROOT` | required | Absolute path boundary for all real library paths. Must exist and be a directory. |
| `state.path` | `SUBSHIM_DOCTOR_STATE__PATH` | required | Absolute path to the JSON state file. Parent directory must exist. |
| `state.ttl_days` | `SUBSHIM_DOCTOR_STATE__TTL_DAYS` | `30` | Integer >= 1. Freshness window for check/replacement results. |
| `dry_run` | `SUBSHIM_DOCTOR_DRY_RUN` | `true` | Read-only mode. `false` from file/env is rejected; only CLI `--apply` may turn it off. |
| `trash.retention_days` | `SUBSHIM_DOCTOR_TRASH__RETENTION_DAYS` | `30` | Integer >= 0. Days to keep doctor-recorded `.trash` entries; `0` keeps them indefinitely. |
| `runtime.concurrency` | `SUBSHIM_DOCTOR_RUNTIME__CONCURRENCY` | `1` | Integer >= 1. Number of tracks checked at once. |
| `runtime.max_requests_per_second` | `SUBSHIM_DOCTOR_RUNTIME__MAX_REQUESTS_PER_SECOND` | `4` | Number > 0. Global cap for doctor-initiated HTTP requests. |
| `runtime.request_timeout_seconds` | `SUBSHIM_DOCTOR_RUNTIME__REQUEST_TIMEOUT_SECONDS` | `30` | Number > 0. Per-request timeout. |

Required values missing, relative `library.root`/`state.path`,
`state.path` inside a path that would escape its own parent, or a
non-writable `state.path` parent fail closed before any request.

### 2. Run modes

- **Dry run (default).** Read-only. Reads configuration, state, Navidrome
  metadata, local file metadata, and Subshim `search3` results. It never
  creates or removes the run lock, never writes state, never downloads or
  streams candidate audio, never creates a temp file, never moves or
  replaces a library file, and never purges trash. It may honor fresh
  state entries to skip provider queries and reports planned actions as
  unverified.
- **Apply (`--apply`).** Requires the single-run lock, may download
  candidate bytes to a temp file for verification, writes state
  atomically, moves old files to `.trash`, and publishes verified
  replacements as specified in ADR-0002. `dry_run=false` in configuration
  cannot enable apply mode.

### 3. State file

The state file is one UTF-8 JSON document written by apply runs and read
by both modes. `schema_version` is `1` in v1. An unreadable, invalid, or
wrong-version state file fails closed (no automatic reset or overwrite)
and names the path so the operator can inspect or remove it manually.

The top level is:

```json
{
  "schema_version": 1,
  "updated_at": "2027-01-01T12:00:00Z",
  "tracks": {
    "<navidrome_song_id>": {
      "song_id": "<navidrome_song_id>",
      "path": "/srv/music/Artist/Album/01 Track.flac",
      "suffix": ".flac",
      "size": 45234123,
      "mtime_ns": 1790000000000000000,
      "sha256": "<hex or null>",
      "identifiers": {
        "isrc": ["USABC1200001"],
        "mbid": "00000000-0000-0000-0000-000000000000"
      },
      "checked_at": "2027-01-01T12:00:00Z",
      "ttl_days": 30,
      "best_candidate": {
        "match_kind": "isrc",
        "match_value": "USABC1200001",
        "matched_values": {"isrc": "USABC1200001", "mbid": null},
        "subshim_id": "yandex:track:789",
        "provider": "yandex",
        "reported": {
          "suffix": "flac",
          "content_type": "audio/flac",
          "bitrate": 1411,
          "sample_rate": 96000,
          "bit_depth": 24,
          "size": 123456789
        }
      },
      "apply": {
        "status": "pending_rescan",
        "attempted_at": "2027-01-01T12:05:00Z",
        "old": {"sha256": "<hex>", "size": 45234123, "mtime_ns": 1789999999000000000},
        "new": {"sha256": "<hex>", "size": 123456789, "mtime_ns": 1790000000000000000},
        "trash_path": "/srv/music/.trash/Artist/Album/01 Track-copy1.flac",
        "trash_purged_at": null,
        "verification": {
          "method": "getSong",
          "checked_at": "2027-01-01T12:05:02Z",
          "status": "pending_rescan",
          "observed": {
            "path": "/srv/music/Artist/Album/01 Track.flac",
            "suffix": "flac",
            "size": 45234123,
            "bitrate": 320,
            "codec": "mp3",
            "sample_rate": 44100,
            "bit_depth": null
          }
        },
        "rollback": {"performed": false, "reason": null, "restored": false}
      }
    }
  }
}
```

Rules for the schema:

- `tracks` is keyed by the Navidrome song `Id` (the opaque stored base62
  identifier returned as `song.Id`). The path is stored as a snapshot and
  is never the sole key. The `Id` does not encode the path; code must not
  derive paths from it or expect a particular suffix/structure. A
  same-path replacement keeps the same song `Id`.
- Per-track identity stores the normalized identifiers from Navidrome
  (ISRC set as a sorted array of non-empty uppercase strings; MBID as a
  lowercase string or null), current path, suffix, size, mtime, optional
  content hash, actual local quality facts used for comparison, and the
  check timestamps. Empty/absent identifiers are stored as `[]`/`null`
  and never participate in matching (ADR-0002).
- `checked_at` is UTC ISO 8601. Freshness uses the current configured
  `state.ttl_days`: an entry is fresh while
  `checked_at >= now - ttl_days`. `ttl_days` in the entry is the policy
  snapshot recorded at check time for audit. In apply mode the entry is
  claimed (written with `checked_at` and identity) before querying
  providers, so an interrupted attempt suppresses immediate re-query
  until the TTL expires. A fresh entry is skipped without provider calls.
  If the stored path, suffix, size, or mtime no longer matches the
  current file, the entry is stale and is re-checked.
- `best_candidate` is the single best exact-match candidate found, with
  provider-prefixed Subshim ID, provider, normalized match values, and
  reported quality as hints only; it is `null` when nothing matched.
  `match_kind` is `isrc`, `mbid`, or `null`. Actual replacement facts live
  under `apply`; `reported` is never treated as verified quality.
- `apply` records the result: old/new size, mtime, and SHA-256; trash
  path; verification method and observed Navidrome fields; rollback
  outcome; and whether the entry is `applied`, `skipped`, `failed`,
  `rolled_back`, or `pending_rescan`. Dry-run never fills `apply` or
  `best_candidate` in the file.
- No credentials, auth parameters, tokens, cookies, request headers, or
  password-bearing URLs are ever written to state. File permissions are
  `0600` where the platform supports them.

### 4. Atomic state write

Every state write serializes the whole document, writes a temporary file
in the same directory (`<state>.tmp.<pid>`), flushes and `fsync`s it,
then atomically replaces the state path with `os.replace` (and fsyncs the
parent directory where supported). A crash leaves either the previous
complete state file or the new complete state file, never a partial JSON
document. If the write fails, the old state file remains and the
in-memory operation is reported as a state-write failure; a replacement
already published to a library file is not rolled back solely because the
state write failed (the next run re-checks and repairs state, and the
library file is valid).

### 5. Single-run lock

Apply mode acquires `<state>.lock` with `O_CREAT | O_EXCL` and writes PID,
hostname, and UTC start time. It holds the lock for the whole run and
removes it on normal exit. If the lock already exists, the run fails
closed with a clear message; doctor never guesses that a lock is stale or
deletes it automatically. The operator removes a stale lock manually
after confirming no run is active. No new dependencies are required.

Dry run never creates, removes, or modifies the lock or state file. It
reads the state file as one atomic snapshot; if another process is in an
apply run, the dry run may see either the pre- or post-write snapshot.

### 6. Trash retention

Replaced files are moved under `<library.root>/.trash/<relative path>`
with non-clobbering names and an mtime stamped to the replacement time
(ADR-0002). Apply runs purge only trash entries recorded in doctor state
whose path still resolves inside `<library.root>/.trash/` and whose age
from mtime is strictly greater than `trash.retention_days`. Unrecorded
files in `.trash` and all library files are never deleted. Dry-run only
reports what would be purged.

## Consequences

- Operators get one configuration style across Subshim and doctor, and
  secrets stay out of config files, state, logs, and reports.
- State is human-inspectable JSON keyed by stable song identity; a full
  rescan that recreates a row leaves an old entry behind rather than
  silently applying it to a different file.
- Dry-run is genuinely side-effect free, at the cost that repeated dry
  runs against an empty state re-query providers (they cannot cache
  results without writing state).
- A stale lock requires manual cleanup; this is intentional fail-closed
  behavior.
- State writes are whole-file rewrites; for a large library each apply
  updates the document atomically. This is acceptable for v1 and can be
  revisited with a different storage design.

## Alternatives considered

- **SQLite or an external database for state**: rejected for v1; adds
  locking/migration machinery beyond a small single-user CLI. JSON with
  atomic replace is sufficient and easy to inspect.
- **Key state by file path**: rejected; path is mutable context, while
  the Navidrome song `Id` survives in-place replacement and avoids
  attaching old results to a different track. State still stores the path
  snapshot and validates it before reuse.
- **Allow `dry_run: false` in config**: rejected; apply must be an
  explicit CLI choice so a copied config cannot start modifying files.
- **Auto-clear stale locks**: rejected; guessing can corrupt a live run.
- **Purge every file in `.trash`**: rejected; doctor must not delete
  files it did not move. Only recorded trash paths are eligible.

## Out of scope (v1)

- Configuration hot reload, remote configuration services, secret
  managers, and `${VAR}` expansion.
- Schema migrations beyond rejecting unknown `schema_version`.
- Deleting library files, automatic lock recovery, or automatic state
  repair.
- Storing provider preferences, API tokens for providers, or Navidrome
  session cookies in doctor state.
