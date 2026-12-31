"""Where a render may write: inside the output folder of its project, and never over the source video."""

from __future__ import annotations

import os
from pathlib import Path

from backend.services.render.errors import UnsafeOutputPath


def require_safe_output(output_path: Path, source_path: Path, output_root: Path) -> Path:
    """Check an output path before anything is written.

    Links and ``..`` are resolved first, so the real target is checked and not its spelling.

    Args:
        output_path: The video to create.
        source_path: The original video.
        output_root: Existing folder that must contain the output.
    Returns:
        The absolute path, without links.
    Raises:
        FileNotFoundError: If ``output_root`` does not exist.
        UnsafeOutputPath: If the output is the source, is a link, or is not inside ``output_root``.
    """
    root = output_root.resolve(strict=True)
    resolved = output_path.resolve()
    if _is_same_file(output_path, source_path):
        raise UnsafeOutputPath(f"the output is the source video itself: {output_path}")
    if output_path.is_symlink():
        raise UnsafeOutputPath(f"the output is a link: {output_path}")
    if root not in resolved.parents:
        raise UnsafeOutputPath(f"the output {output_path} is not inside the output folder {root}")
    return resolved


def _is_same_file(first: Path, second: Path) -> bool:
    if first.resolve() == second.resolve():
        return True
    try:
        return os.path.samefile(first, second)  # hard links have different paths
    except OSError:  # one of them does not exist
        return False
