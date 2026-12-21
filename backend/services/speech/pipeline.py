"""Phase 4 speech-analysis orchestrator.

This module coordinates VAD -> chunking -> ASR -> alignment -> segmentation
-> filler detection -> B0 silence-candidate analysis and emits a validated
`Transcript` artifact payload.

Scope (Phase 4 only):
- Produces structured speech-analysis data + reviewable B0 candidate plan.
- Does NOT render video, cut media, or generate EDLs.
- Does NOT assume Phases 0-3 are fully implemented.

GPU lifecycle is sequential by design:
  1) Silero VAD CPU (ONNX)
  2) faster-whisper GPU (ASR) then unload + cleanup
  3) WhisperX alignment GPU (subprocess) then cleanup
  4) segmentation/fillers/B0 CPU

No ASR and alignment models are loaded on GPU at the same time.
"""

from __future__ import annotations

import logging
import tempfile
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from backend.core.artifact_models import (
    AlignmentStatus,
    ASRSegment,
    ASRWord,
    FillerCandidate,
    ModelInfo,
    ProcessingWarning,
    ProtectedInterval,
    Sentence,
    SilenceCandidate,
    SpeechAudioMetadata,
    SpeechProcessingInfo,
    SpeechStatistics,
    TimeRange,
    Transcript,
    VadInterval,
    Word,
)
from backend.services.speech.alignment import align_chunks
from backend.services.speech.asr import FasterWhisperASR, build_glossary_prompt
from backend.services.speech.audio import ensure_wav_info, normalize_audio_to_wav
from backend.services.speech.chunking import build_chunks
from backend.services.speech.exceptions import SpeechError, SpeechInputError
from backend.services.speech.fillers import detect_fillers
from backend.services.speech.models import (
    AlignmentChunkResult,
    AsrPassResult,
    AudioChunk,
    NormalizedAudio,
    SpeechPipelineConfig,
    WordTiming,
)
from backend.services.speech.vad import VadPassResult
from backend.services.speech.segmentation import segment_sentences
from backend.services.speech.silence_analysis import analyze_silences_b0
from backend.services.speech.vad import run_vad

logger = logging.getLogger(__name__)



def _package_version(dist_name: str) -> str:
    try:
        from importlib.metadata import version
        return version(dist_name)
    except Exception:
        return "unknown"
def _now_ms() -> int:
    return int(time.time() * 1000)


def _safe_text(text: str) -> str:
    return " ".join((text or "").replace("\u0000", " ").split()).strip()


def _asr_segments_to_artifact(segments) -> list[ASRSegment]:
    out: list[ASRSegment] = []
    for i, seg in enumerate(segments):
        out.append(
            ASRSegment(
                id=f"asr_{i:04d}",
                chunk_id=f"chunk_{seg.chunk_index:04d}",
                time=TimeRange(start_ms=seg.start_ms, end_ms=seg.end_ms),
                text=seg.text,
                words=[
                    ASRWord(
                        text=w.text,
                        time=TimeRange(start_ms=w.start_ms, end_ms=w.end_ms),
                        confidence=w.confidence,
                    )
                    for w in seg.words
                ],
                avg_logprob=seg.avg_logprob,
                no_speech_prob=seg.no_speech_prob,
                compression_ratio=seg.compression_ratio,
                temperature=seg.temperature,
                hallucination_suspected=bool(seg.is_hallucination),
            )
        )
    return out


def _vad_to_artifact(vad: VadPassResult) -> tuple[list[VadInterval], list[VadInterval]]:
    speech: list[VadInterval] = []
    for i, it in enumerate(vad.speech):
        speech.append(
            VadInterval(
                id=f"vad_speech_{i:04d}",
                time=TimeRange(start_ms=it.start_ms, end_ms=it.end_ms),
                raw_time=TimeRange(start_ms=it.raw_start_ms or it.start_ms, end_ms=it.raw_end_ms or it.end_ms),
                confidence=it.confidence,
                label="speech",
            )
        )
    silence: list[VadInterval] = []
    for i, it in enumerate(vad.silence):
        silence.append(
            VadInterval(
                id=f"vad_silence_{i:04d}",
                time=TimeRange(start_ms=it.start_ms, end_ms=it.end_ms),
                raw_time=TimeRange(start_ms=it.raw_start_ms or it.start_ms, end_ms=it.raw_end_ms or it.end_ms),
                confidence=it.confidence,
                label="silence",
            )
        )
    return speech, silence


