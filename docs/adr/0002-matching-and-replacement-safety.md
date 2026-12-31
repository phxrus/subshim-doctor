# ADR-0002: Exact matching, quality threshold, and replacement safety

Status: Proposed
Date: 2027-01-01
Deciders: owner (items 366, 372)
Related: README.md; docs/adr/0001-config-and-state.md;
docs/adr/0003-architecture-and-contract.md; subshim
docs/adr/0036-provider-identifiers-in-search3.md; subshim
docs/adr/0038-library-quality-upgrade.md; item 364 research and its live
coverage probe.

## Context

Owner decisions for v1 restrict matching and replacement to the safest
possible behavior: exact identifiers only, ISRC before MusicBrainz
recording ID (MBID), no fuzzy fallback, no renaming, in-place replacement
at the same path and filename, dry-run by default, and `.trash` with
30-day retention. `subshim-doctor` must never downgrade a file or leave a
partial file at a library path.

Repository and live facts constrain what matching data exists:

- Navidrome exposes `isrc` as an array (`[]` when absent in JSON) and
  `musicBrainzId` as a string (`""` when absent). Navidrome's
  `musicBrainzId` is the recording MBID (`MbzRecordingID`).
- Subshim `search3` exposes `isrc` as a single string and
  `musicBrainzId` as a single string, sourced from provider/enrichment
  fields only when `subsonic.expose_provider_identifiers` is enabled and
  enrichment is present or the provider supplies the value (ADR-0036).
  Enrichment is optional and disabled by default; doctor must not require
  or enable it.
- A live coverage probe of Subshim `search3` found 0 non-empty `isrc` or
  `musicBrainzId` values in 12 x 50 results across providers; Yandex raw
  upstream data had empty ISRC, Zvuk exposes no ISRC, and no provider maps
  MBIDs (item 364 research; live coverage probe). The MBID leg is
  therefore inert today. Documentation saying a provider can map ISRC
  does not establish live coverage, and this ADR does not assume it.
- Subshim's `musicBrainzId` comes from `Track.musicbrainz_trackid`
  (ADR-0036 calls this the recording ID). Navidrome's tag mapping notes
  that `musicbrainz_trackid` is also associated with release-track
  metadata, while its `MbzRecordingID` comes from the recording-ID tag.
  Doctor compares the two exposed fields under recording-MBID semantics;
  the semantic mismatch is an open question and must be resolved before
  the MBID leg can produce real matches.

## Decision

### 1. Identifier normalization and absence rules

Normalization is exact and total:

- **ISRC**: trim leading/trailing whitespace and uppercase. Do not strip
  internal separators or digits. Navidrome's array becomes a set of
  non-empty normalized values (empty strings are dropped). Subshim's
  string is trimmed/uppercased; empty becomes absent. Equal means the
  candidate's single normalized ISRC is a member of the local set.
- **MBID**: trim leading/trailing whitespace and casefold. Do not invent,
  re-derive, or synthesize an MBID. Equal means non-empty normalized
  string equality.
- `null`, missing, `""`, whitespace-only, and `[]` are absent. Absence is
  never a match: `empty == empty` is false, an absent local identifier
  never matches any candidate, and an absent candidate identifier never
  matches any local identifier.
- A track with no non-empty local ISRC is counted/skipped with reason
  `no identifier (isrc)` when the ISRC phase cannot evaluate it; a track
  with no non-empty local MBID is counted/skipped with reason
  `no identifier (mbid)` when the MBID phase cannot evaluate it. A
  candidate missing an identifier in the active phase is ignored for that
  phase and counted in the report.

### 2. Match order and conflict veto

Matching is two-phase and strict:

1. **ISRC phase.** Search Subshim candidates and evaluate every returned
   candidate for exact normalized ISRC membership. If at least one
   candidate matches, choose among those ISRC matches only (section 3).
   Never fall through to MBID for that track, even if an MBID match has
   better claimed quality. If no candidate has an exact ISRC match, the
   ISRC phase yields no match and the MBID phase may run.
2. **MBID phase.** Only if the ISRC phase yielded no match, compare
   non-empty normalized MBIDs for exact equality. Absence never matches.

A **conflicting ISRC veto** applies in both phases: when the local
track has a non-empty ISRC set, a candidate with a non-empty normalized
ISRC outside that set is rejected, even if its MBID equals the local
MBID. A candidate with no ISRC is not a conflict. If the local file has
no ISRC, a candidate ISRC cannot match and is not a conflict, so the MBID
phase may still match it.

If the local track has neither a non-empty ISRC nor a non-empty MBID,
no Subshim query is made at all: the track is skipped and counted with
`no identifier (isrc)` and/or `no identifier (mbid)` as applicable.

