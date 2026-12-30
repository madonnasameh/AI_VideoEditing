"""Runs FFmpeg for a render: a timeout, no shell, and errors that show the call and the end of stderr.

Separate from ``media/proc.py`` because that keeps the first part of stderr. In a long render the reason for
a failure is at the end.
"""

from __future__ import annotations

import logging
import subprocess
import tempfile
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from typing import IO

from backend.services.media.errors import ToolNotFound
from backend.services.media.proc import _minimal_env
from backend.services.render.errors import RenderTimeout, RenderToolFailed

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class FfmpegRun:
    """A call that succeeded."""

    wall_time_ms: int
    stderr_tail: str  # normally empty, because only errors are logged


def run_ffmpeg(argv: Sequence[str], *, timeout_s: float, stderr_tail_lines: int) -> FfmpegRun:
    """Run FFmpeg until it ends. Blocking.

    Args:
        argv: Argument list, starting with the executable.
        timeout_s: The process is killed after this many seconds.
        stderr_tail_lines: How many of the last stderr lines to keep.
    Returns:
        How long it took, and what it reported.
    Raises:
        TypeError: If ``argv`` is a string.
        ToolNotFound: If the executable cannot be started.
        RenderTimeout: If it took too long.
        RenderToolFailed: If it ended with an error.
    """
    if isinstance(argv, str):
        raise TypeError("argv must be a list of arguments, not a string")
    logger.debug("running %s", list(argv))
    started = time.perf_counter()
    with (
        tempfile.TemporaryFile() as errors
    ):  # a file, so that a flood of messages cannot fill memory
        try:
            done = subprocess.run(
                list(argv),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=errors,
                timeout=timeout_s,
                check=False,
                env=_minimal_env(),
            )
        except subprocess.TimeoutExpired as exc:
            tail = _tail(errors, stderr_tail_lines)
            message = f"FFmpeg was stopped after {timeout_s:g} s\n{list(argv)}\n{tail}"
            raise RenderTimeout(message) from exc
        except (FileNotFoundError, PermissionError) as exc:
            raise ToolNotFound(detail=f"cannot execute {argv[0]}: {exc}") from exc
        tail = _tail(errors, stderr_tail_lines)
    if done.returncode != 0:
        raise RenderToolFailed(argv, done.returncode, tail)
    return FfmpegRun(round((time.perf_counter() - started) * 1000), tail)


def _tail(errors: IO[bytes], lines: int) -> str:
    errors.seek(0)
    kept = deque(errors, maxlen=lines)
    return b"".join(kept).decode("utf-8", errors="replace").strip()
