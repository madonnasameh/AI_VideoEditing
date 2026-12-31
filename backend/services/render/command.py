"""Turns an edit plan into one FFmpeg command (decision 0019). Pure: nothing here runs a program.

How a cut is made. ``-copyts`` keeps the source timestamps, so plan times can be compared with them. The
stream is split once per time map segment, and each branch is cut, moved to 0 and forced to an exact number of
frames or samples. The branches are then joined. The frame numbers come from the time map, so the video and
the map cannot disagree.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from backend.services.media.derive_plan import AUDIO_TIMELINE_FILTER
from backend.services.media.models import AudioStreamInfo, ProbeReport, VideoStreamInfo
from backend.services.media.probe_parse import parse_rational
from backend.services.media.signatures import FORCED_DEMUXER
from backend.services.render.config import RenderConfig
from backend.services.render.errors import RenderError
from backend.services.render.models import EditPlan
from backend.services.render.time_map import Segment, TimeMapping, plan_time_mapping
from backend.services.render.timing import frame_to_sample, ms_to_ffmpeg_s, ms_to_sample

# How far a measured rate may be from the stated one, because timestamps are rounded. Same limit as Phase 2.
_RATE_MISMATCH = Fraction(1, 100)


@dataclass(frozen=True, slots=True)
class Piece:
    """One segment of the output, in the units that the filters need."""

    start_ms: int  # source time
    end_ms: int  # source time; the audio after it was removed by the plan
    frames: int
    samples: int  # 0 without audio
    kept_samples: int  # sound that belongs to the clip; the rest of ``samples`` is silence
    fade_in_samples: int
    fade_out_samples: int


@dataclass(frozen=True, slots=True)
class RenderSpec:
    """Everything the command needs, already decided. Equal plans, reports and settings give equal specs."""

    mapping: TimeMapping
    pieces: tuple[Piece, ...]
    demuxer: str
    video_index: int
    width: int  # as displayed: upright, square pixels, even
    height: int
    resize: bool
    audio_index: int | None  # None: the output has no audio
    audio_channels: int
    audio_first_sample: int  # source time at which the gap-free audio starts, in output samples
    audio_length: int  # its length, in samples


def choose_frame_rate(video: VideoStreamInfo, cfg: RenderConfig) -> str:
    """Pick the constant output frame rate (decisions 0020 and 0027).

    Args:
        video: The selected video stream.
        cfg: Holds the highest and lowest rate allowed, and the rate for variable sources.
    Returns:
        A fraction such as ``"30000/1001"``.
    """
    rate = _constant_rate(video)
    if rate is None:
        return cfg.vfr_frame_rate
    limit = Fraction(cfg.max_frame_rate)
    # Whole divisors only: dropping every second frame looks even, dropping 2 of 5 does not.
    divisor = -(-rate // limit)
    rate /= max(divisor, 1)
    # Whole multiples for the same reason: every source frame is repeated equally often.
    multiple = -(-Fraction(cfg.min_frame_rate) // rate)
    rate *= max(multiple, 1)
    return f"{rate.numerator}/{rate.denominator}"


def build_render_spec(edl: EditPlan, report: ProbeReport, cfg: RenderConfig) -> RenderSpec:
    """Decide everything about a render that depends on the plan and the source.

    Args:
        edl: A plan that was checked against ``report``.
        report: The probe report of the source.
        cfg: Render settings.
    Returns:
        The specification that both the command and the output check use.
    Raises:
        RenderError: If the report has no selected video stream.
    """
    video = next((v for v in report.video_streams if v.index == report.selected_video_index), None)
    if video is None:
        raise RenderError("the probe report has no selected video stream")
    audio = next((a for a in report.audio_streams if a.index == report.selected_audio_index), None)
    mapping = plan_time_mapping(edl, choose_frame_rate(video, cfg))
    first_ms = _audio_origin_ms(mapping, audio)
    end_ms = max(s.kept_end_ms for s in mapping.segments) + cfg.audio_tail_ms
    width, height, resize = _output_size(video)
    return RenderSpec(
        mapping=mapping,
        pieces=_pieces(edl, mapping, cfg.audio_sample_rate if audio else None),
        demuxer=FORCED_DEMUXER[report.container_class],
        video_index=video.index,
        width=width,
        height=height,
        resize=resize,
        audio_index=audio.index if audio else None,
        audio_channels=min(audio.channels, cfg.max_audio_channels) if audio else 0,
        audio_first_sample=ms_to_sample(first_ms, cfg.audio_sample_rate),
        audio_length=ms_to_sample(end_ms - first_ms, cfg.audio_sample_rate),
    )


def build_filter_graph(spec: RenderSpec, cfg: RenderConfig) -> str:
    """Write the filter graph, one chain per line. Its outputs are ``[v]`` and, with audio, ``[a]``."""
    chains = [_split_chain(f"0:{spec.video_index}", "split", "v", len(spec.pieces))]
    chains += [
        _video_chain(n, piece, spec.mapping.frame_rate, cfg) for n, piece in enumerate(spec.pieces)
    ]
    chains.append(_video_join(spec, cfg))
    if spec.audio_index is not None:
        # Filled once for the whole file, before any cut: a branch that got no samples at all, because the
        # audio ends before its clip, makes FFmpeg fail.
        fill = (
            f"{AUDIO_TIMELINE_FILTER}:first_pts={spec.audio_first_sample}"
            f":osr={cfg.audio_sample_rate},apad=whole_len={spec.audio_length},asplit"
        )
        chains.append(_split_chain(f"0:{spec.audio_index}", fill, "a", len(spec.pieces)))
        chains += [_audio_chain(n, piece) for n, piece in enumerate(spec.pieces)]
        inputs = "".join(f"[ax{n}]" for n in range(len(spec.pieces)))
        chains.append(f"{inputs}concat=n={len(spec.pieces)}:v=0:a=1[a]")
    return ";\n".join(chains) + "\n"


def build_render_argv(
    ffmpeg: str,
    source: Path,
    graph_file: Path,
    output: Path,
    spec: RenderSpec,
    cfg: RenderConfig,
) -> list[str]:
    """Build the argument list of the render.

    Args:
        ffmpeg: FFmpeg executable.
        source: The original video. Only read.
        graph_file: File that will hold :func:`build_filter_graph`. A file, because Windows limits a command
            line to 32,767 characters, which about 130 clips would exceed.
        output: Temporary file to create. Never replaced if it exists (``-n``).
        spec: What to render.
        cfg: Encoder settings.
    Returns:
        The argument list.
    """
    argv = [
        ffmpeg, "-nostdin", "-nostats", "-hide_banner", "-v", "error", "-xerror", "-n",
        "-copyts", "-protocol_whitelist", "file", "-f", spec.demuxer,
        "-i", f"file:{source.resolve()}",
        "-/filter_complex", str(graph_file),
        "-map", "[v]",
        "-map_metadata", "-1", "-map_chapters", "-1",
        "-fps_mode", "passthrough",
        "-c:v", cfg.video_codec, "-preset", cfg.preset, "-crf", str(cfg.crf),
        "-pix_fmt", cfg.pixel_format,
    ]  # fmt: skip
    if spec.audio_index is not None:
        argv += [
            "-map", "[a]",
            "-c:a", cfg.audio_codec, "-b:a", str(cfg.audio_bitrate_bps),
            "-ac", str(spec.audio_channels), "-ar", str(cfg.audio_sample_rate),
        ]  # fmt: skip
    if cfg.faststart:
        argv += ["-movflags", "+faststart"]
    return [*argv, "-f", "mp4", f"file:{output.resolve()}"]


# ---- decisions ---------------------------------------------------------------------------------
def _constant_rate(video: VideoStreamInfo) -> Fraction | None:
    """The source's own rate, or ``None`` if it varies or is unknown."""
    if video.is_vfr is not False:
        return None
    base = parse_rational(video.real_frame_rate)
    if not base:
        return parse_rational(video.avg_frame_rate) or None
    # The average cannot decide: a last slide held for a while lowers it, although every step is regular.
    measured = _measured_rate(video)
    if measured and abs(measured * 2 - base) <= base * _RATE_MISMATCH:
        return base / 2  # interlaced H.264 can state twice the real rate
    return base


