"""Rounding between milliseconds, frames and samples (REN-5)."""

from __future__ import annotations

from fractions import Fraction

import pytest

from backend.services.render.timing import frame_to_ms, frame_to_sample, ms_to_frame

NTSC = Fraction(30000, 1001)


@pytest.mark.parametrize(
    ("ms", "frame", "back_ms", "sample"),
    [
        (0, 0, 0, 0),
        (30_000, 899, 29_997, 1_439_838),
        (75_000, 2248, 75_008, 3_600_397),
        (105_000, 3147, 105_005, 5_040_235),
    ],
)
def test_three_clip_boundaries_at_29_97_fps(ms: int, frame: int, back_ms: int, sample: int):
    assert ms_to_frame(ms, NTSC) == frame
    assert frame_to_ms(frame, NTSC) == back_ms
    assert frame_to_sample(frame, NTSC, 48_000) == sample


def test_halves_round_up():
    assert ms_to_frame(20, Fraction(25)) == 1  # exactly half a frame
    assert ms_to_frame(19, Fraction(25)) == 0
    assert frame_to_ms(1, Fraction(16)) == 63  # 62.5 ms


@pytest.mark.parametrize("rate", [Fraction(10), Fraction(25), NTSC, Fraction(60)])
def test_frame_numbers_survive_a_round_trip(rate: Fraction):
    for frame in range(5000):
        assert ms_to_frame(frame_to_ms(frame, rate), rate) == frame