Subshim `search3` text query is only candidate discovery (derived from
local artist/title metadata for the search request); it is never an
acceptance rule. Only the exact identifier comparison above accepts a
candidate. There is no fuzzy, title/artist/duration, ranking-by-name, or
"best effort" fallback.

### 3. Candidate selection and the quality threshold

Among accepted exact matches, candidates are ranked by reported quality
(from `search3`, which is a hint only), then by the order returned by
Subshim (deterministic participant interleave). The single best reported
candidate that reports a container compatible with the destination
extension is recorded as `best_candidate` and verified in apply mode.
Apply attempts only that single candidate in v1; no automatic cascade to
another candidate on verification failure. The old file stays untouched
and the failure is reported.

The upgrade decision uses actual bytes, never only reported metadata:

- Probe the current local file and the downloaded candidate temp file to
  determine container, codec, bit depth, sample rate, and actual bitrate
  (lossy files), plus byte size. Search3 `suffix`, `contentType`,
  `bitRate`, `samplingRate`, and `bitDepth` are hints.
- Classify codecs as lossless (FLAC, ALAC, PCM/WAV, AIFF) or lossy
  (MP3, AAC/M4A, Vorbis, Opus, WMA). Unknown or unparseable quality on
  either side is not eligible.
- A candidate must be **strictly better** and never a downgrade:
  - lossless replaces lossy (lossless > lossy);
  - lossy never replaces lossless;
  - lossy -> lossy requires a strictly higher actual bitrate and sample
    rate not lower (unknown bitrate or sample rate is ineligible);
  - lossless -> lossless requires sample rate not lower and bit depth not
    lower, with at least one of the two strictly higher (unknown either
    value is ineligible);
  - equal quality is not an upgrade.
- Dry run cannot download or probe candidate bytes, so it reports exact
  candidates and planned actions as **unverified** using reported hints;
  only apply can declare a verified replacement.

### 4. In-place replacement rules

- **Path and filename unchanged.** The destination is exactly the current
  song's real absolute path inside `library.root`; doctor never renames,
  moves, or reorganizes. If the Navidrome song `Id` lookup and the path
  disagree, or the path is not inside the configured root, fail closed
  (ADR-0003).
- **Extension/container match.** The destination filename suffix
  (lowercase, without dot) must match the candidate's actual container;
  bytes are probed, not trusted from `Content-Type` alone. For example,
  Zvuk lossless is FLAC-in-MP4 (`audio/mp4`), which cannot replace a
  `.flac` path because that would require renaming; such a candidate is
  skipped and reported with a container-mismatch reason. A generic
  `application/octet-stream` or mismatched content type is rejected.
  Existing suffix/container mismatch on the local file is also a
  fail-closed skip.
- **Fetch and verify before touching the old file.** Apply fetches the
  candidate through Subshim `/rest/stream` with the provider-prefixed
  candidate ID and a `bitRate=1411` lossless hint (ADR-0003), writing to a
  sibling temp file in the destination directory (same filesystem,
  hidden name, restricted permissions). While/after writing: enforce
  non-empty size, match `Content-Length` when present, compute SHA-256,
  probe actual container/codec/bitrate/sample rate/bit depth, verify
  extension/container match and the strict quality threshold above. Use
  bounded reads/timeouts; never write directly to the destination.
- **Trash move.** Only after verification succeeds, move the old file to
  `<library.root>/.trash/<relative path>` (same relative subdirectories),
  using a non-clobbering name `<stem>-copy<N><suffix>` when needed (e.g.
  `01 Track-copy1.flac`). Reject any relative path that is absolute or
  contains `..` components. Stamp the trash file's mtime to the
  replacement time so retention is measured from replacement. Default
  retention is 30 days (`trash.retention_days` in ADR-0001). Apply runs
  purge only doctor-recorded trash paths that still resolve under
  `.trash` and are strictly older than retention; unrecorded files and
  library files are never deleted. Dry run never moves or purges.
- **Publish atomically.** Set the verified temp file's mtime forward
  before publication: `max(now_utc, old_mtime + 1s)`, so Navidrome's
  quick scan sees a newer file. Atomically rename the temp file over the
  original path (same directory/filesystem). The library path is never
  occupied by a partial file.
- **Rollback.** If any step after the trash move (for example the final
  atomic rename) fails, attempt to move the old file back from `.trash`
  to the original path and record `rolled_back`. If restoring the old
  file also fails (double fault), do not claim success: record `failed`
  with the exact trash path and original path, leave the temp cleaned,
  and surface the condition in the report. Write/update state with the
  outcome; a state-write failure after a successful publish does not
  undo a valid library file but is reported and repaired on re-check.
- **Sidecars preserved.** Per-track sidecars such as `.lrc` or cover files
  beside the audio file are left in place untouched; only the audio file
  is moved. No cover work and no sidecar rewriting in v1.

