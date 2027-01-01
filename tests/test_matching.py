"""Matching, hint filtering/ranking, and quality threshold tests."""

from __future__ import annotations

from subshim_doctor.matching import (
    DESTINATION_RULES,
    HintAssessment,
    assess_candidate_hints,
    assess_dry_run_quality,
    candidate_rank_key,
    check_local_compatibility,
    exact_isrc_matches,
    is_conflicting_isrc,
)
from subshim_doctor.probe import AudioQuality
from tests.conftest import make_candidate


def quality(
    container: str,
    codec: str,
    *,
    bitrate: float | None = None,
    rate: int | None = 44100,
    depth: int | None = None,
) -> AudioQuality:
    return AudioQuality(
        container=container,
        codec=codec,
        bitrate_kbps=bitrate,
        sample_rate_hz=rate,
        bit_depth=depth,
    )


def test_exact_isrc_membership_and_absence() -> None:
    candidate = make_candidate(isrc="USABC1200001")
    matches = exact_isrc_matches(frozenset({"USABC1200001"}), [candidate])
    assert len(matches) == 1
    assert matches[0].candidate_index == 0
    assert matches[0].matched_isrc == "USABC1200001"

    assert exact_isrc_matches(frozenset(), [candidate]) == []
    assert exact_isrc_matches(frozenset({"USABC1200002"}), [candidate]) == []
    assert (
        exact_isrc_matches(frozenset({"USABC1200001"}), [make_candidate(isrc=None)])
        == []
    )


def test_conflicting_isrc_veto() -> None:
    local = frozenset({"USABC1200001"})
    assert is_conflicting_isrc(local, make_candidate(isrc="USABC1200002")) is True
    assert is_conflicting_isrc(local, make_candidate(isrc="USABC1200001")) is False
    assert is_conflicting_isrc(local, make_candidate(isrc=None)) is False
    assert (
        is_conflicting_isrc(frozenset(), make_candidate(isrc="USABC1200002")) is False
    )


def test_local_compatibility_for_main_destinations() -> None:
    cases = [
        ("flac", quality("flac", "flac", depth=16)),
        ("FLAC", quality("flac", "flac", depth=16)),
        (".mp3", quality("mp3", "mp3", bitrate=128)),
        ("m4a", quality("mp4", "aac", bitrate=256)),
        ("m4a", quality("mp4", "alac", depth=16)),
        ("m4a", quality("mp4", "flac", depth=24)),
        ("mp4", quality("mp4", "aac", bitrate=256)),
        ("ogg", quality("ogg", "vorbis", bitrate=160)),
        ("oga", quality("ogg", "opus", bitrate=128)),
        ("opus", quality("ogg", "opus", bitrate=128)),
        ("wav", quality("wav", "pcm", rate=48000, depth=24)),
        ("aif", quality("aiff", "pcm", depth=16)),
        ("aiff", quality("aiff", "pcm", depth=16)),
        ("wma", quality("asf", "wma", bitrate=192)),
    ]
    for suffix, local_quality in cases:
        result = check_local_compatibility(suffix, local_quality)
        assert result.compatible is True, (suffix, result)
        assert result.codec_class in ("lossless", "lossy")


def test_local_compatibility_rejects_mismatch_and_unsupported() -> None:
    mismatch = check_local_compatibility("flac", quality("mp3", "mp3", bitrate=128))
    assert mismatch.compatible is False
    assert "does not match destination suffix" in mismatch.detail

    unsupported = check_local_compatibility("aac", quality("mp3", "mp3"))
    assert unsupported.compatible is False
    assert "unsupported destination suffix" in unsupported.detail

    bad_codec = check_local_compatibility("flac", quality("flac", "weird"))
    assert bad_codec.compatible is False
    assert "does not match" in bad_codec.detail


