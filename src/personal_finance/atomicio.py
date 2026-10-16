"""Atomic text writes for anything the pipeline regenerates.

A cron run can be killed at any instant — an OOM, a timeout, a shutdown, someone
pressing Ctrl-C on a manual invocation. `Path.write_text` truncates the file and
then streams into it, so a kill halfway through leaves a half-written file where a
complete one used to be. For a Beancount include or a registry record that means
the repository is invalid until the next run happens to rewrite the same path, and
"invalid until tomorrow" is a bad failure mode for a system whose whole job is to
be trustworthy about the past.

`os.replace` is atomic within a filesystem: readers see either the old file or the
new one, never a partial one. The temp file goes in the same directory so the rename
cannot cross a filesystem boundary.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def atomic_write_text(path: Path, text: str) -> None:
    """Write `text` to `path` so a crash leaves the previous content intact."""
    directory = path.parent
    directory.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=str(directory), prefix=f".{path.name}.",
        suffix=".tmp", delete=False)
    try:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
    except BaseException:
        handle.close()
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise
    os.replace(handle.name, path)
