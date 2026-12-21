import json
from pathlib import Path
from statistics import mean


ROOT = Path(__file__).resolve().parent.parent

SENTENCES_PATH = (
    ROOT / "artifacts/lecture_001/sentence_quality_report_v2.json"
)

GAPS_PATH = (
    ROOT / "artifacts/lecture_001/sentence_gap_analysis.json"
)

LEXICAL_PATH = (
    ROOT / "artifacts/lecture_001/lexical_transition_analysis_v2.json"
)

OUTPUT_PATH = (
    ROOT / "artifacts/lecture_001/boundary_candidates_v1.json"
)

MAX_LEXICAL_DISTANCE_MS = 30000


def load_json(path):
    if not path.exists():
        raise FileNotFoundError(f"Missing file: {path}")

    return json.loads(path.read_text(encoding="utf-8"))


def percentile_ranks(values):
    sorted_values = sorted(values)

    if len(sorted_values) <= 1:
        return [0.0] * len(values)

    result = []

    for value in values:
        rank = sum(v <= value for v in sorted_values) - 1
        result.append(rank / (len(sorted_values) - 1))

    return result


def main():

    sentence_data = load_json(SENTENCES_PATH)
    gap_data = load_json(GAPS_PATH)
    lexical_data = load_json(LEXICAL_PATH)

    sentences = sentence_data["sentences"]
    windows = lexical_data["windows"]
    transitions = lexical_data["all_transitions"]

    print("Loaded:")
    print("Sentences:", len(sentences))
    print("Lexical windows:", len(windows))
    print("Lexical transitions:", len(transitions))

    # -------------------------------------------------
    # 1. Calculate temporal gaps directly from sentences
    # -------------------------------------------------

    gaps = []

    for i in range(len(sentences) - 1):

        previous = sentences[i]
        current = sentences[i + 1]

        if previous["end_ms"] is None or current["start_ms"] is None:
            continue

        gap_ms = current["start_ms"] - previous["end_ms"]

        if gap_ms < 0:
            continue

        boundary_ms = (
            previous["end_ms"] + current["start_ms"]
        ) // 2

        gaps.append({
            "after_sentence": previous["sentence_id"],
            "before_sentence": current["sentence_id"],
            "boundary_ms": boundary_ms,
            "gap_ms": gap_ms
        })

    # -------------------------------------------------
    # 2. Correct lexical transition boundary positions
    # -------------------------------------------------

    corrected_transitions = []

    for item in transitions:

        previous_index = item["previous_window"]
        current_index = item["current_window"]

        previous_window = windows[previous_index]
        current_window = windows[current_index]

        previous_center = (
            previous_window["start_ms"] +
            previous_window["end_ms"]
        ) / 2

        current_center = (
            current_window["start_ms"] +
            current_window["end_ms"]
        ) / 2

        corrected_boundary = int(
            (previous_center + current_center) / 2
        )

        corrected_transitions.append({
            "boundary_ms": corrected_boundary,
            "similarity": item["similarity"],
            "change_score": item["change_score"]
        })

    # -------------------------------------------------
    # 3. Associate each sentence gap with nearest
    #    lexical transition
    # -------------------------------------------------

    for gap in gaps:

        nearest = None
        nearest_distance = float("inf")

        for transition in corrected_transitions:

            distance = abs(
                gap["boundary_ms"] -
                transition["boundary_ms"]
            )

            if distance < nearest_distance:
                nearest_distance = distance
                nearest = transition

        if (
            nearest is not None
            and nearest_distance <= MAX_LEXICAL_DISTANCE_MS
        ):

            gap["lexical_change_score"] = nearest["change_score"]
            gap["lexical_similarity"] = nearest["similarity"]
            gap["lexical_distance_ms"] = nearest_distance

        else:

            gap["lexical_change_score"] = 0.0
            gap["lexical_similarity"] = None
            gap["lexical_distance_ms"] = None

    # -------------------------------------------------
    # 4. Normalize the two signals using percentile ranks
    # -------------------------------------------------

    gap_ranks = percentile_ranks([
        item["gap_ms"] for item in gaps
    ])

    lexical_ranks = percentile_ranks([
        item["lexical_change_score"] for item in gaps
    ])

    for i, gap in enumerate(gaps):

        gap["gap_percentile"] = gap_ranks[i]
        gap["lexical_percentile"] = lexical_ranks[i]

        gap["combined_score"] = (
            0.5 * gap["gap_percentile"] +
            0.5 * gap["lexical_percentile"]
        )

    # -------------------------------------------------
    # 5. Rank candidates
    # -------------------------------------------------

    ranked = sorted(
        gaps,
        key=lambda x: x["combined_score"],
        reverse=True
    )

    for rank, item in enumerate(ranked, start=1):
        item["rank"] = rank

    result = {
        "video_id": sentence_data.get("video_id"),
        "method": "temporal_gap_plus_lexical_change",
        "version": 1,
        "parameters": {
            "max_lexical_distance_ms": MAX_LEXICAL_DISTANCE_MS,
            "gap_weight": 0.5,
            "lexical_weight": 0.5
        },
        "source_counts": {
            "sentences": len(sentences),
            "temporal_gaps": len(gaps),
            "lexical_windows": len(windows),
            "lexical_transitions": len(transitions)
        },
        "gap_analysis_summary": gap_data.get("summary", {}),
        "candidate_count": len(ranked),
        "top_30_candidates": ranked[:30],
        "all_candidates": ranked
    }

    OUTPUT_PATH.write_text(
        json.dumps(result, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )

    print("\nBoundary candidate generation completed!")
    print("Candidates:", len(ranked))
    print("Output:", OUTPUT_PATH)

    print("\nTOP 15 CANDIDATES")
    print("=" * 75)

    for item in ranked[:15]:

        print(
            f'\nRank: {item["rank"]}'
            f'\nTime: {item["boundary_ms"] / 1000:.2f}s'
            f'\nGap: {item["gap_ms"]} ms'
            f'\nLexical change: {item["lexical_change_score"]:.4f}'
            f'\nCombined: {item["combined_score"]:.4f}'
        )


if __name__ == "__main__":
    main()