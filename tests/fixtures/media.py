"""Small synthetic videos with beeps at known times, made with FFmpeg and cached per test session.

A test module uses the fixtures by naming this plugin once::

    pytest_plugins = ("tests.fixtures.media",)

    def test_something(cfr_basic, beeps_known):
        clip = beeps_known([1_000, 2_500])
        assert detect_beeps(clip.path) == pytest.approx(clip.beeps_ms, abs=10)

Every time here is an integer number of milliseconds on the file's own presentation timeline, the same
timeline as ``start_ms`` and ``end_ms`` in an edit plan. For a file that starts at 1500 ms, a beep at
2000 ms is therefore heard half a second after playback starts.

``testsrc2`` draws the timecode and, below it, the frame number into every picture with a font built into
FFmpeg. ``drawtext`` is avoided because it needs a font file, which differs between Windows and Linux.

PYTEST_DONT_REWRITE: there are no asserts here, and without this marker pytest warns when a test module
imports ``detect_beeps`` before it loads the plugin.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path
from typing import Annotated

import numpy as np
import pytest
from pydantic import BaseModel, ConfigDict, Field

from backend.services.media.errors import ToolError, ToolNotFound
from backend.services.media.proc import resolve_tool, run_tool

logger = logging.getLogger(__name__)

PosInt = Annotated[int, Field(gt=0)]
Fraction01 = Annotated[float, Field(gt=0, lt=1)]
MS_PER_S = 1000
PCM_FULL_SCALE = 32_768  # signed 16-bit


class MediaFixtureConfig(BaseModel):
    """Settings for generating the clips and for finding beeps in them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ffmpeg_path: str = "ffmpeg"
    timeout_s: Annotated[float, Field(gt=0)] = 60.0
    stderr_tail_lines: PosInt = 50

    # Limits every generated clip must respect.
    max_bytes: PosInt = 1_000_000
    # Generous, because the time depends on what else the computer is doing. Only catches a clip that is far too slow.
    max_build_s: Annotated[float, Field(gt=0)] = 10.0
    max_duration_ms: PosInt = 60_000

    # Encoding. testsrc2 is hard to compress: for 20 s of 640x360 this pair stays below both limits above.
    preset: str = "superfast"
    crf: Annotated[int, Field(ge=0, le=51)] = 38
    audio_bitrate_bps: PosInt = 64_000

    # Beeps. A whole number of cycles per ms, so that each beep starts at a zero crossing without a click.
    beep_hz: PosInt = 1_000
    beep_ms: PosInt = 40
    beep_amplitude: Fraction01 = 0.5
    min_beep_spacing_ms: PosInt = 100  # start to start; closer beeps could be read as one

    # Detection. The rate must be a multiple of 1000, so that one block is exactly 1 ms.
    detect_rate_hz: Annotated[int, Field(gt=0, multiple_of=MS_PER_S)] = 16_000
    detect_relative_level: Fraction01 = (
        0.4  # of the loudest block; above AAC pre-echo, below a faded beep
    )
    detect_min_level: Fraction01 = 0.02  # of full scale; below this the file counts as silent
    detect_merge_gap_ms: PosInt = 20  # shorter dips inside a beep do not start a new one
    max_decoded_bytes: PosInt = 16 * 1024 * 1024  # run_tool cuts stdout here without an error


CONFIG = MediaFixtureConfig()


class MediaFixtureError(RuntimeError):
    """A clip could not be generated or decoded.

    Attributes:
        argv: The FFmpeg call that failed.
        returncode: Its exit code, or None when it did not finish.
        stderr_tail: The last lines it wrote to stderr.
    """

    def __init__(
        self, message: str, argv: Sequence[str], returncode: int | None, stderr: str
    ) -> None:
        self.argv = tuple(argv)
        self.returncode = returncode
        self.stderr_tail = "\n".join(stderr.splitlines()[-CONFIG.stderr_tail_lines :])
        super().__init__(f"{message} (exit {returncode})\n{list(argv)}\n{self.stderr_tail}")


