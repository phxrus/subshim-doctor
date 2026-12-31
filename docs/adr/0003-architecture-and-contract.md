# ADR-0003: Architecture and external contracts

Status: Proposed
Date: 2027-01-01
Deciders: owner (items 366, 372)
Related: README.md; docs/adr/0001-config-and-state.md;
docs/adr/0002-matching-and-replacement-safety.md; subshim
docs/subsonic-api.md; subshim docs/configuration.md; subshim
docs/adr/0007-provider-selection.md; subshim
docs/adr/0020-lossless-quality-request.md; subshim
docs/adr/0033-unified-id-scheme.md; subshim
docs/adr/0036-provider-identifiers-in-search3.md; subshim
docs/adr/0038-library-quality-upgrade.md; item 364 research.

## Context

`subshim-doctor` is a standalone Python 3.12+ command-line tool operating
between an existing Navidrome server and an existing Subshim server. It
does not modify either server. It reads library facts and identifiers,
queries Subshim for exact candidate matches, and in apply mode verifies
and replaces a local file in place. v1 is exact-only: when the required
identifier is absent or no candidate matches it, doctor makes no
download/stream request and changes nothing.

Contract facts were verified against Navidrome v0.66.0 and Subshim
`origin/main` plus its provider packages (item 364 research). Research
notes and live probes show several pitfalls that shape this design:
Navidrome paths can be simulated; song IDs are opaque stored identifiers,
not path hashes; Subshim search3 currently exposes almost no identifiers;
Subshim has no `/rest/*` rate limiting while providers have limits;
search3 fans out concurrently; and Navidrome's local watcher is
unreliable on network mounts and WSL2, while quick scan depends on mtime.

## Decision

### 1. Components and flow

A single-process CLI with clear boundaries:

- **CLI/config/state** (ADR-0001): parse options, validate settings,
  acquire the apply lock, load/save JSON state atomically.
- **Navidrome client**: authenticated Subsonic API reads only.
- **Subshim client**: authenticated Subsonic API reads; `search3` for
  candidate discovery and `/rest/stream` for verified candidate bytes.
- **Matcher and quality probe** (ADR-0002): normalize/filter exact
  identifiers, probe actual local/temp audio, compare quality.
- **Replacer**: temp download, verify, trash move, atomic publish,
  rollback, rescan verification.
- **Reporter**: per-track decisions, skip/match counters, per-provider
  identifier coverage; no secrets.

Flow per track: read Navidrome song -> validate real path inside
`library.root` -> probe local file -> check state TTL (fresh skips) ->
if the local track has at least one non-empty identifier, query Subshim
`search3` (otherwise skip without a provider query) -> exact ISRC/MBID
selection (if none, stop with report reason) -> dry-run report, or apply: claim state, fetch candidate
to temp, verify bytes/container/quality, move old to `.trash`, publish,
update state, verify Navidrome metadata/rescan state.

### 2. Navidrome endpoints and real-path contract

Doctor calls only these Subsonic reads (verified in v0.66.0 item 364
research):

| Endpoint | Role |
|---|---|
| `getAlbumList2` | Paged album enumeration (`type=alphabeticalByName`, `size`, `offset`). Returns album entries only, never songs; doctor pages until exhausted. |
| `getAlbum` | Album details with songs; primary source of song records (Id, path, size, suffix, contentType, bitRate, samplingRate, bitDepth, isrc, musicBrainzId). |
| `getSong` | Authoritative single-song read before replacement and post-replacement verification by stored song Id. |
| `search3` | Targeted lookup/verification fallback only (for example when `getSong` by stored Id is not found); never bulk enumeration and never acceptance matching. |

Doctor never calls Navidrome scan-trigger endpoints (`startScan` or any
scan mutation) and does not alter Navidrome configuration. It sends the
`ReportRealPath` request setting where Navidrome's player contract uses
it (README prerequisite), and relies on the server/player permission
(`ReportRealPath` plus plugin/admin/`EnableReportRealPaths`).

