"""Streaming ``multipart/form-data`` reader for exactly one file part named ``file``.
Starlette's ``request.form()`` spools every file part to disk before the handler runs, so a
size limit could only be enforced after the whole body was written. This reader parses the
body incrementally instead, enforcing a total body cap and exposing file bytes as an async
iterator for :func:`backend.services.media.upload.receive_stream`.
"""
from __future__ import annotations
from collections import deque
from collections.abc import AsyncIterable, AsyncIterator
from python_multipart.multipart import MultipartParser, parse_options_header
from backend.services.media.errors import (FileTooLarge, MalformedUpload, UploadInterrupted)

FILE_FIELD = "file"


class MultipartFileStream:
    """Incremental parser for a single-file ``multipart/form-data`` request body.
    Bridges ``python-multipart``'s push-style callbacks to an async pull interface:
    1. Call :meth:`read_headers` first to validate the upload and retrieve the filename.
    2. Iterate over :meth:`chunks` to stream the file payload while enforcing ``max_body_bytes``.
    """
    def __init__(self, body: AsyncIterable[bytes], content_type: str, *, max_body_bytes: int) -> None:
        """Validate the Content-Type header and initialize the streaming parser.
        Args:
            body: Async byte stream of the raw HTTP request body.
            content_type: Raw ``Content-Type`` header value from the request.
            max_body_bytes: Maximum allowed size (in bytes) for the entire request body.
        Raises:
            MalformedUpload: If ``content_type`` is not ``multipart/form-data`` or lacks a boundary.
        """
        # Extract the MIME type and boundary delimiter (e.g., boundary=----WebKitFormBoundary...)
        mime, params = parse_options_header(content_type)
        boundary = params.get(b"boundary")
        if mime.lower() != b"multipart/form-data" or not boundary:
            raise MalformedUpload(detail="expected multipart/form-data with a boundary")

        self._body: AsyncIterator[bytes] = body.__aiter__()
        self._max_body = max_body_bytes
        self._seen = 0  # Total raw body bytes consumed from the network so far

        # Queue bridging push callbacks (_on_part_data) to the pull generator (chunks)
        self._pending: deque[bytes] = deque()

        # Multipart state tracking
        self._parts = 0
        self._headers: dict[bytes, bytes] = {}
        self._field = b""
        self._value = b""
        self._headers_done = False
        self._part_done = False
        self._ended = False

        # Stores the first validation error encountered inside parser callbacks
        self._error: Exception | None = None
        self.filename: str | None = None

        self._parser = MultipartParser(
            boundary,
            {
                "on_part_begin": self._on_part_begin,
                "on_header_field": self._on_header_field,
                "on_header_value": self._on_header_value,
                "on_header_end": self._on_header_end,
                "on_headers_finished": self._on_headers_finished,
                "on_part_data": self._on_part_data,
                "on_part_end": self._on_part_end,
                "on_end": self._on_end,
            },
        )

    # ---- parser callbacks (never raise; record the first error instead) -------------
    def _fail(self, message: str) -> None:
        """Record a MalformedUpload error without raising inside parser callbacks"""
        if self._error is None:
            self._error = MalformedUpload(detail=message)

    def _on_part_begin(self) -> None:
        """Track part count and reject payloads containing more than one form part"""
        self._parts += 1
        if self._parts > 1:
            self._fail("more than one part")
        self._headers = {}

    def _on_header_field(self, data: bytes, start: int, end: int) -> None:
        """Accumulate header name bytes (a single header may span multiple chunks)"""
        self._field += data[start:end]

    def _on_header_value(self, data: bytes, start: int, end: int) -> None:
        """Accumulate header value bytes (a single value may span multiple chunks)"""
        self._value += data[start:end]

    def _on_header_end(self) -> None:
        """Store the completed header pair using a lowercase key and reset buffers"""
        self._headers[self._field.lower()] = self._value
        self._field, self._value = b"", b""

    def _on_headers_finished(self) -> None:
        """Validate Content-Disposition once all headers for the part are parsed"""
        disposition = self._headers.get(b"content-disposition")
        if disposition is None:
            return self._fail("part without Content-Disposition")

        kind, options = parse_options_header(disposition)
        name = options.get(b"name", b"").decode("utf-8", errors="replace")
        filename = options.get(b"filename")

        # Reject plain text fields (no filename) or fields not named "file"
        if kind.lower() != b"form-data" or name != FILE_FIELD or filename is None:
            return self._fail(f"expected a file part named {FILE_FIELD!r}")

        self.filename = filename.decode("utf-8", errors="replace")
        self._headers_done = True
        return None

    def _on_part_data(self, data: bytes, start: int, end: int) -> None:
        """Buffer valid file payload slices for downstream consumption"""
        if self._headers_done and self._parts == 1:
            self._pending.append(data[start:end])

    def _on_part_end(self) -> None:
        """Mark that the current part's closing boundary was reached"""
        self._part_done = True

    def _on_end(self) -> None:
        """Mark that the final multipart closing boundary (--boundary--) was reached"""
        self._ended = True

    # ---- pull interface -------------------------------------------------------------
    async def _feed_next(self) -> bool:
        """Read and parse one network chunk, enforcing the body size limit
        Returns:
            True if a chunk was read and parsed; False if the request body reached EOF
        Raises:
            FileTooLarge: If cumulative bytes read exceed ``max_body_bytes``
            MalformedUpload: If any parser callback recorded a structural error
        """
        try:
            chunk = await self._body.__anext__()
        except StopAsyncIteration:
            return False

        self._seen += len(chunk)
        if self._seen > self._max_body:
            raise FileTooLarge(detail="request body exceeds limit")

        self._parser.write(chunk)
        if self._error is not None:
            raise self._error
        return True

    async def read_headers(self) -> str:
        """Consume the body until the file part's headers are parsed
        Returns:
            The decoded filename from the ``Content-Disposition`` header
        Raises:
            FileTooLarge: If the body exceeds ``max_body_bytes`` before headers finish
            MalformedUpload: If the stream ends before a valid file part is found
        """
        while not self._headers_done:
            if not await self._feed_next():
                raise MalformedUpload(detail="no file part found")
        assert self.filename is not None
        return self.filename

    async def chunks(self) -> AsyncIterator[bytes]:
        """Yield decoded file bytes until the multipart stream completes
        Yields:
            Contiguous byte chunks belonging to the uploaded file
        Raises:
            FileTooLarge: If total body bytes exceed ``max_body_bytes``
            MalformedUpload: If multiple parts or invalid framing are encountered
            UploadInterrupted: If the body stream ends before the closing boundary
        """
        while True:
            # Drain any bytes buffered during read_headers() or the previous _feed_next()
            while self._pending:
                yield self._pending.popleft()
            if self._part_done and self._ended:
                break
            if not await self._feed_next():
                break

        # Flush any remaining buffered bytes and tell the parser the stream has ended
        while self._pending:
            yield self._pending.popleft()
        self._parser.finalize()

        if self._error is not None:
            raise self._error
        if not (self._part_done and self._ended):
            raise UploadInterrupted(detail="body ended before the closing boundary")
