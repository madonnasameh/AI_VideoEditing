import json
import re
from pathlib import Path
from datetime import datetime, timezone


PROJECT_ROOT = Path(__file__).resolve().parent.parent

INPUT_PATH = (
    PROJECT_ROOT
    / "artifacts"
    / "lecture_001"
    / "transcript.json"
)

OUTPUT_PATH = (
    PROJECT_ROOT
    / "artifacts"
    / "lecture_001"
    / "sentences_draft.json"
)


def is_sentence_end(word_text):
    """
    Detect sentence-ending punctuation.

    Periods, question marks, and exclamation marks
    are considered sentence boundaries.
    """

    text = word_text.strip()

    if not text:
        return False

    return bool(re.search(r'[.!?]["\')\]]*$', text))


def build_sentences(transcript):
    sentences = []
    current_words = []

    def finalize_sentence():
        nonlocal current_words

        if not current_words:
            return

        timed_words = [
            word for word in current_words
            if word["start_ms"] is not None
            and word["end_ms"] is not None
            and word["end_ms"] > word["start_ms"]
        ]

        start_ms = (
            min(w["start_ms"] for w in timed_words)
            if timed_words else None
        )

        end_ms = (
            max(w["end_ms"] for w in timed_words)
            if timed_words else None
        )

        text = " ".join(
            word["text"] for word in current_words
        )

        segment_ids = list(dict.fromkeys(
            word["segment_id"] for word in current_words
        ))

        sentence = {
            "sentence_id": f"sentence_{len(sentences) + 1:04d}",
            "text": text,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "segment_ids": segment_ids,
            "word_count": len(current_words),
            "timed_word_count": len(timed_words),
            "missing_timestamp_word_count": (
                len(current_words) - len(timed_words)
            ),
            "words": current_words.copy()
        }

        sentences.append(sentence)
        current_words = []

    for segment in transcript["segments"]:

        segment_id = segment["segment_id"]

        for word_index, word in enumerate(
            segment.get("words", [])
        ):

            word_text = word.get("text", "").strip()

            if not word_text:
                continue

            start_ms = word.get("start_ms")
            end_ms = word.get("end_ms")

            # Invalid or unavailable timestamps remain None.
            if not (
                isinstance(start_ms, int)
                and isinstance(end_ms, int)
                and end_ms > start_ms
            ):
                start_ms = None
                end_ms = None

            word_record = {
                "text": word_text,
                "segment_id": segment_id,
                "word_index": word_index,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "confidence": word.get("confidence")
            }

            current_words.append(word_record)

            if is_sentence_end(word_text):
                finalize_sentence()

    # Preserve the final unfinished sentence.
    finalize_sentence()

    return sentences


def main():

    if not INPUT_PATH.exists():
        raise FileNotFoundError(
            f"Transcript not found: {INPUT_PATH}"
        )

    transcript = json.loads(
        INPUT_PATH.read_text(encoding="utf-8")
    )

    sentences = build_sentences(transcript)

    total_words = sum(
        sentence["word_count"]
        for sentence in sentences
    )

    missing_timestamp_words = sum(
        sentence["missing_timestamp_word_count"]
        for sentence in sentences
    )

    output = {
        "schema_version": "1.0.0",
        "artifact_type": "sentence_collection",
        "video_id": transcript["video_id"],
        "source_transcript": str(INPUT_PATH.name),
        "created_at": datetime.now(
            timezone.utc
        ).isoformat(),
        "method": {
            "name": "punctuation_based_sentence_segmentation",
            "sentence_endings": [".", "?", "!"],
            "uses_word_level_timestamps": True,
            "uses_silence_as_boundary": False
        },
        "statistics": {
            "total_sentences": len(sentences),
            "total_words": total_words,
            "words_with_missing_timestamps": (
                missing_timestamp_words
            )
        },
        "sentences": sentences
    }

    OUTPUT_PATH.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    OUTPUT_PATH.write_text(
        json.dumps(
            output,
            indent=2,
            ensure_ascii=False
        ),
        encoding="utf-8"
    )

    print("Sentence segmentation completed!")
    print("Sentences:", len(sentences))
    print("Words:", total_words)
    print(
        "Words with missing timestamps:",
        missing_timestamp_words
    )
    print("Output:", OUTPUT_PATH)

    print("\nFIRST 10 SENTENCES:")

    for sentence in sentences[:10]:
        print(
            sentence["sentence_id"],
            sentence["start_ms"],
            sentence["end_ms"],
            sentence["text"]
        )


if __name__ == "__main__":
    main()