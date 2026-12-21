import json
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "evaluation" / "results"
ARTIFACTS = ROOT / "artifacts" / "lecture_001"

def load_json(path):
    if not path.exists():
        raise FileNotFoundError(f"Missing required file: {path}")
    return json.loads(path.read_text(encoding="utf-8"))

files = {
    "basic": RESULTS / "lecture_001_metrics.json",
    "midword": RESULTS / "lecture_001_midword_metrics.json",
    "locked": RESULTS / "lecture_001_locked_metrics.json",
    "concept": RESULTS / "lecture_001_concept_metrics.json",
    "prerequisite": RESULTS / "lecture_001_prerequisite_metrics.json",
    "boundary": ARTIFACTS / "boundary_quality_report.json",
    "edit_plan": ARTIFACTS / "edit_plan_from_annotation_v2.json",
    "probe": ARTIFACTS / "probe_report.json",
}

data = {name: load_json(path) for name, path in files.items()}

# Read the old boundary result only to document the discrepancy.
old_boundary_path = RESULTS / "lecture_001_boundary_metrics.json"
old_boundary = load_json(old_boundary_path) if old_boundary_path.exists() else None

summary = {
    "report_title": "Phase 1 Evaluation Summary",
    "video_id": "lecture_001",
    "evaluation_stage": "preliminary_partial_evaluation",
    "generated_at_utc": datetime.now(timezone.utc).isoformat(),
    "source_duration_ms": 3134369,
    "edit_plan_id": data["edit_plan"].get("plan_id"),
    "edit_plan_status": data["edit_plan"].get("plan_status"),
    "render_status": "not_rendered",
    "metrics": {
        "duration_error": data["basic"]["metrics"]["duration_error"],
        "decode_success": data["basic"]["metrics"]["decode_success"],
        "boundary_quality": {
            "status": data["boundary"].get("status"),
            "method": data["boundary"].get("method"),
            "evaluated_boundaries": data["boundary"].get("evaluated_boundaries"),
            "matched_boundaries": data["boundary"].get("matched_boundaries"),
            "unmatched_boundaries": data["boundary"].get("unmatched_boundaries"),
            "alignment_percent": data["boundary"].get("alignment_percent"),
            "mean_boundary_error_ms": data["boundary"].get("mean_boundary_error_ms"),
            "unknown_units": data["boundary"].get("unknown_units"),
        },
        "midword_cuts": data["midword"],
        "locked_content_retention": data["locked"],
        "concept_recall": data["concept"],
        "prerequisite_violations": data["prerequisite"],
    },
    "boundary_report_discrepancy": {
        "canonical_report": "artifacts/lecture_001/boundary_quality_report.json",
        "canonical_alignment_percent": data["boundary"].get("alignment_percent"),
        "older_report": "evaluation/results/lecture_001_boundary_metrics.json",
        "older_alignment_percent": (
            old_boundary.get("alignment_percent") if old_boundary else None
        ),
        "resolution": (
            "The artifact report is used because it evaluates teaching-unit "
            "transition alignment for the current edit plan. The older results "
            "file is retained as a historical result and is not used as the "
            "current boundary score."
        ),
    },
    "limitations": [
        "The target duration currently equals the original duration, so the 0% duration error does not demonstrate successful shortening.",
        "Decode success was checked on the source video, not on a rendered output.",
        "No final edited video has been rendered or evaluated.",
        "SHORTEN clips do not yet specify exact retained subintervals, so their concept coverage remains uncertain.",
        "Concept recall is based on temporal coverage and is not semantic verification.",
        "Locked-content retention is a temporal coverage proxy, not semantic verification.",
        "Prerequisite evaluation covers only relationships with sufficient timestamp evidence.",
        "Five prerequisite relationships were not evaluable.",
        "Boundary alignment measures temporal alignment with annotated teaching-unit transitions; it does not establish semantic boundary quality.",
        "No inter-annotator agreement has been measured.",
    ],
    "next_steps": [
        "Specify retained subintervals for SHORTEN clips.",
        "Define a realistic target duration for the edited video.",
        "Render the edited video.",
        "Evaluate the rendered output for duration, decoding, audio/video synchronization, and visual quality.",
        "Perform semantic verification of concept retention and locked content.",
        "Collect a second independent annotation to measure inter-annotator agreement.",
        "Investigate the five prerequisite relationships that currently lack sufficient evidence.",
    ],
}

# Save JSON report.
json_path = RESULTS / "phase1_evaluation_summary.json"
json_path.write_text(
    json.dumps(summary, indent=2, ensure_ascii=False),
    encoding="utf-8"
)