def _select_words(
    *,
    asr_pass: AsrPassResult,
    alignment_results: list[AlignmentChunkResult],
) -> tuple[list[WordTiming], list[ProcessingWarning], dict[str, Any]]:
    warnings: list[ProcessingWarning] = []
    asr_words_by_chunk: dict[int, list[WordTiming]] = {}
    for seg in asr_pass.segments:
        for w in seg.words:
            asr_words_by_chunk.setdefault(seg.chunk_index, []).append(
                WordTiming(
                    text=w.text,
                    start_ms=w.start_ms,
                    end_ms=w.end_ms,
                    confidence=w.confidence,
                    timestamp_source="asr",
                    alignment_status="unaligned",
                )
            )

    words: list[WordTiming] = []
    aligned_chunks = 0
    total_aligned_words = 0
    suspicious_words = 0
    used_alignment = False
    for res in sorted(alignment_results, key=lambda r: r.chunk_index):
        if res.status == "ok" and res.words:
            aligned_chunks += 1
            used_alignment = True
            for w in res.words:
                flags = list(w.flags)
                wt = WordTiming(
                    text=w.text,
                    start_ms=w.start_ms,
                    end_ms=w.end_ms,
                    confidence=w.confidence,
                    timestamp_source="alignment",
                    alignment_status=w.alignment_status,
                    flags=flags,
                )
                if wt.alignment_status == "suspicious":
                    suspicious_words += 1
                words.append(wt)
                total_aligned_words += 1
        elif res.status in {"failed", "oom", "unavailable", "disabled", "skipped", "partial"}:
            # fallback to ASR words for that chunk
            fallback = asr_words_by_chunk.get(res.chunk_index, [])
            if fallback:
                if res.status not in {"disabled", "skipped"}:
                    warnings.append(
                        ProcessingWarning(
                            code="alignment_fallback_to_asr",
                            message=f"Chunk {res.chunk_index} alignment status={res.status}; using ASR word timestamps for this chunk.",
                            stage="alignment",
                            details={"chunk_index": res.chunk_index, "status": res.status, "reason": res.reason},
                        )
                    )
                words.extend(fallback)
            else:
                if res.status not in {"disabled", "skipped"}:
                    warnings.append(
                        ProcessingWarning(
                            code="alignment_chunk_missing_words",
                            message=f"Chunk {res.chunk_index} alignment produced no usable words and no ASR word fallback exists.",
                            stage="alignment",
                            details={"chunk_index": res.chunk_index, "status": res.status, "reason": res.reason},
                        )
                    )

    seen_chunks = {r.chunk_index for r in alignment_results}
    for chunk_index, chunk_words in asr_words_by_chunk.items():
        if chunk_index in seen_chunks:
            continue
        words.extend(chunk_words)

    dedup: list[WordTiming] = []
    seen = set()
    for w in sorted(words, key=lambda x: (x.start_ms, x.end_ms, x.text)):
        key = (w.text.strip().lower(), w.start_ms, w.end_ms)
        if key in seen:
            continue
        seen.add(key)
        dedup.append(w)

    dedup.sort(key=lambda x: (x.start_ms, x.end_ms))
    meta = {
        "used_alignment": used_alignment,
        "aligned_chunks": aligned_chunks,
        "total_aligned_words": total_aligned_words,
        "suspicious_words": suspicious_words,
        "word_count": len(dedup),
    }
    return dedup, warnings, meta


