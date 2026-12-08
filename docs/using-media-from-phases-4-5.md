# Using Phase 2 media from the speech (Phase 4) and visual (Phase 5) stages

You do not need the HTTP API or the pipeline runner. Use `backend/services/media/consumer.py`.

## 0. One-time setup
1. `pip install -r requirements-dev.txt` (or your project's equivalent) and install FFmpeg/FFprobe 5.1+ on PATH.
2. `python -m pytest tests -q` must pass on your machine (it exercises real FFmpeg).

## 1. Prepare a lecture
    python scripts/prepare_media.py path/to/lecture.mp4 --project demo
Prints the `video_id`, the paths of `audio.wav` and `proxy.mp4`, and the timestamp rules. Re-running is free
(cached). Use `--video vid_<hex>` to skip ingest. Originals are never modified.

## 2. In your code
```python
from pathlib import Path
from backend.services.media.consumer import MediaWorkspace

ws = MediaWorkspace(Path("projects"))            # build ONE per process
media = ws.media("demo", video_id)               # blocking; use asyncio.to_thread from async code
```
`MediaHandle` fields: `audio_path`, `proxy_path`, `source_duration_ms`, `audio_offset_ms`,
`proxy_video_offset_ms`, `proxy_width/height`, `scale_x/scale_y`, `frame_timing_preserved`,
`cache_key_digest`, `reused`.

## 3. Timestamps (the part that is easy to get wrong)
All application times are **integer milliseconds on the source (original video) timeline**.

| You read | Convert with | Rule |
|---|---|---|
| `audio.wav` (ASR words, VAD) | `media.wav_ms_to_source_ms(t)` | `source_ms = wav_ms + audio_offset_ms` |
| `proxy.mp4` (frames, slides) | `media.proxy_ms_to_source_ms(t)` | `source_ms = proxy_ms + proxy_video_offset_ms` |
| proxy pixels (OCR boxes) | `media.proxy_xy_to_source(x, y)` | `x_source = x_proxy / scale_x` |

Store converted times in your artifacts. Do not recompute offsets yourself; they are measured by Phase 2.
`frame_timing_preserved is False` means proxy frame times drifted from the source: do not use proxy
timestamps for frame-accurate cuts.

## 4. Your own cache entries
Key them on `media.cache_key_digest` (`upstream={"derive": digest}`) plus your model name/version and
parameters, via `backend/services/media/cache_key.py`. When the media is regenerated the digest changes,
so your results are invalidated automatically. See `docs/media-cache.md` section "adding a stage".

## 5. Errors
| Exception | Meaning | Action |
|---|---|---|
| `SourceModified` | original changed on disk | fatal for that video, do not retry |
| `CacheLockTimeout` | another worker is generating | retryable |
| other `IngestError` | rejected/corrupt media, tool timeout, storage | read `.code` and `.public_message` |

## 6. Rules
- Get files only through `MediaWorkspace.media()`. Never read `derived/` or `metadata.json` directly.
- Never write into `derived/`. Never delete lock files. Never edit manifests by hand.
- First call on a new lecture runs FFmpeg (CPU heavy). Limit concurrent first calls.
- Known limits: single video stream; first selected audio stream only; tested on Linux/Python 3.13/FFmpeg 6.1.1,
  Windows unverified.