**Real path requirement, fail closed.** Navidrome returns the real
absolute `mf.AbsolutePath()` only when the player has `ReportRealPath`
enabled and can see real paths; otherwise it returns `fakePath`, a
relative sanitized path. Doctor rejects simulated and unsafe paths:

- every path used for a local file operation must be absolute, resolve
  inside `library.root` (symlink/`..` escape rejected), exist, and be a
  regular file;
- a relative path, a path outside `library.root`, or a path that cannot
  be resolved fails closed before any file operation. If Navidrome
  returns simulated/relative paths, the run stops with a clear message
  instead of acting on them (dry run also fails);
- the path must stay the same destination path during replace; doctor
  never creates directories or renames;
- the filename suffix must match the song's actual local container and
  the candidate's actual container (ADR-0002). A candidate such as Zvuk
  FLAC-in-MP4 (`audio/mp4`) cannot replace an existing `.flac` path; it
  is skipped and reported as a container mismatch.

Navidrome JSON OpenSubsonic emptiness pitfall: empty `isrc` is `[]` and
empty `musicBrainzId` is `""` in JSON; both are treated as absent
(ADR-0002). `MinimalClients`/legacy-client responses can omit fields;
absent fields are absent, never synthesized.

### 3. Subshim `search3` contract

- `GET /rest/search3` with the standard Subsonic auth/envelope params
  (`u`, `p`, `v`, `c`, `f=json`; redacted in logs), `query` built from
  the local track's artist/title metadata for candidate discovery only,
  `songCount=10` (fixed in v1; Subshim hard-caps at `MAX_SONG_COUNT=50`,
  default 20), and `songOffset=0`. Single page, no unbounded pagination.
  No `musicFolderId` restriction is used (provider folder IDs are not
  needed for exact identifier discovery).
- Subshim fans out `search3` concurrently to aggregation participants
  (`search_target` providers plus the default provider in configuration
  order, ADR-0034). Doctor cannot choose provider order per query, but
  returned song IDs carry the provider prefix and every accepted
  candidate retains its exact prefix.
- Song fields: canonical client-facing ID
  `<provider>:<kind>:<external>` (for example `yandex:track:789`), optional
  string `isrc`, optional string `musicBrainzId`, plus quality hints
  (`suffix`, `contentType`, `bitRate`, `samplingRate`, `bitDepth`).
  Provider identifiers are emitted only per ADR-0036/its configuration;
  with enrichment off or providers lacking mappings they are absent. A
  zero-identifier result is reported as such, never treated as a match.
- Subshim negative cache applies only to allowlisted misses (300 s
  default, hits not cached); circuit breaker defaults to 5 failures /
  30 s cooldown; Subshim itself has no `/rest/*` rate limiting. Doctor
  treats open-circuit/provider errors as isolated skips and does not
  hammer retries.

### 4. Candidate audio fetch: provider and quality pinning

For an accepted exact candidate, apply fetches bytes with:

`GET /rest/stream?id=<provider-prefixed-song-id>&bitRate=1411`

- **Provider pinned by ID prefix.** The exact `subshim_id` from `search3`
  is passed unchanged. Subshim routes streams/downloads strictly by the
  ID's provider prefix and never falls back to another provider for a
  prefixed ID (ADR-0007/ADR-0033). Doctor never strips the prefix to a
  bare ID and never guesses a provider.
- **Quality requested via `bitRate=1411`.** Subshim's media router maps
  `bitRate`/`maxBitRate >= 1411` to `Quality.LOSSLESS` (>=320 HIGH,
  >=160 MEDIUM, else LOW) and passes it to the provider's
  `open_stream(quality=...)` (verified source). Per ADR-0020 this is a
  hint, not a mandate: providers may fall back to their best available
  stream, and `content_type`/actual bytes are the only delivery signal.
  Doctor therefore verifies the downloaded bytes with the quality/container
  rules in ADR-0002 and skips if they are not a strict upgrade; it never
  assumes lossless was delivered.
