import json
import re
from pathlib import Path

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity


ROOT = Path(__file__).resolve().parent.parent

INPUT_PATH = (
    ROOT / "artifacts/lecture_001/sentence_quality_report_v2.json"
)

OUTPUT_PATH = (
    ROOT / "artifacts/lecture_001/boundary_context_analysis.json"
)

CONTEXT_SIZE = 8


def normalize_text(text):
    text = text.lower()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return " ".join(text.split())


def main():

    data = json.loads(INPUT_PATH.read_text(encoding="utf-8"))
    sentences = data["sentences"]

    results = []

    for i in range(1, len(sentences)):

        previous = sentences[i - CONTEXT_SIZE:i]
        current = sentences[i:i + CONTEXT_SIZE]

        if len(previous) < CONTEXT_SIZE:
            continue

        if len(current) < CONTEXT_SIZE:
            continue

        previous_text = " ".join(
            normalize_text(s["text"]) for s in previous
        )

        current_text = " ".join(
            normalize_text(s["text"]) for s in current
        )

        vectorizer = TfidfVectorizer(
            stop_words="english",
            ngram_range=(1, 2)
        )

        matrix = vectorizer.fit_transform([
            previous_text,
            current_text
        ])

        similarity = float(
            cosine_similarity(matrix[0:1], matrix[1:2])[0][0]
        )

        previous_sentence = sentences[i - 1]
        current_sentence = sentences[i]

        if (
            previous_sentence["end_ms"] is None
            or current_sentence["start_ms"] is None
        ):
            continue

        boundary_ms = (
            previous_sentence["end_ms"]
            + current_sentence["start_ms"]
        ) // 2

        gap_ms = (
            current_sentence["start_ms"]
            - previous_sentence["end_ms"]
        )

        if gap_ms < 0:
            continue

        results.append({
            "after_sentence": previous_sentence["sentence_id"],
            "before_sentence": current_sentence["sentence_id"],
            "boundary_ms": boundary_ms,
            "gap_ms": gap_ms,
            "similarity": similarity,
            "change_score": 1.0 - similarity,
            "previous_context": previous_text,
            "current_context": current_text
        })

    output = {
        "video_id": data.get("video_id"),
        "method": "non_overlapping_boundary_context",
        "context_size": CONTEXT_SIZE,
        "boundary_count": len(results),
        "boundaries": results
    }

    OUTPUT_PATH.write_text(
        json.dumps(output, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )

    print("Boundary context analysis completed!")
    print("Boundaries:", len(results))
    print("Output:", OUTPUT_PATH)

    ranked = sorted(
        results,
        key=lambda x: x["change_score"],
        reverse=True
    )

    print("\nTOP 15 LEXICAL CHANGES")
    print("=" * 75)

    for item in ranked[:15]:

        print(f'\nTime: {item["boundary_ms"] / 1000:.2f}s')
        print(f'Gap: {item["gap_ms"]} ms')
        print(f'Similarity: {item["similarity"]:.4f}')
        print(f'Change: {item["change_score"]:.4f}')

        print("\nPrevious context:")
        print(item["previous_context"][:400])

        print("\nNext context:")
        print(item["current_context"][:400])

        print("-" * 75)


if __name__ == "__main__":
    main()