def _measured_rate(video: VideoStreamInfo) -> Fraction | None:
    """Rate that follows from the usual step between two frames."""
    step = video.packet_timing.median_interval_pts if video.packet_timing else None
    base = parse_rational(video.time_base)
    return 1 / (step * base) if step and base else None


def _output_size(video: VideoStreamInfo) -> tuple[int, int, bool]:
    """Upright size with square pixels, and whether that needs scaling. FFmpeg itself applies the rotation."""
    shape = video.sample_aspect_ratio
    pixel = (parse_rational(shape.replace(":", "/")) if shape else None) or Fraction(1)
    width, height = Fraction(video.width) * pixel, Fraction(video.height)
    if video.rotation in (90, 270):
        width, height = height, width
    even = tuple(max(2, 2 * int(side / 2)) for side in (width, height))
    return even[0], even[1], pixel != 1 or even != (width, height)


def _audio_origin_ms(mapping: TimeMapping, audio: AudioStreamInfo | None) -> int:
    """Start of the filled audio. Early enough for the first clip, and never after the real audio starts,
    because then FFmpeg could drop all of it and fail."""
    first_clip_ms = mapping.segments[0].source_start_ms
    return min(first_clip_ms, (audio.start_time_ms or 0) if audio else 0)


def _pieces(edl: EditPlan, mapping: TimeMapping, sample_rate: int | None) -> tuple[Piece, ...]:
    clips = {clip.id: clip for clip in edl.clips}
    pieces = []
    for segment in mapping.segments:
        # Fades between touching clips are not allowed, so only the outer two can have one.
        fades = (
            clips[segment.clip_ids[0]].fade_in_ms,
            clips[segment.clip_ids[-1]].fade_out_ms,
        )
        fade_in, fade_out = (ms_to_sample(ms, sample_rate or 0) for ms in fades)
        samples = _samples(segment, mapping, sample_rate)
        kept_ms = segment.kept_end_ms - segment.source_start_ms
        pieces.append(
            Piece(
                start_ms=segment.source_start_ms,
                end_ms=segment.kept_end_ms,
                frames=segment.output_end_frame - segment.output_start_frame,
                samples=samples,
                kept_samples=min(samples, ms_to_sample(kept_ms, sample_rate or 0)),
                fade_in_samples=fade_in,
                fade_out_samples=fade_out,
            )
        )
    return tuple(pieces)


