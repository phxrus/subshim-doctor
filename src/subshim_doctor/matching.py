"""Exact matching, hint filtering/ranking, and dry-run quality threshold.

Implements ADR-0002 sections 2 and 3. Matching is exact ISRC membership only;
MBID is inert/deferred in v1. Candidate reported hints are filtered and ranked
deterministically and are never treated as verified facts.
"""

from __future__ import annotations

from dataclasses import dataclass

from .probe import AudioQuality
from .subshim import Candidate


@dataclass(frozen=True)
class DestinationRules:
    containers: frozenset[str]
    codecs: frozenset[str]
    compatible_hints: frozenset[str]


DESTINATION_RULES: dict[str, DestinationRules] = {
    "flac": DestinationRules(
        containers=frozenset({"flac"}),
        codecs=frozenset({"flac"}),
        compatible_hints=frozenset({"flac", "audio/flac"}),
    ),
    "mp3": DestinationRules(
        containers=frozenset({"mp3"}),
        codecs=frozenset({"mp3"}),
        compatible_hints=frozenset({"mp3", "mpeg", "audio/mpeg"}),
    ),
    "m4a": DestinationRules(
        containers=frozenset({"mp4"}),
        codecs=frozenset({"aac", "alac", "flac"}),
        compatible_hints=frozenset(
            {
                "flac",
                "flac-mp4",
                "alac",
                "aac",
                "aac-mp4",
                "he-aac",
                "he-aac-mp4",
                "m4a",
                "mp4",
                "audio/mp4",
            }
        ),
    ),
    "mp4": DestinationRules(
        containers=frozenset({"mp4"}),
        codecs=frozenset({"aac", "alac", "flac"}),
        compatible_hints=frozenset(
            {
                "flac",
                "flac-mp4",
                "alac",
                "aac",
                "aac-mp4",
                "he-aac",
                "he-aac-mp4",
                "m4a",
                "mp4",
                "audio/mp4",
            }
        ),
    ),
    "ogg": DestinationRules(
        containers=frozenset({"ogg"}),
        codecs=frozenset({"vorbis", "opus", "flac"}),
        compatible_hints=frozenset({"ogg", "oga", "vorbis", "opus", "audio/ogg"}),
    ),
    "oga": DestinationRules(
        containers=frozenset({"ogg"}),
        codecs=frozenset({"vorbis", "opus", "flac"}),
        compatible_hints=frozenset({"ogg", "oga", "vorbis", "opus", "audio/ogg"}),
    ),
    "opus": DestinationRules(
        containers=frozenset({"ogg"}),
        codecs=frozenset({"opus"}),
        compatible_hints=frozenset({"opus", "audio/opus", "ogg", "audio/ogg"}),
    ),
    "wav": DestinationRules(
        containers=frozenset({"wav"}),
        codecs=frozenset({"pcm"}),
        compatible_hints=frozenset({"wav", "pcm", "audio/wav", "audio/x-wav"}),
    ),
    "aif": DestinationRules(
        containers=frozenset({"aiff"}),
        codecs=frozenset({"pcm"}),
        compatible_hints=frozenset(
            {"aiff", "aif", "pcm", "audio/aiff", "audio/x-aiff"}
        ),
    ),
    "aiff": DestinationRules(
        containers=frozenset({"aiff"}),
        codecs=frozenset({"pcm"}),
        compatible_hints=frozenset(
            {"aiff", "aif", "pcm", "audio/aiff", "audio/x-aiff"}
        ),
    ),
    "wma": DestinationRules(
        containers=frozenset({"asf"}),
        codecs=frozenset({"wma"}),
        compatible_hints=frozenset({"wma", "audio/x-ms-wma"}),
    ),
}