def test_hint_classification_container_only_and_unknown() -> None:
    lossless = assess_candidate_hints(
        make_candidate(
            suffix="flac", content_type="audio/flac", sample_rate_hz=96000, bit_depth=24
        ),
        "flac",
    )
    assert lossless.compatible is True
    assert lossless.codec_class == "lossless"
    assert lossless.has_unknown_hints is False

    lossy = assess_candidate_hints(
        make_candidate(
            suffix="mp3",
            content_type="audio/mpeg",
            bitrate_kbps=320,
            sample_rate_hz=44100,
        ),
        "mp3",
    )
    assert lossy.codec_class == "lossy"
    assert lossy.has_unknown_hints is False

    missing_hints = assess_candidate_hints(
        make_candidate(suffix="mp3", content_type="audio/mpeg"), "mp3"
    )
    assert missing_hints.codec_class == "lossy"
    assert missing_hints.has_unknown_hints is True

    container_only = assess_candidate_hints(
        make_candidate(suffix="m4a", content_type="audio/mp4"), "m4a"
    )
    assert container_only.compatible is True
    assert container_only.codec_class is None
    assert container_only.has_unknown_hints is True

    unknown = assess_candidate_hints(
        make_candidate(suffix="weird", content_type=None), "flac"
    )
    assert unknown.compatible is True
    assert unknown.codec_class is None
    assert unknown.has_unknown_hints is True

    incompatible = assess_candidate_hints(
        make_candidate(suffix="mp3", content_type="audio/mpeg"), "flac"
    )
    assert incompatible.compatible is False
    assert incompatible.known_incompatible is True
    assert incompatible.incompatible_labels == ("mp3", "audio/mpeg")

    unsupported_destination = assess_candidate_hints(
        make_candidate(suffix="flac"), "unknown-suffix"
    )
    assert unsupported_destination.compatible is False
    assert unsupported_destination.known_incompatible is True


def test_ranking_lossless_over_lossy_over_unknown_and_tiebreak() -> None:
    lossless_low = make_candidate(
        "a:1", suffix="flac", sample_rate_hz=44100, bit_depth=16
    )
    lossless_high = make_candidate(
        "a:2", suffix="flac", sample_rate_hz=96000, bit_depth=24
    )
    lossless_same_rate_more_depth = make_candidate(
        "a:3", suffix="flac", sample_rate_hz=96000, bit_depth=24
    )
    lossy_low = make_candidate(
        "a:4", suffix="aac", bitrate_kbps=192, sample_rate_hz=44100
    )
    lossy_high = make_candidate(
        "a:5", suffix="aac", bitrate_kbps=320, sample_rate_hz=44100
    )
    unknown = make_candidate("a:6", suffix="weird")

    ranked_inputs = [
        (lossless_low, 0),
        (lossy_low, 1),
        (unknown, 2),
        (lossless_high, 3),
        (lossy_high, 4),
        (lossless_same_rate_more_depth, 5),
    ]
    keyed = []
    for candidate, index in ranked_inputs:
        hint = assess_candidate_hints(candidate, "m4a")
        keyed.append((candidate_rank_key(candidate, hint, index), index))
    keyed.sort()
    order = [index for _key, index in keyed]
    # lossless 96/24 before 44.1/16, equal lossless preserves original index;
    # then lossy 320 before 192; unknown last.
    assert order == [3, 5, 0, 4, 1, 2]


def test_quality_threshold_lossless_to_lossless() -> None:
    local = quality("flac", "flac", rate=48000, depth=24)

    better = assess_dry_run_quality(
        local,
        "lossless",
        make_candidate(suffix="flac", sample_rate_hz=96000, bit_depth=24),
        assess_candidate_hints(
            make_candidate(suffix="flac", sample_rate_hz=96000, bit_depth=24), "flac"
        ),
    )
    assert better.eligible is True

    equal = assess_dry_run_quality(
        local,
        "lossless",
        make_candidate(suffix="flac", sample_rate_hz=48000, bit_depth=24),
        assess_candidate_hints(
            make_candidate(suffix="flac", sample_rate_hz=48000, bit_depth=24), "flac"
        ),
    )
    assert equal.eligible is False
    assert equal.reasons == ("quality not better",)

    lower_depth = assess_dry_run_quality(
        local,
        "lossless",
        make_candidate(suffix="flac", sample_rate_hz=48000, bit_depth=16),
        assess_candidate_hints(
            make_candidate(suffix="flac", sample_rate_hz=48000, bit_depth=16), "flac"
        ),
    )
    assert lower_depth.eligible is False

    missing = make_candidate(suffix="flac", sample_rate_hz=96000, bit_depth=None)
    missing_decision = assess_dry_run_quality(
        local, "lossless", missing, assess_candidate_hints(missing, "flac")
    )
    assert missing_decision.eligible is True
    assert missing_decision.reasons == ("candidate hints unknown/unverified",)

    lossy_candidate = make_candidate(
        suffix="mp3", bitrate_kbps=320, sample_rate_hz=48000
    )
    lossy_decision = assess_dry_run_quality(
        local,
        "lossless",
        lossy_candidate,
        assess_candidate_hints(lossy_candidate, "flac"),
    )
    # lossy hints are incompatible with flac destination; direct quality check:
    lossy_decision = assess_dry_run_quality(
        local,
        "lossless",
        lossy_candidate,
        HintAssessment(
            destination_suffix="flac",
            compatible=True,
            known_incompatible=False,
            incompatible_labels=(),
            recognized_labels=("mp3",),
            codec_class="lossy",
            has_unknown_hints=False,
        ),
    )
    assert lossy_decision.eligible is False
    assert lossy_decision.reasons == ("quality not better",)


def test_quality_threshold_lossless_to_lossy_and_unknown_local() -> None:
    local_lossless = quality("flac", "flac", rate=44100, depth=16)
    lossy_candidate = make_candidate(suffix="flac", sample_rate_hz=96000, bit_depth=24)
    lossless_hint = assess_candidate_hints(lossy_candidate, "flac")
    decision = assess_dry_run_quality(
        local_lossless, "lossy", lossy_candidate, lossless_hint
    )
    assert decision.eligible is True
    assert decision.reasons == ()

    unknown_local = quality("x", "x", rate=44100)
    unknown_decision = assess_dry_run_quality(
        unknown_local, None, lossy_candidate, lossless_hint
    )
    assert unknown_decision.eligible is False
    assert unknown_decision.reasons == ("unknown quality",)

    local_lossy = quality("mp3", "mp3", bitrate=128, rate=44100)
    higher = make_candidate(suffix="mp3", bitrate_kbps=320, sample_rate_hz=44100)
    assert (
        assess_dry_run_quality(
            local_lossy, "lossy", higher, assess_candidate_hints(higher, "mp3")
        ).eligible
        is True
    )

    equal = make_candidate(suffix="mp3", bitrate_kbps=128, sample_rate_hz=44100)
    equal_decision = assess_dry_run_quality(
        local_lossy, "lossy", equal, assess_candidate_hints(equal, "mp3")
    )
    assert equal_decision.eligible is False
    assert equal_decision.reasons == ("quality not better",)

    lower_rate = make_candidate(suffix="mp3", bitrate_kbps=320, sample_rate_hz=32000)
    assert (
        assess_dry_run_quality(
            local_lossy,
            "lossy",
            lower_rate,
            assess_candidate_hints(lower_rate, "mp3"),
        ).eligible
        is False
    )

    unknown_bitrate = make_candidate(suffix="mp3", sample_rate_hz=44100)
    unknown_decision = assess_dry_run_quality(
        local_lossy,
        "lossy",
        unknown_bitrate,
        assess_candidate_hints(unknown_bitrate, "mp3"),
    )
    assert unknown_decision.eligible is True
    assert unknown_decision.reasons == ("candidate hints unknown/unverified",)

    unknown_rate = make_candidate(suffix="mp3", bitrate_kbps=320)
    unknown_rate_decision = assess_dry_run_quality(
        local_lossy,
        "lossy",
        unknown_rate,
        assess_candidate_hints(unknown_rate, "mp3"),
    )
    assert unknown_rate_decision.eligible is True
    assert unknown_rate_decision.reasons == ("candidate hints unknown/unverified",)

    assert "mp3" in DESTINATION_RULES
