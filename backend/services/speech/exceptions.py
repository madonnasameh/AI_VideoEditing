
from __future__ import annotations

from backend.core.errors import EditorError


class SpeechError(EditorError):
    """Base error for speech-analysis failures."""


class SpeechInputError(SpeechError):
    """Raised when the speech stage receives an invalid or missing input."""


class AudioNormalizationError(SpeechError):
    """Raised when audio cannot be normalized into the canonical WAV format."""


class VADBackendUnavailable(SpeechError):
    """Raised when the configured VAD backend cannot be loaded."""


class ASRBackendUnavailable(SpeechError):
    """Raised when the configured ASR backend cannot be loaded."""


class AlignmentBackendUnavailable(SpeechError):
    """Raised when the configured alignment backend cannot be loaded."""


class SpeechModelOOMError(SpeechError):
    """Raised when a speech model exhausts GPU/host memory."""


class SpeechDependencyError(SpeechError):
    """Raised when a required dependency is missing or incompatible."""