CODEC_HINT_CLASSES: dict[str, str] = {
    "flac": "lossless",
    "audio/flac": "lossless",
    "flac-mp4": "lossless",
    "alac": "lossless",
    "pcm": "lossless",
    "wav": "lossless",
    "audio/wav": "lossless",
    "audio/x-wav": "lossless",
    "aiff": "lossless",
    "aif": "lossless",
    "audio/aiff": "lossless",
    "audio/x-aiff": "lossless",
    "mp3": "lossy",
    "mpeg": "lossy",
    "audio/mpeg": "lossy",
    "aac": "lossy",
    "aac-mp4": "lossy",
    "he-aac": "lossy",
    "he-aac-mp4": "lossy",
    "vorbis": "lossy",
    "opus": "lossy",
    "audio/opus": "lossy",
    "wma": "lossy",
    "audio/x-ms-wma": "lossy",
}

CONTAINER_ONLY_HINTS = frozenset({"m4a", "mp4", "audio/mp4", "ogg", "oga", "audio/ogg"})
ALL_KNOWN_HINT_LABELS = frozenset(CODEC_HINT_CLASSES) | CONTAINER_ONLY_HINTS


def normalize_destination_suffix(suffix: str) -> str:
    return suffix.strip().lower().lstrip(".")


@dataclass(frozen=True)
class LocalCompatibility:
    compatible: bool
    destination_suffix: str
    codec_class: str | None
    detail: str


def check_local_compatibility(suffix: str, quality: AudioQuality) -> LocalCompatibility:
    """Check local destination suffix against probed local container/codec."""

    destination = normalize_destination_suffix(suffix)
    rules = DESTINATION_RULES.get(destination)
    if rules is None:
        suffix_label = f".{destination}" if destination else "(none)"
        return LocalCompatibility(
            compatible=False,
            destination_suffix=destination,
            codec_class=None,
            detail=f"unsupported destination suffix {suffix_label}",
        )
    if quality.container not in rules.containers or quality.codec not in rules.codecs:
        return LocalCompatibility(
            compatible=False,
            destination_suffix=destination,
            codec_class=None,
            detail=(
                f"local container/codec {quality.container}/{quality.codec} "
                f"does not match destination suffix '.{destination}'"
            ),
        )
    codec_class = quality.codec_class
    if codec_class not in ("lossless", "lossy"):
        return LocalCompatibility(
            compatible=False,
            destination_suffix=destination,
            codec_class=None,
            detail=f"unclassifiable local codec {quality.codec}",
        )
    return LocalCompatibility(
        compatible=True,
        destination_suffix=destination,
        codec_class=codec_class,
        detail=f"local {quality.container}/{quality.codec} matches '.{destination}'",
    )


@dataclass(frozen=True)
class HintAssessment:
    destination_suffix: str
    compatible: bool
    known_incompatible: bool
    incompatible_labels: tuple[str, ...]
    recognized_labels: tuple[str, ...]
    codec_class: str | None
    has_unknown_hints: bool


def _present_hint_labels(candidate: Candidate) -> list[str]:
    labels: list[str] = []
    for label in (candidate.suffix_hint, candidate.content_type_hint):
        if label is not None and label not in labels:
            labels.append(label)
    return labels


