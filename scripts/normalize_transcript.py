import json
from pathlib import Path
from datetime import datetime, timezone
from importlib.metadata import version


PROJECT_ROOT = Path(__file__).resolve().parent.parent

INPUT_PATH = (
    PROJECT_ROOT
    / "artifacts"
    / "lecture_001"
    / "transcript_raw.json"
)

OUTPUT_PATH = (
    PROJECT_ROOT
    / "artifacts"
    / "lecture_001"
    / "transcript.json"
)


def main():
    with INPUT_PATH.open("r", encoding="utf-8") as file:
        raw = json.load(file)

    segments = []

    for item in raw["segments"]:

        words = []

        for word in item.get("words", []):
            words.append({
                "text": word["text"].strip(),
                "start_ms": word["start_ms"],
                "end_ms": word["end_ms"],
                "confidence": word["confidence"]
            })

        segment = {
            "segment_id": f"seg_{item['id']:04d}",
            "start_ms": item["start_ms"],
            "end_ms": item["end_ms"],
            "text": item["text"],
            "words": words,
            "language": raw["language"]
        }

        segments.append(segment)

    transcript = {
        "schema_version": "1.0.0",
        "artifact_type": "transcript",
        "video_id": "lecture_001",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_duration_ms": round(
            raw["duration_seconds"] * 1000
        ),
        "language": raw["language"],
        "transcription_status": "success",
        "segments": segments,
        "sentences": [],
        "speech_intervals": [],
        "model": {
            "name": "faster-whisper-small",
            "version": version("faster-whisper"),
            "alignment_model": None
        },
        "warnings": [
            "Segment-level avg_logprob was not converted to confidence.",
            "Sentence grouping and speech interval detection are pending."
        ]
    }

    OUTPUT_PATH.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    with OUTPUT_PATH.open("w", encoding="utf-8") as file:
        json.dump(
            transcript,
            file,
            ensure_ascii=False,
            indent=2
        )

    print("Transcript normalization completed!")
    print("Segments:", len(segments))
    print("Output:", OUTPUT_PATH)


if __name__ == "__main__":
    main()