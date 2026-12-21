import json
import wave
from pathlib import Path

from faster_whisper import WhisperModel


PROJECT_ROOT = Path(__file__).resolve().parent.parent

CHUNKS_DIR = (
    PROJECT_ROOT
    / "artifacts"
    / "lecture_002"
    / "audio_chunks"
)

AUDIO_PATH = (
    PROJECT_ROOT
    / "artifacts"
    / "lecture_002"
    / "audio.wav"
)

OUTPUT_PATH = (
    PROJECT_ROOT
    / "artifacts"
    / "lecture_002"
    / "transcript_raw.json"
)

PARTIAL_PATH = (
    PROJECT_ROOT
    / "artifacts"
    / "lecture_002"
    / "transcript_raw_partial.json"
)


def get_audio_duration(path):
    with wave.open(str(path), "rb") as audio:
        return audio.getnframes() / audio.getframerate()


def save_transcript(path, result):
    with path.open("w", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)


def main():
    if not AUDIO_PATH.exists():
        raise FileNotFoundError(f"Audio file not found: {AUDIO_PATH}")

    if not CHUNKS_DIR.exists():
        raise FileNotFoundError(f"Audio chunks folder not found: {CHUNKS_DIR}")

    chunk_files = sorted(CHUNKS_DIR.glob("chunk_*.wav"))

    if not chunk_files:
        raise FileNotFoundError("No audio chunks found!")

    full_duration = get_audio_duration(AUDIO_PATH)

    print(f"Audio chunks found: {len(chunk_files)}")
    print(f"Full audio duration: {full_duration:.2f} seconds")

    print("\nLoading Whisper model...")

    model = WhisperModel(
        "small",
        device="cpu",
        compute_type="int8",
        cpu_threads=2,
        num_workers=1
    )

    transcript_segments = []
    language = "en"
    language_probability = 0.0

    offset_ms = 0

    for chunk_index, chunk_path in enumerate(chunk_files):

        chunk_duration = get_audio_duration(chunk_path)

        print(
            f"\nProcessing chunk {chunk_index + 1}/{len(chunk_files)}"
        )
        print(f"File: {chunk_path.name}")
        print(f"Offset: {offset_ms} ms")

        segments, info = model.transcribe(
            str(chunk_path),
            language="en",
            beam_size=5,
            word_timestamps=True,
            vad_filter=True
        )

        if chunk_index == 0:
            language = info.language
            language_probability = info.language_probability

        chunk_segment_count = 0

        for segment in segments:

            words = []

            if segment.words:
                for word in segment.words:
                    words.append({
                        "text": word.word,
                        "start_ms": offset_ms + round(word.start * 1000),
                        "end_ms": offset_ms + round(word.end * 1000),
                        "confidence": round(word.probability, 4)
                    })

            transcript_segments.append({
                "id": len(transcript_segments) + 1,
                "text": segment.text.strip(),
                "start_ms": offset_ms + round(segment.start * 1000),
                "end_ms": offset_ms + round(segment.end * 1000),
                "confidence": round(segment.avg_logprob, 4),
                "words": words
            })

            chunk_segment_count += 1

        offset_ms += round(chunk_duration * 1000)

        result = {
            "lecture_id": "lecture_002",
            "language": language,
            "language_probability": language_probability,
            "duration_seconds": full_duration,
            "segments": transcript_segments
        }

        save_transcript(PARTIAL_PATH, result)

        print(f"Chunk completed: {chunk_segment_count} segments")
        print(f"Total segments so far: {len(transcript_segments)}")
        print(f"Progress saved: {PARTIAL_PATH}")

    save_transcript(OUTPUT_PATH, result)

    print("\nTranscription completed!")
    print(f"Total chunks: {len(chunk_files)}")
    print(f"Total segments: {len(transcript_segments)}")
    print(f"Output: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()