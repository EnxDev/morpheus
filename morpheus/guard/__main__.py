from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))  # last, so no file there can pose as a standard module

from guard.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
