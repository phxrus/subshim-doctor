# ADR-0002: Exact matching, quality threshold, and replacement safety

Status: Proposed
Date: 2027-01-01
Deciders: owner (items 366, 372)
Related: README.md; docs/adr/0001-config-and-state.md;
docs/adr/0003-architecture-and-contract.md; subshim
docs/adr/0036-provider-identifiers-in-search3.md; subshim
docs/adr/0038-library-quality-upgrade.md; item 364 research; item 379
live coverage probe.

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
- Item 379 live coverage probed 700 unique tracks (200 Yandex, 300 Zvuk,
  200 KION; 10/8/10 queries; per-query yields 20 for Yandex/KION, 50 for
  Zvuk): 0 non-empty ISRC and 0 MBID values. Yandex raw `/search` and
  `/tracks` responses had no `isrc` key at all (absent, not empty); Zvuk
  exposes no ISRC, and no provider maps MBIDs. Documentation saying a
  provider can map ISRC does not establish live coverage; this ADR does
  not assume it. Decided v1 position (pending owner acceptance): accept
  fail-closed zero-match behavior and per-provider coverage reporting;
  provider ISRC mapping and enrichment are separate owner scope, not a
  doctor v1 requirement or dependency.
- Subshim's `musicBrainzId` comes from `Track.musicbrainz_trackid`
  (ADR-0036 calls this the recording ID). Navidrome's tag mapping notes
  that `musicbrainz_trackid` is also associated with release-track
  metadata, while its `MbzRecordingID` comes from the recording-ID tag.
  Decided v1 position (pending owner acceptance): MBID matching is exact
  normalized string equality only, with no synthesis or fuzzy matching;
  the MBID leg stays inert/deferred in v1 until owner and Subshim
  reconcile Navidrome `MbzRecordingID` with Subshim's release-track
  `musicbrainz_trackid` semantics. MBID is not a v1 acceptance
  requirement.

## Decision

The v1 positions below are proposed decisions pending owner acceptance,
including the reviewer-recommended resolutions recorded in this ADR set.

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

Matching order is strict ISRC then MBID:

1. **ISRC phase.** Search Subshim candidates and evaluate every returned
   candidate for exact normalized ISRC membership. If at least one
   candidate matches, choose among those ISRC matches only (section 3).
   Never fall through to MBID for that track, even if an MBID match has
   better claimed quality. If no candidate has an exact ISRC match, the
   ISRC phase yields no match; in v1 the MBID phase is deferred/inert as
   described next.
2. **MBID phase (inert/deferred in v1).** If the ISRC phase yields no
   match, v1 does not accept a replacement through MBID. When activated
   after owner and Subshim reconcile the recording vs release-track
   semantics, this phase compares only non-empty normalized MBID strings
   for exact equality (no synthesis or fuzzy fallback); absence never
   matches. MBID is not a v1 acceptance requirement.

A **conflicting ISRC veto** applies in both phases: when the local
track has a non-empty ISRC set, a candidate with a non-empty normalized
ISRC outside that set is rejected, even if its MBID equals the local
MBID. A candidate with no ISRC is not a conflict. If the local file has
no ISRC, a candidate ISRC cannot match and is not a conflict, so an
enabled MBID phase may still match it.

If the local track has neither a non-empty ISRC nor a non-empty MBID,
no Subshim query is made at all: the track is skipped and counted with
`no identifier (isrc)` and/or `no identifier (mbid)` as applicable.
If a track has an MBID but no ISRC match in v1, report the MBID leg as
deferred (`mbid deferred`, plus `no identifier (mbid)` when the local
MBID is absent) rather than accepting via MBID.

Subshim `search3` text query is only candidate discovery (derived from
local artist/title metadata for the search request); it is never an
acceptance rule. Only the exact identifier comparison above accepts a
candidate. There is no fuzzy, title/artist/duration, ranking-by-name, or
"best effort" fallback.

### 3. Candidate selection, reported hints, and quality threshold

Search3 quality fields are **hints**, never verified facts. Subshim's
`search3` sets both `suffix` and `contentType` from `Track.codec` (not a
MIME type or container guarantee), and sets `bitRate` from
`Track.bitrate` in **bps**. Navidrome `getSong` reports `bitRate` in
**kbps**. Doctor converts explicitly with 1 kbps = 1000 bps and never
mixes units: Subshim hint bps -> kbps (`/1000`), Navidrome kbps used
directly, actual audio-probe bitrate bps -> kbps (`/1000`). State and
reports store `bitrate_kbps`.

Reported-hint availability:

- Zvuk tracks have no codec, bitrate, or file size, so Zvuk candidates
  generally lack `suffix`, `contentType`, and `bitRate`; those hints are
  unknown.
- `samplingRate` and `bitDepth` come only from local/cached hires probes
  in Subshim, so remote candidates generally lack them; they are unknown
  unless present.
- Missing, `null`, empty, zero, or unrecognized quality hints are
  **unknown**. Unknown hints do not disqualify an exact-match candidate
  from selection and apply probing; ranking below known-class candidates
  still applies, and the actual-byte gate below decides acceptance. They
  are reported explicitly as unknown/unverified in dry run.

Destination suffix/container mapping (pre-selection hint filter and
actual-byte gate). Reported `Track.codec` hints are normalized lowercase
labels; they never justify renaming:

| Destination suffix | Allowed actual container/codec | Compatible reported `Track.codec` hints | Notes |
|---|---|---|---|
| `.flac` | native FLAC (`fLaC`, `audio/flac`) | `flac`, `audio/flac` | FLAC-in-MP4 is `audio/mp4`/MP4, **not** `.flac`; actual probe rejects it for `.flac`. |
| `.mp3` | MPEG audio (MP3, `audio/mpeg`) | `mp3`, `mpeg`, `audio/mpeg` | |
| `.m4a`, `.mp4` | MP4 audio container (`audio/mp4`; AAC, ALAC, or FLAC-in-MP4) | `flac`, `flac-mp4`, `alac`, `aac`, `aac-mp4`, `he-aac`, `he-aac-mp4`, `m4a`, `mp4`, `audio/mp4` | FLAC-in-MP4 belongs only here; probe confirms actual MP4/FLAC bytes. |
| `.ogg`, `.oga` | Ogg container (`audio/ogg`; Vorbis, Opus, or FLAC-in-Ogg) | `ogg`, `oga`, `vorbis`, `opus`, `audio/ogg` | |
| `.opus` | Ogg Opus (`audio/ogg` or `audio/opus`) | `opus`, `audio/opus`, `ogg`, `audio/ogg` | |
| `.wav` | WAV/PCM (`audio/wav`, `audio/x-wav`) | `wav`, `pcm`, `audio/wav`, `audio/x-wav` | |
| `.aif`, `.aiff` | AIFF/PCM (`audio/aiff`, `audio/x-aiff`) | `aiff`, `aif`, `pcm`, `audio/aiff`, `audio/x-aiff` | |
| `.wma` | ASF/WMA (`audio/x-ms-wma`) | `wma`, `audio/x-ms-wma` | |
| any other suffix | no automatic hint compatibility | none | fail closed and report unsupported container. |

Reported codec hint classification (used for compatible-hint filtering and
known-class ranking):

| Normalized hint labels | Codec class |
|---|---|
| `flac`, `audio/flac`, `flac-mp4` | lossless FLAC |
| `alac` | lossless ALAC |
| `pcm`, `wav`, `audio/wav`, `audio/x-wav`, `aiff`, `aif`, `audio/aiff`, `audio/x-aiff` | lossless PCM/AIFF |
| `mp3`, `mpeg`, `audio/mpeg` | lossy MP3 |
| `aac`, `aac-mp4`, `he-aac`, `he-aac-mp4` | lossy AAC/HE-AAC |
| `vorbis` | lossy Vorbis |
| `opus`, `audio/opus` | lossy Opus |
| `wma`, `audio/x-ms-wma` | lossy WMA |
| `m4a`, `mp4`, `audio/mp4`, `ogg`, `oga`, `audio/ogg` | container-only; no codec class (unknown-class/incomplete hint) |

Container labels that can carry multiple codec classes (`m4a`, `mp4`,
`audio/mp4`, `ogg`, `oga`, `audio/ogg`) are recognized as compatible only
with their listed destination suffixes but have no codec class and
therefore rank as unknown-class/incomplete; WAV/AIFF labels are lossless
because those destination mappings allow only PCM. Unrecognized hint labels
are unknown, not known-incompatible.

Candidate selection among accepted exact matches is deterministic:

1. Filter out candidates whose reported codec hint is **known
   incompatible** with the destination suffix per the tables; report them
   as `container mismatch (reported hint)` without downloading. A missing
   or unrecognized hint is unknown, not incompatible; a recognized
   container-only hint is compatible only with its listed destination
   suffixes and is unknown-class for ranking.