def _make_alignment_status(
    *,
    alignment_results: list[AlignmentChunkResult],
    words: list[WordTiming],
) -> AlignmentStatus:
    if not alignment_results:
        return AlignmentStatus(status="skipped", method=None, reason="no alignment results", aligned_word_count=0, total_word_count=len(words), suspicious_word_count=0)
    statuses = [r.status for r in alignment_results]
    total = len(words)
    aligned = sum(1 for w in words if w.timestamp_source == "alignment")
    suspicious = sum(1 for w in words if w.alignment_status == "suspicious")
    if all(s == "disabled" for s in statuses):
        return AlignmentStatus(status="skipped", method="whisperx", reason="alignment disabled", aligned_word_count=aligned, total_word_count=total, suspicious_word_count=suspicious)
    if all(s == "unavailable" for s in statuses):
        return AlignmentStatus(status="unavailable", method="whisperx", reason=alignment_results[0].reason, aligned_word_count=aligned, total_word_count=total, suspicious_word_count=suspicious)
    if any(s == "ok" for s in statuses) and any(s in {"failed", "oom", "unavailable", "partial", "skipped"} for s in statuses):
        return AlignmentStatus(status="partial", method="whisperx", reason="some chunks aligned; others fell back to ASR timestamps", aligned_word_count=aligned, total_word_count=total, suspicious_word_count=suspicious)
    if all(s == "ok" for s in statuses):
        return AlignmentStatus(status="aligned", method="whisperx", reason=None, aligned_word_count=aligned, total_word_count=total, suspicious_word_count=suspicious)
    if any(s == "ok" for s in statuses):
        return AlignmentStatus(status="partial", method="whisperx", reason="partial alignment", aligned_word_count=aligned, total_word_count=total, suspicious_word_count=suspicious)
    return AlignmentStatus(status="failed", method="whisperx", reason="; ".join([r.reason or r.status for r in alignment_results[:3]]), aligned_word_count=aligned, total_word_count=total, suspicious_word_count=suspicious)


def _merge_segment_words_to_transcript_words(words: list[WordTiming]) -> list[Word]:
    out: list[Word] = []
    for w in words:
        out.append(
            Word(
                text=w.text,
                time=TimeRange(start_ms=w.start_ms, end_ms=w.end_ms),
                lang="en",
                confidence=w.confidence if w.confidence is not None else 0.0,
                timestamp_source="alignment" if w.timestamp_source == "alignment" else "asr",
                alignment_status=w.alignment_status if w.alignment_status in {"aligned", "approximate", "missing", "suspicious"} else "approximate",
                flags=list(w.flags),
            )
        )
    return out


def _build_transcript_segments(
    *,
    asr_pass: AsrPassResult,
    words: list[WordTiming],
) -> list:
    # The schema requires segments[].words. We attach word timings by time overlap.
    # We keep segment text from ASR (no rewrite).
    transcript_segments = []
    sorted_words = sorted(words, key=lambda w: (w.start_ms, w.end_ms))
    for i, seg in enumerate(asr_pass.segments):
        seg_words = [
            w for w in sorted_words
            if w.start_ms >= seg.start_ms - 250 and w.end_ms <= seg.end_ms + 250
        ]
        # fallback: if alignment didn't produce words in window, use ASR words
        if not seg_words and seg.words:
            seg_words = [
                WordTiming(
                    text=w.text,
                    start_ms=w.start_ms,
                    end_ms=w.end_ms,
                    confidence=w.confidence,
                    timestamp_source="asr",
                    alignment_status="unaligned",
                )
                for w in seg.words
            ]
        # determine timestamp source
        sources = {w.timestamp_source for w in seg_words} if seg_words else {"asr"}
        if len(sources) == 1:
            src = next(iter(sources))
            ts_source = "alignment" if src == "alignment" else "asr"
        elif not sources:
            ts_source = "unknown"
        else:
            ts_source = "mixed"

        confidence = 0.0
        if seg.avg_logprob is not None:
            # avg_logprob is roughly -inf..0; map conservatively into 0..1 for display.
            confidence = max(0.0, min(1.0, 1.0 + float(seg.avg_logprob)))
        transcript_segments.append(
            {
                "id": f"seg_{i:04d}",
                "time": TimeRange(start_ms=seg.start_ms, end_ms=seg.end_ms),
                "text": seg.text,
                "lang": "en",
                "confidence": confidence,
                "words": _merge_segment_words_to_transcript_words(seg_words),
                "timestamp_source": ts_source,
            }
        )
    # convert to Pydantic Segment models lazily in caller
    return transcript_segments


