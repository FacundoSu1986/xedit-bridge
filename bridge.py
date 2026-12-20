"""Punto de entrada para ejecutar la consola en modo aislado de Python."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
if sys.platform != "win32":
    raise SystemExit("xEdit Bridge requires Windows x64")
from xedit_bridge.cli import main  # noqa: E402

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, KeyError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1)