2. Rank remaining candidates:
   - **Known-class candidates first.** A candidate is known-class when
     its reported codec hint maps to a lossless or lossy codec class in
     the classification table and, for lossy, a positive `bitrate_kbps`
     hint is present. Lossless class > lossy class.
   - **Within lossless:** rank by the descending lexicographic tuple
     `(sample_rate_hz, bit_depth)`, using `0` for a missing/unknown value
     (so known values rank above unknown and the ordering is total).
     Thus 96000 Hz/16-bit ranks above 48000 Hz/24-bit; equal tuples break
     by original Subshim `search3` result order.
   - **Within lossy:** higher `bitrate_kbps` ranks higher; equal bitrates
     break by original Subshim `search3` result order (missing/zero
     bitrate is not known-class).
   - **Unknown/incomplete-hint candidates after all known-class
     candidates**: includes container-only hints (`m4a`, `mp4`,
     `audio/mp4`, `ogg`, `oga`, `audio/ogg`), Zvuk candidates lacking
     codec/bitrate, and lossy candidates without a positive bitrate. They
     remain eligible for apply probing, tie-broken by original Subshim
     `search3` result order.
3. Select only the single highest-ranked candidate as
   `best_candidate`. Apply probes that one candidate; no automatic
   cascade to another candidate on verification failure. Unknown hints do
   not make a candidate ineligible for probing; the actual bytes decide
   acceptance. If every exact candidate was filtered as known
   container-incompatible, report container mismatch and fetch nothing.

The upgrade decision uses actual bytes, never only reported metadata:

- Probe the current local file and the downloaded candidate temp file to
  determine container, codec, bit depth, sample rate, and actual bitrate
  (lossy files), plus byte size. Search3 `suffix`, `contentType`,
  `bitRate`, `samplingRate`, and `bitDepth` are hints only; actual
  bitrate is normalized to `bitrate_kbps` for comparison.
- Classify codecs as lossless (FLAC, ALAC, PCM/WAV, AIFF) or lossy
  (MP3, AAC/M4A, Vorbis, Opus, WMA). Unknown or unparseable actual
  quality on either side is not eligible. (Missing search3 hints are not
  actual-quality failures.)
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
  it marks missing/unknown hints explicitly as unknown and still reports
  such an exact candidate as eligible for apply probing. Only apply can
  declare a verified replacement; hints never prove an upgrade.

### 4. In-place replacement rules

- **Path and filename unchanged.** The destination is exactly the current
  song's real absolute path inside `library.root`; doctor never renames,
  moves, or reorganizes. If the Navidrome song `Id` lookup and the path
  disagree, or the path is not inside the configured root, fail closed
  (ADR-0003).
- **Extension/container match.** The destination filename suffix
  (lowercase, without dot) must match the candidate's actual container
  per the mapping table in section 3; bytes are probed, not trusted from
  `Content-Type` or search3 hints alone. For example, Zvuk lossless is
  FLAC-in-MP4 (`audio/mp4`), which can only target `.mp4`/`.m4a`, not a
  `.flac` path because that would require renaming; such a candidate is
  skipped for `.flac` and reported with a container-mismatch reason. A
  generic `application/octet-stream` or mismatched content type is
  rejected. Existing suffix/container mismatch on the local file is also
  a fail-closed skip.
- **Fetch and verify before touching the old file.** Apply fetches the
  candidate through Subshim `/rest/stream` with the provider-prefixed
  candidate ID and a `bitRate=1411` lossless hint (decided v1 fetch,
  ADR-0003), writing to the deterministic hidden sibling temp file
  `.<destination filename>.doctor-tmp` in the destination directory (same
  filesystem, restricted permissions; created/truncated only under the
  run lock). While/after writing: enforce non-empty size, match
  `Content-Length` when present, compute SHA-256, probe actual
  container/codec/bitrate/sample rate/bit depth, verify
  extension/container match and the strict quality threshold above. Use
  bounded reads/timeouts; never write directly to the destination.
- **Durable intent and trash move.** After the temp file passes
  verification, select the non-clobbering trash path under
  `<library.root>/.trash/<relative path>` (same relative subdirectories,
  `<stem>-copy<N><suffix>` when needed, reject absolute or `..` paths),
  then atomically persist the attempt intent in state before moving the
  old file: `apply.status="publishing"`, old/new hashes/sizes/mtimes,
  `temp_path`, and exact `trash_path`; the top-level snapshot remains the
  pre-replacement facts and `verification` is null (ADR-0001). Only after
  that write succeeds may the old file move to `.trash`. If a collision
  appears before the move, atomically update the intent with the new
  non-clobbering path before retrying. If the move fails, clean temp,
  clear `temp_path`, leave the old file intact, and record
  `apply.status="failed"` with reason. Stamp the trash file's mtime to
  the replacement time so retention is measured from replacement. Default
  retention is 30 days
  (`trash.retention_days` in ADR-0001). Apply runs purge only when
  `trash.retention_days > 0`; `0` disables purge and keeps retained
  entries indefinitely. When enabled, only recorded trash paths for
  entries with `apply.status="applied"` and `verification.status` not
  `failed` that still resolve under `.trash` and are strictly older than
  retention are eligible; unresolved intent, `failed`, and `rolled_back`
  paths are never purged, and unrecorded files/library files are never
  deleted. Dry run never moves or purges.
