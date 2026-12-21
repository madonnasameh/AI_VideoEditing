import json
import hashlib
import subprocess
from pathlib import Path
from datetime import datetime, timezone


PROJECT_ROOT = Path(__file__).resolve().parent.parent

RAW_PROBE_PATH = (
    PROJECT_ROOT
    / "artifacts"
    / "lecture_003"
    / "probe_raw.json"
)

OUTPUT_PATH = (
    PROJECT_ROOT
    / "artifacts"
    / "lecture_003"
    / "probe_report.json"
)

VIDEO_PATH = (
    PROJECT_ROOT
    / "evaluation"
    / "datasets"
    / "Lec03"
    / "video.mp4"
)

VIDEO_ID = "lecture_003"


def to_int(value):
    if value is None:
        return None

    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def to_ms(value):
    if value is None:
        return None

    try:
        return int(round(float(value) * 1000))
    except (ValueError, TypeError):
        return None


def calculate_sha256(path):
    sha256 = hashlib.sha256()

    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            sha256.update(chunk)

    return sha256.hexdigest()


def get_rotation(stream):
    for side_data in stream.get("side_data_list", []):
        rotation = side_data.get("rotation")

        if rotation is not None:
            try:
                return float(rotation)
            except (ValueError, TypeError):
                pass

    rotation = stream.get("tags", {}).get("rotate")

    if rotation is not None:
        try:
            return float(rotation)
        except (ValueError, TypeError):
            pass

    return None


def get_ffprobe_version():
    try:
        result = subprocess.run(
            ["ffprobe", "-version"],
            capture_output=True,
            text=True,
            check=True
        )

        first_line = result.stdout.splitlines()[0]

        return first_line

    except (FileNotFoundError, subprocess.CalledProcessError):
        return None


def normalize_stream(stream):
    codec_type = stream.get("codec_type", "unknown")

    allowed_types = {
        "video",
        "audio",
        "subtitle",
        "data",
        "attachment",
        "unknown"
    }

    if codec_type not in allowed_types:
        codec_type = "unknown"

    return {
        "index": int(stream["index"]),
        "codec_type": codec_type,
        "codec_name": stream.get("codec_name"),
        "codec_long_name": stream.get("codec_long_name"),
        "time_base": stream.get("time_base"),
        "duration_ms": to_ms(stream.get("duration")),
        "bit_rate": to_int(stream.get("bit_rate")),
        "width": to_int(stream.get("width")),
        "height": to_int(stream.get("height")),
        "r_frame_rate": stream.get("r_frame_rate"),
        "avg_frame_rate": stream.get("avg_frame_rate"),
        "sample_rate": to_int(stream.get("sample_rate")),
        "channels": to_int(stream.get("channels")),
        "channel_layout": stream.get("channel_layout"),
        "language": stream.get("tags", {}).get("language"),
        "rotation_degrees": get_rotation(stream)
    }


def main():

    if not RAW_PROBE_PATH.exists():
        raise FileNotFoundError(
            f"Raw probe file not found: {RAW_PROBE_PATH}"
        )

    if not VIDEO_PATH.exists():
        raise FileNotFoundError(
            f"Video file not found: {VIDEO_PATH}"
        )

    with RAW_PROBE_PATH.open("r", encoding="utf-16") as file:
        raw = json.load(file)

    raw_format = raw.get("format", {})
    raw_streams = raw.get("streams", [])

    duration_ms = to_ms(raw_format.get("duration"))

    if duration_ms is None:
        raise ValueError(
            "FFprobe did not provide a valid video duration."
        )

    file_size = VIDEO_PATH.stat().st_size
    sha256 = calculate_sha256(VIDEO_PATH)

    streams = [
        normalize_stream(stream)
        for stream in raw_streams
    ]

    has_video = any(
        stream["codec_type"] == "video"
        for stream in streams
    )

    has_audio = any(
        stream["codec_type"] == "audio"
        for stream in streams
    )

    warnings = []

    if not has_video:
        warnings.append("No video stream was detected.")

    if not has_audio:
        warnings.append("No audio stream was detected.")

    # VFR status cannot be reliably determined from average frame rate alone.
    is_vfr = None

    warnings.append(
        "VFR status was not determined during this probe normalization."
    )

    probe_status = (
        "success"
        if has_video and raw_format and raw_streams
        else "partial"
    )

    format_data = {
        "duration_ms": duration_ms,
        "start_time_ms": to_ms(raw_format.get("start_time")),
        "bit_rate": to_int(raw_format.get("bit_rate")),
        "format_name": raw_format.get("format_name"),
        "nb_streams": to_int(
            raw_format.get("nb_streams")
        ),
        "is_vfr": is_vfr
    }

    if format_data["nb_streams"] is None:
        format_data["nb_streams"] = len(raw_streams)

    report = {
        "schema_version": "1.0.0",
        "artifact_type": "probe_report",
        "video_id": VIDEO_ID,

        "created_at": datetime.now(
            timezone.utc
        ).isoformat(),

        "source": {
            "original_filename": VIDEO_PATH.name,
            "stored_path": str(
                VIDEO_PATH.relative_to(PROJECT_ROOT)
            ).replace("\\", "/"),
            "file_size_bytes": file_size,
            "sha256": sha256,
            "container_format": raw_format.get("format_name")
        },

        "format": format_data,

        "streams": streams,

        "has_video": has_video,
        "has_audio": has_audio,

        "probe_status": probe_status,

        "warnings": warnings,
        "errors": [],

        "tool": {
            "name": "ffprobe",
            "version": get_ffprobe_version()
        }
    }

    OUTPUT_PATH.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    with OUTPUT_PATH.open("w", encoding="utf-8") as file:
        json.dump(
            report,
            file,
            ensure_ascii=False,
            indent=2
        )

    print("Probe report normalization completed!")
    print("Video ID:", VIDEO_ID)
    print("Duration (ms):", duration_ms)
    print("Streams:", len(streams))
    print("Has video:", has_video)
    print("Has audio:", has_audio)
    print("Probe status:", probe_status)
    print("Output:", OUTPUT_PATH)


if __name__ == "__main__":
    main()