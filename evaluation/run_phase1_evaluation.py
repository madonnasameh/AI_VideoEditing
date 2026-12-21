import json
import subprocess
import sys
import time
from pathlib import Path
from datetime import datetime, timezone


ROOT = Path(__file__).resolve().parent.parent
EVALUATION_DIR = ROOT / "evaluation"
RESULTS_DIR = EVALUATION_DIR / "results"

STEPS = [
    {
        "name": "Duration and Decode",
        "script": "evaluate_lecture_001.py",
        "outputs": [
            "evaluation/results/lecture_001_metrics.json"
        ]
    },
    {
        "name": "Mid-word Cuts",
        "script": "evaluate_midword_cuts.py",
        "outputs": [
            "evaluation/results/lecture_001_midword_metrics.json"
        ]
    },
    {
        "name": "Locked Content",
        "script": "evaluate_locked_content.py",
        "outputs": [
            "evaluation/results/lecture_001_locked_metrics.json"
        ]
    },
    {
        "name": "Concept Recall",
        "script": "evaluate_concept_recall.py",
        "outputs": [
            "evaluation/results/lecture_001_concept_metrics.json"
        ]
    },
    {
        "name": "Prerequisite Violations",
        "script": "evaluate_prerequisite_violations.py",
        "outputs": [
            "evaluation/results/lecture_001_prerequisite_metrics.json"
        ]
    },
    {
        "name": "Boundary Quality",
        "script": "evaluate_boundary_quality.py",
        "outputs": [
            "artifacts/lecture_001/boundary_quality_report.json"
        ]
    },
    {
        "name": "Phase 1 Summary",
        "script": "generate_phase1_summary.py",
        "outputs": [
            "evaluation/results/phase1_evaluation_summary.json",
            "evaluation/results/phase1_evaluation_summary.md"
        ]
    }
]


def run_step(step):
    script_path = EVALUATION_DIR / step["script"]

    print("\n" + "=" * 65)
    print("RUNNING:", step["name"])
    print("=" * 65)

    if not script_path.exists():
        return {
            "name": step["name"],
            "status": "failed",
            "reason": f"Script not found: {script_path}"
        }

    previous_times = {}

    for output in step["outputs"]:
        path = ROOT / output
        previous_times[output] = (
            path.stat().st_mtime_ns if path.exists() else None
        )

    start_time = time.time_ns()

    try:
        result = subprocess.run(
            [sys.executable, str(script_path)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600
        )

        print(result.stdout)

        if result.returncode != 0:
            print("ERROR:")
            print(result.stderr)

            return {
                "name": step["name"],
                "status": "failed",
                "return_code": result.returncode,
                "stderr": result.stderr[-3000:]
            }

        missing = []
        unchanged = []

        for output in step["outputs"]:
            path = ROOT / output

            if not path.exists():
                missing.append(output)
                continue

            previous = previous_times[output]

            if previous is not None and path.stat().st_mtime_ns <= previous:
                unchanged.append(output)

            elif previous is None and path.stat().st_mtime_ns < start_time:
                unchanged.append(output)

        if missing or unchanged:
            return {
                "name": step["name"],
                "status": "failed",
                "reason": "Output validation failed",
                "missing_outputs": missing,
                "unchanged_outputs": unchanged
            }

        return {
            "name": step["name"],
            "status": "passed",
            "outputs": step["outputs"]
        }

    except subprocess.TimeoutExpired:
        return {
            "name": step["name"],
            "status": "failed",
            "reason": "Execution timed out"
        }

    except Exception as error:
        return {
            "name": step["name"],
            "status": "failed",
            "reason": str(error)
        }


def main():
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    started_at = datetime.now(timezone.utc).isoformat()

    print("=" * 65)
    print("PHASE 1 EVALUATION HARNESS")
    print("=" * 65)

    results = []

    for step in STEPS:
        result = run_step(step)
        results.append(result)

        if result["status"] != "passed":
            print("\nEvaluation stopped because a step failed.")
            break

    passed = sum(r["status"] == "passed" for r in results)
    failed = sum(r["status"] == "failed" for r in results)

    report = {
        "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "overall_status": "passed" if failed == 0 and passed == len(STEPS) else "failed",
        "total_steps": len(STEPS),
        "passed_steps": passed,
        "failed_steps": failed,
        "steps": results
    }

    report_path = RESULTS_DIR / "phase1_runner_report.json"

    report_path.write_text(
        json.dumps(report, indent=4, ensure_ascii=False),
        encoding="utf-8"
    )

    print("\n" + "=" * 65)
    print("FINAL RESULT")
    print("=" * 65)
    print("Status:", report["overall_status"])
    print("Passed:", passed)
    print("Failed:", failed)
    print("Report:", report_path)

    if failed or passed != len(STEPS):
        sys.exit(1)


if __name__ == "__main__":
    main()
