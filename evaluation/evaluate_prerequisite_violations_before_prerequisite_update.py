import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

annotation_path = ROOT / "evaluation/annotations/lecture_001.json"
plan_path = ROOT / "artifacts/lecture_001/edit_plan_from_annotation_v2.json"
output_path = ROOT / "evaluation/results/lecture_001_prerequisite_metrics.json"

annotation = json.loads(annotation_path.read_text(encoding="utf-8"))
plan = json.loads(plan_path.read_text(encoding="utf-8"))

concepts = annotation["important_concepts"]
clips = plan["clips"]

# Explicit mapping: prerequisite concept -> dependent concept
relationships = [
    {
        "prerequisite": "Linear Combinations",
        "dependent": "Column Space",
        "prerequisite_interval": (356710, 553040),
        "dependent_interval": (553040, 694280)
    },
    {
        "prerequisite": "Independent Columns and Column-Space Basis",
        "dependent": "A = CR Factorization",
        "prerequisite_interval": (1082690, 1264140),
        "dependent_interval": (1264140, 1576400)
    },
    {
        "prerequisite": "Matrix Multiplication",
        "dependent": "Outer Products",
        "prerequisite_interval": (2740620, 2798130),
        "dependent_interval": (2798130, 2989300)
    }
]

def overlaps(a, b):
    return max(a[0], b[0]) < min(a[1], b[1])

def classify(interval):
    start, end = interval
    duration = end - start

    keep_intervals = []
    shorten_intervals = []

    for clip in clips:
        clip_start = clip["start_ms"]
        clip_end = clip["end_ms"]

        overlap_start = max(start, clip_start)
        overlap_end = min(end, clip_end)

        if overlap_start < overlap_end:
            action = clip["operation"].upper()

            if action == "KEEP":
                keep_intervals.append((overlap_start, overlap_end))
            elif action == "SHORTEN":
                shorten_intervals.append((overlap_start, overlap_end))

    def merged_duration(intervals):
        if not intervals:
            return 0

        intervals.sort()
        total = 0
        current_start, current_end = intervals[0]

        for next_start, next_end in intervals[1:]:
            if next_start <= current_end:
                current_end = max(current_end, next_end)
            else:
                total += current_end - current_start
                current_start, current_end = next_start, next_end

        total += current_end - current_start
        return total

    keep_ms = merged_duration(keep_intervals)
    all_ms = merged_duration(keep_intervals + shorten_intervals)

    keep_ratio = keep_ms / duration
    total_ratio = all_ms / duration

    if keep_ratio >= 0.95:
        return "confirmed_keep"

    if total_ratio >= 0.95:
        return "uncertain_shorten"

    return "not_preserved"
results = []

for relation in relationships:
    pre_status = classify(relation["prerequisite_interval"])
    dep_status = classify(relation["dependent_interval"])

    if pre_status == "confirmed_keep" and dep_status == "confirmed_keep":
        status = "no_violation_detected"
    elif pre_status == "uncertain_shorten" and dep_status == "confirmed_keep":
        status = "potential_violation"
    elif pre_status == "not_preserved" and dep_status == "confirmed_keep":
        status = "violation"
    else:
        status = "not_evaluable"

    results.append({
        "prerequisite": relation["prerequisite"],
        "dependent": relation["dependent"],
        "prerequisite_status": pre_status,
        "dependent_status": dep_status,
        "result": status
    })

evaluable = [
    item for item in results
    if item["result"] != "not_evaluable"
]

violations = sum(
    item["result"] == "violation"
    for item in evaluable
)

report = {
    "video_id": annotation["video_id"],
    "metric": "prerequisite_violations",
    "status": "evaluated",
    "total_relationships": len(relationships),
    "evaluable_relationships": len(evaluable),
    "violations": violations,
    "potential_violations": sum(
        item["result"] == "potential_violation"
        for item in evaluable
    ),
    "no_violations_detected": sum(
        item["result"] == "no_violation_detected"
        for item in evaluable
    ),
    "details": results,
    "note": (
        "Temporal preservation proxy only. SHORTEN intervals are uncertain "
        "because retained subintervals are not specified. This does not "
        "verify semantic preservation."
    )
}

output_path.parent.mkdir(parents=True, exist_ok=True)
output_path.write_text(
    json.dumps(report, indent=2, ensure_ascii=False),
    encoding="utf-8"
)

print(json.dumps(report, indent=2, ensure_ascii=False))
print(f"\nSaved to: {output_path}")
