

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any

from backend.services.speech.exceptions import AlignmentBackendUnavailable, SpeechModelOOMError
from backend.services.speech.models import (
    AlignedWordResult,
    AlignmentChunkResult,
    AlignmentConfig,
    AsrSegmentResult,
    AudioChunk,
)


def _release_gpu_memory() -> None:
    import gc

    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            torch.cuda.ipc_collect()
    except Exception:
        pass


def _word_suspicious(text: str, start_ms: int, end_ms: int) -> tuple[bool, list[str]]:
    flags: list[str] = []
    stripped = text.strip()
    if not stripped:
        return True, ["empty_word"]
    if end_ms < start_ms:
        return True, ["negative_duration"]
    dur = end_ms - start_ms
    if dur == 0:
        flags.append("zero_duration")
    if dur > 5000:
        flags.append("very_long_word")
    if any(ch.isdigit() for ch in stripped):
        flags.append("contains_digit")
    if any(ch in stripped for ch in "_/\\=+^%$#@"):
        flags.append("symbolic_token")
    if len(stripped) >= 18:
        flags.append("long_token")
    if stripped.lower() != stripped and stripped.upper() != stripped and any(ch.isdigit() for ch in stripped):
        flags.append("mixed_alnum")
    suspicious = any(f in {"empty_word", "negative_duration"} for f in flags)
    return suspicious, flags


class WhisperXSubprocessAligner:


    def __init__(self, cfg: AlignmentConfig | None = None):
        self.cfg = cfg or AlignmentConfig()

    def _python_exe(self) -> str:
        if self.cfg.aligner_python:
            return str(self.cfg.aligner_python)
        project_root = Path(__file__).resolve().parents[3]
        candidates = [
            project_root / ".venv-align" / "bin" / "python",
            project_root / ".venv-speech-align" / "bin" / "python",
            project_root / ".venv312-align" / "bin" / "python",
        ]
        for cand in candidates:
            if cand.exists():
                return str(cand)
        return sys.executable

    def is_available(self) -> tuple[bool, str]:
        py = self._python_exe()
        probe = (
            "import json, importlib.util, sys;"
            "spec=importlib.util.find_spec('whisperx');"
            "print(json.dumps({'ok': spec is not None, 'python': sys.executable}))"
        )
        try:
            proc = subprocess.run(
                [py, "-c", probe],
                capture_output=True,
                text=True,
                timeout=30,
                env={**os.environ},
            )
        except Exception as exc:
            return False, f"aligner probe failed: {exc}"
        if proc.returncode != 0:
            return False, (proc.stderr or proc.stdout).strip()[:400]
        try:
            data = json.loads(proc.stdout.strip().splitlines()[-1])
        except Exception:
            return False, f"aligner probe returned unreadable output: {proc.stdout[:200]}"
        if data.get("ok"):
            return True, f"whisperx available in {data.get('python')}"
        return False, f"whisperx not installed in {py}"

    def align_chunk(
        self,
        *,
        chunk: AudioChunk,
        segments: list[AsrSegmentResult],
    ) -> AlignmentChunkResult:
        py = self._python_exe()
        available, reason = self.is_available()
        if not available:
            return AlignmentChunkResult(
                chunk_index=chunk.index,
                status="unavailable",
                reason=reason,
                words=[],
                original_start_ms=chunk.original_start_ms,
                original_end_ms=chunk.original_end_ms,
            )

        payload = {
            "audio_path": str(chunk.path),
            "language": "en",
            "device": self.cfg.device,
            "model_name": self.cfg.model_name,
            "chunk_start_ms": chunk.original_start_ms,
            "chunk_end_ms": chunk.original_end_ms,
            "segments": [
                {
                    "start": max(0.0, (s.start_ms - chunk.original_start_ms) / 1000.0),
                    "end": max(0.0, (s.end_ms - chunk.original_start_ms) / 1000.0),
                    "text": s.text,
                    "words": [
                        {
                            "word": w.text,
                            "start": max(0.0, (w.start_ms - chunk.original_start_ms) / 1000.0),
                            "end": max(0.0, (w.end_ms - chunk.original_start_ms) / 1000.0),
                            "score": w.confidence,
                        }
                        for w in s.words
                    ],
                }
                for s in segments
                if s.text.strip()
            ],
        }

        script = r'''
import json, sys
payload = json.load(sys.stdin)
try:
    import whisperx
    import gc
    device = payload.get("device", "cuda")
    model_name = payload.get("model_name", "WAV2VEC2_ASR_BASE_960H")
    audio = whisperx.load_audio(payload["audio_path"])
    model, metadata = whisperx.load_align_model(language_code=payload.get("language", "en"), device=device, model_name=None if model_name == "default" else model_name)
    result = {"segments": payload["segments"], "language": payload.get("language", "en")}
    aligned = whisperx.align(result["segments"], model, metadata, audio, device, return_char_alignments=False)
    # release
    del model
    gc.collect()
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass
    out = []
    for seg in aligned.get("segments", []):
        for w in seg.get("words", []):
            out.append({
                "word": w.get("word", ""),
                "start": w.get("start"),
                "end": w.get("end"),
                "score": w.get("score"),
            })
    print(json.dumps({"ok": True, "words": out}))
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc), "error_type": type(exc).__name__}))
'''
        with tempfile.TemporaryDirectory(prefix="speech_align_") as td:
            proc = subprocess.run(
                [py, "-c", script],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                timeout=self.cfg.aligner_timeout_s,
                env={**os.environ},
            )
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout).strip()[:800]
            lower = msg.lower()
            status = "oom" if ("out of memory" in lower or "cuda oom" in lower) else "failed"
            return AlignmentChunkResult(
                chunk_index=chunk.index,
                status=status,
                reason=msg or f"aligner exited with {proc.returncode}",
                words=[],
                original_start_ms=chunk.original_start_ms,
                original_end_ms=chunk.original_end_ms,
            )

        raw_lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
        if not raw_lines:
            return AlignmentChunkResult(
                chunk_index=chunk.index,
                status="failed",
                reason=f"aligner produced no JSON output. stderr={proc.stderr[:400]}",
                words=[],
                original_start_ms=chunk.original_start_ms,
                original_end_ms=chunk.original_end_ms,
            )
        try:
            data = json.loads(raw_lines[-1])
        except Exception as exc:
            return AlignmentChunkResult(
                chunk_index=chunk.index,
                status="failed",
                reason=f"aligner JSON parse failed: {exc}; stdout={proc.stdout[:400]}",
                words=[],
                original_start_ms=chunk.original_start_ms,
                original_end_ms=chunk.original_end_ms,
            )

        if not data.get("ok"):
            err = str(data.get("error") or "unknown aligner error")
            lower = err.lower()
            status = "oom" if ("out of memory" in lower or "cuda oom" in lower) else "failed"
            return AlignmentChunkResult(
                chunk_index=chunk.index,
                status=status,
                reason=err,
                words=[],
                original_start_ms=chunk.original_start_ms,
                original_end_ms=chunk.original_end_ms,
            )

        words: list[AlignedWordResult] = []
        for item in data.get("words", []):
            text = str(item.get("word") or "").strip()
            if not text:
                continue
            start_s = item.get("start")
            end_s = item.get("end")
            score = item.get("score")
            if start_s is None or end_s is None:
                continue
            start_ms = chunk.original_start_ms + int(round(float(start_s) * 1000))
            end_ms = chunk.original_start_ms + int(round(float(end_s) * 1000))
            start_ms = max(chunk.original_start_ms, min(start_ms, chunk.original_end_ms))
            end_ms = max(chunk.original_start_ms, min(end_ms, chunk.original_end_ms))
            if end_ms < start_ms:
                end_ms = start_ms
            suspicious, flags = _word_suspicious(text, start_ms, end_ms)
            if score is not None:
                try:
                    score_f = float(score)
                except Exception:
                    score_f = None
                if score_f is not None and score_f < 0.2:
                    flags.append("low_alignment_score")
                    suspicious = True or suspicious
            else:
                score_f = None
            words.append(
                AlignedWordResult(
                    text=text,
                    start_ms=start_ms,
                    end_ms=end_ms,
                    confidence=score_f,
                    alignment_status="suspicious" if suspicious else "aligned",
                    flags=flags,
                )
            )

        status = "ok" if words else "partial"
        reason = None if words else "aligner returned no word timestamps"
        return AlignmentChunkResult(
            chunk_index=chunk.index,
            status=status,
            reason=reason,
            words=words,
            original_start_ms=chunk.original_start_ms,
            original_end_ms=chunk.original_end_ms,
        )


