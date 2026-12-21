import json
import statistics
from pathlib import Path

INPUT = Path("artifacts/lecture_001/sentence_quality_report_v2.json")
OUTPUT = Path("artifacts/lecture_001/sentence_gap_analysis.json")

data = json.loads(INPUT.read_text(encoding="utf-8"))
sentences = data["sentences"]

gaps = []

for previous, current in zip(sentences, sentences[1:]):
    if previous["end_ms"] is None or current["start_ms"] is None:
        continue

    gap_ms = current["start_ms"] - previous["end_ms"]

    gaps.append({
        "previous_sentence_id": previous["sentence_id"],
        "current_sentence_id": current["sentence_id"],
        "previous_text": previous["text"],
        "current_text": current["text"],
        "previous_end_ms": previous["end_ms"],
        "current_start_ms": current["start_ms"],
        "gap_ms": gap_ms
    })

thresholds = [500, 1000, 2000, 3000, 5000]

summary = {
    "total_gaps": len(gaps),
    "negative_gaps": sum(g["gap_ms"] < 0 for g in gaps),
    "median_gap_ms": statistics.median(g["gap_ms"] for g in gaps),
    "mean_gap_ms": round(statistics.mean(g["gap_ms"] for g in gaps), 2),
    "threshold_counts": {
        str(t): sum(g["gap_ms"] >= t for g in gaps)
        for t in thresholds
    }
}

large_gaps = sorted(
    [g for g in gaps if g["gap_ms"] >= 1000],
    key=lambda x: x["gap_ms"],
    reverse=True
)

result = {
    "video_id": data["video_id"],
    "method": "sentence_gap_analysis_v1",
    "summary": summary,
    "largest_gaps": large_gaps[:50],
    "all_gaps": gaps
}

OUTPUT.write_text(
    json.dumps(result, indent=2, ensure_ascii=False),
    encoding="utf-8"
)

print("Sentence gap analysis completed!")
print(json.dumps(summary, indent=2))
print("Largest gaps:", len(result["largest_gaps"]))
print("Output:", OUTPUT)