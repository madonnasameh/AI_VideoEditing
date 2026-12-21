
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal


@dataclass(slots=True)
class AudioNormalizationConfig:
    target_sample_rate_hz: int = 16_000
    target_channels: int = 1
    sample_format: str = "pcm_s16le"
    ffmpeg_timeout_s: int = 600


@dataclass(slots=True)
class VADConfig:
    model_path: Path | None = None
    speech_threshold: float = 0.35
    neg_threshold: float | None = None
    min_speech_ms: int = 250
    min_silence_ms: int = 300
    speech_pad_ms: int = 500
    window_size_samples: int = 512
    sample_rate_hz: int = 16_000


@dataclass(slots=True)
class ChunkingConfig:
    target_chunk_s: float = 25.0
    max_chunk_s: float = 30.0
    min_chunk_s: float = 1.0
    overlap_s: float = 1.0
    merge_gap_s: float = 0.4
    hard_context_reset_gap_s: float = 1.5


@dataclass(slots=True)
class ASRConfig:
    model_name: str = "large-v3-turbo"
    device: str = "cuda"
    compute_type: str = "int8_float16"
    language: str = "en"
    beam_size: int = 5
    best_of: int = 1
    temperature: list[float] = field(default_factory=lambda: [0.0])
    condition_on_previous_text: bool = False
    word_timestamps: bool = True
    vad_filter: bool = False  # we run our own VAD
    batch_size: int = 4  # conservative for 4GB VRAM
    suppress_hallucinations: bool = True
    no_speech_prob_hallucination: float = 0.85
    avg_logprob_hallucination: float = -1.2
    compression_ratio_hallucination: float = 2.4
    enable_second_pass_glossary: bool = False
    glossary_max_terms: int = 30
    glossary_min_occurrences: int = 2
    download_root: Path | None = None


@dataclass(slots=True)
class AlignmentConfig:
    enabled: bool = True
    model_name: str = "WAV2VEC2_ASR_BASE_960H"
    device: str = "cuda"
    aligner_python: Path | None = None  # optional isolated subprocess python
    aligner_timeout_s: int = 900
    max_words_per_chunk: int | None = None


@dataclass(slots=True)
class SegmentationConfig:
    min_pause_for_boundary_s: float = 0.8
    max_pause_for_boundary_s: float = 1.2
    spacy_model: str = "en_core_web_sm"
    max_sentence_words: int = 80


@dataclass(slots=True)
class FillerConfig:
    min_non_lexical_gap_s: float = 0.25
    repetition_max_gap_s: float = 1.0
    acoustic_classifier_enabled: bool = False


@dataclass(slots=True)
class SilenceAnalysisConfig:
    min_candidate_s: float = 2.4
    safety_padding_ms: int = 200
    protected_start_s: float = 10.0
    protected_end_s: float = 10.0
    long_pause_review_s: float = 30.0
    global_candidate_cap_ratio: float = 0.20
    lexical_protection_cues: tuple[str, ...] = (
        "equals",
        "equal to",
        "therefore",
        "let's write",
        "lets write",
        "let us write",
        "let's draw",
        "lets draw",
        "let us draw",
        "for all",
        "squared",
        "cubed",
        "equation",
        "formula",
        "derivative",
        "integral",
        "matrix",
        "vector",
        "code",
        "function",
        "variable",
        "let's look at",
        "on the board",
        "on the screen",
    )


