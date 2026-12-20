"""Copiar un plugin y sus dependencias desde MO2 o Data para su auditoría local."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from xedit_bridge import admission, config  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Admit a plugin and its masters for a native audit."
    )
    parser.add_argument("config", nargs="?", type=Path)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--mo2", type=Path, help="Folder containing ModOrganizer.ini")
    sources.add_argument(
        "--data", type=Path, help="Folder containing the plugin and all its masters"
    )
    parser.add_argument("--profile", help="MO2 profile name")
    parser.add_argument("--plugin", required=True, help="plugin file name, e.g. Mod.esp")
    args = parser.parse_args(argv)
    try:
        cfg = config.load(args.config)
        result = admission.admit(args.mo2, args.profile, args.plugin, cfg, data_dir=args.data)
    except (ValueError, OSError, RuntimeError, KeyError) as exc:
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
