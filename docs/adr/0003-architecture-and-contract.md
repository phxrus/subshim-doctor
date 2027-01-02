# ADR-0003: Architecture and external contracts

Status: Accepted
Date: 2027-01-01
Deciders: owner (items 366, 372)
Related: README.md; docs/adr/0001-config-and-state.md;
docs/adr/0002-matching-and-replacement-safety.md (including the accepted
2027-01-02 amendment); subshim docs/subsonic-api.md; subshim
docs/configuration.md; subshim
docs/adr/0007-provider-selection.md; subshim
docs/adr/0020-lossless-quality-request.md; subshim
docs/adr/0033-unified-id-scheme.md; subshim
docs/adr/0036-provider-identifiers-in-search3.md; subshim
docs/adr/0038-library-quality-upgrade.md; item 364 research; item 379
live coverage probe.

## Context

`subshim-doctor` is a standalone Python 3.12+ command-line tool operating
between an existing Navidrome server and an existing Subshim server. It
does not modify either server. It reads library facts and identifiers,
queries Subshim for exact candidate matches, and in apply mode verifies
and replaces a local file in place. v1 is exact-only: when the required
identifier is absent or no candidate matches it, doctor makes no
download/stream request and changes nothing.

Contract facts were verified against Navidrome v0.66.0 and Subshim
`origin/main` plus its provider packages (item 364 research), with
identifier coverage measured by item 379. Research notes and live probes
show several pitfalls that shape this design:
Navidrome paths can be simulated; song IDs are opaque stored identifiers,
not path hashes; Subshim search3 currently exposes almost no identifiers;
Subshim has no `/rest/*` rate limiting while providers have limits;
search3 fans out concurrently; and Navidrome's local watcher is
unreliable on network mounts and WSL2, while quick scan depends on mtime.

## Decision

The v1 positions below are accepted decisions, including the
reviewer-recommended resolutions recorded in this ADR set.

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
  durable intent/rollback, crash recovery, orphan temp sweep, rescan
  verification.
- **Reporter**: per-track decisions, skip/match counters, per-provider
  identifier coverage; no secrets.

Flow per track: read Navidrome song -> validate real path inside
`library.root` -> probe local file -> check state TTL (fresh skips) ->
if the local track has at least one non-empty identifier, query Subshim
`search3` (otherwise skip without a provider query) -> exact identifier
matching in strict ISRC then MBID order per the 2027-01-02 ADR-0002
amendment (v1 0.1.0 deferred the MBID phase; 1.17.0 activates the
recording-MBID phase and the enrichment-derived ISRC high-confidence gate;
if none, stop with report reason) ->
dry-run report, or apply: claim state, fetch candidate
to temp, verify bytes/container/quality, persist `publishing` intent,
move old to `.trash`, publish atomically, update state, verify Navidrome
metadata/rescan state.

### 2. Navidrome endpoints and real-path contract

Doctor calls only these Subsonic reads (verified in v0.66.0 item 364
research):

| Endpoint | Role |
|---|---|
| `getAlbumList2` | Paged album enumeration (`type=alphabeticalByName`, `size`, `offset`). Returns album entries only, never songs; doctor pages until exhausted. |
| `getAlbum` | Album details with songs; primary source of song records (Id, path, size, suffix, contentType, bitRate, samplingRate, bitDepth, isrc, musicBrainzId). |
| `getSong` | Authoritative single-song read before replacement and post-replacement verification by stored song Id. |
| `search3` | Targeted lookup/verification fallback only (for example when `getSong` by stored Id is not found); never bulk enumeration and never acceptance matching. |

Accepted v1 position: paged `getAlbumList2` albums plus `getAlbum` songs,
authoritative `getSong`, and `search3`
fallback is accepted as viable against Navidrome v0.66.0.

