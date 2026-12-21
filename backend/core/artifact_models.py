
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.services.media.derive_models import MediaMetadata, SourceMap
from backend.services.media.models import ProbeReport


class _StrictArtifact(BaseModel):
    
    model_config = ConfigDict(extra="forbid")


class TimeRange(_StrictArtifact):
    start_ms: int
    end_ms: int
    start_pts: int | None = None
    end_pts: int | None = None
    time_base: str | None = None




class ModelInfo(_StrictArtifact):
    name: str
    version: str


class Word(_StrictArtifact):
    text: str
    time: TimeRange
    lang: Literal["ar", "en", "und"]
    confidence: float
    timestamp_source: Literal["asr", "alignment", "interpolated", "unknown"] = "unknown"
    alignment_status: Literal["aligned", "approximate", "missing", "suspicious"] = "aligned"
    flags: list[str] = Field(default_factory=list)


class Segment(_StrictArtifact):
    id: str
    time: TimeRange
    text: str
    lang: Literal["ar", "en", "und"]
    confidence: float
    words: list[Word]
    timestamp_source: Literal["asr", "alignment", "mixed", "unknown"] = "unknown"


class VadInterval(_StrictArtifact):
    id: str
    time: TimeRange
    raw_time: TimeRange
    confidence: float | None = None
    label: Literal["speech", "silence"]


class ASRWord(_StrictArtifact):
    text: str
    time: TimeRange
    confidence: float | None = None


class ASRSegment(_StrictArtifact):
    id: str
    chunk_id: str | None = None
    time: TimeRange
    text: str
    words: list[ASRWord] = Field(default_factory=list)
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    compression_ratio: float | None = None
    temperature: float | None = None
    hallucination_suspected: bool = False


class AlignmentStatus(_StrictArtifact):
    status: Literal["aligned", "partial", "failed", "skipped", "unavailable"]
    method: str | None = None
    reason: str | None = None
    aligned_word_count: int = 0
    total_word_count: int = 0
    suspicious_word_count: int = 0


class Sentence(_StrictArtifact):
    id: str
    time: TimeRange
    text: str
    word_start_index: int | None = None
    word_end_index: int | None = None
    boundary_reason: str
    confidence: float | None = None
    review_required: bool = False


class FillerCandidate(_StrictArtifact):
    id: str
    time: TimeRange
    kind: Literal["non_lexical", "repetition", "discourse_marker"]
    text: str
    detection_method: str
    confidence: float | None = None
    uncertainty: str | None = None
    review_status: Literal["candidate", "review_required", "protected", "rejected"] = "candidate"
    explanation: str


class SilenceCandidate(_StrictArtifact):
    id: str
    original_time: TimeRange
    proposed_time: TimeRange
    duration_ms: int
    vad_evidence: str
    previous_sentence_id: str | None = None
    next_sentence_id: str | None = None
    adjacent_word_before: str | None = None
    adjacent_word_after: str | None = None
    alignment_quality: str | None = None
    protection_rules_triggered: list[str] = Field(default_factory=list)
    reason: str
    confidence: float | None = None
    uncertainty: str | None = None
    review_status: Literal["candidate", "review_required", "protected"] = "candidate"


class ProtectedInterval(_StrictArtifact):
    id: str
    time: TimeRange
    reason: str
    source: str


class ProcessingWarning(_StrictArtifact):
    code: str
    message: str
    stage: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class SpeechStatistics(_StrictArtifact):
    source_duration_ms: int | None = None
    speech_duration_ms: int = 0
    silence_duration_ms: int = 0
    chunk_count: int = 0
    asr_segment_count: int = 0
    word_count: int = 0
    aligned_word_count: int = 0
    sentence_count: int = 0
    filler_candidate_count: int = 0
    repetition_candidate_count: int = 0
    discourse_marker_count: int = 0
    silence_candidate_count: int = 0
    protected_candidate_count: int = 0


class SpeechAudioMetadata(_StrictArtifact):
    source_path: str | None = None
    normalized_path: str | None = None
    sample_rate_hz: int = 16000
    channels: int = 1
    sample_format: str = "pcm_s16le"
    duration_ms: int | None = None


class SpeechProcessingInfo(_StrictArtifact):
    vad_model: str | None = None
    asr_model: str | None = None
    alignment_model: str | None = None
    sentence_model: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    timestamp_source_policy: str | None = None