@dataclass(frozen=True, slots=True)
class ClipSpec:
    """What a clip contains. Also its cache key, so equal specs share one file.

    Attributes:
        name: Start of the file name.
        duration_ms: Length of the video and of every audio track.
        beeps_ms: Beep start times for each audio track; empty for a clip without audio.
        size: Coded picture size, ``WIDTHxHEIGHT``.
        fps: Frame rate of the test source.
        sample_rate: Audio sample rate in Hz.
        start_ms: Presentation time of the first frame.
        frame_steps: For a variable frame rate: ``(first_frame, keep_every)`` sections of the source.
        rotation: Counter-clockwise display rotation in degrees, written as metadata only.
    """

    name: str
    duration_ms: int
    beeps_ms: tuple[tuple[int, ...], ...]
    size: str = "320x180"
    fps: int = 30
    sample_rate: int = 48_000
    start_ms: int = 0
    frame_steps: tuple[tuple[int, int], ...] = ()
    rotation: int = 0


@dataclass(frozen=True, slots=True)
class MediaSample:
    """A generated clip and the facts a test may rely on.

    Attributes:
        path: The file. Shared by the whole session, so it must never be modified.
        spec: What was asked for.
        argvs: The FFmpeg calls that made it, in order.
        build_s: How long they took.
    """

    path: Path
    spec: ClipSpec
    argvs: tuple[tuple[str, ...], ...]
    build_s: float

    @property
    def beeps_ms(self) -> list[int]:
        """Beep start times of the first audio track; empty without audio."""
        return list(self.spec.beeps_ms[0]) if self.spec.beeps_ms else []


BeepClipMaker = Callable[..., MediaSample]


# ---- FFmpeg arguments ----------------------------------------------------------------------------------
def _seconds(ms: int) -> str:
    """Write integer milliseconds as an FFmpeg time. The only ms to seconds conversion in this module."""
    return f"{ms // MS_PER_S}.{ms % MS_PER_S:03d}"