Doctor never calls Navidrome scan-trigger endpoints (`startScan` or any
scan mutation) and does not alter Navidrome configuration. There is no
per-request real-path parameter in Navidrome v0.66.0: `ReportRealPath` is
a stored per-player setting (`model/player.go:22`, UI
`ui/src/player/playerInputs.jsx:30-32`), defaulted from
`Subsonic.DefaultReportRealPath` when a player is registered
(`core/players.go:56`). Navidrome returns the real absolute
`mf.AbsolutePath()` only when both `player.ReportRealPath` is true and
`canSeeRealPaths(ctx)` is true, where `canSeeRealPaths` is plugin OR
`EnableReportRealPaths` OR an admin user
(`server/subsonic/helpers.go:226,323-326`). This is an
operator/Navidrome configuration prerequisite: enable `ReportRealPath`/
`Subsonic.DefaultReportRealPath` for the doctor player, or use an
admin/`EnableReportRealPaths`-permitted account. Doctor cannot enable it
per request and does not claim to; it validates returned paths and fails
closed on `fakePath`.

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
  FLAC-in-MP4 (`audio/mp4`) can target only `.mp4`/`.m4a` and cannot
  replace an existing `.flac` path; it is skipped for `.flac` and
  reported as a container mismatch.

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
  string `isrc`, optional string `musicBrainzId` (MusicBrainz recording
  ID; release and artist MBIDs are separate fields and not a track match
  key, per the 2027-01-02 ADR-0002 amendment), plus quality hints
  (`suffix`, `contentType`, `bitRate`, `samplingRate`, `bitDepth`).
  Provider identifiers are emitted only per ADR-0036/its configuration;
  with enrichment off or providers lacking mappings they are absent.
  Persisted enrichment-derived identifiers may be consumed only under the
  high-confidence gate of the 2027-01-02 ADR-0002 amendment; doctor still
  never performs, enables, or requires enrichment. A zero-identifier
  result is reported as such, never treated as a match.
- **Quality hint semantics.** Subshim sets both `suffix` and
  `contentType` from `Track.codec` (not MIME/container), and `bitRate`
  from `Track.bitrate` in bps while Navidrome `getSong` `bitRate` is
  kbps. Doctor treats these fields as hints only, converts bitrates
  explicitly with 1 kbps = 1000 bps (never mixing units), and applies
  the suffix-to-container mapping, unknown-hint ranking, and
  missing-hint eligibility rules in ADR-0002. Zvuk tracks have no
  codec/bitrate/file size, so Zvuk candidates generally lack
  `suffix`/`contentType`/`bitRate`; `samplingRate`/`bitDepth` come only
  from local/cached hires probes, so remote candidates generally lack
  them. Unknown hints rank after known-class hints, remain eligible for
  apply probing, and are reported unverified in dry run; actual bytes
  remain the acceptance gate.
- **Zero live identifier coverage.** Accepted v1 position: accept
  fail-closed zero-match behavior and per-provider
  coverage reporting (item 379 measured 0 non-empty ISRC and 0 MBID
  across 700 unique tracks). Provider ISRC mapping and enrichment are
  separate owner scope, not a doctor v1 requirement or dependency. For
  1.17.0 matching signals, the recording-MBID phase, the
  enrichment-derived ISRC gate, and the N/700 > 0 `--apply` coverage gate,
  see the 2027-01-02 ADR-0002 amendment sections 1-3 and 6. With no exact
  match doctor makes no download/stream request and changes nothing.
- Subshim negative cache applies only to allowlisted misses (300 s
  default, hits not cached); circuit breaker defaults to 5 failures /
  30 s cooldown; Subshim itself has no `/rest/*` rate limiting. Doctor
  treats open-circuit/provider errors as isolated skips and does not
  hammer retries.

### 4. Candidate audio fetch: provider and quality pinning

Accepted v1 position: for an accepted exact candidate, apply fetches bytes
with:

`GET /rest/stream?id=<provider-prefixed-song-id>&bitRate=1411`

This is the canonical v1 fetch with mandatory actual-byte verification;
no Subshim change is required for v1. The coupling is to Subshim's stream
quality hint, not a lossless guarantee.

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
  quality), so it cannot request the lossless hint per candidate and is
  not the v1 upgrade-fetch path. Known limitations: Subshim's
  `stream` `format`/`bitRate` parameters are documented as planned/partial
  and a cached local file may be served ignoring quality; doctor's
  actual-byte verification handles both. A future Subshim per-candidate
  quality parameter or `/download` quality support is not needed for v1.
- Download bytes go to a deterministic hidden sibling temp file
  `.<destination filename>.doctor-tmp` in the destination directory
  (same filesystem) only in apply mode, with bounded read timeout and
  size from config/Content-Length; no candidate bytes are fetched in dry
  run or for tracks without an exact match.