- **Why not `/rest/download`.** `GET /rest/download?id=...` accepts only
  `id` and calls `open_stream` with `quality=None` (provider configured
  quality), so it cannot request the lossless hint per candidate. It is
  not the v1 upgrade-fetch path. Known limitations: Subshim's
  `stream` `format`/`bitRate` parameters are documented as planned/partial
  and a cached local file may be served ignoring quality; doctor's
  actual-byte verification handles both. A canonical per-candidate
  lossless parameter or fixing `/download` quality is reported as an open
  question for Subshim/owner.
- Download bytes go to a sibling temp file in the destination directory
  (same filesystem) only in apply mode, with bounded read timeout and
  size from config/Content-Length; no candidate bytes are fetched in dry
  run or for tracks without an exact match.

### 5. Scan ownership and rescan verification

Operator/Navidrome owns scanning; doctor v1 never triggers scans (see
ADR-0002 section 5 for the verification algorithm). Contract points:

- After a verified replace, doctor advances the replacement file's mtime
  to `max(now_utc, old_mtime + 1s)` before atomic publish so Navidrome's
  quick scan condition (`mtime > stored UpdatedAt`, or missing/full scan)
  sees it.
- Doctor asks the operator to rescan when the API still shows old facts,
  because the local watcher may not fire on NFS/WSL2. It records
  `pending_rescan` and re-verifies later using `getSong` (stored song
  `Id`) or `search3` fallback, comparing `path`, `size`, `suffix`,
  `contentType`/codec, `bitRate`, `samplingRate`, and `bitDepth`.
- Song `Id` is a stored 22-character canonical base62 identifier, not a
  path hash; `PID` is a separate persistent ID. Same-path replacement
  updates the existing media-file row and keeps the `Id`. State and
  verification key on the opaque `Id` and stored path snapshot; code
  never parses or derives paths from IDs.

### 6. Rate limits, concurrency, and API budget

Defaults (config keys in ADR-0001): tracks sequential
(`runtime.concurrency=1`), global doctor-initiated HTTP request cap
`runtime.max_requests_per_second=4` via a token bucket, per-request
timeout 30 s. This sits below the tightest known provider limit (Zvuk
5 req/s, Yandex 4 concurrent; KION none documented) but one `search3`
fans out to multiple providers concurrently, and each accepted candidate
adds a stream fetch plus Navidrome reads, so the global cap is
conservative and bounds doctor's own pressure. Provider-side official
limits remain unverified; operators raising concurrency do so at their
own risk.

- Respect TTL: fresh state entries skip provider `search3`/stream work.
- Negative cache/circuit breaker in Subshim are relied on passively:
  skip requests to a provider whose circuit is open; do not retry in a
  tight loop. On HTTP 429 or 5xx, honor `Retry-After` when present and
  use bounded backoff (at most a small fixed retry count); after the
  retry budget, fail that track/provider isolated and continue. Never
  unbounded retry/pagination.
- A ~13k-track / ~20k-call library is a multi-hour run even at
  conservative pacing; progress/reporting is required, not high
  concurrency. No synthetic parallelism beyond configured values.
- Bounded prefetch is not allowed across writes: at most configured
  tracks in flight, each with its own temp file cleaned up on
  failure/cancellation.

### 7. Failure handling and isolation

- **Fail closed / abort before writes:** invalid config, missing
  credentials, auth failure, unreadable/corrupt state, existing run
  lock, or simulated/invalid Navidrome real paths. No library file is
  modified.
- **Isolated per track:** provider error, no identifiers/no exact match,
  container mismatch, quality not better, download failure, or
  verification failure leaves the old file intact, cleans the temp file,
  reports the reason, and continues with other tracks.
- **Publish failures:** rollback old file from trash as ADR-0002; a
  double fault is reported with exact paths and marked failed. Partial
  temp files are never left in the library.
- **State write failure after publish:** valid replacement stays in
  place; error is reported and re-check on a later run repairs state.
