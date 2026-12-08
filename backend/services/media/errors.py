"""Structured exceptions for media ingestion. Every error has a stable machine-readable ``code``,
a ``category`` and an HTTP status. ``public_message`` is safe to show to API clients.
``detail`` is for logs only and may
contain tool output or paths, so it must never be put in an API response.
"""
from __future__ import annotations


class IngestError(Exception):
    """Base class for all ingestion failures."""
    code: str = "INGEST_ERROR"
    category: str = "internal"  # High-level failure domain (input, validation, tool, resource, storage)
    http_status: int = 500
    retryable: bool = False
    public_message: str = "Ingestion failed."

    def __init__(self, public_message: str | None = None, *, detail: str | None = None, code: str | None = None,) -> None:
        self.public_message = public_message or type(self).public_message
        self.detail = detail
        if code is not None:
            self.code = code
        # Include ``detail`` in the base Exception message so logs and tracebacks capture it, while API handlers read ``self.public_message`` exclusively.
        super().__init__(self.public_message if detail is None else f"{self.public_message} [{detail}]")


# --- Input errors: the client sent something we will not accept -------------------------
class InputError(IngestError):
    """Base class for client-side request, identifier, or raw-file intake errors."""
    category = "input"
    http_status = 400


class MalformedUpload(InputError):
    """Raised when the incoming upload request body or multipart framing is invalid."""
    code = "MALFORMED_UPLOAD"
    public_message = "The upload request is malformed."


class UploadInterrupted(InputError):
    """Raised when the client disconnects or aborts mid-stream before upload completion."""
    code = "UPLOAD_INTERRUPTED"
    http_status = 400
    public_message = "The upload was interrupted before it completed."


class InvalidIdentifier(InputError):
    """Raised when a project_id or video_id fails syntax or safety validation."""
    code = "INVALID_IDENTIFIER"
    public_message = "Invalid identifier."


class ProjectNotFound(InputError):
    """Raised when the target project does not exist."""
    code = "PROJECT_NOT_FOUND"
    http_status = 404
    public_message = "Project not found."


class VideoNotFound(InputError):
    """Raised when the requested video record does not exist."""
    code = "VIDEO_NOT_FOUND"
    http_status = 404
    public_message = "Video not found."


class FileTooLarge(InputError):
    """Raised when the uploaded file exceeds the maximum permitted byte size."""
    code = "FILE_TOO_LARGE"
    http_status = 413
    public_message = "The file exceeds the maximum allowed size."


class UnsupportedSignature(InputError):
    """Raised when magic-byte header sniffing does not match any supported container."""
    code = "UNSUPPORTED_SIGNATURE"
    http_status = 415
    public_message = "The file content is not a recognised video container."


class ExtensionMismatch(InputError):
    """Raised when the filename extension contradicts the sniffed binary container signature."""
    code = "EXTENSION_MISMATCH"
    http_status = 415
    public_message = "The file extension does not match the file content."


class UnsafeInput(InputError):
    """Raised when the upload appears to be a playlist (e.g., M3U8/MPD), URL, or text file."""
    code = "UNSAFE_INPUT"
    http_status = 400
    public_message = "Playlist-like inputs, URLs and text files are not accepted."


# --- Validation errors: the file is understood but unacceptable ------------------------
class ValidationFailure(IngestError):
    """Base class for media files that parse structurally but violate policy or track rules."""
    category = "validation"
    http_status = 422


class UnsupportedContainer(ValidationFailure):
    """Raised when ingestion policy does not allow the probed container format."""
    code = "UNSUPPORTED_CONTAINER"
    http_status = 415
    public_message = "This container format is not permitted."


class UnsupportedCodec(ValidationFailure):
    """Raised when a primary video or audio stream uses an unsupported codec."""
    code = "UNSUPPORTED_CODEC"
    public_message = "The file uses a codec that is not supported."


class MissingVideoStream(ValidationFailure):
    """Raised when the container has no usable video stream (e.g., audio-only files)."""
    code = "MISSING_VIDEO_STREAM"
    public_message = "The file contains no usable video stream."


class MissingAudioStream(ValidationFailure):
    """Raised when the container has no usable audio stream where audio is required."""
    code = "MISSING_AUDIO_STREAM"
    public_message = "The file contains no usable audio stream."