### 5. Scan ownership and rescan verification

Operator/Navidrome owns scanning; doctor v1 never triggers scans (see
ADR-0002 section 5 for the verification algorithm). Contract points:

- **Pending rescan (accepted v1 position):**
  no scan trigger is required for v1; a replacement may be published with
  `apply.status="applied"` and `verification.status="pending_rescan"`.
  Doctor records the state, instructs the operator to rescan, and
  re-verifies via the stored song `Id` on a later run (even while TTL is
  fresh), comparing old and new facts. The successful end state is
  `apply.status="applied"` with `verification.status="verified"`.
- After a verified replace, doctor advances the replacement file's mtime
  to `max(now_utc, old_mtime + 1s)` before atomic publish so Navidrome's
  quick scan condition (`mtime > stored UpdatedAt`, or missing/full scan)
  sees it.
- Doctor asks the operator to rescan when the API still shows old facts,
  because the local watcher may not fire on NFS/WSL2. It records
  `verification.status="pending_rescan"` and re-verifies later using
  `getSong` (stored song `Id`) or `search3` fallback, comparing `path`,
  `size`, `suffix`, `contentType`/codec, `bitRate`, `samplingRate`, and
  `bitDepth`. Navidrome `bitRate` is kbps and is normalized to
  `bitrate_kbps` before comparison with actual new-file facts; Subshim
  hint bps is converted explicitly and never mixed with Navidrome units.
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
  tracks in flight, each with its own deterministic temp file cleaned up
  on failure/cancellation, with crash leftovers removed by the next apply
  startup sweep.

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
  double fault is reported with exact paths and marked failed. A partial
  temp file is never published at a library path; normal
  failure/cancellation cleans it immediately, and any crash leftover is
  removed by the next apply startup sweep.
- **Crash recovery:** every apply run first reconciles persisted
  `apply.status="publishing"` intents under the lock using recorded
  old/new hashes, sizes, temp path, and exact trash path (ADR-0002). A
  completed publish is finalized as `applied`; a pre-publish crash
  restores the old file and records `rolled_back`; an unverifiable or
  double-fault state is preserved and reported for manual recovery,
  blocking new apply file operations until resolved. When no unresolved
  manual-recovery state blocks the run, the same startup pass sweeps
  unreferenced stale `.<destination filename>.doctor-tmp` files under
  `library.root` (excluding `.trash`) before new provider work, so a
  crash during download/verification before any `publishing` intent is
  cleaned up.
  Dry run reports unresolved intents read-only and never sweeps.
- **State write failure after publish:** valid replacement stays in
  place; the persisted `publishing` intent remains, the failure is
  reported, and the next apply run's recovery finalizes state. It is not
  rolled back solely because the state write failed.
- **Logging/reporting:** structured, secret-free; redact Subsonic auth
  params (`u`, `p`, `t`, `s`), `password`, `token`, `Authorization`,
  cookies, and URL userinfo. Never log candidate bytes or full response
  bodies containing credentials.

### 8. Research pitfalls carried into the contract

The item 364 findings that must not be forgotten by implementers:

1. Live `search3` identifier coverage is zero today: item 379 probed 700
   unique tracks (200 Yandex, 300 Zvuk, 200 KION; 10/8/10 queries;
   per-query yields 20 for Yandex/KION and 50 for Zvuk) and found 0
   non-empty ISRC and 0 MBID; Yandex raw `/search` and `/tracks` responses
   had no `isrc` key at all (absent, not empty). Provider mapping docs do
   not guarantee live coverage, and no current provider maps MBIDs. Zero
   matches must be reported clearly (`no identifier (isrc)`/`(mbid)`);
   provider ISRC mapping and enrichment are separate owner scope, not a
   doctor v1 requirement or dependency (for 1.17.0 matching signals and
   the enrichment-derived ISRC high-confidence gate, see the 2027-01-02
   ADR-0002 amendment).
