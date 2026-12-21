from pathlib import Path

import pytest

from backend.core.artifact_models import (
    AlignmentStatus,
    ASRSegment,
    ASRWord,
    ModelInfo,
    ProcessingWarning,
    Segment,
    Sentence,
    SpeechAudioMetadata,
    SpeechProcessingInfo,
    SpeechStatistics,
    TimeRange,
    Transcript,
    VadInterval,
    Word,
)
from backend.core.errors import StageInputError
from backend.core.manifest import load_manifest
from backend.services.projects import create_project
from backend.workers.runner import StageRunner, register_stage
from backend.workers.stages.speech import run as run_speech_stage


def _fake_transcript() -> Transcript:
    return Transcript(
        language="en",
        model=ModelInfo(name="large-v3-turbo", version="1.2.1"),
        segments=[
            Segment(
                id="seg_0000",
                time=TimeRange(start_ms=0, end_ms=1000),
                text="hello world",
                lang="en",
                confidence=0.9,
                words=[
                    Word(
                        text="hello",
                        time=TimeRange(start_ms=0, end_ms=500),
                        lang="en",
                        confidence=0.9,
                        timestamp_source="asr",
                    )
                ],
                timestamp_source="asr",
            )
        ],
        asr_segments=[
            ASRSegment(
                id="asr_0000",
                chunk_id="chunk_0000",
                time=TimeRange(start_ms=0, end_ms=1000),
                text="hello world",
                words=[ASRWord(text="hello", time=TimeRange(start_ms=0, end_ms=500), confidence=0.9)],
            )
        ],
        vad_speech_intervals=[
            VadInterval(
                id="vad_0000",
                time=TimeRange(start_ms=0, end_ms=1000),
                raw_time=TimeRange(start_ms=0, end_ms=1000),
                label="speech",
            )
        ],
        sentences=[
            Sentence(
                id="sent_0000",
                time=TimeRange(start_ms=0, end_ms=1000),
                text="hello world",
                boundary_reason="punctuation",
            )
        ],
        alignment=AlignmentStatus(status="unavailable", method=None, reason="not_run"),
        warnings=[ProcessingWarning(code="alignment_unavailable", message="alignment not run in test", stage="alignment")],
        processing=SpeechProcessingInfo(
            vad_model="silero-vad-onnx-v6",
            asr_model="large-v3-turbo",
            alignment_model=None,
        ),
        statistics=SpeechStatistics(word_count=1, asr_segment_count=1),
        audio=SpeechAudioMetadata(
            source_path="/tmp/in.mp4",
            normalized_path="/tmp/n.wav",
            sample_rate_hz=16000,
            channels=1,
            duration_ms=10000,
        ),
        status="partial",
    )


def test_speech_stage_requires_source_path(conn, data_dir):
    manifest = load_manifest(Path(__file__).resolve().parents[1] / "pipeline_defs" / "speech.yaml")
    project = create_project(conn, data_dir, "p", "speech", {})
    register_stage("speech", run_speech_stage, impl_version="test")
    runner = StageRunner(conn, manifest, data_dir)
    with pytest.raises(StageInputError):
        runner.run_stage(project["id"], "speech")


def test_speech_stage_runs_with_mocked_pipeline(monkeypatch, conn, data_dir, tmp_path):
    source = tmp_path / "lecture.mp4"
    source.write_bytes(b"fake")
    manifest = load_manifest(Path(__file__).resolve().parents[1] / "pipeline_defs" / "speech.yaml")
    project = create_project(conn, data_dir, "p", "speech", {"source_path": str(source)})
    register_stage("speech", run_speech_stage, impl_version="test")

    captured = {}

    def fake_run_speech_pipeline(*, source_path, project_id, source_id, config, work_dir, keep_temp):
        captured["source_path"] = source_path
        captured["project_id"] = project_id
        captured["source_id"] = source_id
        captured["language"] = config.language
        captured["keep_temp"] = keep_temp
        return _fake_transcript()

    monkeypatch.setattr("backend.workers.stages.speech.run_speech_pipeline", fake_run_speech_pipeline)
    runner = StageRunner(conn, manifest, data_dir)
    result = runner.run_stage(project["id"], "speech")

    assert result.status == "completed"
    assert result.artifact_ids["transcript"]
    assert captured["source_path"] == source.resolve()
    assert captured["project_id"] == project["id"]
    assert captured["source_id"] == "lecture.mp4"
    assert captured["language"] == "en"

    record = runner.store.latest(project["id"], "speech", "transcript")
    assert record is not None
    assert record.data.language == "en"
    assert record.data.status == "partial"
