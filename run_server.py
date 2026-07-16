"""Source-tree launcher that does not depend on editable-install path hooks."""

from __future__ import annotations

import sys
from importlib import import_module
from pathlib import Path

SOURCE_DIRECTORY = Path(__file__).resolve().parent / "src"
sys.path.insert(0, str(SOURCE_DIRECTORY))


if __name__ == "__main__":
    import_module("logitech_sync_mcp.server").main()
