"""Running FFmpeg for a render: failures, timeouts and the end of stderr. Uses Python as the program."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from backend.services.media.errors import ToolNotFound
from backend.services.render.errors import RenderTimeout, RenderToolFailed
from backend.services.render.ffmpeg import Deadline, run_ffmpeg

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


# A launcher that starts the program doing the work, as ffmpeg.exe can be on Windows.
LAUNCHER = """
import subprocess, sys
worker = '''
import sys, time
while True:
    with open(sys.argv[1], "a") as beat:
        beat.write("x")
    time.sleep(0.05)
'''
subprocess.run([sys.executable, "-c", worker, sys.argv[1]])
"""


def assert_worker_has_stopped(beat: Path) -> None:
    size = beat.stat().st_size
    assert size > 0
    time.sleep(0.5)
    assert beat.stat().st_size == size


def test_timeout_also_stops_the_processes_it_started(tmp_path: Path):
    beat = tmp_path / "beat"
    with pytest.raises(RenderTimeout) as caught:
        run_ffmpeg([*python(LAUNCHER), str(beat)], timeout_s=3, stderr_tail_lines=5)
    assert caught.value.argv[-1] == str(beat)
    assert_worker_has_stopped(beat)


def test_ctrl_c_also_stops_the_processes_it_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    beat = tmp_path / "beat"
    real = subprocess.Popen.wait

    def interrupted(self: subprocess.Popen[bytes], timeout: float | None = None) -> int:
        if timeout != 77:
            return real(self, timeout)
        while not (beat.exists() and beat.stat().st_size):
            time.sleep(0.05)
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess.Popen, "wait", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run_ffmpeg([*python(LAUNCHER), str(beat)], timeout_s=77, stderr_tail_lines=5)
    assert_worker_has_stopped(beat)


def test_deadline_shortens_a_timeout_and_then_refuses():
    assert Deadline(100).limit(5) == 5
    assert 0 < Deadline(100).limit(500) <= 100
    with pytest.raises(RenderTimeout, match="did not finish"):
        Deadline(0).limit(5)
