import pytest

from backend.services.media.probe import is_crash


@pytest.mark.parametrize("code", [0xC0000005, 0xC00000FD, 0xC0000374, 0xC0000409])
def test_windows_crash_codes(code):
    assert is_crash(code, windows=True)


@pytest.mark.parametrize("error", [0, 1, -2, -22, -28, -541478725, -1094995529])
def test_ffmpeg_errors_on_windows_are_not_crashes(error):
    """Windows shows FFmpeg's negative codes as unsigned. Regression: -22 was reported as a crash."""
    assert not is_crash(error % 2**32, windows=True)


def test_posix_signals_are_crashes():
    assert is_crash(-11, windows=False)
    assert not is_crash(1, windows=False)
