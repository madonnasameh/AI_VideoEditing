"""FastAPI router for video upload. Mount it in ``backend/api/main.py``
(I assumed that Anton will use FastAPI)"""
from __future__ import annotations
import logging
from collections.abc import Callable
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect
from backend.services.media.errors import (IngestError, MalformedUpload, UploadInterrupted)
from backend.services.media.models import (ErrorBody, ErrorResponse, UploadResponse, VideoRecord)
from backend.services.media.multipart import MultipartFileStream
from backend.services.media.service import MediaIngestService, to_response

log = logging.getLogger(__name__)

# Because `upload_video` reads `request.stream()` directly instead of using
# FastAPI's `UploadFile`, FastAPI cannot auto-generate the file upload schema.
# This dictionary injects the multipart binary file spec into OpenAPI/Swagger docs.
_UPLOAD_OPENAPI = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {"file": {"type": "string", "format": "binary"}},
                }
            }
        },
    }
}


def error_response(exc: IngestError) -> JSONResponse:
    """Serialise an error. Only ``public_message`` is exposed; ``detail`` goes to the log."""
    if exc.detail:
        log.warning("ingest error %s: %s", exc.code, exc.detail)
    body = ErrorResponse(
        error=ErrorBody(
            code=exc.code, category=exc.category, message=exc.public_message, retryable=exc.retryable
        )
    )
    return JSONResponse(status_code=exc.http_status, content=body.model_dump())


def create_media_router(get_service: Callable[[], MediaIngestService]) -> APIRouter:
    """Create and configure the media ``APIRouter`` with injected service access
    Args:
        get_service: Zero-argument factory/provider returning the active
            ``MediaIngestService`` instance for handling requests
    Returns:
        A configured FastAPI ``APIRouter`` exposing video upload and lookup routes
    """
    router = APIRouter(tags=["media"])

    @router.post(
        "/projects/{project_id}/videos",
        status_code=201,
        response_model=UploadResponse,
        openapi_extra=_UPLOAD_OPENAPI,
    )
    async def upload_video(project_id: str, request: Request):
        """Stream a multipart video upload into the media ingestion pipeline.
        Args:
            project_id: Identifier of the project that will own the uploaded video.
            request: Raw Starlette/FastAPI request used to stream incoming body chunks.
        Returns:
            An ``UploadResponse`` (HTTP 201) on success, or a structured
            ``JSONResponse`` error if validation, streaming, or ingestion fails.
        """
        service = get_service()
        try:
            content_length = _parse_content_length(request.headers.get("content-length"))

            # Wrap the raw async byte stream in a multipart parser that enforces size limits
            upload = MultipartFileStream(
                request.stream(),
                request.headers.get("content-type", ""),
                max_body_bytes=service.max_body_bytes(),
            )

            # Parse multipart part headers first to extract the original filename before streaming the binary file payload
            client_filename = await upload.read_headers()

            # Stream file chunks directly into the service without buffering the whole file
            record, report = await service.ingest(
                project_id, client_filename, upload.chunks(), content_length=content_length
            )
            return to_response(record, report)
        except ClientDisconnect:
            # Handle network drops or client cancellations mid-upload gracefully
            return error_response(UploadInterrupted(detail="client disconnected"))
        except IngestError as exc:
            return error_response(exc)

    @router.get("/projects/{project_id}/videos/{video_id}", response_model=VideoRecord)
    async def get_video(project_id: str, video_id: str):
        """Retrieve metadata and status for a specific video within a project
        Returns:
            The matching ``VideoRecord``, or a structured error ``JSONResponse``
        """
        try:
            return service_record(get_service(), project_id, video_id)
        except IngestError as exc:
            return error_response(exc)

    return router


def service_record(service: MediaIngestService, project_id: str, video_id: str) -> VideoRecord:
    """Fetch a single video record from the ingestion service"""
    return service.get_record(project_id, video_id)


def _parse_content_length(raw: str | None) -> int | None:
    """Parse and validate the HTTP ``Content-Length`` header"""
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise MalformedUpload(detail="bad Content-Length") from exc
    if value < 0:
        raise MalformedUpload(detail="negative Content-Length")
    return value
