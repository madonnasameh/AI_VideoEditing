"""Ingest a lecture video and generate its derived media (audio.wav, proxy.mp4, source_map.json).

    python scripts/prepare_media.py lecture.mp4 --project demo
    python scripts/prepare_media.py --project demo --video vid_<hex>      # reuse an already ingested video

The result is cached: running it again prints the same paths without re-encoding.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.services.media.config import IngestConfig  # noqa: E402
from backend.services.media.consumer import MediaWorkspace  # noqa: E402
from backend.services.media.errors import IngestError  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file", nargs="?", type=Path, help="video file to ingest")
    parser.add_argument("--project", required=True, help="project id (letters, digits, _ and -)")
    parser.add_argument("--video", help="existing video id (skip ingest)")
    parser.add_argument("--projects-root", type=Path, default=REPO_ROOT / "projects")
    parser.add_argument("--ffmpeg", default=None, help="path to ffmpeg (default: on PATH)")
    parser.add_argument("--ffprobe", default=None, help="path to ffprobe (default: on PATH)")
    parser.add_argument("--regenerate", action="store_true", help="force rebuilding derived media")
    args = parser.parse_args(argv)

    if (args.file is None) == (args.video is None):
        parser.error("give exactly one of FILE or --video")

    overrides = {}
    if args.ffmpeg:
        overrides["ffmpeg_path"] = args.ffmpeg
    if args.ffprobe:
        overrides["ffprobe_path"] = args.ffprobe
    workspace = MediaWorkspace(args.projects_root, ingest_cfg=IngestConfig(**overrides))

    try:
        video_id = args.video or workspace.ingest_file(args.project, args.file)
        media = workspace.media(args.project, video_id, regenerate=args.regenerate)
    except IngestError as exc:
        print(f"FAILED [{exc.code}] {exc.public_message}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"FAILED file not found: {exc}", file=sys.stderr)
        return 2

    print(f"video_id            {media.video_id}")
    print(f"cache               {'reused' if media.reused else 'generated'}")
    print(f"source duration     {media.source_duration_ms} ms")
    print(f"audio.wav           {media.audio_path}")
    print(f"proxy.mp4           {media.proxy_path}  ({media.proxy_width}x{media.proxy_height})")
    print(f"source_ms           = wav_ms + {media.audio_offset_ms}   (audio)")
    print(f"source_ms           = proxy_ms + {media.proxy_video_offset_ms}   (proxy video)")
    print(f"scale_x / scale_y   {media.scale_x:.6f} / {media.scale_y:.6f}")
    print(f"frame timing kept   {media.frame_timing_preserved}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
