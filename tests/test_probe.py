"""Local audio header probing tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from subshim_doctor.probe import AudioQuality, ProbeError, probe_audio_file
from tests.conftest import (
    build_aiff_bytes,
    build_flac_bytes,
    build_mp3_bytes,
    build_ogg_page,
    build_wav_bytes,
    write_aiff,
    write_flac,
    write_flac_ogg,
    write_mp3,
    write_mp4_audio,
    write_ogg_opus,
    write_ogg_vorbis,
    write_wav,
)


def test_probe_flac_44k_16bit(tmp_path: Path) -> None:
    path = write_flac(
        tmp_path / "a.flac", sample_rate=44100, bit_depth=16, total_samples=441000
    )
    quality = probe_audio_file(path)
    assert quality.container == "flac"
    assert quality.codec == "flac"
    assert quality.sample_rate_hz == 44100
    assert quality.bit_depth == 16
    assert quality.codec_class == "lossless"
    assert quality.bitrate_kbps is not None


def test_probe_flac_48k_24bit(tmp_path: Path) -> None:
    path = write_flac(
        tmp_path / "hires.flac", sample_rate=48000, bit_depth=24, total_samples=480000
    )
    quality = probe_audio_file(path)
    assert quality.sample_rate_hz == 48000
    assert quality.bit_depth == 24
    assert quality.codec_class == "lossless"


@pytest.mark.parametrize("bit_depth", [16, 24])
def test_probe_flac_stereo_with_channel_bits(tmp_path: Path, bit_depth: int) -> None:
    path = write_flac(
        tmp_path / f"stereo-{bit_depth}.flac",
        sample_rate=48000,
        bit_depth=bit_depth,
        channels=2,
        total_samples=480000,
    )
    quality = probe_audio_file(path)
    assert quality.container == "flac"
    assert quality.codec == "flac"
    assert quality.sample_rate_hz == 48000
    assert quality.bit_depth == bit_depth
    assert quality.codec_class == "lossless"


@pytest.mark.parametrize("bit_depth", [16, 24])
def test_probe_flac_in_ogg_stereo_uses_channel_bits(
    tmp_path: Path, bit_depth: int
) -> None:
    path = write_flac_ogg(
        tmp_path / f"stereo-{bit_depth}.oga",
        sample_rate=48000,
        bit_depth=bit_depth,
        channels=2,
        total_samples=480000,
    )
    quality = probe_audio_file(path)
    assert quality.container == "ogg"
    assert quality.codec == "flac"
    assert quality.sample_rate_hz == 48000
    assert quality.bit_depth == bit_depth
    assert quality.codec_class == "lossless"


@pytest.mark.parametrize("codec", ["alac", "flac"])
def test_probe_mp4_stereo_lossless_uses_samplesize(tmp_path: Path, codec: str) -> None:
    path = write_mp4_audio(
        tmp_path / f"stereo-{codec}.m4a",
        codec=codec,
        sample_rate=48000,
        bit_depth=24,
        channels=2,
    )
    quality = probe_audio_file(path)
    assert quality.container == "mp4"
    assert quality.codec == codec
    assert quality.sample_rate_hz == 48000
    assert quality.bit_depth == 24
    assert quality.codec_class == "lossless"


@pytest.mark.parametrize("codec", ["alac", "flac"])
def test_probe_mp4_zero_samplesize_reports_unknown_bit_depth(
    tmp_path: Path, codec: str
) -> None:
    path = write_mp4_audio(
        tmp_path / f"missing-samplesize-{codec}.m4a",
        codec=codec,
        sample_rate=48000,
        bit_depth=None,
        channels=2,
    )
    quality = probe_audio_file(path)
    assert quality.container == "mp4"
    assert quality.codec == codec
    assert quality.sample_rate_hz == 48000
    assert quality.bit_depth is None


def test_probe_mp3_128_44100(tmp_path: Path) -> None:
    path = write_mp3(tmp_path / "a.mp3")
    quality = probe_audio_file(path)
    assert quality.container == "mp3"
    assert quality.codec == "mp3"
    assert quality.bitrate_kbps == 128.0
    assert quality.sample_rate_hz == 44100
    assert quality.bit_depth is None
    assert quality.codec_class == "lossy"


def test_probe_mp3_with_id3_prefix(tmp_path: Path) -> None:
    path = tmp_path / "tagged.mp3"
    path.write_bytes(b"ID3\x04\x00\x00\x00\x00\x00\x00" + build_mp3_bytes())
    quality = probe_audio_file(path)
    assert quality.container == "mp3"
    assert quality.bitrate_kbps == 128.0


def test_probe_wav_pcm(tmp_path: Path) -> None:
    path = write_wav(tmp_path / "a.wav")
    quality = probe_audio_file(path)
    assert quality.container == "wav"
    assert quality.codec == "pcm"
    assert quality.sample_rate_hz == 44100
    assert quality.bit_depth == 16
    assert quality.bitrate_kbps == pytest.approx(1411.2)
    assert quality.codec_class == "lossless"


def test_probe_aiff(tmp_path: Path) -> None:
    path = write_aiff(tmp_path / "a.aiff")
    quality = probe_audio_file(path)
    assert quality.container == "aiff"
    assert quality.codec == "pcm"
    assert quality.sample_rate_hz == 44100
    assert quality.bit_depth == 16
    assert quality.codec_class == "lossless"


def test_probe_ogg_vorbis(tmp_path: Path) -> None:
    path = write_ogg_vorbis(tmp_path / "a.ogg", sample_rate=44100)
    quality = probe_audio_file(path)
    assert quality.container == "ogg"
    assert quality.codec == "vorbis"
    assert quality.sample_rate_hz == 44100
    assert quality.codec_class == "lossy"


def test_probe_ogg_opus(tmp_path: Path) -> None:
    path = write_ogg_opus(tmp_path / "a.opus")
    quality = probe_audio_file(path)
    assert quality.container == "ogg"
    assert quality.codec == "opus"
    assert quality.sample_rate_hz == 48000
    assert quality.codec_class == "lossy"


def test_probe_errors_empty_truncated_garbage(tmp_path: Path) -> None:
    empty = tmp_path / "empty.flac"
    empty.write_bytes(b"")
    with pytest.raises(ProbeError, match="empty"):
        probe_audio_file(empty)

    truncated = tmp_path / "trunc.flac"
    truncated.write_bytes(build_flac_bytes()[:12])
    with pytest.raises(ProbeError):
        probe_audio_file(truncated)

    garbage = tmp_path / "garbage.flac"
    garbage.write_bytes(b"not audio at all" * 4)
    with pytest.raises(ProbeError):
        probe_audio_file(garbage)

    unsupported_ogg = tmp_path / "speex.ogg"
    unsupported_ogg.write_bytes(build_ogg_page(b"\x01speex" + b"\x00" * 40))
    with pytest.raises(ProbeError, match="unsupported Ogg codec"):
        probe_audio_file(unsupported_ogg)


def test_probe_bad_wav_and_aiff(tmp_path: Path) -> None:
    bad_wav = tmp_path / "bad.wav"
    bad_wav.write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
    with pytest.raises(ProbeError):
        probe_audio_file(bad_wav)

    bad_aiff = tmp_path / "bad.aiff"
    bad_aiff.write_bytes(b"FORM\x00\x00\x00\x00AIFF")
    with pytest.raises(ProbeError):
        probe_audio_file(bad_aiff)

    assert build_wav_bytes()[:4] == b"RIFF"
    assert build_aiff_bytes()[:4] == b"FORM"
    assert AudioQuality("mp3", "mp3", 1.0, 1, None).codec_class == "lossy"
