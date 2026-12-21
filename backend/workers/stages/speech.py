

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from backend.core.errors import StageInputError
from backend.services.speech.models import (
    AlignmentConfig,
    ASRConfig,
    AudioNormalizationConfig,
    ChunkingConfig,
    FillerConfig,
    SegmentationConfig,
    SilenceAnalysisConfig,
    SpeechPipelineConfig,
    VADConfig,
)
from backend.services.speech.pipeline import run_speech_pipeline
from backend.workers.runner import StageContext

STAGE_ID = "speech"
OUTPUT_ARTIFACT = "transcript"


def _nested_get(config: Mapping[str, Any], *keys: str) -> Any:
    cur: Any = config
    for key in keys:
        if not isinstance(cur, Mapping) or key not in cur:
            return None
        cur = cur[key]
    return cur


def _resolve_source_path(ctx: StageContext) -> Path:
    cfg = ctx.config
    candidates = [
        cfg.get("source_path"),
        cfg.get("source_media_path"),
        cfg.get("video_path"),
        cfg.get("audio_path"),
        _nested_get(cfg, "media", "source_path"),
        _nested_get(cfg, "media", "video_path"),
        _nested_get(cfg, "media", "audio_path"),
        _nested_get(cfg, "speech", "source_path"),
        _nested_get(cfg, "speech", "audio_path"),
    ]
    for value in candidates:
        if isinstance(value, str) and value.strip():
            path = Path(value).expanduser()
            if not path.is_absolute():
                path = (Path.cwd() / path).resolve()
            else:
                path = path.resolve()
            if not path.exists():
                raise StageInputError(f"speech source media does not exist: {path}")
            return path


    raise StageInputError(
        "speech stage requires a source media path. Provide config.source_path "
        "(or media.source_path/audio_path). Upstream probe/media/source_map "
        "artifacts do not contain a filesystem path in the current schema."
    )


def _coerce_path(value: Any) -> Path | None:
    if isinstance(value, Path):
        return value
    if isinstance(value, str) and value.strip():
        return Path(value).expanduser()
    return None


def _build_config(config: Mapping[str, Any]) -> SpeechPipelineConfig:
    speech_cfg = config.get("speech") if isinstance(config.get("speech"), Mapping) else {}
    speech_cfg = dict(speech_cfg)

    def section(name: str) -> dict[str, Any]:
        value = speech_cfg.get(name)
        return dict(value) if isinstance(value, Mapping) else {}

    vad = section("vad")
    asr = section("asr")
    align = section("alignment")
    chunk = section("chunking")
    seg = section("segmentation")
    fillers = section("fillers")
    silence = section("silence")
    audio = section("audio")

    return SpeechPipelineConfig(
        language=str(speech_cfg.get("language", config.get("language", "en"))),
        keep_temp=bool(speech_cfg.get("keep_temp", False)),
        audio=AudioNormalizationConfig(
            target_sample_rate_hz=int(audio.get("target_sample_rate_hz", 16_000)),
            target_channels=int(audio.get("target_channels", 1)),
            sample_format=str(audio.get("sample_format", "pcm_s16le")),
            ffmpeg_timeout_s=int(audio.get("ffmpeg_timeout_s", 600)),
        ),
        vad=VADConfig(
            model_path=_coerce_path(vad.get("model_path")),
            speech_threshold=float(vad.get("speech_threshold", 0.35)),
            min_speech_ms=int(vad.get("min_speech_ms", 250)),
            min_silence_ms=int(vad.get("min_silence_ms", 300)),
            speech_pad_ms=int(vad.get("speech_pad_ms", 500)),
        ),
        chunking=ChunkingConfig(
            target_chunk_s=float(chunk.get("target_chunk_s", 25.0)),
            max_chunk_s=float(chunk.get("max_chunk_s", 30.0)),
            min_chunk_s=float(chunk.get("min_chunk_s", 1.0)),
            overlap_s=float(chunk.get("overlap_s", 1.0)),
            merge_gap_s=float(chunk.get("merge_gap_s", 0.4)),
            hard_context_reset_gap_s=float(chunk.get("hard_context_reset_gap_s", 1.5)),
        ),
        asr=ASRConfig(
            model_name=str(asr.get("model_name", "large-v3-turbo")),
            device=str(asr.get("device", "cuda")),
            compute_type=str(asr.get("compute_type", "int8_float16")),
            language=str(asr.get("language", speech_cfg.get("language", config.get("language", "en")))),
            beam_size=int(asr.get("beam_size", 5)),
            best_of=int(asr.get("best_of", 1)),
            condition_on_previous_text=bool(asr.get("condition_on_previous_text", False)),
            batch_size=int(asr.get("batch_size", 4)),
            enable_second_pass_glossary=bool(asr.get("enable_second_pass_glossary", False)),
            download_root=_coerce_path(asr.get("download_root")),
        ),
        alignment=AlignmentConfig(
            enabled=bool(align.get("enabled", True)),
            model_name=str(align.get("model_name", "WAV2VEC2_ASR_BASE_960H")),
            device=str(align.get("device", "cuda")),
            aligner_python=_coerce_path(align.get("aligner_python")),
            aligner_timeout_s=int(align.get("aligner_timeout_s", 900)),
        ),
        segmentation=SegmentationConfig(
            min_pause_for_boundary_s=float(seg.get("min_pause_for_boundary_s", 0.8)),
            max_pause_for_boundary_s=float(seg.get("max_pause_for_boundary_s", 1.2)),
            spacy_model=str(seg.get("spacy_model", "en_core_web_sm")),
            max_sentence_words=int(seg.get("max_sentence_words", 80)),
        ),
        fillers=FillerConfig(
            min_non_lexical_gap_s=float(fillers.get("min_non_lexical_gap_s", 0.25)),
            repetition_max_gap_s=float(fillers.get("repetition_max_gap_s", 1.0)),
        ),
        silence=SilenceAnalysisConfig(
            min_candidate_s=float(silence.get("min_candidate_s", 2.4)),
            safety_padding_ms=int(silence.get("safety_padding_ms", 200)),
            protected_start_s=float(silence.get("protected_start_s", 10.0)),
            protected_end_s=float(silence.get("protected_end_s", 10.0)),
            long_pause_review_s=float(silence.get("long_pause_review_s", 30.0)),
            global_candidate_cap_ratio=float(silence.get("global_candidate_cap_ratio", 0.20)),
        ),
    )


def run(ctx: StageContext) -> dict[str, Any]:
    """Execute Phase 4 speech analysis and return a transcript artifact."""
    ctx.check_deadline()
    source_path = _resolve_source_path(ctx)
    config = _build_config(ctx.config)
    work_dir = _coerce_path(ctx.config.get("work_dir"))
    if work_dir is not None and not work_dir.is_absolute():
        work_dir = (Path.cwd() / work_dir).resolve()

    transcript = run_speech_pipeline(
        source_path=source_path,
        project_id=ctx.project_id,
        source_id=source_path.name,
        config=config,
        work_dir=work_dir,
        keep_temp=config.keep_temp,
    )
    return {OUTPUT_ARTIFACT: transcript}
