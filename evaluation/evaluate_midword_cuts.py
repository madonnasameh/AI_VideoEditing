import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

TRANSCRIPT_PATH = PROJECT_ROOT / "artifacts/lecture_001/transcript.json"

PLAN_PATH = PROJECT_ROOT / "artifacts/lecture_001/edit_plan_from_annotation_v2.json"

OUTPUT_PATH = PROJECT_ROOT / "evaluation/results/lecture_001_midword_metrics.json"


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def evaluate_midword_cuts():
    transcript = load_json(TRANSCRIPT_PATH)
    plan = load_json(PLAN_PATH)

    words = []

    for segment in transcript["segments"]:
        for word in segment.get("words", []):
            start = word.get("start_ms")
            end = word.get("end_ms")

            if start is not None and end is not None and end > start:
                words.append({
                    "text": word["text"],
                    "start_ms": start,
                    "end_ms": end
                })

    boundaries = set()

    for clip in plan["clips"]:
        boundaries.add(clip["start_ms"])
        boundaries.add(clip["end_ms"])

    source_duration = plan["source_duration_ms"]

    cuts = sorted(
        boundary for boundary in boundaries
        if 0 < boundary < source_duration
    )

    midword_cuts = []

    for cut in cuts:
        for word in words:
            if word["start_ms"] < cut < word["end_ms"]:
                midword_cuts.append({
                    "cut_ms": cut,
                    "word": word["text"],
                    "word_start_ms": word["start_ms"],
                    "word_end_ms": word["end_ms"]
                })
                break

    total_cuts = len(cuts)
    bad_cuts = len(midword_cuts)

    rate = (
        (bad_cuts / total_cuts) * 100
        if total_cuts > 0 else None
    )

    return {
        "status": "evaluated",
        "plan_id": plan["plan_id"],
        "total_clips": len(plan["clips"]),
        "total_cuts": total_cuts,
        "midword_cuts": bad_cuts,
        "safe_cuts": total_cuts - bad_cuts,
        "midword_cut_rate_percent": round(rate, 2) if rate is not None else None,
        "details": midword_cuts
    }


def main():
    result = evaluate_midword_cuts()

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)

    OUTPUT_PATH.write_text(
        json.dumps(result, indent=4, ensure_ascii=False),
        encoding="utf-8"
    )

    print(json.dumps(result, indent=4, ensure_ascii=False))
    print("\nSaved to:", OUTPUT_PATH)


if __name__ == "__main__":
    main()