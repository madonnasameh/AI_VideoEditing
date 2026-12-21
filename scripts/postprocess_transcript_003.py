import json
import re
import shutil
from pathlib import Path
from datetime import datetime, timezone


PROJECT_ROOT = Path(__file__).resolve().parent.parent

TRANSCRIPT_PATH = (
    PROJECT_ROOT / "artifacts" / "lecture_003" / "transcript.json"
)

BACKUP_PATH = (
    PROJECT_ROOT
    / "artifacts"
    / "lecture_003"
    / "transcript_before_postprocessing.json"
)

SILENCE_THRESHOLD_MS = 500


def group_sentences(segments):
    sentences = []
    current_words = []
    sentence_number = 1

    def save_sentence():
        nonlocal sentence_number, current_words

        if not current_words:
            return

        text = " ".join(item["text"] for item in current_words)

        valid_starts = [
            item["start_ms"]
            for item in current_words
            if item["start_ms"] is not None
        ]

        valid_ends = [
            item["end_ms"]
            for item in current_words
            if item["end_ms"] is not None
        ]

        segment_ids = list(dict.fromkeys(
            item["segment_id"] for item in current_words
        ))

        if valid_starts and valid_ends:
            start_ms = min(valid_starts)
            end_ms = max(valid_ends)
        else:
            related_segments = [
                seg for seg in segments
                if seg["segment_id"] in segment_ids
            ]
            start_ms = min(seg["start_ms"] for seg in related_segments)
            end_ms = max(seg["end_ms"] for seg in related_segments)

        confidence_values = [
            item["confidence"]
            for item in current_words
            if item["confidence"] is not None
        ]

        sentence = {
            "sentence_id": f"sent_{sentence_number:04d}",
            "start_ms": start_ms,
            "end_ms": end_ms,
            "text": text,
            "segment_ids": segment_ids
        }

        if confidence_values:
            sentence["confidence"] = round(
                sum(confidence_values) / len(confidence_values), 4
            )

        sentences.append(sentence)
        sentence_number += 1
        current_words = []

    for segment in segments:
        words = segment.get("words", [])

        for word in words:
            token = word["text"].strip()

            if not token:
                continue

            current_words.append({
                "text": token,
                "start_ms": word.get("start_ms"),
                "end_ms": word.get("end_ms"),
                "confidence": word.get("confidence"),
                "segment_id": segment["segment_id"]
            })

            if re.search(r'[.!?]["\')\]]*$', token):
                save_sentence()

    save_sentence()

    return sentences


def build_speech_intervals(segments, duration_ms):
    intervals = []

    if not segments:
        return intervals

    ordered = sorted(
        segments,
        key=lambda item: item["start_ms"]
    )

    first_start = ordered[0]["start_ms"]

    if first_start > 0:
        intervals.append({
            "start_ms": 0,
            "end_ms": first_start,
            "kind": "silence"
        })

    speech_start = ordered[0]["start_ms"]
    speech_end = ordered[0]["end_ms"]

    for segment in ordered[1:]:
        next_start = segment["start_ms"]
        next_end = segment["end_ms"]

        gap = next_start - speech_end

        if gap <= SILENCE_THRESHOLD_MS:
            speech_end = max(speech_end, next_end)

        else:
            intervals.append({
                "start_ms": speech_start,
                "end_ms": speech_end,
                "kind": "speech"
            })

            intervals.append({
                "start_ms": speech_end,
                "end_ms": next_start,
                "kind": "silence"
            })

            speech_start = next_start
            speech_end = next_end

    intervals.append({
        "start_ms": speech_start,
        "end_ms": speech_end,
        "kind": "speech"
    })

    if duration_ms > speech_end:
        intervals.append({
            "start_ms": speech_end,
            "end_ms": duration_ms,
            "kind": "silence"
        })

    return intervals


def main():
    if not TRANSCRIPT_PATH.exists():
        raise FileNotFoundError(TRANSCRIPT_PATH)

    with TRANSCRIPT_PATH.open("r", encoding="utf-8") as file:
        transcript = json.load(file)

    # Keep the repaired transcript safe.
    shutil.copy2(TRANSCRIPT_PATH, BACKUP_PATH)

    segments = transcript["segments"]

    transcript["sentences"] = group_sentences(segments)

    transcript["speech_intervals"] = build_speech_intervals(
        segments,
        transcript["source_duration_ms"]
    )

    transcript["warnings"] = [
        warning
        for warning in transcript.get("warnings", [])
        if "Sentence grouping and speech interval detection are pending."
        not in warning
    ]

    transcript["warnings"].append(
        "Sentences were grouped using word-level punctuation heuristics."
    )

    transcript["warnings"].append(
        "Speech intervals were estimated from segment boundaries; "
        "gaps up to 500 ms were merged into speech intervals."
    )

    with TRANSCRIPT_PATH.open("w", encoding="utf-8") as file:
        json.dump(transcript, file, ensure_ascii=False, indent=2)

    print("Transcript post-processing completed!")
    print("Segments:", len(segments))
    print("Sentences:", len(transcript["sentences"]))
    print("Speech intervals:", len(transcript["speech_intervals"]))
    print("Backup:", BACKUP_PATH)


if __name__ == "__main__":
    main()