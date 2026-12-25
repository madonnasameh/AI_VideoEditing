"""Pure parsing of ffprobe JSON into typed facts. No subprocesses, no I/O.
Rules that apply to every field read here:
* ``Unavailable`` means ffprobe did not report the value (key absent, ``null``, ``"N/A"``, or a
  rational such as ``0/0`` that ffprobe uses for "unknown"). The field stays ``None`` and its
  name is listed in the stream's ``gaps.unavailable``.
* ``Invalid`` means a value was reported but cannot be trusted (not a number, negative where that
  is impossible, outside a plausible range, not a multiple of 90 for rotation). The field stays
  ``None`` (rotation falls back to 0) and ``gaps.invalid`` records the raw value and the reason.
* Nothing is ever guessed: no field is filled from a neighbouring field except the documented
  fallbacks (start/duration from the seconds string, stream duration from a container tag).
* Application timestamps are integer milliseconds rounded half-up (``floor(x + 1/2)``); the source
  PTS and time base are stored beside them (ADR 0002).
"""
from __future__ import annotations
import math
import re
import statistics
from array import array
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Decimal
from fractions import Fraction
from typing import Any
from pydantic import ValidationError
from backend.services.media.errors import CorruptMedia
from backend.services.media.models import (
    AudioStreamInfo,
    DurationSource,
    IgnoredStream,
    IgnoreReason,
    InvalidField,
    MediaWarning,
    MetadataGaps,
    PacketScan,
    PacketTimingSample,
    VfrBasis,
    VideoPacketScan,
    VideoStreamInfo,
)

# Integers above 2**53 cannot be represented exactly by the JavaScript frontend.
MAX_SAFE_INT = 2**53 - 1

# Plausibility bounds. A value beyond them is reported as invalid instead of being trusted.
_MAX_SAMPLE_RATE = 4_000_000
_MAX_CHANNELS = 255
_MAX_DIMENSION = 1_000_000

# VFR evidence thresholds.
RATE_MISMATCH_TOLERANCE = Fraction(
    1, 100
)  # |avg - base| / base above 1% => frame rates disagree
MIN_SAMPLE_INTERVALS = 8  # fewer intervals than this is not evidence either way
REORDER_MARGIN_PACKETS = 16  # H.264/HEVC allow at most 16 frames of reordering
INTERVAL_TOLERANCE_FRACTION = Fraction(
    1, 10
)  # intervals within 10% of the median are regular
INTERVAL_TOLERANCE_MIN_TICKS = (
    2  # ...and never stricter than 2 ticks (ms-based time bases jitter by 1)
)

_NA = frozenset({"", "N/A", "n/a"})
_DECIMAL_RE = re.compile(r"^[+-]?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?$")
_INT_RE = re.compile(r"^[+-]?[0-9]{1,18}$")
_RATIONAL_RE = re.compile(r"^([0-9]{1,12})/([0-9]{1,12})$")
_ASPECT_RE = re.compile(r"^([0-9]{1,9}):([0-9]{1,9})$")
_LANG_RE = re.compile(r"^[A-Za-z0-9]{2,8}(-[A-Za-z0-9]{1,8})*$")
_TAG_DURATION_RE = re.compile(
    r"^([0-9]{1,6}):([0-5][0-9]):([0-5][0-9])(\.[0-9]{1,9})?$"
)


