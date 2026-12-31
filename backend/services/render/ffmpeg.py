"""Runs FFmpeg for a render: a timeout, no shell, and errors that show the call and the end of stderr.

A call that takes too long or is interrupted is stopped together with every process it started. On Windows
``ffmpeg`` can be a small launcher, and stopping only that would leave the real FFmpeg running.

Separate from ``media/proc.py`` because that keeps the first part of stderr. In a long render the reason for
a failure is at the end.
"""

from __future__ import annotations

import contextlib
import logging
import os
import signal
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

_TASKKILL_TIMEOUT_S = 15.0


class Deadline:
    """Time left for a whole render. Hashing, rendering and checking share it."""

    def __init__(self, seconds: float) -> None:
        self._seconds = seconds
        self._ends = time.monotonic() + seconds

    def limit(self, wanted_s: float) -> float:
        """Shorten a step's own timeout to the time that is left.

        Args:
            wanted_s: Timeout of the step alone, in seconds.
        Returns:
            The timeout to use, in seconds.
        Raises:
            RenderTimeout: If no time is left.
        """
        left = self._ends - time.monotonic()
        if left <= 0:
            raise RenderTimeout(f"the render did not finish within {self._seconds:g} s")
        return min(wanted_s, left)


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
            process = subprocess.Popen(
                list(argv),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=errors,
                env=_minimal_env(),
                # Its own process group, so that kill_tree can reach its children. Windows has no groups.
                start_new_session=(os.name == "posix"),
            )
        except (FileNotFoundError, PermissionError) as exc:
            raise ToolNotFound(detail=f"cannot execute {argv[0]}: {exc}") from exc
        try:
            returncode = process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired as exc:
            kill_tree(process)
            tail = _tail(errors, stderr_tail_lines)
            message = f"FFmpeg was stopped after {timeout_s:g} s"
            raise RenderTimeout(message, argv, tail) from exc
        except BaseException:
            # Ctrl+C: FFmpeg must not go on writing to a folder that is being removed.
            kill_tree(process)
            raise
        tail = _tail(errors, stderr_tail_lines)
    if returncode != 0:
        raise RenderToolFailed(argv, returncode, tail)
    return FfmpegRun(round((time.perf_counter() - started) * 1000), tail)


def kill_tree(process: subprocess.Popen[bytes]) -> None:
    """Stop a process and everything it started, and wait until it has ended.

    Args:
        process: A process started by :func:`run_ffmpeg`, in its own process group on Linux and macOS.
    """
    if process.poll() is not None:
        return  # its ID may already belong to another process
    if os.name == "nt":
        _taskkill(process.pid)
    else:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
    process.kill()  # in case the tree could not be stopped; does nothing if it has ended
    process.wait()  # Windows cannot delete files that a running process has open


def _taskkill(pid: int) -> None:
    """Windows: stop a process and its children."""
    # The full path, so that a file named taskkill in the current folder is never run.
    tool = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "taskkill.exe")
    try:
        subprocess.run(
            [tool, "/PID", str(pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=_TASKKILL_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("could not stop the children of process %d: %s", pid, exc)


def _tail(errors: IO[bytes], lines: int) -> str:
    errors.seek(0)
    kept = deque(errors, maxlen=lines)
    return b"".join(kept).decode("utf-8", errors="replace").strip()