def _samples(segment: Segment, mapping: TimeMapping, sample_rate: int | None) -> int:
    if sample_rate is None:
        return 0
    rate = Fraction(mapping.frame_rate)
    # A difference of two positions, not a rounded length, so that errors cannot add up.
    start = frame_to_sample(segment.output_start_frame, rate, sample_rate)
    return frame_to_sample(segment.output_end_frame, rate, sample_rate) - start


# ---- filter chains -----------------------------------------------------------------------------
def _split_chain(stream: str, filters: str, label: str, count: int) -> str:
    return f"[{stream}]{filters}={count}" + "".join(f"[{label}{n}]" for n in range(count))


def _video_chain(number: int, piece: Piece, frame_rate: str, cfg: RenderConfig) -> str:
    """Cut one piece of video.

    ``round=up`` and ``start_time=0`` show the last source frame at or before each output time (decision
    0016), moved by the rounding that decision 0022 allows. Microseconds come first, because a time base can be
    too coarse for that. ``tpad`` repeats the last frame if the source ends a moment before the last output frame is due.
    """
    start = ms_to_ffmpeg_s(piece.start_ms + cfg.frame_rounding_ms)
    return (
        f"[v{number}]settb=1/1000000,setpts=PTS-({start})/TB,"
        f"fps={frame_rate}:start_time=0:round=up,"
        f"tpad=stop=-1:stop_mode=clone,trim=end_frame={piece.frames}[vx{number}]"
    )


def _video_join(spec: RenderSpec, cfg: RenderConfig) -> str:
    rate = Fraction(spec.mapping.frame_rate)
    count = len(spec.pieces)
    filters = [f"concat=n={count}:v=1:a=0"]
    if spec.resize:
        filters.append(f"scale={spec.width}:{spec.height}:flags=bicubic")
    # One tick per frame, numbered from 0: concat's own timestamps are rounded to microseconds.
    ticks = f"settb={rate.denominator}/{rate.numerator},setpts=N"
    filters += ["setsar=1", f"format={cfg.pixel_format}", ticks]
    return "".join(f"[vx{n}]" for n in range(count)) + ",".join(filters) + "[v]"


def _audio_chain(number: int, piece: Piece) -> str:
    start, end = ms_to_ffmpeg_s(piece.start_ms), ms_to_ffmpeg_s(piece.end_ms)
    filters = [f"atrim=start={start}:end={end}", f"asetpts=PTS-({start})/TB"]
    if piece.fade_in_samples:
        filters.append(f"afade=t=in:start_sample=0:nb_samples={piece.fade_in_samples}")
    if piece.fade_out_samples:
        first = max(0, piece.kept_samples - piece.fade_out_samples)
        filters.append(f"afade=t=out:start_sample={first}:nb_samples={piece.fade_out_samples}")
    # The picture can run up to one frame past the cut, or stop one before it.
    filters += [f"apad=whole_len={piece.samples}", f"atrim=end_sample={piece.samples}"]
    return f"[a{number}]" + ",".join(filters) + f"[ax{number}]"
