"""Stage implementations registered by the runner/CLI/API."""

from backend.workers.stages.speech import run as run_speech_stage

__all__ = ["run_speech_stage"]