def _validate_no_overlap(candidates: list[SilenceCandidate]) -> list[ProcessingWarning]:
    warnings: list[ProcessingWarning] = []
    accepted = [c for c in candidates if c.review_status == "candidate"]
    accepted_sorted = sorted(accepted, key=lambda c: (c.proposed_time.start_ms, c.proposed_time.end_ms))
    prev = None
    for c in accepted_sorted:
        if prev and c.proposed_time.start_ms < prev.proposed_time.end_ms:
            warnings.append(
                ProcessingWarning(
                    code="b0_overlap_detected",
                    message="B0 produced overlapping removable candidates; candidate demoted to review_required.",
                    stage="b0",
                    details={"first": prev.id, "second": c.id},
                )
            )
            c.review_status = "review_required"
            c.reason = c.reason + " Overlap detected with previous candidate; downgraded."
        prev = c
    return warnings

def run_speech_pipeline(
    *,
    source_path: str | Path,
    project_id: str | None = None,
    source_id: str | None = None,
    config: SpeechPipelineConfig | None = None,
    work_dir: str | Path | None = None,
    keep_temp: bool | None = None,
) -> Transcript:
    """Run the Phase 4 speech pipeline and return a validated Transcript model.

    Input contract (Phase 4 only):
    - source_path: path to an existing local media/audio file. Phase 4 can
      normalize via FFmpeg itself; it does NOT require Phase 2 outputs.
    - project_id/source_id: optional metadata only.

    No video editing/cutting/rendering is performed.
    """
    cfg = config or SpeechPipelineConfig()
    keep_temp = cfg.keep_temp if keep_temp is None else keep_temp
    source_path = Path(source_path)
    if not source_path.exists():
        raise SpeechInputError(f"source_path does not exist: {source_path}")

    warnings: list[ProcessingWarning] = []
    work_root = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="speech_phase4_"))
    work_root.mkdir(parents=True, exist_ok=True)
    chunks_dir = work_root / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)

    logger.info("speech_pipeline.start source=%s work_dir=%s", source_path, work_root)

    # 1) Audio normalization (FFmpeg)
    normalized_wav = work_root / "normalized_16k_mono.wav"
    norm: NormalizedAudio = normalize_audio_to_wav(
        source_path,
        normalized_wav,
        sample_rate_hz=cfg.audio.target_sample_rate_hz,
        channels=cfg.audio.target_channels,
        sample_format=cfg.audio.sample_format,
        timeout_s=cfg.audio.ffmpeg_timeout_s,
    )
    wav_info = ensure_wav_info(normalized_wav)
    duration_ms = wav_info.duration_ms

    # 2) VAD (CPU ONNX)
    vad_result = run_vad(normalized_wav, cfg=cfg.vad, model_path=cfg.vad.model_path)
    vad_speech, vad_silence = _vad_to_artifact(vad_result)

    # 3) Chunking
    chunks = build_chunks(vad_result.speech, source_wav=normalized_wav, chunk_dir=chunks_dir, cfg=cfg.chunking)
    if not chunks:
        # Fall back to a single whole-audio chunk so pipeline can still produce output.
        warnings.append(
            ProcessingWarning(
                code="no_vad_speech_chunks",
                message="VAD produced no speech chunks; falling back to single full-audio chunk.",
                stage="chunking",
                details={},
            )
        )
        from backend.services.speech.models import AudioChunk
        chunks = [
            AudioChunk(index=0, path=normalized_wav, original_start_ms=0, original_end_ms=duration_ms, duration_ms=duration_ms, gap_before_ms=None, is_hard_reset=False)
        ]

    # 4) ASR (GPU) - load, run, unload before alignment.
    asr_pass: AsrPassResult | None = None
    asr: FasterWhisperASR | None = None
    asr_error: Exception | None = None
    try:
        asr = FasterWhisperASR(cfg.asr)
        asr.load()
        asr_pass = asr.transcribe_chunks(chunks)
        # Optional second pass glossary (disabled by default)
        if cfg.asr.enable_second_pass_glossary:
            glossary_prompt = build_glossary_prompt(asr_pass.segments, max_terms=cfg.asr.glossary_max_terms)
            if glossary_prompt:
                warnings.append(
                    ProcessingWarning(
                        code="glossary_second_pass_available",
                        message="Glossary prompt was generated; second-pass re-transcription is not auto-applied in this build (preserve original).",
                        stage="asr",
                        details={"prompt_preview": glossary_prompt[:300]},
                    )
                )
    except Exception as exc:
        asr_error = exc
        logger.exception("ASR failed: %s", exc)
        warnings.append(
            ProcessingWarning(
                code="asr_failed",
                message=f"ASR failed: {exc}",
                stage="asr",
                details={"error_type": type(exc).__name__},
            )
        )
    finally:
        if asr is not None:
            try:
                asr.close()
            except Exception:
                pass
        # extra safety cleanup
        try:
            import gc, torch
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                torch.cuda.ipc_collect()
        except Exception:
            pass

    if asr_pass is None:
        stats = SpeechStatistics(
            source_duration_ms=duration_ms,
            speech_duration_ms=sum(max(0, it.end_ms - it.start_ms) for it in vad_result.speech),
            silence_duration_ms=sum(max(0, it.end_ms - it.start_ms) for it in vad_result.silence),
            chunk_count=len(chunks),
            asr_segment_count=0,
            word_count=0,
            aligned_word_count=0,
            sentence_count=0,
            filler_candidate_count=0,
            repetition_candidate_count=0,
            discourse_marker_count=0,
            silence_candidate_count=0,
            protected_candidate_count=0,
        )
        return Transcript(
            language="en",
            model=ModelInfo(name=cfg.asr.model_name, version="unknown"),
            segments=[],
            source_id=source_id,
            audio=SpeechAudioMetadata(
                source_path=str(source_path),
                normalized_path=str(norm.normalized_path),
                sample_rate_hz=norm.sample_rate_hz,
                channels=norm.channels,
                sample_format=norm.sample_format,
                duration_ms=norm.duration_ms,
            ),
            processing=SpeechProcessingInfo(
                vad_model=vad_result.model_name,
                asr_model=cfg.asr.model_name,
                alignment_model=cfg.alignment.model_name,
                sentence_model=cfg.segmentation.spacy_model,
                config=cfg.to_metadata(),
                timestamp_source_policy="prefer_alignment_else_asr",
            ),
            vad_speech_intervals=vad_speech,
            vad_silence_intervals=vad_silence,
            asr_segments=[],
            alignment=AlignmentStatus(status="skipped", method=None, reason="ASR failed", aligned_word_count=0, total_word_count=0, suspicious_word_count=0),
            sentences=[],
            filler_candidates=[],
            repetition_candidates=[],
            discourse_marker_flags=[],
            silence_candidates=[],
            protected_intervals=[],
            warnings=warnings,
            statistics=stats,
            status="failed",
        )

    asr_by_chunk: dict[int, list] = {}
    for seg in asr_pass.segments:
        asr_by_chunk.setdefault(seg.chunk_index, []).append(seg)

    alignment_results: list[AlignmentChunkResult] = []
    if cfg.alignment.enabled:
        alignment_results = align_chunks(chunks=chunks, asr_by_chunk=asr_by_chunk, cfg=cfg.alignment)
    else:
        for chunk in chunks:
            alignment_results.append(
                AlignmentChunkResult(
                    chunk_index=chunk.index,
                    status="disabled",
                    reason="alignment disabled by config",
                    words=[],
                    original_start_ms=chunk.original_start_ms,
                    original_end_ms=chunk.original_end_ms,
                )
            )

    merged_words, align_warnings, align_meta = _select_words(asr_pass=asr_pass, alignment_results=alignment_results)
    warnings.extend(align_warnings)

    # 6) Sentence segmentation (CPU)
    sentences = segment_sentences(words=merged_words, asr_segments=asr_pass.segments, cfg=cfg.segmentation)

    # 7) Fillers (CPU)
    filler_candidates, repetition_candidates, discourse_flags = detect_fillers(
        asr_segments=asr_pass.segments,
        words=merged_words,
        vad_speech=vad_result.speech,
        vad_silence=vad_result.silence,
        cfg=cfg.fillers,
    )

    b0 = analyze_silences_b0(
        vad_silences=vad_result.silence,
        sentences=sentences,
        words=merged_words,
        audio_duration_ms=duration_ms,
        cfg=cfg.silence,
    )
    warnings.extend(_validate_no_overlap(b0.candidates))

    transcript_segment_dicts = _build_transcript_segments(asr_pass=asr_pass, words=merged_words)
    from backend.core.artifact_models import Segment
    transcript_segments = [Segment.model_validate(d) for d in transcript_segment_dicts]

    asr_artifacts = _asr_segments_to_artifact(asr_pass.segments)
    alignment_status = _make_alignment_status(alignment_results=alignment_results, words=merged_words)

    speech_ms = sum(max(0, it.end_ms - it.start_ms) for it in vad_result.speech)
    silence_ms = sum(max(0, it.end_ms - it.start_ms) for it in vad_result.silence)
    stats = SpeechStatistics(
        source_duration_ms=duration_ms,
        speech_duration_ms=speech_ms,
        silence_duration_ms=silence_ms,
        chunk_count=len(chunks),
        asr_segment_count=len(asr_artifacts),
        word_count=len(merged_words),
        aligned_word_count=sum(1 for w in merged_words if w.timestamp_source == "alignment"),
        sentence_count=len(sentences),
        filler_candidate_count=len(filler_candidates),
        repetition_candidate_count=len(repetition_candidates),
        discourse_marker_count=len(discourse_flags),
        silence_candidate_count=sum(1 for c in b0.candidates if c.review_status == "candidate"),
        protected_candidate_count=sum(1 for c in b0.candidates if c.review_status == "protected"),
    )

    transcript = Transcript(
        language="en",
        model=ModelInfo(name=cfg.asr.model_name, version=_package_version("faster-whisper")),
        segments=transcript_segments,
        source_id=source_id,
        audio=SpeechAudioMetadata(
            source_path=str(source_path),
            normalized_path=str(norm.normalized_path),
            sample_rate_hz=norm.sample_rate_hz,
            channels=norm.channels,
            sample_format=norm.sample_format,
            duration_ms=norm.duration_ms,
        ),
        processing=SpeechProcessingInfo(
            vad_model=vad_result.model_name,
            asr_model=cfg.asr.model_name,
            alignment_model=cfg.alignment.model_name,
            sentence_model=cfg.segmentation.spacy_model,
            config=cfg.to_metadata(),
            timestamp_source_policy="prefer_alignment_else_asr_keep_asr_fallback",
        ),
        vad_speech_intervals=vad_speech,
        vad_silence_intervals=vad_silence,
        asr_segments=asr_artifacts,
        alignment=alignment_status,
        sentences=sentences,
        filler_candidates=filler_candidates,
        repetition_candidates=repetition_candidates,
        discourse_marker_flags=discourse_flags,
        silence_candidates=b0.candidates,
        protected_intervals=b0.protected_intervals,
        warnings=warnings,
        statistics=stats,
        status="partial" if warnings or alignment_status.status in {"partial", "failed", "unavailable"} else "ok",
    )

    _ = Transcript.model_validate(transcript.model_dump(mode="json"))

    if not keep_temp:

        pass

    logger.info(
        "speech_pipeline.done status=%s segments=%s words=%s sentences=%s sil_cand=%s warnings=%s",
        transcript.status,
        len(transcript.segments),
        stats.word_count,
        stats.sentence_count,
        stats.silence_candidate_count,
        len(warnings),
    )
    return transcript

