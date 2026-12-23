"""Copiar un plugin y sus dependencias (o --snapshot, el load order completo) para auditar."""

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
    parser.add_argument("--plugin", help="plugin file name, e.g. Mod.esp")
    parser.add_argument(
        "--snapshot",
        action="store_true",
        help="copy the whole effective load order as one snapshot (Fase 1)",
    )
    parser.add_argument("--language", help="idioma de los textos, p. ej. spanish")
    args = parser.parse_args(argv)
    if not args.snapshot and not args.plugin:
        parser.error("--plugin is required unless --snapshot is used")
    try:
        cfg = config.load(args.config)
        if args.snapshot:
            result = admission.admit_snapshot(
                args.mo2, args.profile, cfg, data_dir=args.data, language=args.language
            )
        else:
            result = admission.admit(
                args.mo2,
                args.profile,
                args.plugin,
                cfg,
                data_dir=args.data,
                language=args.language,
            )
    except (ValueError, OSError, RuntimeError, KeyError) as exc:
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