2. Navidrome returns `fakePath` unless the stored per-player
   `ReportRealPath` setting is enabled (defaulted from
   `Subsonic.DefaultReportRealPath` at player registration) and
   `canSeeRealPaths` is true (plugin, `EnableReportRealPaths`, or admin).
   There is no per-request parameter; doctor treats this as an operator
   prerequisite and fails closed on simulated/relative paths, never
   guessing filesystem paths.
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
8. Search3 quality metadata is hint only: `suffix`/`contentType` come
   from `Track.codec` (not MIME/container), `bitRate` is bps versus
   Navidrome kbps, Zvuk lacks codec/bitrate, and remote candidates
   generally lack `samplingRate`/`bitDepth`. Use ADR-0002's mapping and
   unknown-hint rules; provider defaults (e.g. MP3 320) can be below
   lossless; fetch with the lossless hint and verify actual bytes.
9. Zvuk lossless is FLAC-in-MP4 (`audio/mp4`), which maps only to
   `.mp4`/`.m4a` actual container and does not match a `.flac` destination
   extension; skip `.flac` rather than rename, and confirm the actual
   container by probing.
10. Navidrome `musicBrainzId` (MusicBrainz recording ID) and Subshim
    `Track.musicbrainz_trackid` naming/tag mapping may not have identical
    semantics. The MBID leg was deferred/inert in v1 (0.1.0) and is
    active in 1.17.0 per the 2027-01-02 ADR-0002 amendment section 3,
    using exact normalized string equality only (no synthesis/fuzzy).
    Release MBID and artist MBID are separate fields, never mixed with or
    substituted for the recording ID and not used as a track match key.
    MBID was not a v1 acceptance requirement.
11. `search3` songCount hard cap is 50 and default 20; doctor's fixed
    10-result single page stays within contract and avoids runaway calls.

## Consequences

- Doctor can be implemented as a thin, testable client around two
  Subsonic-compatible APIs, with deterministic matching and byte-level
  verification independent of server metadata quality.
- Strict fail-closed path/identifier rules mean many runs report zero
  replacements until Navidrome real-path reporting (`ReportRealPath`/
  `Subsonic.DefaultReportRealPath` or admin/`EnableReportRealPaths`) and
  provider identifiers are configured; that is the intended cost of
  safety. Zero-match fail-closed behavior and per-provider coverage
  reporting are accepted v1 positions.
- `/rest/stream?bitRate=1411` couples doctor to Subshim's current hint
  mapping and caching behavior, not to a lossless guarantee; it is the
  decided v1 fetch and no Subshim change is required for v1. Actual-byte
  verification keeps writes safe; the endpoint/param choice can be
  revisited if Subshim later adds per-candidate quality parameters.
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
  non-goal); doctor records `verification.status="pending_rescan"` and
  verifies read-only later via the stored song `Id`.
- **Trusting `search3` quality/suffix for decisions**: rejected; hints
  only, actual bytes are probed and container must match path suffix.
- **Waiting for a Subshim API change before v1**: rejected; the decided
  v1 fetch uses `/rest/stream?...&bitRate=1411`, understands that it is a
  stream quality hint (not a lossless guarantee), and verifies actual
  bytes before replacement.
- **MBID-only matching in v1**: rejected/deferred for v1 (0.1.0) until
  owner and Subshim reconcile Navidrome `MbzRecordingID` vs Subshim
  release-track `musicbrainz_trackid`; MBID was not a v1 acceptance
  requirement. For 1.17.0 the semantics deferral is resolved by the
  2027-01-02 ADR-0002 amendment section 3: the recording-MBID phase is
  active as the strict second phase after ISRC, while release and artist
  MBIDs stay separate and are not used as a track match key.
- **Unbounded parallel track processing or search pagination**: rejected;
  risks provider throttling/circuit opening and multiplies unbounded
  traffic.
- **Deriving local path from Navidrome song IDs**: rejected; IDs are
  opaque stored identifiers.

## Out of scope (v1)

- Server-side Navidrome/Subshim changes, new provider functionality,
  provider ISRC mapping, or enrichment orchestration (for 1.17.0, doctor
  may consume persisted enrichment-derived identifiers under the
  high-confidence gate of the 2027-01-02 ADR-0002 amendment while still
  never performing, enabling, or requiring enrichment; see amendment
  sections 1 and 2).
- Fuzzy matching, transcoding/remuxing/renaming, cover work, and scan
  triggering.
- Automatic retry/recovery of a double fault, manual-recovery state, or
  corrupt state; state-write failure after publish is covered by
  `publishing`-intent recovery, not by undoing a valid replacement.
- Multi-user/web service/daemon mode; v1 is a single-run CLI with a
  single-run apply lock.
