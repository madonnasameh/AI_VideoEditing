import json
import re
import shutil
from pathlib import Path
from datetime import datetime, timezone

from deepmultilingualpunctuation import PunctuationModel


INPUT_PATH = Path("artifacts/lecture_003/transcript.json")
BACKUP_PATH = Path("artifacts/lecture_003/transcript_before_punctuation_restoration.json")
OUTPUT_PATH = Path("artifacts/lecture_003/transcript_punctuated_candidate.json")
AUDIT_PATH = Path("artifacts/lecture_003/punctuation_restoration_audit.json")


def remove_trailing_punctuation(text):
    return re.sub(r"[.,;:!?]+$", "", text)


def main():
    if not INPUT_PATH.exists():
        raise FileNotFoundError(INPUT_PATH)

    original_data = json.loads(INPUT_PATH.read_text(encoding="utf-8"))

    # Preserve the exact source transcript before processing.
    if not BACKUP_PATH.exists():
        shutil.copy2(INPUT_PATH, BACKUP_PATH)

    candidate = json.loads(json.dumps(original_data))

    print("Loading punctuation model...")
    model = PunctuationModel(
        model="Horizon-Labs/punctuation-restoration-small"
    )

    audit = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "model": "Horizon-Labs/punctuation-restoration-small",
        "source": str(INPUT_PATH),
        "candidate": str(OUTPUT_PATH),
        "backup": str(BACKUP_PATH),
        "segments_processed": 0,
        "segments_skipped": 0,
        "words_processed": 0,
        "punctuation_changes": 0,
        "skipped_segments": [],
        "changes": []
    }

    for original_segment, new_segment in zip(
        original_data["segments"], candidate["segments"]
    ):
        words = original_segment.get("words", [])

        if not words:
            audit["segments_skipped"] += 1
            audit["skipped_segments"].append({
                "segment_id": original_segment.get("segment_id"),
                "reason": "No word-level tokens"
            })
            continue

        original_tokens = [word["text"] for word in words]
        model_input = model.preprocess(" ".join(original_tokens))

        if len(model_input) != len(words):
            audit["segments_skipped"] += 1
            audit["skipped_segments"].append({
                "segment_id": original_segment.get("segment_id"),
                "reason": "Model input count does not match original word count"
            })
            continue

        predictions = model.predict(model_input)

        if len(predictions) != len(words):
            audit["segments_skipped"] += 1
            audit["skipped_segments"].append({
                "segment_id": original_segment.get("segment_id"),
                "reason": "Prediction count does not match original word count"
            })
            continue

        # Verify that the model preserved the exact token sequence.
        if [item[0] for item in predictions] != model_input:
            audit["segments_skipped"] += 1
            audit["skipped_segments"].append({
                "segment_id": original_segment.get("segment_id"),
                "reason": "Model token sequence mismatch"
            })
            continue

        segment_changes = []

        for word, prediction in zip(new_segment["words"], predictions):
            old_text = word["text"]
            predicted_token, label, score = prediction

            # Keep the original token and only apply a punctuation label.
            if label in {".", ",", "?", "!", ":", "-"}:
                base_text = remove_trailing_punctuation(old_text)
                new_text = base_text + label
            else:
                new_text = old_text

            if new_text != old_text:
                word["text"] = new_text
                audit["punctuation_changes"] += 1
                segment_changes.append({
                    "original": old_text,
                    "updated": new_text,
                    "model_label": str(label),
                    "model_confidence": float(score)
                })

            audit["words_processed"] += 1

        # Rebuild segment text from its updated word tokens.
        new_segment["text"] = " ".join(
            word["text"] for word in new_segment["words"]
        )

        audit["segments_processed"] += 1

        if segment_changes:
            audit["changes"].append({
                "segment_id": original_segment.get("segment_id"),
                "changes": segment_changes
            })

    OUTPUT_PATH.write_text(
        json.dumps(candidate, ensure_ascii=False, indent=4),
        encoding="utf-8"
    )

    AUDIT_PATH.write_text(
        json.dumps(audit, ensure_ascii=False, indent=4),
        encoding="utf-8"
    )

    print("\nPunctuation restoration candidate created!")
    print("Segments processed:", audit["segments_processed"])
    print("Segments skipped:", audit["segments_skipped"])
    print("Words processed:", audit["words_processed"])
    print("Punctuation changes:", audit["punctuation_changes"])
    print("Candidate:", OUTPUT_PATH.resolve())
    print("Backup:", BACKUP_PATH.resolve())
    print("Audit:", AUDIT_PATH.resolve())


if __name__ == "__main__":
    main()
