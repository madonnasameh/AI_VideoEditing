import json
import subprocess
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent

VIDEO_PATH = PROJECT_ROOT / "evaluation/datasets/Lec01/video.mp4"

PROBE_PATH = PROJECT_ROOT / "artifacts/lecture_001/probe_report.json"

PLAN_PATH = PROJECT_ROOT / "artifacts/lecture_001/edit_plan_from_annotation_v2.json"
OUTPUT_PATH = PROJECT_ROOT / "evaluation/results/lecture_001_metrics.json"


def load_json(path):
    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


def evaluate_duration():
    probe = load_json(PROBE_PATH)
    plan = load_json(PLAN_PATH)

    actual_duration = probe["format"]["duration_ms"]
    target_duration = plan.get("target_duration_ms")

    if target_duration is None or target_duration <= 0:
        return {
            "status": "not_evaluable",
            "actual_duration_ms": actual_duration,
            "target_duration_ms": target_duration,
            "absolute_error_ms": None,
            "relative_error_percent": None,
            "reason": "Target duration is missing or invalid."
        }

    absolute_error = abs(actual_duration - target_duration)

    relative_error = (
        absolute_error / target_duration
    ) * 100

    return {
        "status": "evaluated",
        "actual_duration_ms": actual_duration,
        "target_duration_ms": target_duration,
        "absolute_error_ms": absolute_error,
        "relative_error_percent": round(relative_error, 2)
    }


def evaluate_decode():
    if not VIDEO_PATH.exists():
        return {
            "status": "failed",
            "reason": "Video file not found."
        }

    command = [
        "ffmpeg",
        "-v", "error",
        "-i", str(VIDEO_PATH),
        "-f", "null",
        "-"
    ]

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=600
        )

        return {
            "status": "passed" if result.returncode == 0 else "failed",
            "return_code": result.returncode,
            "errors": result.stderr.strip().splitlines()
        }

    except FileNotFoundError:
        return {
            "status": "failed",
            "reason": "FFmpeg was not found."
        }

    except subprocess.TimeoutExpired:
        return {
            "status": "failed",
            "reason": "FFmpeg decoding timed out."
        }


def main():
    results = {
        "video_id": "lecture_001",
        "evaluation_status": "initial",
        "metrics": {
            "duration_error": evaluate_duration(),
            "decode_success": evaluate_decode()
        }
    }

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)

    OUTPUT_PATH.write_text(
        json.dumps(results, indent=4, ensure_ascii=False),
        encoding="utf-8"
    )

    print(json.dumps(results, indent=4, ensure_ascii=False))
    print("\nResults saved to:", OUTPUT_PATH)


if __name__ == "__main__":
    main()
