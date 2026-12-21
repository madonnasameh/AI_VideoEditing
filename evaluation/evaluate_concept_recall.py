import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

ANNOTATION_PATH = ROOT / "evaluation/annotations/lecture_001.json"
PLAN_PATH = ROOT / "artifacts/lecture_001/edit_plan_from_annotation_v2.json"
OUTPUT_PATH = ROOT / "evaluation/results/lecture_001_concept_metrics.json"


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def merge_intervals(intervals):
    if not intervals:
        return []

    intervals = sorted(intervals)
    merged = [list(intervals[0])]

    for start, end in intervals[1:]:
        if start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])

    return merged


def covered_duration(start, end, clips):
    intervals = []

    for clip in clips:
        left = max(start, clip["start_ms"])
        right = min(end, clip["end_ms"])

        if right > left:
            intervals.append((left, right))

    merged = merge_intervals(intervals)

    return sum(right - left for left, right in merged)


def evaluate():
    annotation = load_json(ANNOTATION_PATH)
    plan = load_json(PLAN_PATH)

    concepts = annotation["important_concepts"]
    clips = plan["clips"]

    keep_clips = [
    c for c in clips
    if c["operation"] == "KEEP"
]

    shorten_clips = [
    c for c in clips
    if c["operation"] == "SHORTEN"
]

    details = []
    total_weighted_confirmed = 0
    total_importance = 0

    for concept in concepts:
        start = concept["start_ms"]
        end = concept["end_ms"]
        duration = end - start
        importance = concept["importance"]

        confirmed = covered_duration(start, end, keep_clips)

        potential = covered_duration(
            start, end, keep_clips + shorten_clips
        )

        uncertain = max(0, potential - confirmed)
        uncovered = max(0, duration - potential)

        details.append({
            "concept": concept["concept"],
            "importance": importance,
            "duration_ms": duration,
            "confirmed_keep_ms": confirmed,
            "shorten_uncertain_ms": uncertain,
            "uncovered_ms": uncovered,
            "confirmed_coverage_percent": round(
                confirmed / duration * 100, 2
            ),
            "potential_coverage_percent": round(
                potential / duration * 100, 2
            )
        })

        total_weighted_confirmed += (
            confirmed / duration * 100
        ) * importance

        total_importance += importance

    return {
        "status": "evaluated",
        "total_concepts": len(concepts),
        "importance_weighted_confirmed_coverage_percent": round(
            total_weighted_confirmed / total_importance, 2
        ) if total_importance else None,
        "details": details,
        "note": (
            "KEEP is treated as confirmed temporal coverage. "
            "SHORTEN is uncertain because retained subintervals "
            "are not specified. This is not semantic verification."
        )
    }


def main():
    result = evaluate()

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(
        json.dumps(result, indent=4, ensure_ascii=False),
        encoding="utf-8"
    )

    print(json.dumps(result, indent=4, ensure_ascii=False))
    print("\nSaved to:", OUTPUT_PATH)


if __name__ == "__main__":
    main()