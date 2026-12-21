import json
from pathlib import Path
from statistics import mean

ANNOTATION_PATH = Path("evaluation/annotations/lecture_001.json")
PLAN_PATH = Path("artifacts/lecture_001/edit_plan_from_annotation_v2.json")

TOLERANCE_MS = 2000


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


annotation = load_json(ANNOTATION_PATH)
plan = load_json(PLAN_PATH)

units = {
    f"unit_{unit['unit_id']:03d}": unit
    for unit in annotation["teaching_units"]
}

clips = sorted(plan["clips"], key=lambda c: c["start_ms"])

results = []
unknown_units = []

previous_unit_id = None

for clip in clips:
    unit_ids = clip.get("teaching_unit_ids", [])

    if len(unit_ids) != 1:
        print(
            f"WARNING: {clip['clip_id']} has "
            f"{len(unit_ids)} teaching units."
        )
        continue

    current_unit_id = unit_ids[0]

    if current_unit_id not in units:
        unknown_units.append(current_unit_id)
        continue

    # The first clip start is an editorial opening cut, not a unit transition.
    if previous_unit_id is None:
        previous_unit_id = current_unit_id
        continue

    # Ignore internal cuts between clips belonging to the same unit.
    if current_unit_id == previous_unit_id:
        continue

    unit = units[current_unit_id]

    predicted_boundary = clip["start_ms"]
    reference_boundary = unit["start_ms"]

    error = abs(predicted_boundary - reference_boundary)

    results.append({
        "clip_id": clip["clip_id"],
        "unit_id": current_unit_id,
        "topic": unit["topic"],
        "predicted_ms": predicted_boundary,
        "reference_ms": reference_boundary,
        "error_ms": error,
        "matched": error <= TOLERANCE_MS
    })

    previous_unit_id = current_unit_id


matched = sum(item["matched"] for item in results)
total = len(results)

alignment = (matched / total * 100) if total else 0

errors = [item["error_ms"] for item in results]

report = {
    "status": "evaluated",
    "plan_id": plan.get("plan_id"),
    "method": "teaching_unit_transition_alignment",
    "tolerance_ms": TOLERANCE_MS,
    "evaluated_boundaries": total,
    "matched_boundaries": matched,
    "unmatched_boundaries": total - matched,
    "alignment_percent": round(alignment, 2),
    "mean_boundary_error_ms": round(mean(errors), 2) if errors else 0,
    "unknown_units": unknown_units,
    "details": results
}

output_path = Path("artifacts/lecture_001/boundary_quality_report.json")
output_path.parent.mkdir(parents=True, exist_ok=True)
output_path.write_text(
    json.dumps(report, indent=2, ensure_ascii=False),
    encoding="utf-8"
)

print("BOUNDARY QUALITY EVALUATION")
print("-" * 45)
print("Evaluated boundaries:", total)
print("Matched boundaries:", matched)
print("Unmatched boundaries:", total - matched)
print("Alignment:", f"{alignment:.2f}%")
print("Mean boundary error:", report["mean_boundary_error_ms"], "ms")

print("\nDETAILS:")
for item in results:
    status = "PASS" if item["matched"] else "FAIL"
    print(
        f"{status} | {item['clip_id']} | "
        f"{item['topic']} | "
        f"Error: {item['error_ms']} ms"
    )

if unknown_units:
    print("\nUnknown units:", unknown_units)

print("\nReport saved to:", output_path)