- **Publish atomically.** Set the verified temp file's mtime forward
  before publication: `max(now_utc, old_mtime + 1s)`, so Navidrome's
  quick scan sees a newer file. Atomically rename the temp file over the
  original path (same directory/filesystem). The library path is never
  occupied by a partial file. After a successful rename, atomically write
  the outcome: update the top-level snapshot to the post-replacement
  facts, clear `temp_path`, set `apply.status="applied"`, and set
  `verification.status` to `verified` or `pending_rescan` from the
  immediate Navidrome check. A state-write failure after rename does not
  undo a valid library file; the persisted `publishing` intent remains
  and the next apply run's recovery finalizes state.
- **Rollback and crash recovery.** If any step after the trash move but
  before publish fails, restore the old file from the recorded trash path
  to the original path, clean temp, clear `temp_path`, and record
  `apply.status="rolled_back"` with `rollback.performed=true` and
  `rollback.restored=true`. If restoring the old file also fails (double
  fault), do not claim success: record `apply.status="failed"` with exact
  `trash_path` and destination path, `rollback.restored=false`, keep the
  recorded trash file (never purge it), preserve `temp_path` if the temp
  file was not cleaned, and surface manual recovery.
  At the start of every apply run, under the run lock before new provider
  work, reconcile every persisted `apply.status="publishing"` intent
  using recorded hashes/sizes/paths: (a) destination matches
  `new.sha256` and trash holds `old.sha256` -> finalize `applied`
  (`verified`/`pending_rescan` from `getSong`), clean temp, and clear
  `temp_path`; (b) destination missing, trash holds `old.sha256`, temp
  matches `new.sha256` -> restore old to destination, clean temp, clear
  `temp_path`, record `rolled_back`; (c) destination matches `old.sha256`
  and trash path is absent -> clean temp, clear `temp_path`, record
  `failed` with old intact; (d) any mismatch/missing/unverifiable expected
  file -> change nothing, preserve all recorded paths, report manual
  recovery, and block further apply file operations until resolved. After
  reconciling intents, when no unresolved manual-recovery state blocks
  the run, still under the run lock and before new provider work, sweep
  non-`.trash` directories under `library.root` (without following
  symlinks) for hidden regular files whose basename has the form
  `.<destination filename>.doctor-tmp` (starts with `.` and ends with
  `.doctor-tmp`) and remove those not named as `temp_path` in a persisted
  `publishing` intent or an unresolved manual-recovery state whose temp
  file is still expected to exist. Terminal `applied`, `rolled_back`, and
  post-cleanup `failed` entries clear `temp_path`; recorded `temp_path`
  values of publishing or unresolved states are never swept. This cleans
  crashes during download/verification before a `publishing` intent
  exists; normal failure/cancellation cleans its temp file immediately.
  Dry run reports unresolved intents read-only and never sweeps or
  repairs temp files. Because the exact trash path is persisted before
  the move, every old file that reaches `.trash` has a recorded path;
  unresolved intent/recovery paths are never purged.
- **Sidecars preserved.** Per-track sidecars such as `.lrc` or cover files
  beside the audio file are left in place untouched; only the audio file
  is moved. No cover work and no sidecar rewriting in v1.

### 5. Rescan ownership and verification

Navidrome (operator or its watcher) owns scanning. Doctor v1 never calls
a scan trigger and never starts/resumes jobs in Navidrome. The operator
is told that a rescan is required after a replacement. Decided v1
position (pending owner acceptance): pending rescan without a scan
trigger is accepted for v1; doctor records `apply.status="applied"` with
`verification.status="pending_rescan"`, instructs the operator to rescan,
and re-verifies via the stored song `Id` on later runs.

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
  new file facts and the old snapshot. Navidrome `bitRate` (kbps) is
  normalized to `bitrate_kbps` and compared with the new actual probe
  bitrate normalized to kbps; it is never compared directly to Subshim
  hint bps. Verification never derives a path from the `Id` or expects
  the `Id` to have a particular format.
