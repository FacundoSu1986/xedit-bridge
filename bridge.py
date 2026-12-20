"""Punto de entrada para ejecutar la consola en modo aislado de Python."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from xedit_bridge.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
