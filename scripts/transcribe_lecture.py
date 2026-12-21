import json
from pathlib import Path
from faster_whisper import WhisperModel

PROJECT_ROOT = Path(__file__).resolve().parent.parent

AUDIO_PATH = (
    PROJECT_ROOT
    / "artifacts"
    / "lecture_001"
    / "audio.wav"
)

OUTPUT_PATH = (
    PROJECT_ROOT
    / "artifacts"
    / "lecture_001"
    / "transcript_raw.json"
)

def main():
    if not AUDIO_PATH.exists():
        raise FileNotFoundError(f"Audio file not found: {AUDIO_PATH}")

    print("Loading Whisper model...")

    model = WhisperModel(
    "small",
    device="cpu",
    compute_type="int8",
    cpu_threads=2,
    num_workers=1
)
    print("Starting transcription...")

    segments, info = model.transcribe(
        str(AUDIO_PATH),
        language="en",
        beam_size=5,
        word_timestamps=True,
        vad_filter=True
    )

    transcript_segments = []

    for segment in segments:
        words = []

        if segment.words:
            for word in segment.words:
                words.append({
                    "text": word.word,
                    "start_ms": round(word.start * 1000),
                    "end_ms": round(word.end * 1000),
                    "confidence": round(word.probability, 4)
                })

        transcript_segments.append({
            "id": len(transcript_segments) + 1,
            "text": segment.text.strip(),
            "start_ms": round(segment.start * 1000),
            "end_ms": round(segment.end * 1000),
            "confidence": round(segment.avg_logprob, 4),
            "words": words
        })

        print(
            f"[{segment.start:.2f}s - {segment.end:.2f}s] "
            f"{segment.text.strip()}"
        )

    result = {
        "lecture_id": "lecture_001",
        "language": info.language,
        "language_probability": info.language_probability,
        "duration_seconds": info.duration,
        "segments": transcript_segments
    }

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)

    with OUTPUT_PATH.open("w", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)

    print("\nTranscription completed!")
    print(f"Segments: {len(transcript_segments)}")
    print(f"Output: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
