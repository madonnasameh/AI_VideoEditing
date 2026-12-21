from fastapi.testclient import TestClient

from backend.api.main import create_app
from backend.database import db
from backend.services.projects import create_project


def test_api_runs_speech_stage(monkeypatch, data_dir, tmp_path):
    source = tmp_path / "lecture.mp4"
    source.write_bytes(b"fake")
    conn = db.initialize(db.connect(data_dir / "editor.db"))
    try:
        project = create_project(conn, data_dir, "Speech demo", "speech", {"source_path": str(source)})
    finally:
        conn.close()

    from backend.core.artifact_models import (
    Segment,
        AlignmentStatus,
        ASRSegment,
        ASRWord,
        ModelInfo,
        Sentence,
        SpeechAudioMetadata,
        SpeechProcessingInfo,
        SpeechStatistics,
        TimeRange,
        Transcript,
        VadInterval,
        Word,
    )

    def fake_run_speech_pipeline(*, source_path, project_id, source_id, config, work_dir, keep_temp):
        return Transcript(
            language="en",
            model=ModelInfo(name="large-v3-turbo", version="1.2.1"),
            segments=[Segment(id="seg_0000", time=TimeRange(start_ms=0, end_ms=1000), text="hello world", lang="en", confidence=0.9, words=[Word(text="hello", time=TimeRange(start_ms=0, end_ms=500), lang="en", confidence=0.9, timestamp_source="asr")], timestamp_source="asr")],
            asr_segments=[ASRSegment(id="asr_0000", chunk_id="chunk_0000", time=TimeRange(start_ms=0, end_ms=1000), text="hello world", words=[ASRWord(text="hello", time=TimeRange(start_ms=0, end_ms=500), confidence=0.9)])],
            vad_speech_intervals=[VadInterval(id="vad_0000", time=TimeRange(start_ms=0, end_ms=1000), raw_time=TimeRange(start_ms=0, end_ms=1000), label="speech")],
            sentences=[Sentence(id="sent_0000", time=TimeRange(start_ms=0, end_ms=1000), text="hello world", boundary_reason="punctuation")],
            alignment=AlignmentStatus(status="unavailable", method=None, reason="not_run"),
            processing=SpeechProcessingInfo(vad_model="silero-vad-onnx-v6", asr_model="large-v3-turbo", alignment_model=None),
            statistics=SpeechStatistics(word_count=1, asr_segment_count=1),
            audio=SpeechAudioMetadata(source_path=str(source_path), normalized_path="/tmp/n.wav", sample_rate_hz=16000, channels=1, duration_ms=10000),
            status="partial",
        )

    monkeypatch.setattr("backend.workers.stages.speech.run_speech_pipeline", fake_run_speech_pipeline)
    app = create_app(data_dir)
    client = TestClient(app)
    response = client.post(f"/projects/{project['id']}/stages/speech/run")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "completed"
    assert "transcript" in body["artifact_ids"]
