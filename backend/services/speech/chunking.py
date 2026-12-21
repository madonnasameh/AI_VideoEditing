

from __future__ import annotations

from pathlib import Path

from backend.services.speech.audio import clamp_ms, ensure_wav_info, ms_to_samples, samples_to_ms, write_wav_segment
from backend.services.speech.models import AudioChunk, ChunkingConfig, SpeechInterval


def _split_long_interval(start_ms: int, end_ms: int, *, target_ms: int, max_ms: int, overlap_ms: int) -> list[tuple[int, int]]:
    if end_ms - start_ms <= max_ms:
        return [(start_ms, end_ms)]
    out: list[tuple[int, int]] = []
    cursor = start_ms
    while cursor < end_ms:
        chunk_end = min(end_ms, cursor + target_ms)
        remaining = end_ms - chunk_end
        if 0 < remaining < max(1000, overlap_ms):
            chunk_end = end_ms
        out.append((cursor, chunk_end))
        if chunk_end >= end_ms:
            break
        cursor = max(cursor + 1, chunk_end - overlap_ms)
        if cursor >= end_ms:
            break
    return out


def build_chunks(
    speech_intervals: list[SpeechInterval],
    *,
    source_wav: Path,
    chunk_dir: Path,
    cfg: ChunkingConfig | None = None,
) -> list[AudioChunk]:
    cfg = cfg or ChunkingConfig()
    info = ensure_wav_info(source_wav)
    duration_ms = info.duration_ms
    target_ms = int(cfg.target_chunk_s * 1000)
    max_ms = int(cfg.max_chunk_s * 1000)
    min_ms = int(cfg.min_chunk_s * 1000)
    overlap_ms = int(cfg.overlap_s * 1000)
    merge_gap_ms = int(cfg.merge_gap_s * 1000)
    hard_reset_ms = int(cfg.hard_context_reset_gap_s * 1000)

    merged: list[dict] = []
    for interval in sorted(speech_intervals, key=lambda x: (x.start_ms, x.end_ms)):
        s = clamp_ms(interval.start_ms, max_ms=duration_ms)
        e = clamp_ms(interval.end_ms, max_ms=duration_ms)
        if e <= s:
            continue
        if not merged:
            merged.append({"start_ms": s, "end_ms": e, "speech_intervals": [(s, e)]})
            continue
        prev = merged[-1]
        gap = s - prev["end_ms"]
        new_duration = e - prev["start_ms"]
        if gap <= merge_gap_ms and gap < hard_reset_ms and new_duration <= max_ms:
            prev["end_ms"] = e
            prev["speech_intervals"].append((s, e))
        else:
            merged.append({"start_ms": s, "end_ms": e, "speech_intervals": [(s, e)]})

    windows: list[tuple[int, int, int | None]] = []  
    prev_end: int | None = None
    for item in merged:
        start = item["start_ms"]
        end = item["end_ms"]
        gap_before = None if prev_end is None else max(0, start - prev_end)
        if end - start <= max_ms:
            windows.append((start, end, gap_before))
            prev_end = end
            continue

        cursor_start = None
        cursor_end = None
        first = True
        for s, e in item["speech_intervals"]:
            if cursor_start is None:
                cursor_start, cursor_end = s, e
                continue
            assert cursor_end is not None
            if e - cursor_start <= target_ms:
                cursor_end = e
                continue
            windows.append((cursor_start, cursor_end, gap_before if first else 0))
            first = False
            gap_before = 0
            cursor_start, cursor_end = s, e
        if cursor_start is not None and cursor_end is not None:
            if cursor_end - cursor_start > max_ms:
                for i, (ss, ee) in enumerate(_split_long_interval(cursor_start, cursor_end, target_ms=target_ms, max_ms=max_ms, overlap_ms=overlap_ms)):
                    windows.append((ss, ee, gap_before if (first and i == 0) else 0))
            else:
                windows.append((cursor_start, cursor_end, gap_before if first else 0))
        prev_end = end

    chunk_dir = Path(chunk_dir)
    chunk_dir.mkdir(parents=True, exist_ok=True)
    chunks: list[AudioChunk] = []
    for idx, (start_ms, end_ms, gap_before) in enumerate(windows):
        start_ms = clamp_ms(start_ms, max_ms=duration_ms)
        end_ms = clamp_ms(end_ms, max_ms=duration_ms)
        if end_ms - start_ms < min_ms:
            if not (len(windows) == 1 and end_ms > start_ms):
                continue
        chunk_path = chunk_dir / f"chunk_{idx:04d}_{start_ms:08d}_{end_ms:08d}.wav"
        write_wav_segment(chunk_path, source_wav, start_ms, end_ms)
        chunks.append(
            AudioChunk(
                index=idx,
                path=chunk_path,
                original_start_ms=start_ms,
                original_end_ms=end_ms,
                duration_ms=end_ms - start_ms,
                gap_before_ms=gap_before,
                is_hard_reset=(gap_before is not None and gap_before > hard_reset_ms),
            )
        )

    for i, chunk in enumerate(chunks):
        chunk.index = i
    return chunks
