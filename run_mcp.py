"""Entry point for MCP clients: `python run_mcp.py`.

Kept at the project root so a client can launch it with an absolute path and no
working-directory assumptions.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from xedit_bridge.mcp_server import serve  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(serve(sys.argv[1] if len(sys.argv) > 1 else None))