class Transcript(_StrictArtifact):
    language: Literal["ar", "en", "mixed", "und"]
    model: ModelInfo
    segments: list[Segment]
    source_id: str | None = None
    audio: SpeechAudioMetadata | None = None
    processing: SpeechProcessingInfo | None = None
    vad_speech_intervals: list[VadInterval] = Field(default_factory=list)
    vad_silence_intervals: list[VadInterval] = Field(default_factory=list)
    asr_segments: list[ASRSegment] = Field(default_factory=list)
    alignment: AlignmentStatus | None = None
    sentences: list[Sentence] = Field(default_factory=list)
    filler_candidates: list[FillerCandidate] = Field(default_factory=list)
    repetition_candidates: list[FillerCandidate] = Field(default_factory=list)
    discourse_marker_flags: list[FillerCandidate] = Field(default_factory=list)
    silence_candidates: list[SilenceCandidate] = Field(default_factory=list)
    protected_intervals: list[ProtectedInterval] = Field(default_factory=list)
    warnings: list[ProcessingWarning] = Field(default_factory=list)
    statistics: SpeechStatistics | None = None
    status: Literal["ok", "partial", "failed"] = "ok"


class OCRBlock(_StrictArtifact):
    text: str
    lang: Literal["ar", "en", "und"]
    confidence: float
    bbox: list[int] | None = None


class Scene(_StrictArtifact):
    id: str
    time: TimeRange


class Slide(_StrictArtifact):
    id: str
    time: TimeRange
    ocr_blocks: list[OCRBlock]


class VisualEvidenceItem(_StrictArtifact):
    evidence_id: str
    kind: str
    time: TimeRange
    method: Literal["measured", "model"]
    confidence: float
    note: str | None = None


class VisualEvidence(_StrictArtifact):
    scenes: list[Scene]
    slides: list[Slide]
    evidence: list[VisualEvidenceItem]




class Concept(_StrictArtifact):
    id: str = Field(pattern=r"^c_[a-z0-9]{6,}$")
    labels: dict[str, str] = Field(min_length=1)
    evidence_ids: list[str]


class Prerequisite(_StrictArtifact):
    from_concept: str
    to_concept: str
    evidence_ids: list[str]
    confidence: float


class TeachingUnit(_StrictArtifact):
    id: str
    time: TimeRange
    role: str | None = None
    title: str | None = None


class KnowledgeGraph(_StrictArtifact):
    teaching_units: list[TeachingUnit]
    concepts: list[Concept]
    prerequisites: list[Prerequisite]



class Clip(_StrictArtifact):
    id: str
    source: TimeRange
    operation: Literal["keep"]
    fade_in_ms: int = Field(default=0, ge=0)
    fade_out_ms: int = Field(default=0, ge=0)
    speed: float = 1.0


class EditPlan(_StrictArtifact):
    source_id: str
    source_sha256: str
    version: int
    status: Literal["draft", "approved"]
    target_duration_ms: int
    clips: list[Clip]
    locked_clip_ids: list[str] | None = None




class RenderReport(_StrictArtifact):
    plan_version: int
    output_sha256: str
    duration_ms: int
    decode_ok: bool
    duration_error_ms: int
    warnings: list[str]





class QACheck(_StrictArtifact):
    id: str
    kind: Literal["technical", "educational"]
    status: Literal["pass", "warn", "fail"]
    detail: str
    evidence_ids: list[str]


class QAReport(_StrictArtifact):
    checks: list[QACheck]
    passed: bool


ARTIFACT_MODELS: dict[str, type[BaseModel]] = {
    "probe_report": ProbeReport,
    "media_metadata": MediaMetadata,
    "source_map": SourceMap,
    "transcript": Transcript,
    "visual_evidence": VisualEvidence,
    "knowledge_graph": KnowledgeGraph,
    "edit_plan": EditPlan,
    "render_report": RenderReport,
    "qa_report": QAReport,
}

__all__ = [
    "ARTIFACT_MODELS",
    "Clip",
    "Concept",
    "EditPlan",
    "KnowledgeGraph",
    "MediaMetadata",
    "ModelInfo",
    "OCRBlock",
    "Prerequisite",
    "ProbeReport",
    "QACheck",
    "QAReport",
    "RenderReport",
    "Scene",
    "Segment",
    "Slide",
    "SourceMap",
    "TeachingUnit",
    "TimeRange",
    "Transcript",
    "VisualEvidence",
    "VisualEvidenceItem",
    "Word",
]
