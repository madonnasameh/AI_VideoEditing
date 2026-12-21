class EditorError(Exception):
    """Base error for the lecture editor backend."""


class ManifestError(EditorError):
    pass


class UnknownArtifactType(EditorError):
    pass


class SchemaNotAvailable(EditorError):
    pass


class ArtifactValidationError(EditorError):
    pass


class ArtifactIntegrityError(EditorError):
    pass


class ApprovalRequired(EditorError):
    pass


class RevisionLimitExceeded(EditorError):
    pass


class StageTimeout(EditorError):
    pass


class StageInputError(EditorError):
    """Raised when a stage is missing required inputs or configuration."""


class StageNotImplemented(EditorError):
    pass


class UpstreamMissing(EditorError):
    pass
