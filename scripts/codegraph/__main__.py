"""Allow running ``python3 -m scripts.codegraph`` or ``python3 scripts/codegraph``."""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.codegraph.cli import main  # noqa: E402

raise SystemExit(main())