def align_chunks(
    *,
    chunks: list[AudioChunk],
    asr_by_chunk: dict[int, list[AsrSegmentResult]],
    cfg: AlignmentConfig | None = None,
) -> list[AlignmentChunkResult]:
    cfg = cfg or AlignmentConfig()
    aligner = WhisperXSubprocessAligner(cfg)
    results: list[AlignmentChunkResult] = []
    if not cfg.enabled:
        for chunk in chunks:
            results.append(
                AlignmentChunkResult(
                    chunk_index=chunk.index,
                    status="disabled",
                    reason="alignment disabled by config",
                    words=[],
                    original_start_ms=chunk.original_start_ms,
                    original_end_ms=chunk.original_end_ms,
                )
            )
        return results

    for chunk in chunks:
        segs = asr_by_chunk.get(chunk.index, [])
        if not segs:
            results.append(
                AlignmentChunkResult(
                    chunk_index=chunk.index,
                    status="skipped",
                    reason="no ASR segments for chunk",
                    words=[],
                    original_start_ms=chunk.original_start_ms,
                    original_end_ms=chunk.original_end_ms,
                )
            )
            continue
        try:
            result = aligner.align_chunk(chunk=chunk, segments=segs)
        except SpeechModelOOMError as exc:
            result = AlignmentChunkResult(
                chunk_index=chunk.index,
                status="oom",
                reason=str(exc),
                words=[],
                original_start_ms=chunk.original_start_ms,
                original_end_ms=chunk.original_end_ms,
            )
        except Exception as exc:
            result = AlignmentChunkResult(
                chunk_index=chunk.index,
                status="failed",
                reason=f"{type(exc).__name__}: {exc}",
                words=[],
                original_start_ms=chunk.original_start_ms,
                original_end_ms=chunk.original_end_ms,
            )
        results.append(result)
    _release_gpu_memory()
    return results