- If Navidrome already reports the new facts (and they differ from the
  old snapshot), record `verification.status="verified"` while
  `apply.status` remains `applied`; this is the successful final state.
  If it still reports the old facts or the replacement is not yet
  visible, record `verification.status="pending_rescan"`, instruct the
  operator to run a Navidrome rescan (watcher may not fire), and leave
  the replaced file and trash in place. A later doctor run re-verifies
  `pending_rescan` entries via the stored song `Id` and `getSong` before
  doing new provider work, even while their TTL is fresh; it updates
  `verification.status` to `verified` when observed facts match the new
  file, or to `failed` if a completed rescan reports neither old nor new
  expected facts. `verification.status="failed"` does not undo
  `apply.status="applied"`; it flags the discrepancy for the operator.
- A full rescan or manual metadata edit that recreates the row under a
  different song `Id` is not auto-migrated in v1; doctor refuses to infer
  identity from path alone and reports the discrepancy.

### 6. Reporting and no-write guarantees

Dry run reports per-track outcomes, exact candidate matches (by phase),
quality facts as reported/unverified (with missing/unknown search3 hints
marked unknown and exact candidates with unknown hints reported as
eligible for apply probing), planned or skipped reasons, and per-provider
identifier coverage: for each provider prefix, candidate counts with
non-empty normalized ISRC/MBID versus total candidates (plus local track
coverage). Match and skip counters include
`no identifier (isrc)`, `no identifier (mbid)`, `conflicting ISRC`,
`mbid deferred`, `container mismatch`,
`container mismatch (reported hint)`, `candidate hints unknown/unverified`,
`quality not better`, `unknown quality`, `verified`, `pending_rescan`,
`failed`, and failure categories, so a zero-match run self-explains (for
example, zero provider identifier coverage). Reports are placed in
logs/stdout and never contain credentials or auth parameters.

Decided v1 position (pending owner acceptance): dry run never writes
state (no state, lock, temp, trash, or library writes). It may read fresh
existing state and reports planned actions unverified; repeated dry runs
with an empty state re-query providers. Apply writes state only, never
provider search caches it owns, and never modifies Navidrome/Subshim
internals. Dry run reports entries with unresolved
`apply.status="publishing"` intents as recovery-required and excludes
them from normal provider work; it never repairs them or sweeps temp
files.

## Consequences

- With current live coverage, most or all tracks will be skipped with
  `no identifier (isrc)` / `no identifier (mbid)` / `mbid deferred`;
  this is correct fail-closed behavior, not a crash. Per-provider
  coverage reporting and fail-closed zero-match behavior are accepted v1
  positions; provider ISRC mapping and enrichment are separate owner
  scope, not a doctor v1 requirement or dependency.
- Exact-only matching cannot recover from missing or wrong tags; the
  report makes that visible per provider instead of silently falling
  back to text matching.
- Two-step trash-then-rename has a small crash window between moves; a
  pre-move durable intent records temp and exact trash paths, and the
  next apply run reconciles it automatically or fails closed for manual
  recovery. Deterministic `.<destination filename>.doctor-tmp` naming plus
  the next apply startup sweep removes unreferenced crash leftovers from
  download/verification before a publishing intent exists. Every old file
  moved to `.trash` has a recorded path, and unresolved paths are never
  purged. No library path is ever left containing unverified bytes.
- Pending rescan means a replacement can be on disk before Navidrome's
  metadata reflects it; doctor explicitly records
  `verification.status="pending_rescan"` (with `apply.status="applied"`)
  and later verifies via the stored song `Id` rather than claiming
  immediate success.

## Alternatives considered

- **ISRC then MBID in one merged candidate pool**: rejected; an ISRC
  match must win over a better-looking MBID match.
- **Treat absent identifiers as wildcard/equal**: rejected; would match
  unrelated tracks lacking tags.
- **Accept equal quality or trust search3 quality**: rejected; actual
  bytes must prove a strict improvement.
- **Skip candidates with missing search3 hints**: rejected; Zvuk
  candidates lack codec/bitrate hints and actual-byte verification is
  the gate. Unknown hints rank after known-class hints, remain eligible
  for apply probing, and are reported unverified in dry run.
- **Accept MBID-only matches in v1 despite the semantics mismatch**:
  rejected; the MBID leg is deferred/inert until owner and Subshim
  reconcile `MbzRecordingID` vs `musicbrainz_trackid`. If activated, it
  is exact normalized string equality only, with no synthesis/fuzzy
  matching.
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
