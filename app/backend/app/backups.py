"""The app's door to the one implementation of a backup: `scripts/lib/backupfile.py` (stdlib only), which the update's
backup script and the restore script use too. The engine's nightly backup (`jobsearch/work/night_backup.py`) and the
owner door's `health` call it through here, so making, checking, compressing and pruning a backup are written once.

The file is loaded from the checkout the app runs from (the repository's `scripts/lib`), the same way `setup_cli` finds
`stack.py`."""

import importlib
import sys
from pathlib import Path
from types import ModuleType

LIB = Path(__file__).resolve().parents[3] / "scripts" / "lib"


def _load() -> ModuleType:
    if str(LIB) not in sys.path:
        sys.path.append(str(LIB))
    return importlib.import_module("backupfile")


#: The shared module: `make`, `write`, `prune`, `listed`, `days_kept`, `DEFAULT_DAYS` and the name patterns.
files = _load()