# Build Markdown report.
m = summary["metrics"]
b = m["boundary_quality"]
mw = m["midword_cuts"]
lc = m["locked_content_retention"]
cr = m["concept_recall"]
pr = m["prerequisite_violations"]
de = m["duration_error"]
ds = m["decode_success"]

lines = [
    "# Phase 1 Evaluation Summary",
    "",
    f"- Video ID: `{summary['video_id']}`",
    f"- Evaluation stage: `{summary['evaluation_stage']}`",
    f"- Edit plan: `{summary['edit_plan_id']}`",
    f"- Edit plan status: `{summary['edit_plan_status']}`",
    f"- Render status: `{summary['render_status']}`",
    f"- Source duration: {summary['source_duration_ms']} ms",
    "",
    "## 1. Evaluation Results",
    "",
    "### Duration",
    f"- Original duration: {de.get('actual_duration_ms')} ms",
    f"- Target duration: {de.get('target_duration_ms')} ms",
    f"- Duration error: {de.get('relative_error_percent')}%",
    "- Interpretation: This is not evidence of successful shortening because the target currently equals the original duration.",
    "",
    "### Decode Success",
    f"- Status: {ds.get('status')}",
    f"- Return code: {ds.get('return_code')}",
    "- Scope: Source video decoding only; rendered output has not been tested.",
    "",
    "### Boundary Quality",
    f"- Method: `{b.get('method')}`",
    f"- Evaluated boundaries: {b.get('evaluated_boundaries')}",
    f"- Matched boundaries: {b.get('matched_boundaries')}",
    f"- Unmatched boundaries: {b.get('unmatched_boundaries')}",
    f"- Alignment: {b.get('alignment_percent')}%",
    f"- Mean boundary error: {b.get('mean_boundary_error_ms')} ms",
    "",
    "### Midword Cuts",
    f"- Total cuts: {mw.get('total_cuts')}",
    f"- Midword cuts: {mw.get('midword_cuts')}",
    f"- Safe cuts: {mw.get('safe_cuts')}",
    f"- Midword cut rate: {mw.get('midword_cut_rate_percent')}%",
    "- Scope: Checks available word timestamps only.",
    "",
    "### Locked Content Retention",
    f"- Total locked segments: {lc.get('total_locked_segments')}",
    f"- Locked content retention: {lc.get('locked_content_retention_percent')}%",
    f"- Lost duration: {lc.get('lost_duration_ms')} ms",
    "- Interpretation: Temporal coverage proxy; not semantic verification.",
    "",
    "### Concept Recall",
    f"- Total concepts: {cr.get('total_concepts')}",
    f"- Importance-weighted confirmed coverage: {cr.get('importance_weighted_confirmed_coverage_percent')}%",
    "- SHORTEN intervals without specified retained subintervals are treated as uncertain.",
    "",
    "### Prerequisite Violations",
    f"- Total relationships: {pr.get('total_relationships')}",
    f"- Evaluable relationships: {pr.get('evaluable_relationships')}",
    f"- Not evaluable: {pr.get('not_evaluable_relationships')}",
    f"- Violations detected: {pr.get('violations')}",
    f"- Potential violations: {pr.get('potential_violations')}",
    "- No violations were detected among the evaluable relationships; this does not establish that all prerequisites are satisfied.",
    "",
    "## 2. Boundary Report Discrepancy",
    f"- Current artifact report alignment: {b.get('alignment_percent')}%",
    f"- Older results report alignment: {old_boundary.get('alignment_percent') if old_boundary else 'not available'}%",
    "- The current artifact report is used for this summary. The older result is treated as historical.",
    "",
    "## 3. Limitations",
]

for item in summary["limitations"]:
    lines.append(f"- {item}")

lines += ["", "## 4. Next Steps"]
for item in summary["next_steps"]:
    lines.append(f"- {item}")

lines += [
    "",
    "## 5. Overall Assessment",
    "",
    "Phase 1 has produced preliminary evaluation results for annotation-based edit planning. "
    "Boundary alignment, available-timestamp cut safety, locked-content temporal coverage, "
    "concept coverage, and a subset of prerequisite relationships have been evaluated. "
    "However, the project is not ready to claim successful video shortening or final editing "
    "quality because no final video has been rendered and evaluated.",
    "",
]

md_path = RESULTS / "phase1_evaluation_summary.md"
md_path.write_text("\n".join(lines), encoding="utf-8")

print("Phase 1 summary generated successfully!")
print(f"JSON: {json_path}")
print(f"Markdown: {md_path}")