@dataclass(slots=True)
class SpeechPipelineConfig:
    language: str = "en"
    audio: AudioNormalizationConfig = field(default_factory=AudioNormalizationConfig)
    vad: VADConfig = field(default_factory=VADConfig)
    chunking: ChunkingConfig = field(default_factory=ChunkingConfig)
    asr: ASRConfig = field(default_factory=ASRConfig)
    alignment: AlignmentConfig = field(default_factory=AlignmentConfig)
    segmentation: SegmentationConfig = field(default_factory=SegmentationConfig)
    fillers: FillerConfig = field(default_factory=FillerConfig)
    silence: SilenceAnalysisConfig = field(default_factory=SilenceAnalysisConfig)
    keep_temp: bool = False

    def to_metadata(self) -> dict[str, Any]:
        return {
            "language": self.language,
            "vad": {
                "speech_threshold": self.vad.speech_threshold,
                "min_speech_ms": self.vad.min_speech_ms,
                "min_silence_ms": self.vad.min_silence_ms,
                "speech_pad_ms": self.vad.speech_pad_ms,
            },
            "chunking": {
                "target_chunk_s": self.chunking.target_chunk_s,
                "max_chunk_s": self.chunking.max_chunk_s,
                "overlap_s": self.chunking.overlap_s,
                "hard_context_reset_gap_s": self.chunking.hard_context_reset_gap_s,
            },
            "asr": {
                "model_name": self.asr.model_name,
                "device": self.asr.device,
                "compute_type": self.asr.compute_type,
                "condition_on_previous_text": self.asr.condition_on_previous_text,
                "enable_second_pass_glossary": self.asr.enable_second_pass_glossary,
                "batch_size": self.asr.batch_size,
            },
            "alignment": {
                "enabled": self.alignment.enabled,
                "model_name": self.alignment.model_name,
                "device": self.alignment.device,
                "isolated_subprocess": str(self.alignment.aligner_python)
                if self.alignment.aligner_python
                else None,
            },
            "segmentation": {
                "min_pause_for_boundary_s": self.segmentation.min_pause_for_boundary_s,
                "max_pause_for_boundary_s": self.segmentation.max_pause_for_boundary_s,
                "spacy_model": self.segmentation.spacy_model,
            },
            "silence_b0": {
                "min_candidate_s": self.silence.min_candidate_s,
                "safety_padding_ms": self.silence.safety_padding_ms,
                "global_candidate_cap_ratio": self.silence.global_candidate_cap_ratio,
            },
        }


@dataclass(slots=True)
class NormalizedAudio:
    source_path: Path
    normalized_path: Path
    sample_rate_hz: int
    channels: int
    sample_format: str
    duration_ms: int
    source_start_offset_ms: int = 0


@dataclass(slots=True)
class SpeechInterval:
    start_ms: int
    end_ms: int
    confidence: float | None = None
    raw_start_ms: int | None = None
    raw_end_ms: int | None = None
    is_padded: bool = False

    @property
    def duration_ms(self) -> int:
        return max(0, self.end_ms - self.start_ms)


@dataclass(slots=True)
class SilenceInterval:
    start_ms: int
    end_ms: int
    confidence: float | None = None
    raw_start_ms: int | None = None
    raw_end_ms: int | None = None

    @property
    def duration_ms(self) -> int:
        return max(0, self.end_ms - self.start_ms)


@dataclass(slots=True)
class AudioChunk:
    index: int
    path: Path
    original_start_ms: int
    original_end_ms: int
    duration_ms: int
    gap_before_ms: int | None = None
    is_hard_reset: bool = False

    @property
    def chunk_id(self) -> str:
        return f"chunk_{self.index:04d}"


@dataclass(slots=True)
class AsrWordResult:
    text: str
    start_ms: int
    end_ms: int
    confidence: float | None = None


@dataclass(slots=True)
class AsrSegmentResult:
    start_ms: int
    end_ms: int
    text: str
    words: list[AsrWordResult] = field(default_factory=list)
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    compression_ratio: float | None = None
    temperature: float | None = None
    tokens: list[int] = field(default_factory=list)
    is_hallucination: bool = False
    chunk_index: int = 0

    @property
    def segment_id(self) -> str:
        return f"chunk{self.chunk_index:04d}_seg_{self.start_ms}_{self.end_ms}"


@dataclass(slots=True)
class AsrPassResult:
    segments: list[AsrSegmentResult]
    model_name: str
    language: str = "en"
    initial_prompt: str | None = None
    glossary_terms: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


TimestampSource = Literal["asr", "alignment", "interpolated", "unknown"]
AlignmentStatus = Literal["aligned", "approximate", "missing", "suspicious"]


@dataclass(slots=True)
class AlignedWordResult:
    text: str
    start_ms: int
    end_ms: int
    confidence: float | None = None
    timestamp_source: TimestampSource = "alignment"
    alignment_status: AlignmentStatus = "aligned"
    flags: list[str] = field(default_factory=list)


@dataclass(slots=True)
class AlignmentChunkResult:
    chunk_index: int
    status: Literal["ok", "partial", "failed", "skipped", "unavailable", "disabled", "oom"]
    reason: str | None
    words: list[AlignedWordResult]
    original_start_ms: int
    original_end_ms: int
    method: str = "whisperx_wav2vec2"


@dataclass(slots=True)
class WordTiming:
    """Unified word timing used by segmentation/fillers/B0 after merge."""

    text: str
    start_ms: int
    end_ms: int
    confidence: float | None = None
    timestamp_source: TimestampSource = "unknown"
    alignment_status: AlignmentStatus = "aligned"
    flags: list[str] = field(default_factory=list)
