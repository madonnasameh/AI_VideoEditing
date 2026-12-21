import json
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent

TRANSCRIPT_PATH = (
    PROJECT_ROOT
    / "artifacts"
    / "lecture_001"
    / "transcript.json"
)


def main():
    with TRANSCRIPT_PATH.open("r", encoding="utf-8") as file:
        transcript = json.load(file)

    duration = transcript["source_duration_ms"]
    segments = transcript["segments"]

    errors = []
    warnings = []

    unavailable_word_timings = 0
    checked_word_timings = 0

    previous_start = -1

    for segment_index, segment in enumerate(segments):

        segment_start = segment["start_ms"]
        segment_end = segment["end_ms"]

        if segment_start >= segment_end:
            errors.append(
                f"Segment {segment_index}: invalid time range"
            )

        if segment_start < previous_start:
            errors.append(
                f"Segment {segment_index}: segments are not ordered"
            )

        if segment_end > duration:
            errors.append(
                f"Segment {segment_index}: exceeds video duration"
            )

        previous_start = segment_start

        previous_word_start = segment_start

        for word_index, word in enumerate(segment.get("words", [])):

            word_start = word["start_ms"]
            word_end = word["end_ms"]

            # Both timestamps are unavailable.
            if word_start is None and word_end is None:
                unavailable_word_timings += 1
                continue

            # Only one timestamp is unavailable.
            if word_start is None or word_end is None:
                errors.append(
                    f"Segment {segment_index}, word {word_index}: "
                    "incomplete timestamp pair"
                )
                continue

            checked_word_timings += 1

            if word_start >= word_end:
                errors.append(
                    f"Segment {segment_index}, word {word_index}: invalid range"
                )

            if word_start < segment_start or word_end > segment_end:
                errors.append(
                    f"Segment {segment_index}, word {word_index}: outside segment"
                )

            if word_start < previous_word_start:
                errors.append(
                    f"Segment {segment_index}, word {word_index}: words are not ordered"
                )

            if word_end > duration:
                errors.append(
                    f"Segment {segment_index}, word {word_index}: exceeds video duration"
                )

            previous_word_start = word_start

    print("Timestamp validation completed!")
    print("Segments checked:", len(segments))
    print("Duration (ms):", duration)
    print("Words with valid timestamps checked:", checked_word_timings)
    print("Words with unavailable timestamps:", unavailable_word_timings)
    print("Errors:", len(errors))

    for error in errors[:30]:
        print("ERROR:", error)

    if warnings:
        print("Warnings:", len(warnings))
        for warning in warnings:
            print("WARNING:", warning)

    if not errors:
        print("All available timestamp checks passed!")


if __name__ == "__main__":
    main()