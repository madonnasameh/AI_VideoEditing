
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

TRANSCRIPT_PATH = (
    PROJECT_ROOT
    / "artifacts"
    / "lecture_002"
    / "transcript.json"
)


def main():
    with TRANSCRIPT_PATH.open("r", encoding="utf-8") as file:
        data = json.load(file)

    count = 0

    for i, segment in enumerate(data["segments"]):
        words = segment.get("words", [])

        for j, word in enumerate(words):

            if word["start_ms"] >= word["end_ms"]:
                count += 1

                previous_word = words[j - 1] if j > 0 else None
                next_word = words[j + 1] if j + 1 < len(words) else None

                print(f"\nSegment: {segment['segment_id']}")
                print(f"Segment text: {segment['text']}")
                print(f"Segment range: {segment['start_ms']} - {segment['end_ms']}")

                print("\nPrevious word:", previous_word)
                print("Invalid word:", word)
                print("Next word:", next_word)

                print("-" * 80)

    print(f"\nTotal invalid words: {count}")


if __name__ == "__main__":
    main()