def assess_candidate_hints(
    candidate: Candidate, destination_suffix: str
) -> HintAssessment:
    """Classify reported codec/container hints against the destination suffix."""

    destination = normalize_destination_suffix(destination_suffix)
    rules = DESTINATION_RULES.get(destination)
    labels = _present_hint_labels(candidate)
    if rules is None:
        return HintAssessment(
            destination_suffix=destination,
            compatible=False,
            known_incompatible=True,
            incompatible_labels=tuple(
                label for label in labels if label in ALL_KNOWN_HINT_LABELS
            ),
            recognized_labels=(),
            codec_class=None,
            has_unknown_hints=True,
        )
    incompatible = tuple(
        label
        for label in labels
        if label in ALL_KNOWN_HINT_LABELS and label not in rules.compatible_hints
    )
    recognized = tuple(label for label in labels if label in rules.compatible_hints)
    if incompatible:
        return HintAssessment(
            destination_suffix=destination,
            compatible=False,
            known_incompatible=True,
            incompatible_labels=incompatible,
            recognized_labels=recognized,
            codec_class=None,
            has_unknown_hints=False,
        )
    classes = {
        CODEC_HINT_CLASSES[label] for label in recognized if label in CODEC_HINT_CLASSES
    }
    if len(classes) == 1:
        codec_class = next(iter(classes))
    else:
        codec_class = None
    unknown = codec_class is None
    if codec_class == "lossy":
        if (
            candidate.bitrate_kbps_hint is None
            or candidate.bitrate_kbps_hint <= 0
            or candidate.sample_rate_hz_hint is None
        ):
            unknown = True
    elif codec_class == "lossless":
        if candidate.sample_rate_hz_hint is None or candidate.bit_depth_hint is None:
            unknown = True
    return HintAssessment(
        destination_suffix=destination,
        compatible=True,
        known_incompatible=False,
        incompatible_labels=(),
        recognized_labels=recognized,
        codec_class=codec_class,
        has_unknown_hints=unknown,
    )


@dataclass(frozen=True)
class ExactIsrcMatch:
    candidate_index: int
    candidate: Candidate
    matched_isrc: str


def exact_isrc_matches(
    local_isrcs: frozenset[str], candidates: list[Candidate]
) -> list[ExactIsrcMatch]:
    """Return exact ISRC matches; absence never matches."""

    if not local_isrcs:
        return []
    matches: list[ExactIsrcMatch] = []
    for index, candidate in enumerate(candidates):
        candidate_isrc = candidate.isrc
        if candidate_isrc is None:
            continue
        if candidate_isrc in local_isrcs:
            matches.append(
                ExactIsrcMatch(
                    candidate_index=index,
                    candidate=candidate,
                    matched_isrc=candidate_isrc,
                )
            )
    return matches


def is_conflicting_isrc(local_isrcs: frozenset[str], candidate: Candidate) -> bool:
    """Conflict veto: non-empty local set and candidate ISRC outside it."""

    if not local_isrcs:
        return False
    candidate_isrc = candidate.isrc
    if candidate_isrc is None:
        return False
    return candidate_isrc not in local_isrcs


def candidate_rank_key(
    candidate: Candidate, hint: HintAssessment, original_index: int
) -> tuple[float, float, float, float]:
    """Deterministic ranking key per ADR-0002 section 3."""

    codec_class = hint.codec_class
    if codec_class == "lossless":
        sample_rate = float(candidate.sample_rate_hz_hint or 0)
        bit_depth = float(candidate.bit_depth_hint or 0)
        return (0.0, -sample_rate, -bit_depth, float(original_index))
    if (
        codec_class == "lossy"
        and candidate.bitrate_kbps_hint is not None
        and candidate.bitrate_kbps_hint > 0
    ):
        return (1.0, -candidate.bitrate_kbps_hint, 0.0, float(original_index))
    return (2.0, 0.0, 0.0, float(original_index))


@dataclass(frozen=True)
class QualityDecision:
    eligible: bool
    reasons: tuple[str, ...]
    detail: str


