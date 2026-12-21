

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import numpy as np

from backend.services.speech.audio import clamp_ms, ensure_wav_info, ms_to_samples, samples_to_ms
from backend.services.speech.exceptions import VADBackendUnavailable
from backend.services.speech.models import SilenceInterval, SpeechInterval, VADConfig


class SileroVADOnnx:
    """Minimal Silero VAD ONNX runtime.

    Expects the official Silero VAD ONNX model with inputs: input, state, sr.
    Outputs: output (prob), stateN.
    """

    def __init__(self, model_path: Path):
        try:
            import onnxruntime as ort
        except Exception as exc:  # pragma: no cover - exercised in envs without onnxruntime
            raise VADBackendUnavailable(f"onnxruntime is not available: {exc}") from exc

        self.model_path = Path(model_path)
        if not self.model_path.exists():
            raise VADBackendUnavailable(
                f"Silero VAD model not found: {self.model_path}. "
                "Download silero_vad.onnx into the project .models/ directory."
            )

        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        self.session = ort.InferenceSession(
            str(self.model_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((0,), dtype=np.float32)
        self._last_sr: int | None = None
        self._input_name = self.session.get_inputs()[0].name

    def reset(self) -> None:
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((0,), dtype=np.float32)
        self._last_sr = None

    def __call__(self, chunk: np.ndarray, sample_rate_hz: int) -> float:
        if sample_rate_hz not in (8000, 16000):
            raise VADBackendUnavailable(f"Silero VAD supports 8000 or 16000 Hz, got {sample_rate_hz}")
        if self._last_sr is not None and self._last_sr != sample_rate_hz:
            self.reset()
        self._last_sr = sample_rate_hz

        x = np.asarray(chunk, dtype=np.float32).reshape(-1)
        context_size = 64 if sample_rate_hz == 16000 else 32
        if self._context.shape[0] != context_size:
            self._context = np.zeros((context_size,), dtype=np.float32)
        if x.shape[0] not in (512, 256, 768):
            # pad/trim to expected window
            expected = 512 if sample_rate_hz == 16000 else 256
            if x.shape[0] < expected:
                x = np.pad(x, (0, expected - x.shape[0]))
            else:
                x = x[:expected]
        x_in = np.concatenate([self._context, x])[None, :].astype(np.float32)
        ort_inputs = {
            "input": x_in,
            "state": self._state,
            "sr": np.array(sample_rate_hz, dtype=np.int64),
        }
        # Some exported models name inputs differently; fall back by position.
        try:
            out, state = self.session.run(None, ort_inputs)
        except Exception:
            names = [i.name for i in self.session.get_inputs()]
            mapped = {}
            for name in names:
                lname = name.lower()
                if "input" in lname:
                    mapped[name] = x_in
                elif "state" in lname:
                    mapped[name] = self._state
                elif "sr" in lname:
                    mapped[name] = np.array(sample_rate_hz, dtype=np.int64)
            if len(mapped) != len(names):
                # positional fallback
                mapped = {names[0]: x_in, names[1]: self._state, names[2]: np.array(sample_rate_hz, dtype=np.int64)}
            out, state = self.session.run(None, mapped)
        self._state = np.asarray(state, dtype=np.float32)
        self._context = x[-context_size:].astype(np.float32)
        return float(np.asarray(out).reshape(-1)[0])


@dataclass(slots=True)
class VadPassResult:
    speech_raw: list[SpeechInterval]
    speech: list[SpeechInterval]
    silence: list[SilenceInterval]
    duration_ms: int
    model_name: str


def _merge_intervals(intervals: list[tuple[int, int, float]], gap_ms: int) -> list[tuple[int, int, float]]:
    if not intervals:
        return []
    merged: list[tuple[int, int, float]] = [intervals[0]]
    for start, end, score in intervals[1:]:
        ps, pe, pscore = merged[-1]
        if start <= pe + gap_ms:
            merged[-1] = (ps, max(pe, end), max(pscore, score))
        else:
            merged.append((start, end, score))
    return merged


def run_vad(
    wav_path: Path,
    *,
    cfg: VADConfig | None = None,
    model_path: Path | None = None,
) -> VadPassResult:
    cfg = cfg or VADConfig()
    info = ensure_wav_info(wav_path)
    if info.sample_rate_hz != cfg.sample_rate_hz:
        raise VADBackendUnavailable(
            f"VAD expects {cfg.sample_rate_hz} Hz canonical WAV, got {info.sample_rate_hz} Hz: {wav_path}"
        )
    if info.channels != 1:
        raise VADBackendUnavailable(f"VAD expects mono WAV, got {info.channels} channels")

    resolved_model = Path(model_path) if model_path else Path(".models/silero_vad_v6.onnx")
    vad = SileroVADOnnx(resolved_model)
    window = cfg.window_size_samples
    neg_threshold = cfg.neg_threshold if cfg.neg_threshold is not None else max(0.01, cfg.speech_threshold - 0.15)

    import wave

    raw_regions: list[tuple[int, int, float]] = []
    triggered = False
    current_start = 0
    current_max = 0.0
    temp_end = 0
    temp_max = 0.0

    with wave.open(str(wav_path), "rb") as wf:
        total_samples = wf.getnframes()
        pos = 0
        while pos < total_samples:
            frames = wf.readframes(window)
            if not frames:
                break
            chunk = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
            if chunk.shape[0] < window:
                chunk = np.pad(chunk, (0, window - chunk.shape[0]))
            prob = vad(chunk, cfg.sample_rate_hz)
            window_start_ms = samples_to_ms(pos, cfg.sample_rate_hz)
            window_end_ms = samples_to_ms(min(pos + window, total_samples), cfg.sample_rate_hz)

            if prob >= cfg.speech_threshold:
                if not triggered:
                    triggered = True
                    current_start = window_start_ms
                    current_max = prob
                    temp_end = 0
                    temp_max = 0.0
                else:
                    current_max = max(current_max, prob)
                if temp_end:
                    # speech resumed before min_silence elapsed
                    temp_end = 0
                    temp_max = 0.0
            elif triggered:
                if prob < neg_threshold:
                    if not temp_end:
                        temp_end = window_end_ms
                        temp_max = prob
                    else:
                        temp_max = max(temp_max, prob)
                    silence_dur = window_end_ms - current_start
                    # close only after enough silence from current_start? use temp_end gap
                    gap = window_end_ms - (temp_end - (window_end_ms - window_start_ms))
                    if (window_end_ms - temp_end) >= cfg.min_silence_ms:
                        end_ms = temp_end
                        if end_ms - current_start >= cfg.min_speech_ms:
                            raw_regions.append((current_start, end_ms, current_max))
                        triggered = False
                        current_start = 0
                        current_max = 0.0
                        temp_end = 0
                        temp_max = 0.0
                else:
                    # in-between zone: keep speech active
                    current_max = max(current_max, prob)
            pos += window

    if triggered:
        end_ms = info.duration_ms
        if end_ms - current_start >= cfg.min_speech_ms:
            raw_regions.append((current_start, end_ms, current_max))

    raw_regions = _merge_intervals(sorted(raw_regions), gap_ms=0)
    # Drop tiny regions after merge.
    raw_regions = [(s, e, sc) for s, e, sc in raw_regions if (e - s) >= cfg.min_speech_ms]

    speech_raw = [
        SpeechInterval(start_ms=s, end_ms=e, confidence=round(sc, 6), raw_start_ms=s, raw_end_ms=e, is_padded=False)
        for s, e, sc in raw_regions
    ]

    padded: list[tuple[int, int, float]] = []
    for s, e, sc in raw_regions:
        ps = clamp_ms(s - cfg.speech_pad_ms, min_ms=0, max_ms=info.duration_ms)
        pe = clamp_ms(e + cfg.speech_pad_ms, min_ms=0, max_ms=info.duration_ms)
        padded.append((ps, pe, sc))
    padded = _merge_intervals(sorted(padded), gap_ms=cfg.min_silence_ms)
    speech = [
        SpeechInterval(
            start_ms=s,
            end_ms=e,
            confidence=round(sc, 6),
            raw_start_ms=next((rs for rs, re, _ in raw_regions if rs >= s - cfg.speech_pad_ms and re <= e + cfg.speech_pad_ms), s),
            raw_end_ms=next((re for rs, re, _ in raw_regions if rs >= s - cfg.speech_pad_ms and re <= e + cfg.speech_pad_ms), e),
            is_padded=(s != next((rs for rs, re, _ in raw_regions if rs >= s - cfg.speech_pad_ms and re <= e + cfg.speech_pad_ms), s) or e != next((re for rs, re, _ in raw_regions if rs >= s - cfg.speech_pad_ms and re <= e + cfg.speech_pad_ms), e)),
        )
        for s, e, sc in padded
    ]
    # Fix raw refs more accurately by selecting the overlapping raw region with max overlap.
    fixed_speech: list[SpeechInterval] = []
    for s, e, sc in padded:
        best = None
        best_overlap = -1
        for rs, re, _rsc in raw_regions:
            overlap = min(e, re) - max(s, rs)
            if overlap > best_overlap:
                best_overlap = overlap
                best = (rs, re)
        rs, re = best if best else (s, e)
        fixed_speech.append(
            SpeechInterval(
                start_ms=s,
                end_ms=e,
                confidence=round(sc, 6),
                raw_start_ms=rs,
                raw_end_ms=re,
                is_padded=(s != rs or e != re),
            )
        )
    speech = fixed_speech

    silence: list[SilenceInterval] = []
    cursor = 0
    for interval in speech:
        if interval.start_ms > cursor:
            silence.append(SilenceInterval(start_ms=cursor, end_ms=interval.start_ms))
        cursor = max(cursor, interval.end_ms)
    if cursor < info.duration_ms:
        silence.append(SilenceInterval(start_ms=cursor, end_ms=info.duration_ms))

    # Remove zero-length silences
    silence = [s for s in silence if s.end_ms > s.start_ms]

    return VadPassResult(
        speech_raw=speech_raw,
        speech=speech,
        silence=silence,
        duration_ms=info.duration_ms,
        model_name=f"silero-vad-onnx:{resolved_model.name}",
    )
