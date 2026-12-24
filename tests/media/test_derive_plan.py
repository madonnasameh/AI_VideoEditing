"""Planning tests. FFmpeg is used once to get a real ProbeReport, which is then resized."""
from pathlib import Path

import pytest

from backend.services.media.config import DeriveConfig
from backend.services.media.derive_plan import build_audio_argv, build_proxy_argv, plan_proxy
from backend.services.media.config import IngestConfig
from backend.services.media.inspector import probe_media
from tests.media.conftest import needs_ffmpeg

pytestmark = needs_ffmpeg


@pytest.fixture(scope="module")
def base(sample_mp4):
    return probe_media(sample_mp4, extension=".mp4", source_id="vid_" + "0" * 32, display_name="s.mp4",
                       sha256="0" * 64, size_bytes=sample_mp4.stat().st_size, cfg=IngestConfig())


@pytest.fixture
def report_for(base):
    def make(width, height, rotation=0):
        video = base.video_streams[0].model_copy(update={"width": width, "height": height, "rotation": rotation,
                                                         "sample_aspect_ratio": None})
        return base.model_copy(update={"video_streams": [video]})
    return make


def test_no_autorotate_flag(report_for):
    """Regression: ``-autorotate`` parses differently across FFmpeg versions (a stray ``1`` became an
    output filename on 9.x). Autorotate is the default, so the argv must not mention it at all."""
    cfg = DeriveConfig()
    plan = plan_proxy(report_for(1280, 720), cfg)
    argv = build_proxy_argv("ffmpeg", Path("/x/in.mp4"), "mov", plan, Path("/x/out.tmp"), cfg)
    assert "-autorotate" not in argv
    assert "-noautorotate" not in argv


def test_audio_filter_keeps_source_timeline():
    """Regression: without the filter a dropout in the source shifts all later WAV times (decision 0013)."""
    argv = build_audio_argv("ffmpeg", Path("/x/in.mp4"), "mov", 1, Path("/x/out.tmp"), DeriveConfig())
    assert argv[argv.index("-af") + 1] == "aresample=async=1:min_hard_comp=0.01"
    assert argv.index("-i") < argv.index("-af") < len(argv) - 1, "must be an output option"


def test_proxy_audio_uses_the_same_timeline_filter(report_for):
    def argv_for(cfg):
        plan = plan_proxy(report_for(1280, 720), cfg)
        return build_proxy_argv("ffmpeg", Path("/x/in.mp4"), "mov", plan, Path("/x/out.tmp"), cfg)

    argv = argv_for(DeriveConfig())
    assert argv[argv.index("-af") + 1] == "aresample=async=1:min_hard_comp=0.01"
    assert "-af" not in argv_for(DeriveConfig(proxy_include_audio=False))


def test_height_capped_and_never_upscaled(report_for):
    cfg = DeriveConfig()
    assert (plan_proxy(report_for(1920, 1080), cfg).width, plan_proxy(report_for(1920, 1080), cfg).height) == (1280, 720)
    small = plan_proxy(report_for(640, 360), cfg)
    assert (small.width, small.height) == (640, 360)


def test_rotation_swaps_dimensions(report_for):
    plan = plan_proxy(report_for(1280, 720, rotation=90), DeriveConfig())
    assert plan.height == 720 and plan.width < plan.height


def test_dimensions_even(report_for):
    plan = plan_proxy(report_for(853, 480), DeriveConfig())
    assert plan.width % 2 == 0 and plan.height % 2 == 0
