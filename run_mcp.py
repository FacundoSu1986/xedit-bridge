"""Entry point for MCP clients: `python run_mcp.py`.

Kept at the project root so a client can launch it with an absolute path and no
working-directory assumptions.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from xedit_bridge.cli import main  # noqa: E402

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Servidor MCP de xEdit Bridge por stdio.")
    parser.add_argument("config", nargs="?", help="Ruta de config.json")
    args = parser.parse_args()
    raise SystemExit(main(["mcp", "--config", args.config] if args.config else ["mcp"]))
