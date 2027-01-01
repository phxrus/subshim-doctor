"""Read-only local audio header probing.

Only container/codec/quality facts are extracted from file headers. No audio is
decoded and no file is modified.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

LOSSLESS_CODECS = frozenset({"flac", "alac", "pcm"})
LOSSY_CODECS = frozenset({"mp3", "aac", "vorbis", "opus", "wma"})


class ProbeError(ValueError):
    """The file header could not be parsed as a supported audio format."""


@dataclass(frozen=True)
class AudioQuality:
    container: str
    codec: str
    bitrate_kbps: float | None
    sample_rate_hz: int | None
    bit_depth: int | None

    @property
    def codec_class(self) -> str | None:
        if self.codec in LOSSLESS_CODECS:
            return "lossless"
        if self.codec in LOSSY_CODECS:
            return "lossy"
        return None


def _read_exact(handle: BinaryIO, count: int) -> bytes:
    data = handle.read(count)
    if len(data) != count:
        raise ProbeError("truncated audio header")
    return data


def _be32(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 4], "big")


def _le32(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 4], "little")


def _parse_flac_streaminfo(
    streaminfo: bytes, *, file_size: int
) -> tuple[int | None, int | None, int | None, float | None]:
    if len(streaminfo) < 34:
        raise ProbeError("truncated FLAC STREAMINFO")
    packed = int.from_bytes(streaminfo[10:18], "big")
    sample_rate = (packed >> 44) & 0xFFFFF
    bit_depth = ((packed >> 36) & 0xFF) + 1
    total_samples = packed & 0xFFFFFFFFF
    bitrate: float | None = None
    if sample_rate > 0 and total_samples > 0:
        duration = total_samples / sample_rate
        if duration > 0:
            bitrate = round(file_size * 8 / duration / 1000.0, 1)
    return (
        sample_rate or None,
        bit_depth or None,
        total_samples or None,
        bitrate,
    )


def _probe_flac(handle: BinaryIO, file_size: int) -> AudioQuality:
    handle.seek(0)
    head = _read_exact(handle, 8)
    if head[:4] != b"fLaC":
        raise ProbeError("missing FLAC marker")
    block_type = head[4] & 0x7F
    block_length = int.from_bytes(head[5:8], "big")
    if block_type != 0 or block_length < 34:
        raise ProbeError("FLAC STREAMINFO block is not first")
    streaminfo = _read_exact(handle, 34)
    sample_rate, bit_depth, _total_samples, bitrate = _parse_flac_streaminfo(
        streaminfo, file_size=file_size
    )
    return AudioQuality(
        container="flac",
        codec="flac",
        bitrate_kbps=bitrate,
        sample_rate_hz=sample_rate,
        bit_depth=bit_depth,
    )


_MP3_BITRATES: dict[tuple[int, int], tuple[int, ...]] = {
    (1, 1): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448, 0),
    (1, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 0),
    (1, 3): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0),
    (2, 1): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256, 0),
    (2, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0),
    (2, 3): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0),
}
_MP3_SAMPLE_RATES: dict[int, tuple[int, int, int]] = {
    3: (44100, 48000, 32000),  # MPEG-1
    2: (22050, 24000, 16000),  # MPEG-2
    0: (11025, 12000, 8000),  # MPEG-2.5
}


def _parse_mp3_header(header: bytes) -> tuple[int, int] | None:
    if len(header) < 4:
        return None
    if header[0] != 0xFF or (header[1] & 0xE0) != 0xE0:
        return None
    version_bits = (header[1] >> 3) & 0x03
    layer_bits = (header[1] >> 1) & 0x03
    if version_bits == 1 or layer_bits == 0:
        return None
    version = 1 if version_bits == 3 else 2
    layer = 4 - layer_bits
    bitrate_index = (header[2] >> 4) & 0x0F
    sample_rate_index = (header[2] >> 2) & 0x03
    if bitrate_index in (0, 15) or sample_rate_index == 3:
        return None
    bitrate = _MP3_BITRATES[(version, layer)][bitrate_index]
    if bitrate == 0:
        return None
    sample_rate = _MP3_SAMPLE_RATES[version_bits][sample_rate_index]
    return bitrate, sample_rate


def _find_mp3_frame(buffer: bytes) -> tuple[int, int, int] | None:
    limit = len(buffer) - 3
    for index in range(max(0, limit)):
        if buffer[index] != 0xFF:
            continue
        parsed = _parse_mp3_header(buffer[index : index + 4])
        if parsed is not None:
            return index, parsed[0], parsed[1]
    return None


def _probe_mp3(handle: BinaryIO, file_size: int) -> AudioQuality:
    handle.seek(0)
    offset = 0
    head = handle.read(10)
    if len(head) >= 10 and head[:3] == b"ID3":
        size_bytes = head[6:10]
        tag_size = (
            ((size_bytes[0] & 0x7F) << 21)
            | ((size_bytes[1] & 0x7F) << 14)
            | ((size_bytes[2] & 0x7F) << 7)
            | (size_bytes[3] & 0x7F)
        )
        offset = 10 + tag_size
        if head[5] & 0x10:
            offset += 10
    if offset >= file_size:
        raise ProbeError("no MPEG audio frame found")
    handle.seek(offset)
    buffer = b""
    while True:
        chunk = handle.read(65536)
        if not chunk:
            break
        buffer += chunk
        parsed = _find_mp3_frame(buffer)
        if parsed is not None:
            _index, bitrate, sample_rate = parsed
            return AudioQuality(
                container="mp3",
                codec="mp3",
                bitrate_kbps=float(bitrate),
                sample_rate_hz=sample_rate,
                bit_depth=None,
            )
        if len(buffer) > 3:
            buffer = buffer[-3:]
    raise ProbeError("no MPEG audio frame found")


def _iter_boxes_buffer(
    data: bytes, start: int, end: int
) -> Iterator[tuple[bytes, int, int]]:
    position = start
    while position + 8 <= end:
        size = int.from_bytes(data[position : position + 4], "big")
        box_type = data[position + 4 : position + 8]
        header_size = 8
        if size == 1:
            if position + 16 > end:
                return
            size = int.from_bytes(data[position + 8 : position + 16], "big")
            header_size = 16
        elif size == 0:
            size = end - position
        if size < header_size or position + size > end:
            return
        yield box_type, position + header_size, position + size
        position += size


def _mp4_audio_entry(
    data: bytes, start: int, end: int
) -> tuple[str, int | None, int | None] | None:
    for box_type, payload_start, payload_end in _iter_boxes_buffer(data, start, end):
        if box_type != b"stsd" or payload_end - payload_start < 16:
            continue
        entry_count = _be32(data, payload_start + 4)
        if entry_count < 1:
            continue
        entry_start = payload_start + 8
        if entry_start + 8 > payload_end:
            continue
        entry_size = _be32(data, entry_start)
        fourcc_bytes = data[entry_start + 4 : entry_start + 8]
        if entry_size < 8 or entry_start + entry_size > payload_end:
            continue
        sample_entry = data[entry_start + 8 : entry_start + entry_size]
        if len(sample_entry) < 28:
            continue
        fourcc = fourcc_bytes.decode("ascii", errors="replace").lower()
        bit_depth_raw = int.from_bytes(sample_entry[16:18], "big")
        sample_rate = int.from_bytes(sample_entry[24:28], "big") >> 16
        bit_depth = bit_depth_raw if bit_depth_raw > 0 else None
        return fourcc, sample_rate or None, bit_depth
    return None


def _mp4_handler_type(data: bytes, start: int, end: int) -> str | None:
    for box_type, payload_start, payload_end in _iter_boxes_buffer(data, start, end):
        if box_type == b"hdlr" and payload_end - payload_start >= 12:
            raw = data[payload_start + 8 : payload_start + 12]
            return raw.decode("ascii", errors="replace").lower()
    return None


def _mp4_trak_stsd(
    data: bytes, trak_start: int, trak_end: int
) -> tuple[str | None, tuple[str, int | None, int | None] | None]:
    handler: str | None = None
    fallback: tuple[str, int | None, int | None] | None = None
    for box_type, payload_start, payload_end in _iter_boxes_buffer(
        data, trak_start, trak_end
    ):
        if box_type != b"mdia":
            continue
        handler = _mp4_handler_type(data, payload_start, payload_end)
        for mdia_type, mdia_start, mdia_end in _iter_boxes_buffer(
            data, payload_start, payload_end
        ):
            if mdia_type != b"minf":
                continue
            for minf_type, minf_start, minf_end in _iter_boxes_buffer(
                data, mdia_start, mdia_end
            ):
                if minf_type != b"stbl":
                    continue
                entry = _mp4_audio_entry(data, minf_start, minf_end)
                if entry is not None:
                    if fallback is None:
                        fallback = entry
                    if handler in (None, "soun"):
                        return handler, entry
    return handler, fallback


def _mp4_duration(data: bytes, start: int, end: int) -> float | None:
    for box_type, payload_start, payload_end in _iter_boxes_buffer(data, start, end):
        if box_type != b"mvhd":
            continue
        if payload_start >= payload_end:
            return None
        version = data[payload_start]
        if version == 0 and payload_end - payload_start >= 20:
            timescale = _be32(data, payload_start + 12)
            duration = _be32(data, payload_start + 16)
        elif version == 1 and payload_end - payload_start >= 32:
            timescale = _be32(data, payload_start + 20)
            duration = int.from_bytes(
                data[payload_start + 24 : payload_start + 32], "big"
            )
        else:
            return None
        if timescale > 0 and duration > 0:
            return duration / timescale
        return None
    return None


def _probe_mp4(handle: BinaryIO, file_size: int) -> AudioQuality:
    position = 0
    moov_data: bytes | None = None
    while position + 8 <= file_size:
        handle.seek(position)
        header = handle.read(8)
        if len(header) < 8:
            break
        size = int.from_bytes(header[:4], "big")
        box_type = header[4:8]
        header_size = 8
        if size == 1:
            extended = handle.read(8)
            if len(extended) < 8:
                break
            size = int.from_bytes(extended, "big")
            header_size = 16
        elif size == 0:
            size = file_size - position
        if size < header_size or position + size > file_size:
            break
        if box_type == b"moov":
            payload_size = size - header_size
            if payload_size > 256 * 1024 * 1024:
                raise ProbeError("MP4 moov atom is too large")
            moov_data = _read_exact(handle, payload_size)
            break
        position += size
    if moov_data is None:
        raise ProbeError("MP4 moov atom not found")
    duration = _mp4_duration(moov_data, 0, len(moov_data))
    fallback: tuple[str, int | None, int | None] | None = None
    for box_type, payload_start, payload_end in _iter_boxes_buffer(
        moov_data, 0, len(moov_data)
    ):
        if box_type != b"trak":
            continue
        handler, entry = _mp4_trak_stsd(moov_data, payload_start, payload_end)
        if entry is None:
            continue
        if fallback is None:
            fallback = entry
        if handler == "soun":
            fallback = entry
            break
    if fallback is None:
        raise ProbeError("MP4 audio sample entry not found")
    fourcc, sample_rate, bit_depth = fallback
    if fourcc in ("mp4a", "aac "):
        codec = "aac"
    elif fourcc == "alac":
        codec = "alac"
    elif fourcc == "flac":
        codec = "flac"
    elif fourcc == "opus":
        codec = "opus"
    else:
        codec = fourcc.strip() or "unknown"
    bitrate: float | None = None
    if codec not in LOSSLESS_CODECS and duration is not None and duration > 0:
        bitrate = round(file_size * 8 / duration / 1000.0, 1)
    return AudioQuality(
        container="mp4",
        codec=codec,
        bitrate_kbps=bitrate,
        sample_rate_hz=sample_rate,
        bit_depth=bit_depth if codec in LOSSLESS_CODECS else None,
    )


def _ogg_last_page(handle: BinaryIO, file_size: int) -> bytes | None:
    window = min(file_size, 65536)
    if window < 27:
        return None
    handle.seek(file_size - window)
    tail = handle.read(window)
    start = tail.rfind(b"OggS")
    if start < 0:
        return None
    page = tail[start:]
    if len(page) < 27:
        return None
    return page


def _ogg_granule(page: bytes | None) -> int | None:
    if page is None or len(page) < 14:
        return None
    granule = int.from_bytes(page[6:14], "little", signed=False)
    if granule == 0xFFFFFFFFFFFFFFFF:
        return None
    return granule


def _probe_ogg(handle: BinaryIO, file_size: int) -> AudioQuality:
    handle.seek(0)
    header = _read_exact(handle, 27)
    if header[:4] != b"OggS":
        raise ProbeError("missing Ogg marker")
    segment_count = header[26]
    segment_table = _read_exact(handle, segment_count)
    payload_length = sum(segment_table)
    if payload_length <= 0:
        raise ProbeError("empty Ogg identification packet")
    payload = _read_exact(handle, payload_length)
    if payload.startswith(b"\x01vorbis"):
        if len(payload) < 28:
            raise ProbeError("truncated Vorbis identification header")
        sample_rate = _le32(payload, 12)
        bitrate_nominal = int.from_bytes(payload[20:24], "little", signed=True)
        bitrate: float | None = None
        if sample_rate > 0:
            granule = _ogg_granule(_ogg_last_page(handle, file_size))
            if granule is not None and granule > 0:
                duration = granule / sample_rate
                if duration > 0:
                    bitrate = round(file_size * 8 / duration / 1000.0, 1)
        if bitrate is None and bitrate_nominal > 0:
            bitrate = bitrate_nominal / 1000.0
        return AudioQuality(
            container="ogg",
            codec="vorbis",
            bitrate_kbps=bitrate,
            sample_rate_hz=sample_rate or None,
            bit_depth=None,
        )
    if payload.startswith(b"OpusHead"):
        if len(payload) < 19:
            raise ProbeError("truncated Opus identification header")
        # Opus granule positions always count 48 kHz samples.
        granule = _ogg_granule(_ogg_last_page(handle, file_size))
        bitrate = None
        if granule is not None and granule > 0:
            duration = granule / 48000.0
            if duration > 0:
                bitrate = round(file_size * 8 / duration / 1000.0, 1)
        return AudioQuality(
            container="ogg",
            codec="opus",
            bitrate_kbps=bitrate,
            sample_rate_hz=48000,
            bit_depth=None,
        )
    if payload.startswith(b"\x7fFLAC"):
        marker_index = payload.find(b"fLaC")
        if marker_index < 0 or len(payload) < marker_index + 8 + 34:
            raise ProbeError("truncated FLAC-in-Ogg header")
        streaminfo = payload[marker_index + 8 : marker_index + 8 + 34]
        (
            flac_sample_rate,
            flac_bit_depth,
            flac_total_samples,
            _flac_bitrate,
        ) = _parse_flac_streaminfo(streaminfo, file_size=file_size)
        bitrate = None
        if flac_sample_rate is not None and flac_total_samples is not None:
            duration = flac_total_samples / flac_sample_rate
            if duration > 0:
                bitrate = round(file_size * 8 / duration / 1000.0, 1)
        return AudioQuality(
            container="ogg",
            codec="flac",
            bitrate_kbps=bitrate,
            sample_rate_hz=flac_sample_rate,
            bit_depth=flac_bit_depth,
        )
    raise ProbeError("unsupported Ogg codec")


def _probe_wav(handle: BinaryIO, file_size: int) -> AudioQuality:
    handle.seek(0)
    header = _read_exact(handle, 12)
    if header[:4] != b"RIFF" or header[8:12] != b"WAVE":
        raise ProbeError("missing WAVE header")
    position = 12
    while position + 8 <= file_size:
        handle.seek(position)
        chunk_header = handle.read(8)
        if len(chunk_header) < 8:
            break
        chunk_id = chunk_header[:4]
        chunk_size = _le32(chunk_header, 4)
        payload_start = position + 8
        if chunk_id == b"fmt ":
            if chunk_size < 16 or payload_start + chunk_size > file_size:
                raise ProbeError("invalid WAV fmt chunk")
            fmt = _read_exact(handle, 16)
            format_tag = int.from_bytes(fmt[0:2], "little")
            channels = int.from_bytes(fmt[2:4], "little")
            sample_rate = _le32(fmt, 4)
            byte_rate = _le32(fmt, 8)
            bits = int.from_bytes(fmt[14:16], "little")
            codec = "pcm" if format_tag == 1 else f"wav-{format_tag:04x}"
            bitrate: float | None = None
            if byte_rate > 0:
                bitrate = byte_rate * 8 / 1000.0
            elif sample_rate > 0 and channels > 0 and bits > 0:
                bitrate = sample_rate * channels * bits / 1000.0
            return AudioQuality(
                container="wav",
                codec=codec,
                bitrate_kbps=bitrate,
                sample_rate_hz=sample_rate or None,
                bit_depth=bits if bits > 0 else None,
            )
        position = payload_start + chunk_size + (chunk_size & 1)
    raise ProbeError("WAV fmt chunk not found")


def _read_extended80(data: bytes) -> float:
    if len(data) < 10:
        raise ProbeError("truncated 80-bit extended float")
    exponent = int.from_bytes(data[0:2], "big")
    mantissa = int.from_bytes(data[2:10], "big")
    sign = -1.0 if exponent & 0x8000 else 1.0
    exponent_value = exponent & 0x7FFF
    if exponent_value == 0 and mantissa == 0:
        return 0.0
    if exponent_value == 0x7FFF:
        raise ProbeError("invalid 80-bit extended float")
    return sign * float(mantissa) * (2.0 ** (exponent_value - 16383 - 63))


def _probe_aiff(handle: BinaryIO, file_size: int) -> AudioQuality:
    handle.seek(0)
    header = _read_exact(handle, 12)
    if header[:4] != b"FORM" or header[8:12] not in (b"AIFF", b"AIFC"):
        raise ProbeError("missing AIFF header")
    position = 12
    while position + 8 <= file_size:
        handle.seek(position)
        chunk_header = handle.read(8)
        if len(chunk_header) < 8:
            break
        chunk_id = chunk_header[:4]
        chunk_size = _be32(chunk_header, 4)
        payload_start = position + 8
        if chunk_id == b"COMM":
            if chunk_size < 18 or payload_start + chunk_size > file_size:
                raise ProbeError("invalid AIFF COMM chunk")
            comm = _read_exact(handle, chunk_size)
            channels = int.from_bytes(comm[0:2], "big")
            sample_frames = _be32(comm, 2)
            bits = int.from_bytes(comm[6:8], "big")
            sample_rate_float = _read_extended80(comm[8:18])
            sample_rate = int(round(sample_rate_float)) if sample_rate_float > 0 else 0
            codec = "pcm"
            if header[8:12] == b"AIFC":
                if len(comm) < 22:
                    raise ProbeError("truncated AIFC compression type")
                compression = comm[18:22]
                if compression not in (b"NONE", b"sowt", b"twos", b"in24", b"in32"):
                    codec = (
                        compression.decode("ascii", errors="replace").strip().lower()
                    )
            bitrate: float | None = None
            if sample_rate > 0 and channels > 0 and bits > 0:
                bitrate = sample_rate * channels * bits / 1000.0
            if sample_frames <= 0:
                bitrate = None
            return AudioQuality(
                container="aiff",
                codec=codec,
                bitrate_kbps=bitrate,
                sample_rate_hz=sample_rate or None,
                bit_depth=bits if bits > 0 else None,
            )
        position = payload_start + chunk_size + (chunk_size & 1)
    raise ProbeError("AIFF COMM chunk not found")


_ASF_HEADER_GUID = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")
_ASF_STREAM_PROPERTIES_GUID = bytes.fromhex("9107dcb7b7a9cf118ee600c00c205365")
_ASF_AUDIO_MEDIA_GUID = bytes.fromhex("409e69f84d5bcf11a8fd00805f5c442b")


def _probe_asf(handle: BinaryIO, file_size: int) -> AudioQuality:
    handle.seek(0)
    header_start = _read_exact(handle, 30)
    if header_start[:16] != _ASF_HEADER_GUID:
        raise ProbeError("missing ASF header")
    header_size = int.from_bytes(header_start[16:24], "little")
    if header_size < 30 or header_size > file_size or header_size > 16 * 1024 * 1024:
        raise ProbeError("invalid ASF header size")
    header_data = _read_exact(handle, header_size - 30)
    position = 0
    while position + 24 <= len(header_data):
        object_guid = header_data[position : position + 16]
        object_size = int.from_bytes(
            header_data[position + 16 : position + 24], "little"
        )
        if object_size < 24 or position + object_size > len(header_data):
            break
        payload_start = position + 24
        payload_end = position + object_size
        if object_guid == _ASF_STREAM_PROPERTIES_GUID:
            payload_length = payload_end - payload_start
            if payload_length >= 54 + 16:
                stream_type = header_data[payload_start : payload_start + 16]
                if stream_type == _ASF_AUDIO_MEDIA_GUID:
                    type_specific_length = int.from_bytes(
                        header_data[payload_start + 40 : payload_start + 44], "little"
                    )
                    wave_start = payload_start + 54
                    if type_specific_length >= 16 and wave_start + 16 <= payload_end:
                        format_tag = int.from_bytes(
                            header_data[wave_start : wave_start + 2], "little"
                        )
                        sample_rate = int.from_bytes(
                            header_data[wave_start + 4 : wave_start + 8], "little"
                        )
                        avg_bytes_per_sec = int.from_bytes(
                            header_data[wave_start + 8 : wave_start + 12], "little"
                        )
                        bits = int.from_bytes(
                            header_data[wave_start + 14 : wave_start + 16], "little"
                        )
                        if 0x0160 <= format_tag <= 0x0164:
                            codec = "wma"
                        else:
                            codec = f"asf-{format_tag:04x}"
                        bitrate = (
                            avg_bytes_per_sec * 8 / 1000.0
                            if avg_bytes_per_sec > 0
                            else None
                        )
                        return AudioQuality(
                            container="asf",
                            codec=codec,
                            bitrate_kbps=bitrate,
                            sample_rate_hz=sample_rate or None,
                            bit_depth=bits if bits > 0 else None,
                        )
        position = payload_end
    raise ProbeError("ASF audio stream properties not found")


def probe_audio_file(path: Path) -> AudioQuality:
    """Read *path* headers and return container/codec/quality facts."""

    file_size = path.stat().st_size
    if file_size <= 0:
        raise ProbeError("empty audio file")
    with path.open("rb") as handle:
        magic = handle.read(16)
        handle.seek(0)
        if magic.startswith(b"fLaC"):
            return _probe_flac(handle, file_size)
        if magic.startswith(b"RIFF") and magic[8:12] == b"WAVE":
            return _probe_wav(handle, file_size)
        if magic.startswith(b"FORM") and magic[8:12] in (b"AIFF", b"AIFC"):
            return _probe_aiff(handle, file_size)
        if magic.startswith(b"OggS"):
            return _probe_ogg(handle, file_size)
        if magic.startswith(_ASF_HEADER_GUID):
            return _probe_asf(handle, file_size)
        if magic[:4] in (b"ftyp", b"moov", b"mdat", b"free", b"wide", b"skip"):
            return _probe_mp4(handle, file_size)
        if magic.startswith(b"ID3"):
            return _probe_mp3(handle, file_size)
        # MP4 files may start with a box whose type is one of the known
        # leading boxes above; very small files can still start with an MPEG
        # frame or an unknown box. Try MP4 when the first box size is valid
        # and the type is printable, otherwise fall through to MP3 scanning.
        if len(magic) >= 8:
            box_size = int.from_bytes(magic[0:4], "big")
            box_type = magic[4:8]
            if (
                box_size >= 8
                and box_size <= file_size
                and all(32 <= byte < 127 for byte in box_type)
            ):
                try:
                    return _probe_mp4(handle, file_size)
                except ProbeError as mp4_error:
                    try:
                        return _probe_mp3(handle, file_size)
                    except ProbeError as mp3_error:
                        raise ProbeError(f"{mp4_error}; {mp3_error}") from mp3_error
        return _probe_mp3(handle, file_size)