def _audio_source(beeps_ms: Sequence[int], spec: ClipSpec) -> str:
    """Build the ``aevalsrc`` filter: silence, with a sine burst at each beep time.

    Bursts are gated by sample number, not by time, so they start on the exact sample.
    """
    length = CONFIG.beep_ms * spec.sample_rate // MS_PER_S
    starts = [(ms - spec.start_ms) * spec.sample_rate // MS_PER_S for ms in beeps_ms]
    gates = "+".join(f"between(n,{start},{start + length - 1})" for start in starts) or "0"
    tone = f"{CONFIG.beep_amplitude}*sin(2*PI*{CONFIG.beep_hz}*t)"
    return f"aevalsrc='{tone}*({gates})':s={spec.sample_rate}:d={_seconds(spec.duration_ms)}"


def _select_filter(steps: Sequence[tuple[int, int]]) -> str:
    """Build the ``select`` filter that keeps every ``keep_every``-th frame of each section."""
    keep = "0"
    for first, every in steps:
        keep = f"if(gte(n,{first}),not(mod(n,{every})),{keep})"
    return f"select='{keep}'"


def build_clip_argv(ffmpeg: str, spec: ClipSpec, output: Path) -> list[str]:
    """Build the FFmpeg call that generates a clip, without its rotation.

    Args:
        ffmpeg: FFmpeg executable.
        spec: What to generate.
        output: File to write.

    Returns:
        The argument list.
    """
    # Shifting every input, instead of the output, is what gives both streams the same start time.
    offset = ["-itsoffset", _seconds(spec.start_ms)] if spec.start_ms else []
    video = f"testsrc2=size={spec.size}:rate={spec.fps}:duration={_seconds(spec.duration_ms)}"
    argv = [ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-y"]
    argv += [*offset, "-f", "lavfi", "-i", video]
    for beeps_ms in spec.beeps_ms:
        argv += [*offset, "-f", "lavfi", "-i", _audio_source(beeps_ms, spec)]
    for index in range(len(spec.beeps_ms) + 1):
        argv += ["-map", str(index)]
    if spec.frame_steps:
        argv += ["-vf", _select_filter(spec.frame_steps)]
    # Without passthrough FFmpeg repeats frames to fill the gaps, which hides a VFR or a late start.
    argv += ["-fps_mode", "passthrough", "-c:v", "libx264", "-preset", CONFIG.preset]
    argv += ["-crf", str(CONFIG.crf), "-pix_fmt", "yuv420p"]
    if spec.beeps_ms:
        argv += ["-c:a", "aac", "-b:a", str(CONFIG.audio_bitrate_bps)]
    return [*argv, f"file:{output}"]


def build_rotate_argv(ffmpeg: str, source: Path, rotation: int, output: Path) -> list[str]:
    """Build the FFmpeg call that copies a clip and marks it as rotated; the pixels stay as they are.

    Args:
        ffmpeg: FFmpeg executable.
        source: Upright clip.
        rotation: Counter-clockwise degrees, as ffprobe and ``probe_report`` give them.
        output: File to write.

    Returns:
        The argument list.
    """
    return [
        ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-y",
        "-display_rotation", str(rotation), "-i", f"file:{source}",
        "-map", "0", "-c", "copy", f"file:{output}",
    ]  # fmt: skip


def build_decode_argv(ffmpeg: str, path: Path, audio_index: int) -> list[str]:
    """Build the FFmpeg call that writes one audio track to stdout as mono 16-bit PCM.

    ``-copyts`` with ``first_pts=0`` puts silence before a late start, so sample 0 is always time 0 of the
    file. ``async=1`` fills dropouts, as Phase 2 does for ``audio.wav`` (decision 0013).

    Args:
        ffmpeg: FFmpeg executable.
        path: File to read.
        audio_index: Position among the audio tracks, from 0.

    Returns:
        The argument list.
    """
    resample = f"aresample={CONFIG.detect_rate_hz}:async=1:min_hard_comp=0.01:first_pts=0"
    return [
        ffmpeg, "-nostdin", "-hide_banner", "-v", "error",
        "-copyts", "-i", f"file:{path}", "-map", f"0:a:{audio_index}",
        "-af", resample, "-ac", "1", "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1",
    ]  # fmt: skip


# ---- running FFmpeg ------------------------------------------------------------------------------------
def _run_ffmpeg(argv: Sequence[str]) -> bytes:
    """Run FFmpeg and return its stdout, or raise :class:`MediaFixtureError`."""
    try:
        result = run_tool(argv, timeout_s=CONFIG.timeout_s)
    except ToolError as exc:
        raise MediaFixtureError(f"FFmpeg did not finish: {exc}", argv, None, "") from exc
    if result.returncode != 0:
        raise MediaFixtureError("FFmpeg failed", argv, result.returncode, result.stderr)
    return result.stdout


def _check_spec(spec: ClipSpec) -> None:
    """Refuse a clip whose beeps would be cut off, merged or impossible to place.

    Raises:
        ValueError: If the duration or a beep time is out of range.
    """
    if not 0 < spec.duration_ms <= CONFIG.max_duration_ms:
        raise ValueError(f"duration_ms must be in 1..{CONFIG.max_duration_ms}: {spec.duration_ms}")
    last = spec.start_ms + spec.duration_ms - CONFIG.beep_ms
    for beeps in spec.beeps_ms:
        if any(not spec.start_ms <= ms <= last for ms in beeps):
            raise ValueError(f"beeps must start in {spec.start_ms}..{last} ms: {list(beeps)}")
        spacing = [after - before for before, after in pairwise(beeps)]
        if any(gap < CONFIG.min_beep_spacing_ms for gap in spacing):
            raise ValueError(
                f"beeps must ascend by at least {CONFIG.min_beep_spacing_ms} ms: {list(beeps)}"
            )


class MediaFactory:
    """Generates clips on demand and keeps them for as long as the factory lives."""

    def __init__(self, directory: Path, ffmpeg: str) -> None:
        """Create a factory.

        Args:
            directory: Existing folder for the clips.
            ffmpeg: FFmpeg executable.
        """
        self._directory = directory
        self._ffmpeg = ffmpeg
        self._samples: dict[ClipSpec, MediaSample] = {}

    def get(self, spec: ClipSpec) -> MediaSample:
        """Return the clip for a spec, generating it the first time.

        Args:
            spec: What the clip contains.

        Returns:
            The clip, shared by every caller with an equal spec.

        Raises:
            ValueError: If the spec cannot be generated faithfully.
            MediaFixtureError: If FFmpeg fails or the file is above the size limit.
        """
        if spec not in self._samples:
            _check_spec(spec)
            self._samples[spec] = self._build(spec)
        return self._samples[spec]

    def _build(self, spec: ClipSpec) -> MediaSample:
        path = self._directory / f"{spec.name}_{len(self._samples)}.mp4"
        upright = path.with_name(f"{path.stem}.upright.partial.mp4")
        partial = path.with_name(f"{path.stem}.partial.mp4")
        argvs = [build_clip_argv(self._ffmpeg, spec, upright if spec.rotation else partial)]
        if spec.rotation:
            argvs.append(build_rotate_argv(self._ffmpeg, upright, spec.rotation, partial))
        started = time.perf_counter()
        try:
            for argv in argvs:
                _run_ffmpeg(argv)
            size = partial.stat().st_size
            if size > CONFIG.max_bytes:
                message = f"{path.name} is {size} bytes, above {CONFIG.max_bytes}"
                raise MediaFixtureError(message, argvs[-1], 0, "")
            os.replace(partial, path)
        finally:
            partial.unlink(missing_ok=True)
            upright.unlink(missing_ok=True)
        build_s = time.perf_counter() - started
        logger.info("generated %s: %d bytes in %.2f s", path.name, size, build_s)
        return MediaSample(path, spec, tuple(tuple(argv) for argv in argvs), build_s)


# ---- finding beeps -------------------------------------------------------------------------------------
def _find_onsets(levels: np.ndarray, threshold: float, merge_gap: int) -> list[int]:
    """Return the index of each block where the level rises above the threshold.

    Args:
        levels: Peak level of each 1 ms block.
        threshold: Level that counts as sound.
        merge_gap: Quiet stretches of at most this many blocks do not end a beep.

    Returns:
        Block indices, ascending.
    """
    loud = np.flatnonzero(levels >= threshold)
    if loud.size == 0:
        return []
    is_onset = np.diff(loud, prepend=loud[0] - merge_gap - 2) > merge_gap + 1
    return [int(index) for index in loud[is_onset]]


def detect_beeps(path: Path, *, audio_index: int = 0) -> list[int]:
    """Find when each beep starts, on the presentation timeline of the file.

    The audio is cut into 1 ms blocks, and a beep starts at the first block that reaches a fixed share of
    the loudest one. It works on any file whose only sound is the beeps, so also on rendered output.
    A beep that a cut enters halfway is reported at the cut.

    Args:
        path: Media file to read.
        audio_index: Position among the audio tracks, from 0.

    Returns:
        Start times in ms, ascending. Empty when the track is silent.

    Raises:
        MediaFixtureError: If the track does not exist, cannot be decoded or is too long to check.
    """
    argv = build_decode_argv(resolve_tool(CONFIG.ffmpeg_path), path, audio_index)
    pcm = _run_ffmpeg(argv)
    if len(pcm) >= CONFIG.max_decoded_bytes:
        raise MediaFixtureError("the audio is too long for detect_beeps", argv, 0, "")
    samples = np.abs(np.frombuffer(pcm, dtype="<i2").astype(np.int32))
    block = CONFIG.detect_rate_hz // MS_PER_S
    padded = np.pad(samples, (0, -samples.size % block))
    if padded.size == 0:
        return []
    levels = padded.reshape(-1, block).max(axis=1)
    peak = int(levels.max())
    if peak < CONFIG.detect_min_level * PCM_FULL_SCALE:
        return []
    return _find_onsets(levels, CONFIG.detect_relative_level * peak, CONFIG.detect_merge_gap_ms)


# ---- the clips -----------------------------------------------------------------------------------------
def _every_second(start_ms: int, end_ms: int) -> tuple[int, ...]:
    """Whole seconds in ``[start_ms, end_ms)``."""
    first = -(-start_ms // MS_PER_S) * MS_PER_S
    return tuple(range(first, end_ms, MS_PER_S))


CFR_BASIC = ClipSpec("cfr_basic", 20_000, (_every_second(0, 20_000),), size="640x360")
CFR_BASIC_16K = replace(CFR_BASIC, name="cfr_basic_16k", sample_rate=16_000)
# A 60 fps source thinned out by section: 30 fps, 10 fps from 2 s, 60 fps from 5 s, 15 fps from 6 s.
VFR = ClipSpec(
    "vfr", 8_000, (_every_second(0, 8_000),), fps=60, frame_steps=((0, 2), (120, 6), (300, 1), (360, 4))
)  # fmt: skip
NO_AUDIO = ClipSpec("no_audio", 6_000, ())
# The second track beeps on the half seconds, so a test can tell which track ended up in the output.
TWO_AUDIO_STREAMS = ClipSpec(
    "two_audio_streams", 6_000, (_every_second(0, 6_000), tuple(range(500, 6_000, MS_PER_S)))
)
ROTATED_90 = ClipSpec("rotated_90", 6_000, (_every_second(0, 6_000),), rotation=90)
NONZERO_START_TIME = ClipSpec(
    "nonzero_start_time", 6_000, (_every_second(1_500, 7_500),), start_ms=1_500
)


@pytest.fixture(scope="session")
def media_factory(tmp_path_factory: pytest.TempPathFactory) -> MediaFactory:
    """The session's clip cache. Skips the test when FFmpeg is not installed."""
    try:
        ffmpeg = resolve_tool(CONFIG.ffmpeg_path)
    except ToolNotFound:
        pytest.skip("ffmpeg not installed")
    return MediaFactory(tmp_path_factory.mktemp("media_fixtures"), ffmpeg)


@pytest.fixture(scope="session")
def cfr_basic(media_factory: MediaFactory) -> MediaSample:
    """20 s, 640x360, constant 30 fps, 48 kHz mono, a beep at every whole second from 0 to 19."""
    return media_factory.get(CFR_BASIC)


@pytest.fixture(scope="session")
def cfr_basic_16k(media_factory: MediaFactory) -> MediaSample:
    """The same clip as ``cfr_basic`` with 16 kHz audio."""
    return media_factory.get(CFR_BASIC_16K)


@pytest.fixture(scope="session")
def beeps_known(media_factory: MediaFactory) -> BeepClipMaker:
    """A function ``(beeps_ms, duration_ms=None)`` that returns a clip with beeps at those times.

    Without a duration the clip ends at the first whole second at least 1 s after the last beep.
    """

    def make(beeps_ms: Sequence[int], duration_ms: int | None = None) -> MediaSample:
        beeps = tuple(beeps_ms)
        if duration_ms is None:
            duration_ms = -(-max(beeps, default=0) // MS_PER_S) * MS_PER_S + MS_PER_S
        return media_factory.get(ClipSpec("beeps_known", duration_ms, (beeps,)))

    return make


@pytest.fixture(scope="session")
def vfr(media_factory: MediaFactory) -> MediaSample:
    """8 s with a variable frame rate: 30, 10, 60 and 15 fps sections, a beep at every whole second.

    The burned-in number counts frames of the 60 fps source, so it jumps where frames were left out.
    """
    return media_factory.get(VFR)


@pytest.fixture(scope="session")
def no_audio(media_factory: MediaFactory) -> MediaSample:
    """6 s of video without an audio stream."""
    return media_factory.get(NO_AUDIO)


@pytest.fixture(scope="session")
def two_audio_streams(media_factory: MediaFactory) -> MediaSample:
    """6 s with two audio tracks: beeps on whole seconds in the first, on half seconds in the second."""
    return media_factory.get(TWO_AUDIO_STREAMS)


@pytest.fixture(scope="session")
def rotated_90(media_factory: MediaFactory) -> MediaSample:
    """6 s coded as 320x180 with 90 degrees of rotation metadata, so players show it as 180x320."""
    return media_factory.get(ROTATED_90)


@pytest.fixture(scope="session")
def nonzero_start_time(media_factory: MediaFactory) -> MediaSample:
    """6 s whose first frame is at 1500 ms. Beeps at 2000 to 7000 ms on that same timeline.

    The burned-in timecode counts from the first frame, so it reads 1500 ms less than the file time.
    """
    return media_factory.get(NONZERO_START_TIME)