### 5. Rescan ownership and verification

Navidrome (operator or its watcher) owns scanning. Doctor v1 never calls
a scan trigger and never starts/resumes jobs in Navidrome. The operator
is told that a rescan is required after a replacement:

- Navidrome quick scan re-imports a file only when it is missing from the
  DB, a full scan is in progress, or the file's mtime is newer than the
  stored `UpdatedAt` (Navidrome `phase_1_folders.go`, v0.66.0). Local
  watcher events trigger a debounced selective scan, but the watcher is
  unreliable on network mounts and Windows with WSL2. Doctor's mtime
  advance makes a quick scan notice the replacement; otherwise the
  operator must run `navidrome scan` (or a full scan) manually.
- After publishing, apply verifies through Navidrome using the stored
  song `Id` (`getSong`, and `search3` only as a lookup fallback per
  ADR-0003). It compares returned `path`, `size`, `suffix`,
  `contentType`/codec, `bitRate`, `samplingRate`, and `bitDepth` with the
  new file facts and the old snapshot. Verification never derives a path
  from the `Id` or expects the `Id` to have a particular format.
- If Navidrome already reports the new facts (and they differ from the
  old snapshot), record `verified`. If it still reports the old facts or
  the replacement is not yet visible, record `pending_rescan`, instruct
  the operator to run a Navidrome rescan (watcher may not fire), and
  leave the replaced file and trash in place. A later doctor run
  re-verifies `pending_rescan` entries via `getSong` before doing new
  provider work, even while their TTL is fresh; it updates to `verified`
  when observed facts match the new file, or `failed` if a completed
  rescan reports neither old nor new expected facts.
- A full rescan or manual metadata edit that recreates the row under a
  different song `Id` is not auto-migrated in v1; doctor refuses to infer
  identity from path alone and reports the discrepancy.

### 6. Reporting and no-write guarantees

Dry run reports per-track outcomes, exact candidate matches (by phase),
quality facts as reported/unverified, planned or skipped reasons, and
per-provider identifier coverage: for each provider prefix, candidate
counts with non-empty normalized ISRC/MBID versus total candidates (plus
local track coverage). Match and skip counters include
`no identifier (isrc)`, `no identifier (mbid)`, `conflicting ISRC`,
`container mismatch`, `quality not better`, `unknown quality`,
`verified`, `pending_rescan`, and failure categories, so a zero-match run
self-explains (for example, zero provider identifier coverage). Reports
are placed in logs/stdout and never contain credentials or auth
parameters.

Dry run writes nothing (no state, lock, temp, trash, or library change).
Apply writes state only, never provider search caches it owns, and never
modifies Navidrome/Subshim internals.

## Consequences

- With current live coverage, most or all tracks will be skipped with
  `no identifier (isrc)` / `no identifier (mbid)`; this is correct
  fail-closed behavior, not a crash. Enabling provider identifier mapping
  or enrichment is outside doctor and requires its own owner decision.
- Exact-only matching cannot recover from missing or wrong tags; the
  report makes that visible per provider instead of silently falling
  back to text matching.
- Two-step trash-then-rename has a small crash window between moves; the
  old file is always in recorded `.trash`, and rollback covers ordinary
  failures. No library path is ever left containing unverified bytes.
- Pending rescan means a replacement can be on disk before Navidrome's
  metadata reflects it; doctor explicitly records and later verifies
  this state rather than claiming immediate success.

## Alternatives considered

- **ISRC then MBID in one merged candidate pool**: rejected; an ISRC
  match must win over a better-looking MBID match.
- **Treat absent identifiers as wildcard/equal**: rejected; would match
  unrelated tracks lacking tags.
- **Accept equal quality or trust search3 quality**: rejected; actual
  bytes must prove a strict improvement.
- **Rename `.flac` to `.m4a`/`.mp4` for Zvuk lossless**: rejected by the
  in-place/no-rename owner decision; skip and report instead.
- **Move sidecars to trash with the old audio**: rejected; path is
  unchanged and sidecars should remain associated with the new audio.
- **Trigger Navidrome scans from doctor**: rejected for v1; scan
  ownership stays with Navidrome/operator.
- **Auto-retry another candidate after verification failure**: rejected
  for v1; keeps one recorded candidate per track and avoids repeated
  downloads/rate-limit pressure.

## Out of scope (v1)

- Fuzzy matching, text/identifier scoring, duration matching, or
  enrichment/provider changes.
- Renaming, relocating, transcoding/remuxing, or converting containers.
- Cover art, lyrics/sidecar edits, or metadata tagging of replacement
  files.
- Triggering scans, watcher installation, or changing Navidrome/Subshim
  configuration.
- Automatic recovery of a double fault or deletion of unrecorded trash.
