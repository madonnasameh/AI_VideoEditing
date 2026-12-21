

from __future__ import annotations

import math
import wave
from dataclasses import dataclass
from pathlib import Path

from backend.services.media.proc import resolve_tool, run_tool
from backend.services.speech.exceptions import AudioNormalizationError
from backend.services.speech.models import AudioNormalizationConfig, NormalizedAudio


@dataclass(slots=True)
class WavInfo:
    path: Path
    sample_rate_hz: int
    channels: int
    sample_width_bytes: int
    n_frames: int

    @property
    def duration_ms(self) -> int:
        if self.sample_rate_hz <= 0:
            return 0
        return int(round((self.n_frames / self.sample_rate_hz) * 1000))


def ms_to_samples(ms: int, sample_rate_hz: int) -> int:
    return int(round((ms / 1000.0) * sample_rate_hz))


def samples_to_ms(samples: int, sample_rate_hz: int) -> int:
    if sample_rate_hz <= 0:
        raise ValueError("sample_rate_hz must be positive")
    return int(round((samples / sample_rate_hz) * 1000))


def clamp_ms(value: int, *, min_ms: int = 0, max_ms: int | None = None) -> int:
    out = max(min_ms, int(value))
    if max_ms is not None:
        out = min(out, int(max_ms))
    return out


def ensure_wav_info(path: Path) -> WavInfo:
    if not path.exists():
        raise AudioNormalizationError(f"audio file does not exist: {path}")
    try:
        with wave.open(str(path), "rb") as wf:
            return WavInfo(
                path=path,
                sample_rate_hz=wf.getframerate(),
                channels=wf.getnchannels(),
                sample_width_bytes=wf.getsampwidth(),
                n_frames=wf.getnframes(),
            )
    except wave.Error as exc:
        raise AudioNormalizationError(f"invalid WAV file {path}: {exc}") from exc
    except OSError as exc:
        raise AudioNormalizationError(f"could not read WAV file {path}: {exc}") from exc


def is_canonical_wav(info: WavInfo, cfg: AudioNormalizationConfig) -> bool:
    return (
        info.sample_rate_hz == cfg.target_sample_rate_hz
        and info.channels == cfg.target_channels
        and info.sample_width_bytes == 2
    )


def normalize_audio_to_wav(
    source_path: Path,
    output_path: Path,
    *,
    cfg: AudioNormalizationConfig | None = None,
    ffmpeg_bin: str = "ffmpeg",
    overwrite: bool = True,
    sample_rate_hz: int | None = None,
    channels: int | None = None,
    sample_format: str | None = None,
    timeout_s: int | None = None,
) -> NormalizedAudio:
    """Normalize audio/video input to canonical mono 16kHz PCM WAV.

    The source file is never modified. Output is written atomically by FFmpeg to
    the requested path via a temp file in the same directory.
    """
    cfg = cfg or AudioNormalizationConfig()
    if sample_rate_hz is not None or channels is not None or sample_format is not None or timeout_s is not None:
        cfg = AudioNormalizationConfig(
            target_sample_rate_hz=sample_rate_hz if sample_rate_hz is not None else cfg.target_sample_rate_hz,
            target_channels=channels if channels is not None else cfg.target_channels,
            sample_format=sample_format if sample_format is not None else cfg.sample_format,
            ffmpeg_timeout_s=timeout_s if timeout_s is not None else cfg.ffmpeg_timeout_s,
        )
    source = Path(source_path)
    if not source.exists():
        raise AudioNormalizationError(f"source audio does not exist: {source}")

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_suffix(output.suffix + ".tmp")

    ffmpeg = resolve_tool(ffmpeg_bin)
    cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y" if overwrite else "-n",
        "-i",
        str(source),
        "-vn",
        "-ac",
        str(cfg.target_channels),
        "-ar",
        str(cfg.target_sample_rate_hz),
        "-c:a",
        "pcm_s16le",
        "-f",
        "wav",
        str(tmp),
    ]

    try:
        result = run_tool(cmd, timeout_s=cfg.ffmpeg_timeout_s)
    except Exception as exc:  # ToolTimeout/ToolNotFound etc.
        tmp.unlink(missing_ok=True)
        raise AudioNormalizationError(f"ffmpeg failed to normalize audio: {exc}") from exc

    if result.returncode != 0:
        tmp.unlink(missing_ok=True)
        detail = (result.stderr or result.stdout.decode("utf-8", "replace")).strip()
        raise AudioNormalizationError(
            f"ffmpeg audio normalization failed (exit {result.returncode}): {detail[:800]}"
        )

    try:
        tmp.replace(output)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise AudioNormalizationError(f"could not move normalized WAV into place: {exc}") from exc

    info = ensure_wav_info(output)
    if not is_canonical_wav(info, cfg):
        raise AudioNormalizationError(
            "normalized WAV does not match canonical format: "
            f"sr={info.sample_rate_hz} channels={info.channels} sample_width={info.sample_width_bytes}"
        )

    return NormalizedAudio(
        source_path=source,
        normalized_path=output,
        sample_rate_hz=info.sample_rate_hz,
        channels=info.channels,
        sample_format=cfg.sample_format,
        duration_ms=info.duration_ms,
        source_start_offset_ms=0,
    )


def read_wav_segment_float32(path: Path, start_ms: int, end_ms: int) -> "tuple[np.ndarray, int]":
    """Read a WAV slice as float32 mono samples in [-1, 1]."""
    import numpy as np

    info = ensure_wav_info(path)
    start = clamp_ms(start_ms, min_ms=0, max_ms=info.duration_ms)
    end = clamp_ms(end_ms, min_ms=start, max_ms=info.duration_ms)
    start_sample = ms_to_samples(start, info.sample_rate_hz)
    end_sample = ms_to_samples(end, info.sample_rate_hz)
    frame_count = max(0, end_sample - start_sample)
    if frame_count == 0:
        return np.zeros((0,), dtype=np.float32), info.sample_rate_hz

    with wave.open(str(path), "rb") as wf:
        wf.setpos(start_sample)
        raw = wf.readframes(frame_count)

    if info.sample_width_bytes == 2:
        audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif info.sample_width_bytes == 4:
        audio = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        raise AudioNormalizationError(
            f"unsupported WAV sample width for numpy decode: {info.sample_width_bytes} bytes"
        )
    if info.channels > 1:
        audio = audio.reshape(-1, info.channels).mean(axis=1)
    return np.ascontiguousarray(audio, dtype=np.float32), info.sample_rate_hz


def write_wav_segment(path: Path, source: Path, start_ms: int, end_ms: int) -> Path:
    """Write a PCM16 mono slice of `source` WAV to `path` without timestamp drift.

    This copies sample ranges, so boundaries are sample-accurate for the source
    sample rate. The caller is responsible for tracking the original start_ms.
    """
    info = ensure_wav_info(source)
    start = clamp_ms(start_ms, min_ms=0, max_ms=info.duration_ms)
    end = clamp_ms(end_ms, min_ms=start, max_ms=info.duration_ms)
    start_sample = ms_to_samples(start, info.sample_rate_hz)
    end_sample = ms_to_samples(end, info.sample_rate_hz)
    frames = max(0, end_sample - start_sample)

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with wave.open(str(source), "rb") as src, wave.open(str(tmp), "wb") as dst:
        dst.setnchannels(info.channels)
        dst.setsampwidth(info.sample_width_bytes)
        dst.setframerate(info.sample_rate_hz)
        src.setpos(start_sample)
        dst.writeframes(src.readframes(frames))
    tmp.replace(path)
    return path


# Backward-compatible alias
normalize_audio = normalize_audio_to_wav