def assess_dry_run_quality(
    local_quality: AudioQuality,
    local_class: str | None,
    candidate: Candidate,
    hint: HintAssessment,
) -> QualityDecision:
    """Assess reported hints for a dry-run planned replacement (unverified)."""

    if local_class not in ("lossless", "lossy"):
        return QualityDecision(
            eligible=False,
            reasons=("unknown quality",),
            detail="local audio quality could not be classified",
        )
    if hint.codec_class is None:
        return QualityDecision(
            eligible=True,
            reasons=("candidate hints unknown/unverified",),
            detail=(
                "candidate hints unknown/unverified; "
                "eligible for apply probing (dry run)"
            ),
        )
    if hint.codec_class == "lossless":
        if local_class == "lossy":
            reasons: tuple[str, ...] = (
                ("candidate hints unknown/unverified",)
                if hint.has_unknown_hints
                else ()
            )
            detail = (
                "lossless candidate hint is better than lossy local "
                "(hints only, unverified)"
            )
            return QualityDecision(eligible=True, reasons=reasons, detail=detail)
        local_sr = local_quality.sample_rate_hz
        local_bd = local_quality.bit_depth
        if local_sr is None or local_bd is None:
            return QualityDecision(
                eligible=False,
                reasons=("unknown quality",),
                detail="local lossless sample rate or bit depth is unknown",
            )
        candidate_sr = candidate.sample_rate_hz_hint
        candidate_bd = candidate.bit_depth_hint
        if (candidate_sr is not None and candidate_sr < local_sr) or (
            candidate_bd is not None and candidate_bd < local_bd
        ):
            return QualityDecision(
                eligible=False,
                reasons=("quality not better",),
                detail=(
                    f"reported lossless hints {candidate_sr}/{candidate_bd} "
                    "are not better than "
                    f"local {local_sr}/{local_bd}"
                ),
            )
        if candidate_sr is None or candidate_bd is None:
            return QualityDecision(
                eligible=True,
                reasons=("candidate hints unknown/unverified",),
                detail=(
                    "candidate sample rate/bit depth hints unknown; "
                    "eligible for apply probing (dry run)"
                ),
            )
        if candidate_sr == local_sr and candidate_bd == local_bd:
            return QualityDecision(
                eligible=False,
                reasons=("quality not better",),
                detail=(
                    f"reported lossless hints {candidate_sr}/{candidate_bd} equal "
                    f"local {local_sr}/{local_bd}"
                ),
            )
        return QualityDecision(
            eligible=True,
            reasons=(),
            detail=(
                f"reported lossless hints {candidate_sr}/{candidate_bd} "
                "are strictly better than "
                f"local {local_sr}/{local_bd} (unverified)"
            ),
        )
    # lossy candidate
    if local_class == "lossless":
        return QualityDecision(
            eligible=False,
            reasons=("quality not better",),
            detail="lossy candidate cannot replace lossless local file",
        )
    local_bitrate = local_quality.bitrate_kbps
    local_sample_rate = local_quality.sample_rate_hz
    if local_bitrate is None or local_sample_rate is None:
        return QualityDecision(
            eligible=False,
            reasons=("unknown quality",),
            detail="local lossy bitrate or sample rate is unknown",
        )
    candidate_bitrate = candidate.bitrate_kbps_hint
    candidate_sample_rate = candidate.sample_rate_hz_hint
    if candidate_sample_rate is not None and candidate_sample_rate < local_sample_rate:
        return QualityDecision(
            eligible=False,
            reasons=("quality not better",),
            detail=(
                f"reported lossy sample rate hint {candidate_sample_rate} Hz "
                "is lower than "
                f"local {local_sample_rate} Hz"
            ),
        )
    if candidate_bitrate is None or candidate_bitrate <= 0:
        return QualityDecision(
            eligible=True,
            reasons=("candidate hints unknown/unverified",),
            detail=(
                "candidate bitrate hint unknown; eligible for apply probing (dry run)"
            ),
        )
    if candidate_bitrate <= local_bitrate:
        return QualityDecision(
            eligible=False,
            reasons=("quality not better",),
            detail=(
                f"reported lossy bitrate hint {candidate_bitrate:g} kbps "
                "is not strictly higher "
                f"than local {local_bitrate:g} kbps"
            ),
        )
    if candidate_sample_rate is None:
        return QualityDecision(
            eligible=True,
            reasons=("candidate hints unknown/unverified",),
            detail=(
                "candidate sample rate hint unknown; "
                "eligible for apply probing (dry run)"
            ),
        )
    return QualityDecision(
        eligible=True,
        reasons=(),
        detail=(
            f"reported lossy bitrate hint {candidate_bitrate:g} kbps "
            "is strictly higher than "
            f"local {local_bitrate:g} kbps and sample rate is not lower (unverified)"
        ),
    )
