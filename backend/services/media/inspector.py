"""Validation orchestration for one file on disk: sniff, probe, policy, decode check.
Separate from storage: it reads a path and returns a validated ``ProbeReport`` or raises.
Runs blocking subprocesses, so call it from a worker thread in async code.
"""
from __future__ import annotations
from pathlib import Path

from backend.services.media.config import IngestConfig
from backend.services.media.errors import (
    CorruptMedia,
    MissingAudioStream,
    MissingVideoStream,
)
from backend.services.media.models import ContainerClass, MediaWarning, ProbeReport
from backend.services.media.probe import probe_file
from backend.services.media.proc import resolve_tool, run_tool
from backend.services.media.signatures import (
    FORCED_DEMUXER,
    HEAD_BYTES,
    sniff_container,
)
from backend.services.media.validation import (
    check_container_allowed,
    check_extension,
    validate_facts,
)


def inspect_head(head: bytes, extension: str, cfg: IngestConfig) -> ContainerClass:
    """Cheap early checks on the first bytes: signature, allowlist, extension cross-check."""
    container = sniff_container(head)
    check_container_allowed(container, cfg)
    check_extension(container, extension)
    return container


def build_decode_argv(
    ffmpeg: str, path: Path, container: ContainerClass, video_index: int, audio_index: int,
    cfg: IngestConfig, *, tail: bool,
) -> list[str]:  # fmt: skip
    argv = [
        ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-xerror",
        "-protocol_whitelist", "file",
        "-f", FORCED_DEMUXER[container],
    ]  # fmt: skip
    if tail:
        argv += ["-sseof", f"-{cfg.decode_check_seconds}"]
    else:
        argv += ["-t", str(cfg.decode_check_seconds)]
    argv += [
        "-i", f"file:{path.resolve()}",
        "-map", f"0:{video_index}", "-map", f"0:{audio_index}",
        "-f", "null", "-",
    ]  # fmt: skip
    return argv


def decode_check(path: Path, report: ProbeReport, cfg: IngestConfig) -> None:
    """Decode a few seconds from the start and the end of the file; any error means corrupt.
    This catches broken headers and truncated files. Corruption confined to the middle of a
    file is only found by the full decode performed when derived media is generated.
    """
    assert (
        report.selected_video_index is not None
        and report.selected_audio_index is not None
    )
    ffmpeg = resolve_tool(cfg.ffmpeg_path)
    for tail in (False, True):
        argv = build_decode_argv(
            ffmpeg, path, report.container_class,
            report.selected_video_index, report.selected_audio_index, cfg, tail=tail,
        )  # fmt: skip
        result = run_tool(argv, timeout_s=cfg.decode_check_timeout_s)
        if result.returncode != 0 or result.stderr.strip():
            where = "end" if tail else "start"
            raise CorruptMedia(
                detail=f"decode check ({where}) failed: {result.stderr.strip()[:500]}"
            )


def probe_media(
    path: Path,
    *,
    extension: str,
    source_id: str,
    display_name: str,
    sha256: str,
    size_bytes: int,
    cfg: IngestConfig,
) -> ProbeReport:
    """Sniff, probe and validate the file at ``path`` into a ``ProbeReport`` (no decode check).

    This is the probing component on its own: it never touches the permanent store. Raises
    :class:`IngestError` subclasses. Runs blocking subprocesses, so call it from a worker thread.
    """
    with path.open("rb") as handle:
        head = handle.read(HEAD_BYTES)
    container = inspect_head(head, extension, cfg)

    outcome = probe_file(path, container, cfg)
    probe_stderr = outcome.diagnostics
    try:
        report = validate_facts(
            outcome.facts,
            source_id=source_id,
            display_name=display_name,
            sha256=sha256,
            size_bytes=size_bytes,
            container=container,
            cfg=cfg,
        )
    except (MissingVideoStream, MissingAudioStream) as exc:
        if probe_stderr.strip():
            # A damaged header often makes streams vanish; report the real cause.
            raise CorruptMedia(
                detail=f"probe diagnostics: {probe_stderr.strip()[:500]}"
            ) from exc
        raise

    extra = check_extension(
        container, extension
    )  # warnings only; mismatches were rejected earlier
    if probe_stderr.strip():
        extra.append(
            MediaWarning(
                code="PROBE_DIAGNOSTICS",
                message="the probe reported non-fatal diagnostics",
            )
        )
    if extra:
        report = report.model_copy(update={"warnings": [*extra, *report.warnings]})
    return report


def inspect_media(
    path: Path,
    *,
    extension: str,
    source_id: str,
    display_name: str,
    sha256: str,
    size_bytes: int,
    cfg: IngestConfig,
) -> ProbeReport:
    """Fully validate the file at ``path``: :func:`probe_media` plus the head/tail decode check."""
    report = probe_media(
        path,
        extension=extension,
        source_id=source_id,
        display_name=display_name,
        sha256=sha256,
        size_bytes=size_bytes,
        cfg=cfg,
    )
    if cfg.decode_check_enabled:
        decode_check(path, report, cfg)
    return report
