import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

ANNOTATION_PATH = ROOT / "evaluation/annotations/lecture_001.json"
PLAN_PATH = ROOT / "artifacts/lecture_001/edit_plan_from_annotation_v2.json"
OUTPUT_PATH = ROOT / "evaluation/results/lecture_001_locked_metrics.json"


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def calculate_covered_duration(start, end, intervals):
    overlapping = []

    for clip_start, clip_end in intervals:
        overlap_start = max(start, clip_start)
        overlap_end = min(end, clip_end)

        if overlap_end > overlap_start:
            overlapping.append((overlap_start, overlap_end))

    overlapping.sort()

    merged = []

    for a, b in overlapping:
        if not merged or a > merged[-1][1]:
            merged.append([a, b])
        else:
            merged[-1][1] = max(merged[-1][1], b)

    return sum(b - a for a, b in merged)


def evaluate_locked_content():
    annotation = load_json(ANNOTATION_PATH)
    plan = load_json(PLAN_PATH)

    locked_segments = annotation["must_keep_segments"]

    clip_intervals = [
        (clip["start_ms"], clip["end_ms"])
        for clip in plan["clips"]
    ]

    total_locked_duration = 0
    preserved_duration = 0
    details = []

    for index, locked in enumerate(locked_segments, start=1):
        start = locked["start_ms"]
        end = locked["end_ms"]
        duration = end - start

        preserved = calculate_covered_duration(
            start,
            end,
            clip_intervals
        )

        total_locked_duration += duration
        preserved_duration += preserved

        details.append({
            "segment": index,
            "locked_duration_ms": duration,
            "preserved_duration_ms": preserved,
            "lost_duration_ms": duration - preserved,
            "retention_percent": round(
                preserved / duration * 100, 2
            ) if duration > 0 else None
        })

    retention = (
        preserved_duration / total_locked_duration * 100
        if total_locked_duration > 0 else None
    )

    return {
        "status": "evaluated",
        "plan_id": plan["plan_id"],
        "total_locked_segments": len(locked_segments),
        "total_locked_duration_ms": total_locked_duration,
        "preserved_duration_ms": preserved_duration,
        "lost_duration_ms": total_locked_duration - preserved_duration,
        "locked_content_retention_percent": round(retention, 2)
        if retention is not None else None,
        "details": details,
        "note": "Temporal coverage estimate based on retained clip intervals; it does not verify semantic content."
    }


def main():
    result = evaluate_locked_content()

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)

    OUTPUT_PATH.write_text(
        json.dumps(result, indent=4, ensure_ascii=False),
        encoding="utf-8"
    )

    print(json.dumps(result, indent=4, ensure_ascii=False))
    print("\nSaved to:", OUTPUT_PATH)


if __name__ == "__main__":
    main()