# ---- conversions ------------------------------------------------------------------------
def seconds_to_ms(value: Any) -> int | None:
    """Seconds (number or decimal string) to integer ms, half-up (``floor(x + 1/2)``). ``None`` if unusable."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip()
        if not _DECIMAL_RE.fullmatch(text):
            return None
        number = Decimal(text)
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            return None
        number = Decimal(repr(value))
    else:
        return None
    try:
        ms = int((number * 1000 + Decimal("0.5")).to_integral_value(ROUND_FLOOR))
    except ArithmeticError:  # decimal overflow on absurd exponents
        return None
    return ms if abs(ms) <= MAX_SAFE_INT else None


def parse_rational(text: Any) -> Fraction | None:
    """``"30000/1001"`` to an exact Fraction. ``None`` for anything else or a zero denominator."""
    if not isinstance(text, str) or "/" not in text:
        return None
    num, _, den = text.partition("/")
    try:
        n, d = int(num), int(den)
    except ValueError:
        return None
    return Fraction(n, d) if d != 0 else None


def pts_to_ms(pts: int, time_base: str) -> int | None:
    """PTS in ``time_base`` (``"1/90000"``) to integer ms, half-up, using exact fractions."""
    if isinstance(pts, bool) or not isinstance(pts, int):
        return None
    base = parse_rational(time_base)
    if base is None or base <= 0:
        return None
    ms = math.floor(Fraction(pts) * base * 1000 + Fraction(1, 2))
    return ms if abs(ms) <= MAX_SAFE_INT else None


def _tag_duration_ms(text: str) -> int | None:
    match = _TAG_DURATION_RE.fullmatch(text.strip())
    if not match:
        return None
    hours, minutes, seconds, frac = match.groups()
    total = Decimal(int(hours) * 3600 + int(minutes) * 60 + int(seconds)) + Decimal(
        frac or "0"
    )
    return seconds_to_ms(total.to_eng_string())


def _clip(raw: Any) -> str:
    text = str(raw)[:80]
    return "".join(ch if ch.isprintable() else "?" for ch in text)


# ---- field reader -----------------------------------------------------------------------
class _Reader:
    """Reads fields from one ffprobe object, recording why a field came back empty."""

    def __init__(self, source: Mapping[str, Any]) -> None:
        self.source = source
        self.unavailable: list[str] = []
        self.invalid: list[InvalidField] = []

    def gaps(self) -> MetadataGaps:
        return MetadataGaps(
            unavailable=list(self.unavailable), invalid=list(self.invalid)
        )

    def mark_invalid(self, label: str, raw: Any, reason: str) -> None:
        self.invalid.append(InvalidField(field=label, raw=_clip(raw), reason=reason))

    def _raw(self, key: str) -> Any:
        value = self.source.get(key)
        if value is None or (isinstance(value, str) and value.strip() in _NA):
            self.unavailable.append(key)
            return None
        return value

    def integer(
        self, key: str, *, minimum: int | None = None, maximum: int = MAX_SAFE_INT
    ) -> int | None:
        raw = self._raw(key)
        if raw is None:
            return None
        if isinstance(raw, bool):
            number = None
        elif isinstance(raw, int):
            number = raw
        elif isinstance(raw, float):
            number = int(raw) if math.isfinite(raw) and raw.is_integer() else None
        elif isinstance(raw, str) and _INT_RE.fullmatch(raw.strip()):
            number = int(raw.strip())
        else:
            number = None
        if number is None:
            self.mark_invalid(key, raw, "not an integer")
            return None
        if minimum is not None and number < minimum:
            self.mark_invalid(key, raw, f"below minimum {minimum}")
            return None
        if abs(number) > maximum:
            self.mark_invalid(key, raw, "out of plausible range")
            return None
        return number

    def seconds_ms(self, key: str, *, minimum: int | None = None) -> int | None:
        raw = self._raw(key)
        if raw is None:
            return None
        ms = seconds_to_ms(raw)
        if ms is None:
            self.mark_invalid(key, raw, "not a number of seconds")
            return None
        if minimum is not None and ms < minimum:
            self.mark_invalid(key, raw, f"below minimum {minimum} ms")
            return None
        return ms

    def text(self, key: str, *, limit: int = 64) -> str | None:
        raw = self._raw(key)
        if raw is None:
            return None
        if not isinstance(raw, (str, int, float)) or isinstance(raw, bool):
            self.mark_invalid(key, raw, "not a string")
            return None
        value = str(raw).strip()
        if not value:
            self.unavailable.append(key)
            return None
        if len(value) > limit or not value.isprintable():
            self.mark_invalid(key, raw, "too long or contains control characters")
            return None
        return value

    def rational(self, key: str) -> str | None:
        """Rational like ``25/1``. ``0/0`` (ffprobe's "unknown") and zero values count as unavailable."""
        raw = self._raw(key)
        if raw is None:
            return None
        match = _RATIONAL_RE.fullmatch(raw.strip()) if isinstance(raw, str) else None
        if not match:
            self.mark_invalid(key, raw, "not a rational number")
            return None
        numerator, denominator = int(match.group(1)), int(match.group(2))
        if numerator == 0 or denominator == 0:
            self.unavailable.append(key)
            return None
        return f"{numerator}/{denominator}"

    def aspect(self, key: str) -> str | None:
        """Aspect ratio like ``16:9``. ``0:1`` is ffprobe's "unknown"."""
        raw = self._raw(key)
        if raw is None:
            return None
        match = _ASPECT_RE.fullmatch(raw.strip()) if isinstance(raw, str) else None
        if not match:
            self.mark_invalid(key, raw, "not an aspect ratio")
            return None
        if int(match.group(1)) == 0 or int(match.group(2)) == 0:
            self.unavailable.append(key)
            return None
        return f"{int(match.group(1))}:{int(match.group(2))}"


def _lower_keys(mapping: Any) -> dict[str, Any]:
    return (
        {str(k).lower(): v for k, v in mapping.items()}
        if isinstance(mapping, dict)
        else {}
    )


def _flag(disposition: Mapping[str, Any], name: str) -> bool:
    return disposition.get(name) in (1, True, "1")


# ---- per-stream parsing -----------------------------------------------------------------
@dataclass(frozen=True)
class _Timing:
    time_base: str | None
    start_pts: int | None
    start_ms: int | None
    duration_pts: int | None
    duration_ms: int | None
    duration_source: DurationSource | None


def _read_timing(reader: _Reader, tags: Mapping[str, Any]) -> _Timing:
    time_base = reader.rational("time_base")

    start_pts = reader.integer("start_pts")
    start_ms = (
        pts_to_ms(start_pts, time_base) if start_pts is not None and time_base else None
    )
    if start_ms is None:
        start_ms = reader.seconds_ms(
            "start_time"
        )  # documented fallback: ffprobe's seconds string

    duration_pts = reader.integer("duration_ts", minimum=0)
    duration_ms = (
        pts_to_ms(duration_pts, time_base)
        if duration_pts is not None and time_base
        else None
    )
    source = DurationSource.STREAM if duration_ms is not None else None
    if duration_ms is None:
        duration_ms = reader.seconds_ms("duration", minimum=0)
        source = DurationSource.STREAM if duration_ms is not None else None
    if duration_ms is None and "duration" in tags:
        duration_ms = _tag_duration_ms(
            str(tags["duration"])
        )  # Matroska stores it only as a tag
        source = DurationSource.CONTAINER_TAG if duration_ms is not None else None
    return _Timing(time_base, start_pts, start_ms, duration_pts, duration_ms, source)


def _read_rotation(
    stream: Mapping[str, Any], tags: Mapping[str, Any], reader: _Reader
) -> int:
    """Counter-clockwise degrees (0/90/180/270) as ffprobe reports them. Absent means upright (0)."""
    raw: Any = None
    for side in stream.get("side_data_list") or []:
        if isinstance(side, dict) and "rotation" in side:
            raw = side["rotation"]
            break
    if raw is None and "rotate" in tags:  # legacy MP4 tag
        raw = tags["rotate"]
    if raw is None:
        return 0
    try:
        if isinstance(raw, bool):
            raise ValueError
        number = Fraction(str(raw).strip()) if isinstance(raw, str) else Fraction(raw)
    except (ValueError, TypeError, ZeroDivisionError, OverflowError):
        reader.mark_invalid("rotation", raw, "not a number")
        return 0
    if abs(number) > 100_000 or number % 90 != 0:
        reader.mark_invalid("rotation", raw, "not a multiple of 90 degrees")
        return 0
    return int(number % 360)


def assess_vfr(
    real_rate: str | None, avg_rate: str | None, sample: PacketTimingSample | None
) -> tuple[bool | None, VfrBasis]:
    """Decide the VFR indication and say what it rests on.

    Conservative by design: either signal alone flags VFR, because a false alarm only costs extra
    care downstream while a missed VFR file breaks time mapping. ``False`` never proves the whole
    file is constant frame rate (the sample covers only the start; :func:`apply_video_scan` covers it all).
    A known false alarm: PAFF-interlaced content can report a base rate of twice the average.
    """
    if (
        sample is not None
        and sample.intervals >= MIN_SAMPLE_INTERVALS
        and sample.irregular_intervals > 0
    ):
        return True, VfrBasis.PACKET_SAMPLE_IRREGULAR
    real, avg = parse_rational(real_rate), parse_rational(avg_rate)
    if real and avg and real > 0 and abs(avg - real) / real > RATE_MISMATCH_TOLERANCE:
        return True, VfrBasis.RATE_MISMATCH
    if sample is not None and sample.intervals >= MIN_SAMPLE_INTERVALS:
        return False, VfrBasis.PACKET_SAMPLE_REGULAR
    if real and avg:
        return False, VfrBasis.RATE_METADATA_ONLY
    return None, VfrBasis.INSUFFICIENT_DATA


def apply_packet_timing(
    video: VideoStreamInfo, sample: PacketTimingSample | None
) -> VideoStreamInfo:
    """Return ``video`` with the VFR indication re-assessed using packet timing evidence."""
    is_vfr, basis = assess_vfr(video.real_frame_rate, video.avg_frame_rate, sample)
    return video.model_copy(
        update={"packet_timing": sample, "is_vfr": is_vfr, "vfr_basis": basis}
    )


def analyze_packet_pts(
    pts_values: Sequence[int], packets_read: int, requested: int
) -> PacketTimingSample:
    """Measure presentation-timestamp intervals from the first packets (given in decode order).

    Packets arrive in decode order, so PTS are sorted first. When the read hit the requested limit the
    newest ``REORDER_MARGIN_PACKETS`` are dropped: their B-frame neighbours were never read, which would
    otherwise show up as a false gap at the window edge.
    """
    ordered = sorted(pts_values)
    trimmed = 0
    if packets_read >= requested and len(ordered) > REORDER_MARGIN_PACKETS:
        ordered = ordered[:-REORDER_MARGIN_PACKETS]
        trimmed = REORDER_MARGIN_PACKETS
    intervals = [b - a for a, b in zip(ordered, ordered[1:], strict=False)]
    if not intervals:
        return PacketTimingSample(
            packets_read=packets_read, intervals=0, trimmed_tail_packets=trimmed
        )
    median = statistics.median_low(intervals)
    tolerance = max(
        INTERVAL_TOLERANCE_MIN_TICKS, math.ceil(median * INTERVAL_TOLERANCE_FRACTION)
    )
    irregular = sum(1 for d in intervals if abs(d - median) > tolerance)
    return PacketTimingSample(
        packets_read=packets_read,
        intervals=len(intervals),
        median_interval_pts=median,
        min_interval_pts=min(intervals),
        max_interval_pts=max(intervals),
        tolerance_pts=tolerance,
        irregular_intervals=irregular,
        trimmed_tail_packets=trimmed,
    )


# ---- full packet scan -------------------------------------------------------------------
@dataclass
class PacketTally:
    """What is collected for one stream while its packets stream by. PTS are in decode order."""

    packets_read: int = 0
    discarded: int = 0
    pts: array[int] = field(default_factory=lambda: array("q"))
    keyframes: array[int] = field(default_factory=lambda: array("q"))
    known_end: int | None = None  # largest PTS + duration over packets that state a duration
    open_pts: int | None = None  # largest PTS over packets that state none


def tally_packet_line(line: bytes, tallies: Mapping[int, PacketTally]) -> None:
    """Add one line of ``ffprobe -print_format compact=p=0`` to the tally of its stream.

    Fields are read by name. ffprobe appends fields and extra lines for packets with side data; anything
    that is not a packet of a wanted stream is skipped.
    """
    fields = {}
    for part in line.decode("ascii", "replace").strip().split("|"):
        name, _, value = part.partition("=")
        fields.setdefault(name, value)
    index = fields.get("stream_index", "")
    tally = tallies.get(int(index)) if index.isascii() and index.isdigit() else None
    if tally is None:
        return
    tally.packets_read += 1
    flags = fields.get("flags", "")
    if "D" in flags:
        tally.discarded += 1
        return
    raw_pts, raw_duration = fields.get("pts", ""), fields.get("duration", "")
    if not _INT_RE.fullmatch(raw_pts):
        return
    pts = int(raw_pts)
    tally.pts.append(pts)
    if "K" in flags:
        tally.keyframes.append(pts)
    if _INT_RE.fullmatch(raw_duration) and int(raw_duration) > 0:
        end = pts + int(raw_duration)
        tally.known_end = end if tally.known_end is None else max(tally.known_end, end)
    else:
        tally.open_pts = pts if tally.open_pts is None else max(tally.open_pts, pts)


def _steps(tally: PacketTally) -> list[int]:
    ordered = sorted(tally.pts)
    return [b - a for a, b in zip(ordered, ordered[1:], strict=False)]


def _scan_facts(tally: PacketTally, time_base: str | None) -> dict[str, Any]:
    counts = {"packets_read": tally.packets_read, "discarded_packets": tally.discarded}
    if not tally.pts:
        return counts
    steps = _steps(tally)
    ends = [] if tally.known_end is None else [tally.known_end]
    if tally.open_pts is not None:  # Matroska may state no duration for the last packet: assume a typical one
        ends.append(tally.open_pts + (statistics.median_low(steps) if steps else 0))
    end = max(ends)
    return {
        **counts,
        "first_pts": min(tally.pts),
        "end_pts": end,
        "end_time_ms": pts_to_ms(end, time_base) if time_base else None,
        "max_gap_pts": max(steps, default=None),
    }


def _measured_duration(
    stream: VideoStreamInfo | AudioStreamInfo, end_time_ms: int | None
) -> dict[str, Any]:
    """Matroska's duration tag holds the end time. Replace it with a real duration when both ends are known."""
    if (
        stream.duration_source is not DurationSource.CONTAINER_TAG
        or stream.start_time_ms is None
        or end_time_ms is None
        or end_time_ms <= stream.start_time_ms
    ):
        return {}
    return {
        "duration_ms": end_time_ms - stream.start_time_ms,
        "duration_source": DurationSource.PACKET_SCAN,
    }


def apply_video_scan(
    video: VideoStreamInfo, tally: PacketTally, max_keyframes: int
) -> VideoStreamInfo:
    """Return ``video`` with its full scan. The scan decides ``is_vfr``: it has seen the whole file."""
    timing = analyze_packet_pts(tally.pts, len(tally.pts), len(tally.pts) + 1)
    is_vfr = (
        timing.irregular_intervals > 0 if timing.intervals >= MIN_SAMPLE_INTERVALS else None
    )
    keyframes = sorted(tally.keyframes)
    scan = VideoPacketScan(
        **_scan_facts(tally, video.time_base),
        is_vfr=is_vfr,
        keyframe_count=len(keyframes),
        keyframe_pts=keyframes if len(keyframes) <= max_keyframes else None,
    )
    update: dict[str, Any] = {"packet_scan": scan, **_measured_duration(video, scan.end_time_ms)}
    if is_vfr is not None:
        update["is_vfr"] = is_vfr
        update["vfr_basis"] = (
            VfrBasis.PACKET_SCAN_IRREGULAR if is_vfr else VfrBasis.PACKET_SCAN_REGULAR
        )
    return video.model_copy(update=update)


def apply_audio_scan(audio: AudioStreamInfo, tally: PacketTally) -> AudioStreamInfo:
    scan = PacketScan(**_scan_facts(tally, audio.time_base))
    return audio.model_copy(
        update={"packet_scan": scan, **_measured_duration(audio, scan.end_time_ms)}
    )


def longest_dropout_ms(tally: PacketTally, time_base: str | None) -> int:
    """Longest stretch of missing audio: the largest step between packets beyond a typical one.

    Packet durations cannot be used: MP4 stretches the packet before a dropout to cover it.
    """
    steps = _steps(tally)
    if not steps or not time_base:
        return 0
    return pts_to_ms(max(steps) - statistics.median_low(steps), time_base) or 0


def _parse_video(
    stream: Mapping[str, Any], index: int, tags: Mapping[str, Any]
) -> VideoStreamInfo | IgnoredStream:
    reader = _Reader(stream)
    codec = reader.text("codec_name")
    width = reader.integer("width", minimum=1, maximum=_MAX_DIMENSION)
    height = reader.integer("height", minimum=1, maximum=_MAX_DIMENSION)
    if width is None or height is None:
        return IgnoredStream(
            index=index,
            codec_type="video",
            codec=codec,
            reason=IgnoreReason.UNUSABLE_VIDEO_PARAMETERS,
        )
    timing = _read_timing(reader, tags)
    real = reader.rational("r_frame_rate")
    avg = reader.rational("avg_frame_rate")
    is_vfr, basis = assess_vfr(real, avg, None)
    return VideoStreamInfo(
        index=index,
        codec=codec or "unknown",
        profile=reader.text("profile"),
        width=width,
        height=height,
        pixel_format=reader.text("pix_fmt"),
        real_frame_rate=real,
        avg_frame_rate=avg,
        time_base=timing.time_base,
        start_presentation=timing.start_pts,
        start_time_ms=timing.start_ms,
        duration_presentation=timing.duration_pts,
        duration_ms=timing.duration_ms,
        duration_source=timing.duration_source,
        nb_frames=reader.integer("nb_frames", minimum=0),
        bit_rate=reader.integer("bit_rate", minimum=0),
        sample_aspect_ratio=reader.aspect("sample_aspect_ratio"),
        display_aspect_ratio=reader.aspect("display_aspect_ratio"),
        rotation=_read_rotation(stream, tags, reader),
        is_vfr=is_vfr,
        vfr_basis=basis,
        gaps=reader.gaps(),
    )


def _parse_audio(
    stream: Mapping[str, Any],
    index: int,
    tags: Mapping[str, Any],
    disposition: Mapping[str, Any],
) -> AudioStreamInfo | IgnoredStream:
    reader = _Reader(stream)
    codec = reader.text("codec_name")
    sample_rate = reader.integer("sample_rate", minimum=1, maximum=_MAX_SAMPLE_RATE)
    channels = reader.integer("channels", minimum=1, maximum=_MAX_CHANNELS)
    if sample_rate is None or channels is None:
        return IgnoredStream(
            index=index,
            codec_type="audio",
            codec=codec,
            reason=IgnoreReason.UNUSABLE_AUDIO_PARAMETERS,
        )
    timing = _read_timing(reader, tags)
    language = tags.get("language")
    language = str(language).strip() if language is not None else None
    if language is not None and not _LANG_RE.fullmatch(language):
        reader.mark_invalid("language", language, "not a language tag")
        language = None
    return AudioStreamInfo(
        index=index,
        codec=codec or "unknown",
        profile=reader.text("profile"),
        sample_rate=sample_rate,
        channels=channels,
        channel_layout=reader.text("channel_layout"),
        bit_rate=reader.integer("bit_rate", minimum=0),
        time_base=timing.time_base,
        start_presentation=timing.start_pts,
        start_time_ms=timing.start_ms,
        duration_presentation=timing.duration_pts,
        duration_ms=timing.duration_ms,
        duration_source=timing.duration_source,
        language=language,
        is_default=_flag(disposition, "default"),
        is_auxiliary=any(
            _flag(disposition, k)
            for k in ("comment", "visual_impaired", "descriptions")
        ),
        gaps=reader.gaps(),
    )


# ---- whole document ---------------------------------------------------------------------
@dataclass(frozen=True)
class ProbeFacts:
    """Parsed, unvalidated ffprobe output. Validation turns it into a ``ProbeReport``."""

    format_name: str
    nb_streams: int | None
    stream_count: int  # streams actually present in the output (nb_streams can be missing or wrong)
    duration_ms: int | None
    start_time_ms: int | None
    bit_rate: int | None
    size_bytes: int | None
    videos: list[VideoStreamInfo]
    audios: list[AudioStreamInfo]
    ignored: list[IgnoredStream]
    warnings: list[MediaWarning]
    format_gaps: MetadataGaps = field(default_factory=MetadataGaps)
    ffprobe_version: str | None = None
    audio_dropouts_ms: Mapping[int, int] = field(default_factory=dict)  # longest one per audio stream


def parse_probe(raw: Any) -> ProbeFacts:
    """Turn raw ffprobe JSON into :class:`ProbeFacts`. Pure: needs no FFmpeg.

    Raises :class:`CorruptMedia` when the document has no usable ``format`` section or a stream
    cannot be represented by the models.
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("format"), dict):
        raise CorruptMedia(detail="ffprobe output has no format section")
    fmt = raw["format"]
    streams = raw.get("streams")
    if streams is None:
        streams = []
    if not isinstance(streams, list):
        raise CorruptMedia(detail="ffprobe streams section is not a list")

    videos: list[VideoStreamInfo] = []
    audios: list[AudioStreamInfo] = []
    ignored: list[IgnoredStream] = []
    warnings: list[MediaWarning] = []
    stream_count = 0

    try:
        for stream in streams:
            if not isinstance(stream, dict):
                continue
            stream_count += 1
            index = stream.get("index")
            if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                raise CorruptMedia(detail="stream without a valid index")
            kind = stream.get("codec_type")
            tags = _lower_keys(stream.get("tags"))
            disposition = (
                stream.get("disposition")
                if isinstance(stream.get("disposition"), dict)
                else {}
            )
            if kind == "video":
                if _flag(disposition, "attached_pic"):
                    ignored.append(
                        IgnoredStream(
                            index=index,
                            codec_type="video",
                            codec=_clip(stream.get("codec_name") or "") or None,
                            reason=IgnoreReason.ATTACHED_PICTURE,
                        )
                    )
                    continue
                parsed: VideoStreamInfo | AudioStreamInfo | IgnoredStream = (
                    _parse_video(stream, index, tags)
                )
                if isinstance(parsed, VideoStreamInfo):
                    videos.append(parsed)
                else:
                    ignored.append(parsed)
            elif kind == "audio":
                parsed = _parse_audio(stream, index, tags, disposition)
                if isinstance(parsed, AudioStreamInfo):
                    audios.append(parsed)
                else:
                    ignored.append(parsed)
            else:
                ignored.append(
                    IgnoredStream(
                        index=index,
                        codec_type=_clip(kind) if isinstance(kind, str) else None,
                        codec=_clip(stream.get("codec_name") or "") or None,
                        reason=IgnoreReason.NOT_AUDIO_OR_VIDEO,
                    )
                )
    except (
        ValidationError
    ) as exc:  # a stream value slipped past the reader: treat the file as malformed
        raise CorruptMedia(
            detail=f"stream metadata rejected: {exc.error_count()} errors"
        ) from exc

    reader = _Reader(fmt)
    format_name = reader.text("format_name", limit=128) or ""
    nb_streams = reader.integer("nb_streams", minimum=0)
    size_bytes = reader.integer("size", minimum=0)
    bit_rate = reader.integer("bit_rate", minimum=0)
    duration_ms = reader.seconds_ms("duration", minimum=0)
    start_time_ms = reader.seconds_ms("start_time")

    if not duration_ms:  # missing, invalid, or zero: fall back to the longest stream
        candidates = [s.duration_ms for s in (*videos, *audios) if s.duration_ms]
        if candidates:
            duration_ms = max(candidates)
            warnings.append(
                MediaWarning(
                    code="DURATION_FROM_STREAM", message="container duration missing"
                )
            )

    version = raw.get("program_version")
    ffprobe_version = None
    if isinstance(version, dict) and isinstance(version.get("version"), str):
        candidate = version["version"].strip()
        ffprobe_version = (
            candidate if candidate.isprintable() and 0 < len(candidate) <= 64 else None
        )

    return ProbeFacts(
        format_name=format_name,
        nb_streams=nb_streams,
        stream_count=stream_count,
        duration_ms=duration_ms,
        start_time_ms=start_time_ms,
        bit_rate=bit_rate,
        size_bytes=size_bytes,
        videos=videos,
        audios=audios,
        ignored=ignored,
        warnings=warnings,
        format_gaps=reader.gaps(),
        ffprobe_version=ffprobe_version,
    )
