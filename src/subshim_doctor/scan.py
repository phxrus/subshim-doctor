"""Read-only dry-run scan orchestration per ADR-0001/0002/0003."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TypedDict, cast

from .config import Settings
from .http import HttpClientTransport, HttpTransport, RateLimiter
from .identifiers import provider_prefix
from .matching import (
    HintAssessment,
    assess_candidate_hints,
    assess_dry_run_quality,
    candidate_rank_key,
    check_local_compatibility,
    exact_isrc_matches,
    is_conflicting_isrc,
)
from .navidrome import NavidromeClient, NavidromeSong
from .paths import UnsafePathError, ValidatedLibraryPath, resolve_library_path
from .probe import ProbeError, probe_audio_file
from .state import RecoveryIntent, StateEntry, is_entry_fresh, load_state
from .subshim import Candidate, SubshimAuthError, SubshimClient, SubshimError

_REQUIRED_COUNTERS = (
    "no identifier (isrc)",
    "no identifier (mbid)",
    "conflicting ISRC",
    "mbid deferred",
    "container mismatch",
    "container mismatch (reported hint)",
    "candidate hints unknown/unverified",
    "quality not better",
    "unknown quality",
    "verified",
    "pending_rescan",
    "failed",
    "matched",
    "would_replace",
)


@dataclass(frozen=True)
class ReportedHints:
    suffix: str | None = None
    content_type: str | None = None
    bitrate_kbps: float | None = None
    sample_rate_hz: int | None = None
    bit_depth: int | None = None
    size: int | None = None


@dataclass(frozen=True)
class MatchedCandidateInfo:
    subshim_id: str
    provider: str
    match_kind: str
    match_value: str | None
    reported: ReportedHints
    unverified: bool = True
    quality_detail: str = ""


@dataclass(frozen=True)
class CandidateCoverage:
    provider: str
    has_isrc: bool
    has_mbid: bool


class _OutcomeBase(TypedDict):
    song_id: str
    path: str
    suffix: str
    local_has_isrc: bool
    local_has_mbid: bool


@dataclass(frozen=True)
class TrackOutcome:
    song_id: str
    path: str
    suffix: str
    status: str
    reasons: tuple[str, ...]
    detail: str
    matched_candidate: MatchedCandidateInfo | None = None
    failure_category: str | None = None
    candidate_coverage: tuple[CandidateCoverage, ...] = ()
    conflicting_candidates_rejected: int = 0
    local_has_isrc: bool = False
    local_has_mbid: bool = False


@dataclass(frozen=True)
class CoverageStats:
    total: int = 0
    with_isrc: int = 0
    with_mbid: int = 0


@dataclass(frozen=True)
class ScanReport:
    tracks: tuple[TrackOutcome, ...]
    recovery_intents: tuple[RecoveryIntent, ...]
    counters: dict[str, int]
    failure_categories: dict[str, int]
    local_isrc_coverage: tuple[int, int]
    local_mbid_coverage: tuple[int, int]
    provider_coverage: dict[str, CoverageStats]
    matched: int
    would_replace: int
    total: int

    def summary_line(self) -> str:
        if self.matched == 0:
            return f"{self.total} tracks, 0 matched (no ISRC/MBID), 0 would be replaced"
        return (
            f"{self.total} tracks, {self.matched} matched (exact ISRC), "
            f"{self.would_replace} would be replaced (planned, unverified)"
        )

    def render(self, redact: Callable[[str], str] | None = None) -> str:
        lines: list[str] = [
            "subshim-doctor dry-run scan (read-only; no files written)",
            self.summary_line(),
        ]
        lines.append("recovery-required intents:")
        if self.recovery_intents:
            for intent in self.recovery_intents:
                temp_path = intent.temp_path if intent.temp_path is not None else "none"
                trash_path = (
                    intent.trash_path if intent.trash_path is not None else "none"
                )
                lines.append(
                    "recovery required: "
                    f"song_id={intent.song_id} "
                    f"path={intent.path if intent.path is not None else 'unknown'} "
                    f"temp_path={temp_path} "
                    f"trash_path={trash_path}"
                )
        else:
            lines.append("recovery required: none")
        lines.append("tracks:")
        for outcome in self.tracks:
            lines.append(f"track {outcome.song_id}: {outcome.status}")
            lines.append(f"  path: {outcome.path}")
            lines.append(f"  suffix: {outcome.suffix or 'unknown'}")
            lines.append(
                "  local identifiers: "
                f"isrc={'yes' if outcome.local_has_isrc else 'no'} "
                f"mbid={'yes' if outcome.local_has_mbid else 'no'}"
            )
            reasons_text = ", ".join(outcome.reasons) if outcome.reasons else "(none)"
            lines.append(f"  reasons: {reasons_text}")
            lines.append(f"  detail: {outcome.detail}")
            matched = outcome.matched_candidate
            if matched is not None:
                lines.append("  planned: would replace (unverified, dry run only)")
                lines.append(
                    f"  candidate: {matched.subshim_id} provider={matched.provider} "
                    f"phase={matched.match_kind} "
                    f"match_value={matched.match_value or 'unknown'}"
                )
                reported = matched.reported
                lines.append(
                    "  reported hints (unverified): "
                    f"suffix={_format_hint(reported.suffix)} "
                    f"content_type={_format_hint(reported.content_type)} "
                    f"bitrate_kbps={_format_hint(reported.bitrate_kbps)} "
                    f"sample_rate_hz={_format_hint(reported.sample_rate_hz)} "
                    f"bit_depth={_format_hint(reported.bit_depth)} "
                    f"size={_format_hint(reported.size)}"
                )
                if matched.quality_detail:
                    lines.append(f"  quality: {matched.quality_detail}")
            if outcome.failure_category is not None:
                lines.append(f"  failure_category: {outcome.failure_category}")
        lines.append("coverage:")
        lines.append(f"coverage: {_format_ratio(*self.local_isrc_coverage)} local isrc")
        lines.append(f"coverage: {_format_ratio(*self.local_mbid_coverage)} local mbid")
        for provider in sorted(self.provider_coverage):
            stats = self.provider_coverage[provider]
            lines.append(
                "coverage: "
                f"{_format_ratio(stats.with_isrc, stats.total)} "
                f"provider={provider} isrc"
            )
            lines.append(
                "coverage: "
                f"{_format_ratio(stats.with_mbid, stats.total)} "
                f"provider={provider} mbid"
            )
        lines.append("counters:")
        for name in _REQUIRED_COUNTERS:
            lines.append(f"  {name}: {self.counters.get(name, 0)}")
        extra_counters = sorted(set(self.counters) - set(_REQUIRED_COUNTERS))
        for name in extra_counters:
            lines.append(f"  {name}: {self.counters[name]}")
        lines.append("failure categories:")
        if self.failure_categories:
            for category in sorted(self.failure_categories):
                lines.append(f"  {category}: {self.failure_categories[category]}")
        else:
            lines.append("  none")
        text = "\n".join(lines)
        return redact(text) if redact is not None else text


def _format_hint(value: object) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _format_percent(non_empty: int, total: int) -> str:
    if total <= 0:
        return "0%"
    value = non_empty * 100.0 / total
    rounded = round(value)
    if abs(value - rounded) < 1e-9:
        return f"{int(rounded)}%"
    return f"{value:.1f}%"


def _format_ratio(non_empty: int, total: int) -> str:
    return f"{non_empty}/{total} ({_format_percent(non_empty, total)})"


def _unique_reasons(items: Iterable[str]) -> tuple[str, ...]:
    result: list[str] = []
    for item in items:
        if item not in result:
            result.append(item)
    return tuple(result)


def _utc_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


def _reported_from_candidate(candidate: Candidate) -> ReportedHints:
    return ReportedHints(
        suffix=candidate.suffix_hint,
        content_type=candidate.content_type_hint,
        bitrate_kbps=candidate.bitrate_kbps_hint,
        sample_rate_hz=candidate.sample_rate_hz_hint,
        bit_depth=candidate.bit_depth_hint,
        size=None,
    )


def _optional_str(mapping: dict[str, object], key: str) -> str | None:
    value = mapping.get(key)
    return value if isinstance(value, str) else None


def _optional_number(mapping: dict[str, object], key: str) -> float | None:
    value = mapping.get(key)
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _optional_int(mapping: dict[str, object], key: str) -> int | None:
    value = mapping.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _cached_candidate_info(best: dict[str, object]) -> MatchedCandidateInfo:
    subshim_id_obj = best.get("subshim_id")
    subshim_id = subshim_id_obj if isinstance(subshim_id_obj, str) else ""
    provider_obj = best.get("provider")
    provider = (
        provider_obj
        if isinstance(provider_obj, str) and provider_obj
        else provider_prefix(subshim_id)
    )
    match_kind_obj = best.get("match_kind")
    match_kind = (
        match_kind_obj
        if isinstance(match_kind_obj, str) and match_kind_obj
        else "cached"
    )
    match_value = _optional_str(best, "match_value")
    reported_raw = best.get("reported")
    reported_dict: dict[str, object] = {}
    if isinstance(reported_raw, dict):
        reported_dict = cast(dict[str, object], reported_raw)
    reported = ReportedHints(
        suffix=_optional_str(reported_dict, "suffix"),
        content_type=_optional_str(reported_dict, "content_type"),
        bitrate_kbps=_optional_number(reported_dict, "bitrate_kbps"),
        sample_rate_hz=_optional_int(reported_dict, "sample_rate_hz"),
        bit_depth=_optional_int(reported_dict, "bit_depth"),
        size=_optional_int(reported_dict, "size"),
    )
    return MatchedCandidateInfo(
        subshim_id=subshim_id,
        provider=provider,
        match_kind=match_kind,
        match_value=match_value,
        reported=reported,
        unverified=True,
        quality_detail="planned from fresh cached state; not reverified in dry run",
    )


@dataclass(frozen=True)
class _TrackContext:
    song: NavidromeSong
    validated: ValidatedLibraryPath
    state_entry: StateEntry | None
    settings: Settings
    navidrome: NavidromeClient
    subshim: SubshimClient
    now: datetime


def _process_track(context: _TrackContext) -> TrackOutcome:
    song = context.song
    validated = context.validated
    settings = context.settings
    local_has_isrc = bool(song.isrcs)
    local_has_mbid = song.music_brainz_id is not None
    base: _OutcomeBase = {
        "song_id": song.song_id,
        "path": validated.raw_path,
        "suffix": validated.suffix,
        "local_has_isrc": local_has_isrc,
        "local_has_mbid": local_has_mbid,
    }

    entry = context.state_entry
    if entry is not None and entry.apply_status == "publishing":
        detail = (
            'unresolved apply.status="publishing" intent is recovery-required; '
            "excluded from provider work"
        )
        return TrackOutcome(
            **base,
            status="skipped",
            reasons=("recovery required",),
            detail=detail,
        )

    if not local_has_isrc and not local_has_mbid:
        return TrackOutcome(
            **base,
            status="skipped",
            reasons=("no identifier (isrc)", "no identifier (mbid)"),
            detail="no local ISRC or MBID; no Subshim query made",
        )

    try:
        local_quality = probe_audio_file(validated.path)
    except ProbeError as exc:
        return TrackOutcome(
            **base,
            status="skipped",
            reasons=("unknown quality",),
            detail=(
                f"local audio header could not be probed: {exc}; no Subshim query made"
            ),
        )
    except OSError as exc:
        message = exc.strerror or type(exc).__name__
        return TrackOutcome(
            **base,
            status="failed",
            reasons=("failed",),
            detail=f"local audio file read error: {message}",
            failure_category="local read error",
        )

    compatibility = check_local_compatibility(validated.suffix, local_quality)
    if not compatibility.compatible:
        return TrackOutcome(
            **base,
            status="skipped",
            reasons=("container mismatch",),
            detail=f"{compatibility.detail}; no Subshim query made",
        )

    if entry is not None and is_entry_fresh(
        entry,
        now=context.now,
        ttl_days=settings.state.ttl_days,
        current_path_key=validated.path_key(),
        current_suffix=validated.suffix,
        current_size=validated.size,
        current_mtime_ns=validated.mtime_ns,
    ):
        if entry.best_candidate is not None:
            candidate_info = _cached_candidate_info(entry.best_candidate)
            return TrackOutcome(
                **base,
                status="matched",
                reasons=("fresh state",),
                detail=(
                    "fresh cached state (TTL and path/suffix/size/mtime unchanged); "
                    "planned replacement is unverified; no Subshim query made"
                ),
                matched_candidate=candidate_info,
            )
        return TrackOutcome(
            **base,
            status="skipped",
            reasons=("fresh state",),
            detail=(
                "fresh cached state reports no exact ISRC match; no Subshim query made"
            ),
        )

    query = " ".join(
        part for part in (song.artist.strip(), song.title.strip()) if part
    ).strip()
    try:
        candidates = context.subshim.search3(query)
    except SubshimAuthError:
        raise
    except SubshimError as exc:
        return TrackOutcome(
            **base,
            status="failed",
            reasons=("failed",),
            detail=f"Subshim search3 failed ({exc.category}): {exc}",
            failure_category=exc.category,
        )

    candidate_coverage = tuple(
        CandidateCoverage(
            provider=candidate.provider,
            has_isrc=candidate.isrc is not None,
            has_mbid=candidate.music_brainz_id is not None,
        )
        for candidate in candidates
    )
    matches = exact_isrc_matches(song.isrcs, candidates)
    conflict_rejections = sum(
        1 for candidate in candidates if is_conflicting_isrc(song.isrcs, candidate)
    )
    conflicts = conflict_rejections > 0
    conflict_candidate_note = (
        f"; {conflict_rejections} candidate(s) rejected for non-matching ISRC "
        "(candidate-level veto)"
        if conflict_rejections
        else ""
    )

    if matches:
        accepted: list[tuple[int, Candidate, HintAssessment, str]] = []
        filtered_labels: list[str] = []
        for match in matches:
            hint = assess_candidate_hints(match.candidate, validated.suffix)
            if hint.known_incompatible:
                filtered_labels.extend(hint.incompatible_labels)
                continue
            accepted.append(
                (match.candidate_index, match.candidate, hint, match.matched_isrc)
            )
        filtered_note = ""
        if filtered_labels:
            filtered_note = (
                "; filtered exact candidate hint(s) as known container-incompatible: "
                + ", ".join(sorted(set(filtered_labels)))
            )
        if not accepted:
            return TrackOutcome(
                **base,
                status="skipped",
                reasons=("container mismatch (reported hint)",),
                detail=(
                    f"all {len(matches)} exact ISRC candidate(s) filtered as known "
                    f"container-incompatible{filtered_note}{conflict_candidate_note}; "
                    "nothing fetched"
                ),
                candidate_coverage=candidate_coverage,
                conflicting_candidates_rejected=conflict_rejections,
            )

        accepted_sorted = sorted(
            accepted,
            key=lambda item: candidate_rank_key(item[1], item[2], item[0]),
        )
        best_index, best_candidate, best_hint, matched_isrc = accepted_sorted[0]
        _ = best_index
        decision = assess_dry_run_quality(
            local_quality, compatibility.codec_class, best_candidate, best_hint
        )
        reason_items: list[str] = list(decision.reasons)
        if (
            decision.eligible
            and best_hint.has_unknown_hints
            and "candidate hints unknown/unverified" not in reason_items
        ):
            reason_items.append("candidate hints unknown/unverified")
        if filtered_labels:
            reason_items.append("container mismatch (reported hint)")
        if decision.eligible:
            reported = _reported_from_candidate(best_candidate)
            detail = (
                "exact ISRC match; would replace in apply "
                "(planned only, unverified in dry run); "
                f"quality: {decision.detail}{filtered_note}{conflict_candidate_note}"
            )
            return TrackOutcome(
                **base,
                status="matched",
                reasons=_unique_reasons(reason_items),
                detail=detail,
                matched_candidate=MatchedCandidateInfo(
                    subshim_id=best_candidate.subshim_id,
                    provider=best_candidate.provider,
                    match_kind="isrc",
                    match_value=matched_isrc,
                    reported=reported,
                    unverified=True,
                    quality_detail=decision.detail,
                ),
                candidate_coverage=candidate_coverage,
                conflicting_candidates_rejected=conflict_rejections,
            )
        detail = (
            f"exact ISRC match rejected by quality threshold: {decision.detail}"
            f"{filtered_note}{conflict_candidate_note}; nothing fetched"
        )
        return TrackOutcome(
            **base,
            status="skipped",
            reasons=_unique_reasons(reason_items),
            detail=detail,
            candidate_coverage=candidate_coverage,
            conflicting_candidates_rejected=conflict_rejections,
        )

    reason_items = ["no ISRC match"]
    if not local_has_isrc:
        reason_items.append("no identifier (isrc)")
    if conflicts:
        reason_items.append("conflicting ISRC")
    reason_items.append("mbid deferred")
    if not local_has_mbid:
        reason_items.append("no identifier (mbid)")
    missing_candidate_isrc = sum(
        1 for candidate in candidates if candidate.isrc is None
    )
    missing_candidate_mbid = sum(
        1 for candidate in candidates if candidate.music_brainz_id is None
    )
    conflict_note = "; conflicting ISRC candidate(s) vetoed" if conflicts else ""
    detail = (
        f"no exact ISRC match among {len(candidates)} candidate(s) "
        f"(candidate missing ISRC: {missing_candidate_isrc}, "
        f"candidate missing MBID: {missing_candidate_mbid}); "
        f"MBID matching is deferred/inert in v1; no fuzzy fallback{conflict_note}"
    )
    return TrackOutcome(
        **base,
        status="skipped",
        reasons=_unique_reasons(reason_items),
        detail=detail,
        candidate_coverage=candidate_coverage,
        conflicting_candidates_rejected=conflict_rejections,
    )


def _aggregate_report(
    *,
    outcomes: list[TrackOutcome],
    recovery_intents: tuple[RecoveryIntent, ...],
    total_songs: int,
) -> ScanReport:
    counters: dict[str, int] = {name: 0 for name in _REQUIRED_COUNTERS}
    failure_categories: dict[str, int] = {}
    local_isrc_count = 0
    local_mbid_count = 0
    provider_totals: dict[str, list[int]] = {}
    matched = 0
    conflict_candidates_rejected = 0
    for outcome in outcomes:
        if outcome.local_has_isrc:
            local_isrc_count += 1
        if outcome.local_has_mbid:
            local_mbid_count += 1
        for reason in outcome.reasons:
            if reason in ("matched", "would_replace"):
                continue
            counters[reason] = counters.get(reason, 0) + 1
        if outcome.failure_category is not None:
            failure_categories[outcome.failure_category] = (
                failure_categories.get(outcome.failure_category, 0) + 1
            )
        for coverage in outcome.candidate_coverage:
            stats = provider_totals.setdefault(coverage.provider, [0, 0, 0])
            stats[0] += 1
            if coverage.has_isrc:
                stats[1] += 1
            if coverage.has_mbid:
                stats[2] += 1
        conflict_candidates_rejected += outcome.conflicting_candidates_rejected
        if outcome.status == "matched":
            matched += 1
    counters["matched"] = matched
    counters["would_replace"] = matched
    if conflict_candidates_rejected:
        counters["non-matching ISRC candidates rejected"] = conflict_candidates_rejected
    provider_coverage = {
        provider: CoverageStats(total=stats[0], with_isrc=stats[1], with_mbid=stats[2])
        for provider, stats in sorted(provider_totals.items())
    }
    return ScanReport(
        tracks=tuple(outcomes),
        recovery_intents=recovery_intents,
        counters=counters,
        failure_categories=failure_categories,
        local_isrc_coverage=(local_isrc_count, total_songs),
        local_mbid_coverage=(local_mbid_count, total_songs),
        provider_coverage=provider_coverage,
        matched=matched,
        would_replace=matched,
        total=total_songs,
    )


def run_scan(
    settings: Settings,
    *,
    transport: HttpTransport | None = None,
    now: datetime | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> ScanReport:
    """Run a read-only dry-run scan; any write is a bug and must not happen."""

    if not settings.dry_run:
        raise ValueError("dry-run scan requires settings.dry_run=True")
    state = load_state(settings.state.path)
    now_utc = _utc_now(now)
    active_transport: HttpTransport = (
        transport if transport is not None else HttpClientTransport()
    )
    limiter = RateLimiter(
        settings.runtime.max_requests_per_second, clock=clock, sleep=sleep
    )
    navidrome = NavidromeClient(
        base_url=settings.navidrome.url,
        username=settings.navidrome.username,
        password=settings.navidrome.password,
        transport=active_transport,
        limiter=limiter,
        timeout=settings.runtime.request_timeout_seconds,
        sleep=sleep,
    )
    subshim = SubshimClient(
        base_url=settings.subshim.url,
        username=settings.subshim.username,
        password=settings.subshim.password,
        transport=active_transport,
        limiter=limiter,
        timeout=settings.runtime.request_timeout_seconds,
        sleep=sleep,
    )
    songs = navidrome.fetch_library()
    validated_songs: list[tuple[NavidromeSong, ValidatedLibraryPath]] = []
    for song in songs:
        try:
            validated = resolve_library_path(song.path, settings.library.root)
        except UnsafePathError as exc:
            raise UnsafePathError(
                f"song {song.song_id} path {song.path!r}: {exc}"
            ) from exc
        validated_songs.append((song, validated))

    contexts = [
        _TrackContext(
            song=song,
            validated=validated,
            state_entry=state.tracks.get(song.song_id),
            settings=settings,
            navidrome=navidrome,
            subshim=subshim,
            now=now_utc,
        )
        for song, validated in validated_songs
    ]
    if settings.runtime.concurrency == 1 or len(contexts) <= 1:
        outcomes = [_process_track(context) for context in contexts]
    else:
        pool = ThreadPoolExecutor(max_workers=settings.runtime.concurrency)
        try:
            futures = [pool.submit(_process_track, context) for context in contexts]
            outcomes = [future.result() for future in futures]
        except BaseException:
            for future in futures:
                future.cancel()
            pool.shutdown(wait=True, cancel_futures=True)
            raise
        else:
            pool.shutdown()
    return _aggregate_report(
        outcomes=outcomes,
        recovery_intents=state.recovery_intents,
        total_songs=len(outcomes),
    )
