"""Replace UTF-8 text in a single step, after flushing it to disk."""

import contextlib
import os
import tempfile
from collections.abc import Callable
from pathlib import Path


def write_text(destination: Path, text: str, *, before_replace: Callable[[], None] | None = None, create: bool = False):
    """Publish flushed text atomically. With create=True an existing file wins."""
    fd, temp = tempfile.mkstemp(dir=destination.parent, prefix=destination.name, suffix=".tmp")
    try:
        with open(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if before_replace is not None:
            before_replace()
        if create:
            os.link(temp, destination)
            os.unlink(temp)
        else:
            os.replace(temp, destination)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise
