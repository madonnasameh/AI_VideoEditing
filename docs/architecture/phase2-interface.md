# Phase 2 interface (media ingestion)

What other phases can rely on. The models in `backend/services/media/models.py` and
`derive_models.py` are the source of truth. Points marked (inferred) are not stated in the code.

## 1. Artifacts

In `projects/<project_id>/media/<video_id>/`:

| Artifact | Path | Version |
|---|---|---|
| `probe_report` | `metadata.json` (there is no `probe_report.json`) | 4, reads 3 |
| `media_metadata` | `derived/metadata.json` | 2, reads 1 |
| `source_map` | `derived/source_map.json` | 1 |
| Speech audio | `derived/audio.wav`, mono, 16 kHz, 16-bit PCM | |
| Proxy | `derived/proxy.mp4`, H.264/AAC, upright, up to 720p, for preview only | |
| Video record | `video.json` | none |
| `cache_manifest` | `cache/probe.manifest.json`, `cache/derive.manifest.json` | 1 |

## 2. Source identity

- The ID is `vid_` plus 32 random hex characters, also stored as `source_id`.
- The fingerprint is the SHA-256 of the whole file, plus its size in bytes.
- The original is `original/source.<ext>`, written once and read-only.
- Before every render, call `verify_original_for_render()`. It re-hashes the file and raises
  `SourceModified` if the file changed or the edit plan belongs to another source.

## 3. Timing

`source_ms = derived_ms + offset_ms` holds for all of `audio.wav` and the proxy, also after a
dropout in the source (decision 0013). `*_ms` fields are integer milliseconds. `*_pts` and
`*_presentation` fields are ticks of the stream's `time_base`, a string in seconds per tick.

| Need | Field | Notes |
|---|---|---|
| Stream start | `start_time_ms`, `start_presentation` | Can be negative or null |
| Stream length | `duration_ms` | Matroska values are measured: `duration_source` is `PACKET_SCAN` |
| Stream end | `packet_scan.end_time_ms`, `end_pts` | End of the last packet |
| File length | `ProbeReport.duration_ms` | As the container states it. Can exceed the video. Check cuts against the video stream |
| Variable frame rate | `is_vfr`, `vfr_basis` | From all packets when the basis is `PACKET_SCAN_*` |
| Keyframes | `packet_scan.keyframe_pts` | Null above 20,000; `keyframe_count` is always set |
| Largest step | `packet_scan.max_gap_pts` | Between the starts of two packets, so it includes one normal packet |
| Frames shown | `nb_frames` minus `packet_scan.discarded_packets` | An MP4 frame count includes hidden frames (decision 0015) |
| Rotation | `rotation` | 0, 90, 180 or 270 degrees counter-clockwise |
| Frame size | `width`, `height`, `sample_aspect_ratio`, `display_aspect_ratio` | Before rotation. Upright size: `proxy_geometry.source_display_width` and `_height` in the source map |
| Audio choice | `selected_audio_index`, `audio_selection.reason` | A guess when the reason is `LOWEST_INDEX_FALLBACK` |

A keyframe flag does not guarantee a clean stream-copy cut, because some codecs let later frames
refer back past it (inferred).

## 4. `packet_scan` (new in `probe_report` 4, decision 0014)

Null in version 3 reports, or if the scan failed (`PACKET_SCAN_UNAVAILABLE` warning).

| Field | Type | Streams |
|---|---|---|
| `packets_read` | int | video, audio |
| `discarded_packets` | int | video, audio |
| `first_pts`, `end_pts` | int or null, ticks | video, audio |
| `end_time_ms` | int or null, ms | video, audio |
| `max_gap_pts` | int or null, ticks | video, audio |
| `is_vfr` | bool or null | video |
| `keyframe_count` | int | video |
| `keyframe_pts` | list of int or null, ticks | video |

## 5. Warnings to handle

| Code | Where | Meaning |
|---|---|---|
| `AUDIO_DROPOUT` | probe report | More than 500 ms of audio is missing in one place. It is silent in the WAV |
| `AUDIO_TIMELINE_MISMATCH` | source map, media metadata | The WAV ends more than 50 ms from the source audio. Its times may be shifted |
| `AUDIO_TIMELINE_UNVERIFIED` | source map, media metadata | The end of the source audio could not be measured |
| `VFR_SUSPECTED` | probe report | `is_vfr` is true |
| `PACKET_SCAN_UNAVAILABLE` | probe report | No keyframes, and VFR comes from a sample only |

## 6. Functions

From `backend.services.media.consumer`. Calls block. Build one workspace per process.

```python
ws = MediaWorkspace(projects_root: Path, *, ingest_cfg=None, derive_cfg=None, cache_cfg=None)
ws.ingest_file(project_id: str, path: Path) -> str                       # video_id
ws.media(project_id: str, video_id: str, *, regenerate=False) -> MediaHandle
ws.verify_original_for_render(project_id: str, video_id: str, *, expected_sha256: str) -> Path
ws.store.read_metadata(project_id: str, video_id: str) -> ProbeReport    # (inferred) for Phase 3
ws.store.read_source_map(project_id: str, video_id: str) -> SourceMap    # (inferred) for Phase 3
```

`MediaHandle` has the paths, offsets and the time and pixel conversions. Its `original_path` is
not verified. See `docs/using-media-from-phases-4-5.md`.

## 7. Cache

The key covers the source hash and size, the FFmpeg and ffprobe versions, the configuration, and
`PROBE_STAGE_VERSION` (3) or `DERIVE_STAGE_VERSION` (2). Any change, or a missing or altered file,
causes a rebuild. Timeouts and tool paths are not part of the key.

## 8. Known limitations

- `ingest` and `derive_media` are not registered pipeline stages, the upload routes are not mounted
  and `backend/core/artifact_models.py` does not exist. Use `MediaWorkspace` directly.
- `cache_key_fields` in `lecture-edit.yaml` does not drive this cache.
- `CacheKey` accepts only `probe` and `derive`, so other phases cannot key their stages with it yet.
- A new lecture is probed twice, at upload and at the first `ws.media()`.
- A change to the original is detected, not prevented.
- One video stream only. Only the selected audio stream is used.
- Matroska/AAC files trimmed without re-encoding can have a constant audio offset of about 21 ms
  (seen with FFmpeg 9.1).
- A stream with a negative start time has not been tested on FFmpeg 9.1.
