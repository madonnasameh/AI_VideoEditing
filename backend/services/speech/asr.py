

from __future__ import annotations

import gc
from pathlib import Path
from typing import Any

from backend.services.speech.exceptions import ASRBackendUnavailable, SpeechModelOOMError
from backend.services.speech.models import (
    ASRConfig,
    AsrPassResult,
    AsrSegmentResult,
    AsrWordResult,
    AudioChunk,
)


def _release_gpu_memory() -> None:
    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            torch.cuda.ipc_collect()
    except Exception:
        pass
    try:
        import ctranslate2

        _ = ctranslate2
    except Exception:
        pass


class FasterWhisperASR:
    def __init__(self, cfg: ASRConfig | None = None):
        self.cfg = cfg or ASRConfig()
        self._model = None

    def load(self) -> None:
        if self._model is not None:
            return
        try:
            from faster_whisper import WhisperModel
        except Exception as exc:
            raise ASRBackendUnavailable(f"faster-whisper is not available: {exc}") from exc
        try:
            self._model = WhisperModel(
                self.cfg.model_name,
                device=self.cfg.device,
                compute_type=self.cfg.compute_type,
                download_root=str(self.cfg.download_root) if self.cfg.download_root else None,
            )
        except RuntimeError as exc:
            msg = str(exc).lower()
            if "out of memory" in msg or "cuda" in msg and "memory" in msg:
                raise SpeechModelOOMError(f"faster-whisper model load OOM/failure: {exc}") from exc
            raise ASRBackendUnavailable(f"failed to load faster-whisper model: {exc}") from exc
        except Exception as exc:
            raise ASRBackendUnavailable(f"failed to load faster-whisper model: {exc}") from exc

    def close(self) -> None:
        model = self._model
        self._model = None
        del model
        _release_gpu_memory()

    def __enter__(self) -> "FasterWhisperASR":
        self.load()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @property
    def model_name(self) -> str:
        return self.cfg.model_name

    def transcribe_chunk(
        self,
        chunk: AudioChunk,
        *,
        initial_prompt: str | None = None,
    ) -> list[AsrSegmentResult]:
        if self._model is None:
            self.load()
        assert self._model is not None

        kwargs: dict[str, Any] = {
            "language": self.cfg.language,
            "task": "transcribe",
            "beam_size": self.cfg.beam_size,
            "best_of": self.cfg.best_of,
            "temperature": self.cfg.temperature,
            "condition_on_previous_text": self.cfg.condition_on_previous_text,
            "word_timestamps": self.cfg.word_timestamps,
            "vad_filter": self.cfg.vad_filter,
            "initial_prompt": initial_prompt,
        }
        try:
            segments_iter, info = self._model.transcribe(str(chunk.path), **kwargs)
        except TypeError:
            kwargs.pop("vad_filter", None)
            segments_iter, info = self._model.transcribe(str(chunk.path), **kwargs)

        segments: list[AsrSegmentResult] = []
        chunk_offset = chunk.original_start_ms
        for seg in segments_iter:
            text = (getattr(seg, "text", "") or "").strip()
            start_ms = chunk_offset + int(round(float(getattr(seg, "start", 0.0)) * 1000))
            end_ms = chunk_offset + int(round(float(getattr(seg, "end", 0.0)) * 1000))
            if end_ms < start_ms:
                end_ms = start_ms
            start_ms = max(chunk.original_start_ms, min(start_ms, chunk.original_end_ms))
            end_ms = max(chunk.original_start_ms, min(end_ms, chunk.original_end_ms))
            if end_ms < start_ms:
                end_ms = start_ms

            avg_logprob = float(getattr(seg, "avg_logprob", 0.0) or 0.0)
            no_speech_prob = float(getattr(seg, "no_speech_prob", 0.0) or 0.0)
            compression_ratio = float(getattr(seg, "compression_ratio", 0.0) or 0.0)
            tokens = list(getattr(seg, "tokens", []) or [])

            is_hallucination = False
            if self.cfg.suppress_hallucinations:
                if not text:
                    is_hallucination = True
                elif no_speech_prob >= self.cfg.no_speech_prob_hallucination:
                    is_hallucination = True
                elif avg_logprob <= self.cfg.avg_logprob_hallucination and no_speech_prob >= 0.5:
                    is_hallucination = True
                elif compression_ratio >= self.cfg.compression_ratio_hallucination:
                    is_hallucination = True

            words: list[AsrWordResult] = []
            for w in (getattr(seg, "words", None) or []):
                w_text = (getattr(w, "word", "") or "").strip()
                if not w_text:
                    continue
                ws = chunk_offset + int(round(float(getattr(w, "start", 0.0)) * 1000))
                we = chunk_offset + int(round(float(getattr(w, "end", 0.0)) * 1000))
                ws = max(chunk.original_start_ms, min(ws, chunk.original_end_ms))
                we = max(chunk.original_start_ms, min(we, chunk.original_end_ms))
                if we < ws:
                    we = ws
                w_prob = getattr(w, "probability", None)
                words.append(
                    AsrWordResult(
                        text=w_text,
                        start_ms=ws,
                        end_ms=we,
                        confidence=float(w_prob) if w_prob is not None else None,
                    )
                )

            segments.append(
                AsrSegmentResult(
                    start_ms=start_ms,
                    end_ms=end_ms,
                    text=text,
                    words=words,
                    avg_logprob=avg_logprob,
                    no_speech_prob=no_speech_prob,
                    compression_ratio=compression_ratio,
                    temperature=float(getattr(seg, "temperature", 0.0) or 0.0),
                    tokens=tokens,
                    is_hallucination=is_hallucination,
                    chunk_index=chunk.index,
                )
            )

        segments.sort(key=lambda s: (s.start_ms, s.end_ms))
        return segments

    def transcribe_chunks(
        self,
        chunks: list[AudioChunk],
        *,
        initial_prompt: str | None = None,
    ) -> AsrPassResult:
        all_segments: list[AsrSegmentResult] = []
        for chunk in chunks:
            chunk_segments = self.transcribe_chunk(chunk, initial_prompt=initial_prompt)

            all_segments.extend(chunk_segments)
        all_segments.sort(key=lambda s: (s.start_ms, s.end_ms, s.chunk_index))
        return AsrPassResult(
            segments=all_segments,
            model_name=self.cfg.model_name,
            language=self.cfg.language,
            initial_prompt=initial_prompt,
        )


