import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CANDIDATES_PATH = (
    ROOT / "artifacts/lecture_001/boundary_candidates_v1.json"
)

SENTENCES_PATH = (
    ROOT / "artifacts/lecture_001/sentence_quality_report_v2.json"
)

candidates = json.loads(
    CANDIDATES_PATH.read_text(encoding="utf-8")
)

sentence_data = json.loads(
    SENTENCES_PATH.read_text(encoding="utf-8")
)

sentences = sentence_data["sentences"]

sentence_map = {
    sentence["sentence_id"]: sentence
    for sentence in sentences
}

print("TOP 20 CANDIDATE CONTEXTS")
print("=" * 100)

for candidate in candidates["all_candidates"][:20]:

    previous_id = candidate["after_sentence"]
    current_id = candidate["before_sentence"]

    previous = sentence_map[previous_id]
    current = sentence_map[current_id]

    print(f'\nRank: {candidate["rank"]}')
    print(f'Time: {candidate["boundary_ms"] / 1000:.2f}s')
    print(f'Gap: {candidate["gap_ms"]} ms')

    print(
        f'Lexical change: '
        f'{candidate["lexical_change_score"]:.4f}'
    )

    print(
        f'Lexical similarity: '
        f'{candidate["lexical_similarity"]}'
    )

    print(
        f'Lexical distance: '
        f'{candidate["lexical_distance_ms"]} ms'
    )

    print(
        f'Combined score: '
        f'{candidate["combined_score"]:.4f}'
    )

    print("\nPrevious sentence:")
    print(previous["text"])

    print("\nNext sentence:")
    print(current["text"])

    print("-" * 100)