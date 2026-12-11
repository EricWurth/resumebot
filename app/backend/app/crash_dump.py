"""Debug mode's crash dump: with JOBSEARCH_DEBUG on, Python's faulthandler writes where every thread was to
`<data folder>/logs/crash-<program>.log` when the process dies hard. Off, nothing is opened. The file is appended to
and kept open for the life of the process (faulthandler needs the descriptor to stay valid)."""

import faulthandler
from pathlib import Path
from typing import IO

_open: IO[str] | None = None


def enable(program: str, folder: Path | None, on: bool) -> Path | None:
    """Start the dump for this program when `on` and a data folder is known; returns its file, or None."""
    global _open
    if not on or folder is None:
        return None
    try:
        logs = folder / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        path = logs / f"crash-{program}.log"
        disable()
        _open = open(path, "a", encoding="utf-8")
        faulthandler.enable(file=_open, all_threads=True)
        return path
    except Exception:
        return None


def disable() -> None:
    global _open
    if _open is not None:
        try:
            faulthandler.disable()
            _open.close()
        except Exception:
            pass
        _open = None
