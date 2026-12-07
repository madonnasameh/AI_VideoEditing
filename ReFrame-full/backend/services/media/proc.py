"""The only place in the media package that runs external programs.
Rules enforced here: argument lists only, never a shell, no stdin, a minimal environment,
a mandatory timeout, and bounded captured output.
"""
from __future__ import annotations
import os
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from backend.services.media.errors import ToolNotFound, ToolTimeout

# Hard limits on captured output to prevent unbounded memory growth from noisy or malformed media files
_MAX_STDERR_CHARS = 8_192
_MAX_STDOUT_BYTES = 16 * 1024 * 1024


def _minimal_env() -> dict[str, str]:
    """Environment for child tools: PATH and a C locale, nothing else from the parent (no secrets).
    Windows additionally needs SYSTEMROOT (and PATHEXT) for process start-up and DLL loading.
    """
    env = {"PATH": os.environ.get("PATH", ""), "LC_ALL": "C"}
    if os.name == "nt":
        for key in ("SYSTEMROOT", "PATHEXT", "TEMP", "TMP"):
            if key in os.environ:
                env[key] = os.environ[key]
    return env


@dataclass(frozen=True)
class ToolResult:
    """Immutable container for the outcome of an external command execution.
    Attributes:
        returncode: Process exit status (``0`` typically indicates success).
        stdout: Raw standard output bytes, truncated to ``_MAX_STDOUT_BYTES``.
        stderr: UTF-8 decoded standard error text, truncated to ``_MAX_STDERR_CHARS``.
    """
    returncode: int
    stdout: bytes
    stderr: str


def resolve_tool(name_or_path: str) -> str:
    """Return an absolute path for a tool, or raise :class:`ToolNotFound`."""
    found = shutil.which(name_or_path)
    if found is None:
        raise ToolNotFound(detail=f"{name_or_path!r} not found on PATH")
    return found


def run_tool(argv: Sequence[str], *, timeout_s: float) -> ToolResult:
    """Execute an external program safely without a shell and return bounded output.
    A non-zero exit code is not treated as an exception here: for corrupt media it
    is an expected outcome, and callers inspect ``ToolResult.returncode`` to decide
    how to proceed.
    Args:
        argv: Non-empty sequence of argument strings, starting with the executable
        timeout_s: Maximum wall-clock execution time in seconds before termination
    Returns:
        A :class:`ToolResult` containing the exit code and truncated ``stdout``/``stderr``
    Raises:
        TypeError: If ``argv`` is empty, a bare ``str``, or contains non-string elements
        ValueError: If any argument contains an embedded NUL (``\\x00``) byte
        ToolTimeout: If execution exceeds ``timeout_s`` seconds
        ToolNotFound: If the target binary does not exist or lacks execute permissions
    """
    if not argv or not all(isinstance(a, str) for a in argv):
        raise TypeError("argv must be a non-empty sequence of str")
    if any("\x00" in a for a in argv):
        # OS execve() expects NUL-terminated C strings and rejects embedded NUL bytes
        raise ValueError("argv must not contain NUL characters")
    if isinstance(argv, str):  # defensive: a bare string would be split per character
        raise TypeError("argv must be a list, not a string")

    try:
        completed = subprocess.run(
            list(argv),
            # Close stdin so interactive tool prompts fail immediately instead of hanging
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout_s,
            check=False,
            # Strip parent secrets from env and force deterministic C/ASCII locale output
            env=_minimal_env(),
            # Detach from controlling TTY and isolate process group on POSIX systems
            start_new_session=(os.name == "posix"),
        )
    except subprocess.TimeoutExpired as exc:
        raise ToolTimeout(
            detail=f"{os.path.basename(argv[0])} exceeded {timeout_s}s"
        ) from exc
    except (FileNotFoundError, PermissionError) as exc:
        raise ToolNotFound(
            detail=f"cannot execute {os.path.basename(argv[0])}: {exc}"
        ) from exc

    # Replace invalid UTF-8 sequences so binary garbage in stderr never crashes decoding
    stderr = completed.stderr.decode("utf-8", errors="replace")[:_MAX_STDERR_CHARS]
    return ToolResult(
        completed.returncode, completed.stdout[:_MAX_STDOUT_BYTES], stderr
    )
