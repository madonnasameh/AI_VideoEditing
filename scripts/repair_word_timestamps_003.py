import json
import shutil
from pathlib import Path
from datetime import datetime, timezone


PROJECT_ROOT = Path(__file__).resolve().parent.parent

TRANSCRIPT_PATH = (
    PROJECT_ROOT
    / "artifacts"
    / "lecture_003"
    / "transcript.json"
)

BACKUP_PATH = TRANSCRIPT_PATH.with_name(
    "transcript_before_timing_repair.json"
)

AUDIT_PATH = TRANSCRIPT_PATH.with_name(
    "word_timing_repairs.json"
)


def main():
    with TRANSCRIPT_PATH.open("r", encoding="utf-8") as file:
        transcript = json.load(file)

    # Preserve the original transcript before modifying it.
    if not BACKUP_PATH.exists():
        shutil.copy2(TRANSCRIPT_PATH, BACKUP_PATH)

    repairs = []

    for segment_index, segment in enumerate(transcript["segments"]):

        for word_index, word in enumerate(segment.get("words", [])):

            start_ms = word["start_ms"]
            end_ms = word["end_ms"]

            if start_ms >= end_ms:

                repairs.append({
                    "segment_id": segment["segment_id"],
                    "segment_index": segment_index,
                    "word_index": word_index,
                    "text": word["text"],
                    "original_start_ms": start_ms,
                    "original_end_ms": end_ms,
                    "reason": "Invalid zero-duration or reversed word timing",
                    "action": "Set both timestamps to null"
                })

                word["start_ms"] = None
                word["end_ms"] = None

    if repairs:
        warning = (
            f"{len(repairs)} word timestamps were marked unavailable "
            "because their original timing intervals were invalid."
        )

        if warning not in transcript.get("warnings", []):
            transcript.setdefault("warnings", []).append(warning)

    with TRANSCRIPT_PATH.open("w", encoding="utf-8") as file:
        json.dump(
            transcript,
            file,
            ensure_ascii=False,
            indent=2
        )

    audit = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "transcript_file": str(TRANSCRIPT_PATH),
        "repair_count": len(repairs),
        "repairs": repairs
    }

    with AUDIT_PATH.open("w", encoding="utf-8") as file:
        json.dump(
            audit,
            file,
            ensure_ascii=False,
            indent=2
        )

    print("Word timestamp repair completed!")
    print("Repaired words:", len(repairs))
    print("Backup:", BACKUP_PATH)
    print("Audit log:", AUDIT_PATH)


if __name__ == "__main__":
    main()