import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

annotation_path = ROOT / "evaluation/annotations/lecture_001.json"
plan_path = ROOT / "artifacts/lecture_001/edit_plan_from_annotation_v2.json"
output_path = ROOT / "evaluation/results/lecture_001_prerequisite_metrics.json"

annotation = json.loads(annotation_path.read_text(encoding="utf-8"))
plan = json.loads(plan_path.read_text(encoding="utf-8"))

concepts = annotation["important_concepts"]
clips = plan["clips"]


def normalize(text):
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def find_dependent_interval(required_before):
    target = normalize(required_before)

    matches = [
        concept for concept in concepts
        if normalize(concept["concept"]) == target
    ]

    if len(matches) == 1:
        concept = matches[0]
        return concept["start_ms"], concept["end_ms"]

    return None


def merged_duration(intervals):
    if not intervals:
        return 0

    intervals = sorted(intervals)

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


def classify(interval):
    start, end = interval
    duration = end - start

    if duration <= 0:
        return "not_evaluable"

    keep_intervals = []
    shorten_intervals = []

    for clip in clips:
        overlap_start = max(start, clip["start_ms"])
        overlap_end = min(end, clip["end_ms"])

        if overlap_start >= overlap_end:
            continue

        action = clip["operation"].upper()

        if action == "KEEP":
            keep_intervals.append((overlap_start, overlap_end))

        elif action == "SHORTEN":
            shorten_intervals.append((overlap_start, overlap_end))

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

for prerequisite in annotation["prerequisites"]:

    topic = prerequisite["topic"]
    required_before = prerequisite["required_before"]

    evidence_intervals = prerequisite.get("evidence_intervals", [])

    dependent_interval = find_dependent_interval(required_before)

    # No verified evidence or no matching dependent concept.
    if not evidence_intervals or dependent_interval is None:
        results.append({
            "prerequisite": topic,
            "dependent": required_before,
            "prerequisite_status": "not_evaluable",
            "dependent_status": (
                classify(dependent_interval)
                if dependent_interval else "not_evaluable"
            ),
            "result": "not_evaluable",
            "reason": (
                "Missing verified prerequisite evidence interval "
                "or dependent concept interval."
            )
        })
        continue

    prerequisite_statuses = [
        classify((item["start_ms"], item["end_ms"]))
        for item in evidence_intervals
    ]

    # All evidence intervals must be preserved to confirm the prerequisite.
    if all(s == "confirmed_keep" for s in prerequisite_statuses):
        prerequisite_status = "confirmed_keep"
    elif all(s in ("confirmed_keep", "uncertain_shorten")
             for s in prerequisite_statuses):
        prerequisite_status = "uncertain_shorten"
    else:
        prerequisite_status = "not_preserved"

    dependent_status = classify(dependent_interval)

    if prerequisite_status == "confirmed_keep" and dependent_status == "confirmed_keep":
        result = "no_violation_detected"

    elif prerequisite_status == "uncertain_shorten" and dependent_status == "confirmed_keep":
        result = "potential_violation"

    elif prerequisite_status == "not_preserved" and dependent_status == "confirmed_keep":
        result = "violation"

    else:
        result = "not_evaluable"

    results.append({
        "prerequisite": topic,
        "dependent": required_before,
        "evidence_intervals": evidence_intervals,
        "dependent_interval": {
            "start_ms": dependent_interval[0],
            "end_ms": dependent_interval[1]
        },
        "prerequisite_status": prerequisite_status,
        "dependent_status": dependent_status,
        "result": result
    })


evaluable = [
    item for item in results
    if item["result"] != "not_evaluable"
]

report = {
    "video_id": annotation["video_id"],
    "metric": "prerequisite_violations",
    "status": "partially_evaluated",
    "total_relationships": len(results),
    "evaluable_relationships": len(evaluable),
    "not_evaluable_relationships": len(results) - len(evaluable),
    "violations": sum(
        item["result"] == "violation" for item in evaluable
    ),
    "potential_violations": sum(
        item["result"] == "potential_violation" for item in evaluable
    ),
    "no_violations_detected": sum(
        item["result"] == "no_violation_detected" for item in evaluable
    ),
    "details": results,
    "note": (
        "Temporal preservation proxy only. Prerequisite evidence intervals "
        "are based on transcript review. SHORTEN intervals are uncertain "
        "because retained subintervals are not specified. This evaluator "
        "does not verify semantic preservation or actual learner knowledge."
    )
}

output_path.parent.mkdir(parents=True, exist_ok=True)

output_path.write_text(
    json.dumps(report, indent=2, ensure_ascii=False),
    encoding="utf-8"
)

print(json.dumps(report, indent=2, ensure_ascii=False))
print(f"\nSaved to: {output_path}")