class UnsupportedStreamLayout(ValidationFailure):
    """Raised when stream counts, track combinations, or channel layouts are unsupported."""
    code = "UNSUPPORTED_STREAM_LAYOUT"
    public_message = "The stream layout of this file is not supported."


class DurationUnavailable(ValidationFailure):
    """Raised when ffprobe cannot determine a valid duration for the media file."""
    code = "DURATION_UNAVAILABLE"
    public_message = "The duration of the file could not be determined."


class DurationOutOfRange(ValidationFailure):
    """Raised when the video duration is shorter than the minimum or longer than the maximum."""
    code = "DURATION_OUT_OF_RANGE"
    public_message = "The video duration is outside the permitted range."


class ResolutionOutOfRange(ValidationFailure):
    """Raised when the video width or height falls outside configured dimension bounds."""
    code = "RESOLUTION_OUT_OF_RANGE"
    public_message = "The video resolution is outside the permitted range."


class MediaLimitExceeded(ValidationFailure):
    """Other configured limits (frame rate, bit rate, stream count). ``code`` is set per use."""
    code = "MEDIA_LIMIT_EXCEEDED"
    public_message = "The media exceeds a configured limit."


class CorruptMedia(ValidationFailure):
    """Raised when ffprobe detects damaged headers, truncated files, or malformed packets."""
    code = "CORRUPT_MEDIA"
    public_message = "The file is corrupted or malformed."


# --- Infrastructure errors -----------------------------------------------------------
class ToolError(IngestError):
    """Base class for failures invoking external media binaries (e.g., ffprobe)."""
    category = "tool"
    http_status = 503


class ToolNotFound(ToolError):
    """Raised when a required external CLI binary (such as ffprobe) is missing on the host."""
    code = "TOOL_NOT_FOUND"
    public_message = "A required media tool is not available on the server."


class ToolFailed(ToolError):
    """Raised when ffprobe/ffmpeg dies abnormally (killed by a signal, e.g. a crash on hostile input)."""
    code = "TOOL_FAILED"
    http_status = 500
    public_message = "The media tool failed unexpectedly."


class ToolTimeout(ToolError):
    """Raised when an external media inspection command exceeds its execution timeout."""
    code = "TOOL_TIMEOUT"
    http_status = 504
    retryable = True
    public_message = "Media analysis timed out."


class InsufficientStorage(IngestError):
    """Raised when the server lacks sufficient disk space to store the uploaded media."""
    code = "INSUFFICIENT_STORAGE"
    category = "resource"
    http_status = 507
    retryable = True
    public_message = "The server does not have enough storage space."


class StorageError(IngestError):
    """Raised when persisting the media file or ``video.json`` metadata fails due to I/O errors."""
    code = "STORAGE_ERROR"
    category = "storage"
    http_status = 500
    public_message = "The file could not be stored."


class VideoIdCollision(StorageError):
    """Raised when a generated ``video_id`` conflicts with an existing record; safe to retry."""
    code = "VIDEO_ID_COLLISION"
    retryable = True
    public_message = "Could not allocate a unique video id; please retry."


class ArtifactInvalid(StorageError):
    """Raised when a persisted artifact (e.g. ``metadata.json``) exists but fails schema validation."""
    code = "ARTIFACT_INVALID"
    public_message = "A stored artifact is invalid."


# --- Derived media (audio.wav, proxy.mp4, ...) ------------------------------------------
class DeriveError(IngestError):
    """Base class for failures while generating derived media."""

    category = "derive"
    http_status = 500


class DeriveFailed(DeriveError):
    """Raised when FFmpeg exits non-zero (or reports errors) while generating a derived file."""

    code = "DERIVE_FAILED"
    public_message = "Derived media could not be generated."


class OutputInvalid(DeriveError):
    """Raised when a generated file fails verification (missing, empty, wrong format, wrong timing)."""

    code = "DERIVED_OUTPUT_INVALID"
    public_message = "Generated media failed verification."


class SourceModified(DeriveError):
    """Raised when the stored original no longer matches its recorded hash or changed during processing."""

    code = "SOURCE_MODIFIED"
    public_message = "The original media does not match its recorded fingerprint."


class DerivedMediaExists(DeriveError):
    """Raised when derived media already exists and replacement was not requested."""

    code = "DERIVED_EXISTS"
    http_status = 409
    public_message = "Derived media already exists for this video."
