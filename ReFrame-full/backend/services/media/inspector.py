"""Validation orchestration for one file on disk: sniff, probe, policy, decode check.
Separate from storage: it reads a path and returns a validated ``ProbeReport`` or raises.
Runs blocking subprocesses, so call it from a worker thread in async code.
"""
from __future__ import annotations
from pathlib import Path
from backend.services.media.config import IngestConfig
from backend.services.media.errors import (CorruptMedia, MissingAudioStream, MissingVideoStrea)
from backend.services.media.models import ContainerClass, MediaWarning, ProbeReport
from backend.services.media.probe import parse_probe, run_probe
from backend.services.media.proc import resolve_tool, run_tool
from backend.services.media.signatures import (FORCED_DEMUXER, HEAD_BYTES, sniff_container)
from backend.services.media.validation import (check_container_allowed, check_extension, validate_facts)


def inspect_head(head: bytes, extension: str, cfg: IngestConfig) -> ContainerClass:
    """Cheap early checks on the first bytes: signature, allowlist, extension cross-check"""
    container = sniff_container(head)
    check_container_allowed(container, cfg)
    check_extension(container, extension)
    return container


def build_decode_argv(ffmpeg: str, path: Path, container: ContainerClass, video_index: int,
                      audio_index: int, cfg: IngestConfig, *, tail: bool,) -> list[str]:  # fmt: skip
    """Build an ``ffmpeg`` command to test-decode a short window at the start or end of a file.
    Security and accuracy flags applied:
    - ``-xerror``: Abort immediately on any bitstream/frame decode error instead of recovering.
    - ``-protocol_whitelist file`` & ``file:`` prefix: Prevent SSRF and flag injection.
    - ``-f``: Force the already-sniffed demuxer so container spoofing is impossible.
    - ``-f null -``: Discard decoded frames in memory without writing output files.
    Args:
        ffmpeg: Resolved path to the ``ffmpeg`` executable.
        path: Path to the media file on disk.
        container: Pre-validated container classification.
        video_index: Stream index of the selected video track.
        audio_index: Stream index of the selected audio track.
        cfg: Ingest configuration specifying ``decode_check_seconds``.
        tail: When ``True``, seek ``decode_check_seconds`` before EOF (``-sseof``);
            when ``False``, decode the first ``decode_check_seconds`` from the start (``-t``).
    """
    argv = [
        ffmpeg,
        "-nostdin",  # Never block waiting for interactive terminal input
        "-hide_banner",  # Omit build configuration banner
        "-v", "error",  # Emit error messages only
        "-xerror",  # Fail fast with non-zero exit on any decode error
        "-protocol_whitelist", "file",  # Block network/pipe protocols
        "-f", FORCED_DEMUXER[container],  # Force expected container demuxer
    ]  # fmt: skip
    if tail:
        # Seek relative to end-of-file to verify trailing frames and footer/index atoms
        argv += ["-sseof", f"-{cfg.decode_check_seconds}"]
    else:
        # Limit input reading to the first N seconds from the start of the stream
        argv += ["-t", str(cfg.decode_check_seconds)]

    argv += [
        "-i", f"file:{path.resolve()}",
        "-map", f"0:{video_index}",  # Decode only the validated video track
        "-map", f"0:{audio_index}",  # Decode only the validated audio track
        "-f", "null", "-",  # Discard decoded output into the null muxer
    ]  # fmt: skip
    return argv


def decode_check(path: Path, report: ProbeReport, cfg: IngestConfig) -> None:
    """Decode a few seconds from the start and the end of the file; any error means corrupt.
    This catches broken headers and truncated files. Corruption confined to the middle of a
    file is only found by the full decode performed when derived media is generated.
    """
    assert report.selected_video_index is not None and report.selected_audio_index is not None
    ffmpeg = resolve_tool(cfg.ffmpeg_path)

    # Pass 1 (tail=False): verify initial headers and opening GOP/audio frames
    # Pass 2 (tail=True): verify file wasn't truncated mid-stream or missing trailing atoms
    for tail in (False, True):
        argv = build_decode_argv(
            ffmpeg, path, report.container_class,
            report.selected_video_index, report.selected_audio_index, cfg, tail=tail,
        )  # fmt: skip
        result = run_tool(argv, timeout_s=cfg.decode_check_timeout_s)
        if result.returncode != 0 or result.stderr.strip():
            where = "end" if tail else "start"
            raise CorruptMedia(detail=f"decode check ({where}) failed: {result.stderr.strip()[:500]}")


def inspect_media(path: Path, *, extension: str, source_id: str, display_name: str, sha256: str,
                  size_bytes: int, cfg: IngestConfig) -> ProbeReport:
    """Fully validate the file at ``path`` from cheapest check to deepest check.
    Pipeline stages:
    1. Read leading bytes and run :func:`inspect_head` (sniff + allowlist + extension)
    2. Probe container/stream metadata via ``ffprobe`` (:func:`run_probe` + :func:`parse_probe`)
    3. Enforce media limits, codec allowlists, and stream rules (:func:`validate_facts`)
    4. Attach extension and non-fatal probe warnings to the report
    5. Optionally test-decode the start and end of the file (:func:`decode_check`)
    Args:
        path: Filesystem path to the candidate media file.
        extension: Client-supplied file extension (or ``""`` if none).
        source_id: Unique identifier for the ingested media asset.
        display_name: Original or sanitized filename for reporting.
        sha256: Hex-encoded SHA-256 digest of the file.
        size_bytes: Exact byte size of the file.
        cfg: Ingest configuration governing tools, limits, and feature flags.
    Returns:
        A fully validated :class:`ProbeReport`.
    Raises:
        IngestError: Any subclass (:class:`CorruptMedia`, :class:`UnsupportedCodec`,
            :class:`MediaLimitExceeded`, etc.) describing why validation failed.
    """
    # 1. Fail-fast byte-header inspection before launching any external process
    with path.open("rb") as handle:
        head = handle.read(HEAD_BYTES)
    container = inspect_head(head, extension, cfg)

    # 2. Extract raw container and stream metadata via ffprobe
    (raw, probe_stderr) = run_probe(path, container, cfg)
    facts = parse_probe(raw)

    # 3. Validate extracted metadata against ingest policy
    try:
        report = validate_facts(
            facts,
            source_id=source_id,
            display_name=display_name,
            sha256=sha256,
            size_bytes=size_bytes,
            container=container,
            cfg=cfg,
        )
    except (MissingVideoStream, MissingAudioStream) as exc:
        if probe_stderr.strip():
            # A damaged header often makes streams vanish; report the real cause
            raise CorruptMedia(detail=f"probe diagnostics: {probe_stderr.strip()[:500]}") from exc
        raise

    # 4. Prepend pre-validation warnings (missing extension, non-fatal ffprobe stderr)
    extra = check_extension(container, extension)  # warnings only; mismatches were rejected earlier
    if probe_stderr.strip():
        extra.append(MediaWarning(code="PROBE_DIAGNOSTICS", message="the probe reported non-fatal diagnostics"))
    if extra:
        report = report.model_copy(update={"warnings": [*extra, *report.warnings]})

    # 5. Deep bitstream check on opening and closing segments
    if cfg.decode_check_enabled:
        decode_check(path, report, cfg)
    return report
