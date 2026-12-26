"""Replace UTF-8 text in a single step, after flushing it to disk."""

import contextlib
import os
import tempfile
from collections.abc import Callable
from pathlib import Path


def write_text(destination: Path, text: str, *, before_replace: Callable[[], None] | None = None):
    """Run any destination check after staging the file, immediately before replacement."""
    fd, temp = tempfile.mkstemp(dir=destination.parent, prefix=destination.name, suffix=".tmp")
    try:
        with open(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if before_replace is not None:
            before_replace()
        os.replace(temp, destination)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise
