"""Running FFmpeg for a render: failures, timeouts and the end of stderr. Uses Python as the program."""

from __future__ import annotations

import sys

import pytest

from backend.services.media.errors import ToolNotFound
from backend.services.render.errors import RenderTimeout, RenderToolFailed
from backend.services.render.ffmpeg import run_ffmpeg

NOISY = "import sys\nfor n in range(5000): print('line', n, file=sys.stderr)\nsys.exit({code})"


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_failure_has_the_call_the_exit_code_and_the_last_lines():
    argv = python(NOISY.format(code=3))
    with pytest.raises(RenderToolFailed) as caught:
        run_ffmpeg(argv, timeout_s=30, stderr_tail_lines=50)
    error = caught.value
    assert (error.argv, error.returncode) == (tuple(argv), 3)
    lines = error.stderr_tail.splitlines()
    assert (len(lines), lines[0], lines[-1]) == (50, "line 4950", "line 4999")


def test_success_keeps_what_was_reported():
    run = run_ffmpeg(python(NOISY.format(code=0)), timeout_s=30, stderr_tail_lines=1)
    assert run.stderr_tail == "line 4999"
    assert run.wall_time_ms > 0


def test_a_slow_program_is_stopped():
    code = "import sys, time\nprint('started', file=sys.stderr, flush=True)\ntime.sleep(60)"
    with pytest.raises(RenderTimeout, match="started"):
        run_ffmpeg(python(code), timeout_s=2, stderr_tail_lines=50)


def test_missing_program_and_string_command():
    with pytest.raises(ToolNotFound):
        run_ffmpeg(["no-such-ffmpeg"], timeout_s=5, stderr_tail_lines=50)
    with pytest.raises(TypeError):
        run_ffmpeg("ffmpeg -version", timeout_s=5, stderr_tail_lines=50)