def build_glossary_prompt(segments: list[AsrSegmentResult], *, max_terms: int = 30) -> str | None:
    """Build a small, bounded glossary prompt from first-pass transcript.

    Heuristic: frequent capitalized/technical-looking tokens, preserving order of
    first appearance. This is optional and off by default.
    """
    import re
    from collections import Counter

    stop = {
        "the","and","that","this","with","from","have","what","when","where","which",
        "your","into","about","there","their","would","could","should","these","those",
        "then","than","them","they","just","also","some","more","very","like","well",
        "okay","over","using","used","let","lets","going","want","need","make","know",
    }
    counts: Counter[str] = Counter()
    first_seen: dict[str, int] = {}
    order = 0
    token_re = re.compile(r"[A-Za-z][A-Za-z0-9_\-]{2,}")
    for seg in segments:
        for token in token_re.findall(seg.text):
            norm = token.strip("-_")
            if not norm:
                continue
            key = norm.lower()
            if key in stop:
                continue
            looks_technical = any(ch.isdigit() for ch in norm) or "_" in token or "-" in token or len(norm) >= 6
            if not looks_technical:
                continue
            counts[key] += 1
            if key not in first_seen:
                first_seen[key] = order
                order += 1

    selected = [k for k, c in counts.most_common() if c >= 2 or len(k) >= 8]
    selected = sorted(selected, key=lambda k: (-counts[k], first_seen[k]))[:max_terms]
    if not selected:
        return None
    display: list[str] = []
    seen = set()
    for seg in segments:
        for token in token_re.findall(seg.text):
            key = token.lower().strip("-_")
            if key in selected and key not in seen:
                display.append(token.strip("-_"))
                seen.add(key)
            if len(display) >= len(selected):
                break
        if len(display) >= len(selected):
            break
    if not display:
        return None
    return "Technical terms: " + ", ".join(display)