- **Logging/reporting:** structured, secret-free; redact Subsonic auth
  params (`u`, `p`, `t`, `s`), `password`, `token`, `Authorization`,
  cookies, and URL userinfo. Never log candidate bytes or full response
  bodies containing credentials.

### 8. Research pitfalls carried into the contract

The item 364 findings that must not be forgotten by implementers:

1. Live `search3` identifier coverage is zero today (0 non-empty
   ISRC/MBID in 12 x 50 results); provider mapping docs do not guarantee
   live coverage; MBID is not supplied by any current provider. Zero
   matches must be reported clearly (`no identifier (isrc)`/`(mbid)`).
2. Navidrome returns simulated paths unless real-path reporting is
   enabled; doctor must fail closed, not guess filesystem paths.
3. `getAlbumList2` returns no songs; `getAlbum` is required for songs.
4. `Id` is an opaque stored base62 ID, not `md5(path)`; preserve and use
   it; PID is separate.
5. Subshim has no `/rest/*` throttling, search3 fans out concurrently,
   and negative cache does not cache hits; only misses are cached.
6. Provider limits are mostly undocumented (Zvuk 5 req/s, Yandex 4
   concurrent, KION none observed); respect global budget and
   `Retry-After`.
7. Navidrome watcher is unreliable on network mounts/WSL2; quick scan
   needs newer mtime; no scan trigger in v1 means pending-rescan
   verification is mandatory.
8. Search3 quality metadata is hint only; the provider/subshim quality
   defaults (e.g. MP3 320) can be below lossless; fetch with the lossless
   hint and verify actual bytes.
9. Zvuk lossless is FLAC-in-MP4 (`audio/mp4`), which does not match a
   `.flac` destination extension; skip rather than rename.
10. Navidrome `musicBrainzId` (recording MBID) and Subshim
    `Track.musicbrainz_trackid` naming/tag mapping may not have identical
    semantics; MBID leg is inert today and confirmation is an open
    question.
11. `search3` songCount hard cap is 50 and default 20; doctor's fixed
    10-result single page stays within contract and avoids runaway calls.

## Consequences

- Doctor can be implemented as a thin, testable client around two
  Subsonic-compatible APIs, with deterministic matching and byte-level
  verification independent of server metadata quality.
- Strict fail-closed path/identifier rules mean many runs report zero
  replacements until Navidrome real paths and provider identifiers are
  configured; that is the intended cost of safety.
- `/rest/stream?bitRate=1411` couples doctor to Subshim's current hint
  mapping and caching behavior; actual-byte verification keeps writes
  safe, but the endpoint/param choice should be revisited when Subshim
  finalizes stream quality parameters.
- Sequential default pacing makes large-library runs slow; operators can
  tune only within conservative bounds in v1.

## Alternatives considered

- **Directly reading Navidrome's SQLite DB/filesystem instead of API**:
  rejected; API is the supported read contract and gives open-song
  identifiers/paths; DB internals are out of scope.
- **Using `/rest/download` for candidate bytes**: rejected as the
  canonical v1 path because it has no quality parameter and requests the
  provider's configured quality, not the lossless hint; it may be an
  alternative if Subshim adds quality support.
- **Triggering Navidrome scans from doctor**: rejected for v1 (owner
  non-goal); doctor records `pending_rescan` and verifies read-only.
- **Trusting `search3` quality/suffix for decisions**: rejected; hints
  only, actual bytes are probed and container must match path suffix.
- **Unbounded parallel track processing or search pagination**: rejected;
  risks provider throttling/circuit opening and multiplies unbounded
  traffic.
- **Deriving local path from Navidrome song IDs**: rejected; IDs are
  opaque stored identifiers.

## Out of scope (v1)

- Server-side Navidrome/Subshim changes, new provider functionality, or
  enrichment orchestration.
- Fuzzy matching, transcoding/remuxing/renaming, cover work, and scan
  triggering.
- Automatic retry/recovery of double faults or state-write failures.
- Multi-user/web service/daemon mode; v1 is a single-run CLI with a
  single-run apply lock.
