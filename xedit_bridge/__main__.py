import sys

from .cli import main

try:
    raise SystemExit(main())
except (ValueError, KeyError, OSError, RuntimeError) as exc:
    print(f"error: {exc}", file=sys.stderr)
    raise SystemExit(2)
