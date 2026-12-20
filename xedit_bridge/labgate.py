"""Control local de integridad de los archivos usados en cada ejecución."""

import ctypes
import stat
import sys
from pathlib import Path

from .fsx import IntegrityChanged, physical, sha, signature, write
from .fsx import read as read

ENGINE_SHA = "ccb7ca9e6d826868b186b0b9a0fc012affb3fdc9688250583353e6d84e6a2545"


def check_platform():
    if sys.platform != "win32" or sys.version_info < (3, 11) or sys.maxsize < 2**32:
        raise RuntimeError("Requires 64-bit Python 3.11 or later on Windows")
    if ctypes.windll.shell32.IsUserAnAdmin():
        raise RuntimeError("Run as a standard user, without elevation")
    if ctypes.windll.kernel32.GetACP() != 1252:
        raise RuntimeError("The validated SSEEdit log encoding requires Windows ACP 1252")


def product_identity():
    root = Path(__file__).resolve().parents[1]
    files = [
        *sorted((root / "xedit_bridge").glob("*.py")),
        root / "run_admit.py",
        root / "run_mcp.py",
        root / "bridge.py",
    ]
    return {p.relative_to(root).as_posix(): sha(p) for p in files}


def check_product(cfg):
    check_platform()
    physical(cfg.xedit_exe)
    physical(cfg.work_dir)
    if cfg.xedit_exe.stat().st_nlink != 1 or sha(cfg.xedit_exe) != ENGINE_SHA:
        raise IntegrityChanged("Engine identity mismatch")
    current = product_identity()
    if current != cfg.identity:
        changed = sorted(
            name
            for name in current.keys() | cfg.identity.keys()
            if current.get(name) != cfg.identity.get(name) or name not in current
        )
        raise IntegrityChanged(
            "Código distinto del registrado en setup ("
            + ", ".join(changed)
            + "). Si actualizaste el código, verificá el origen y ejecutá setup --refresh."
        )


def capture(path: Path) -> dict:
    physical(path)
    before = signature(path)
    digest = sha(path)
    if before != signature(path):
        raise IntegrityChanged(f"File changed during hashing: {path.name}")
    return {"identity_size_mtime_links": before, "sha256": digest}


def check_admitted(cfg, profile):
    data = profile.data_path
    physical(data)
    # Fase 1: snapshots live under snapshots/, admissions under admissions/.
    # Both share the same Data/ + manifest.json layout and read-only invariant.
    if (
        data.parent.parent not in (cfg.root / "admissions", cfg.root / "snapshots")
        or data.name != "Data"
    ):
        raise IntegrityChanged("Unexpected audit directory")
    if set(profile.plugins) != set(profile.entries) or {p.name for p in data.iterdir()} != set(
        profile.plugins
    ):
        raise IntegrityChanged("Admitted files differ from the manifest")
    for path in data.iterdir():
        physical(path)
        info = path.stat()
        if (
            not path.is_file()
            or info.st_nlink != 1
            or not (info.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
        ):
            raise IntegrityChanged(f"Expected an independent read-only copy: {path.name}")
        if capture(path) != profile.entries[path.name]:
            raise IntegrityChanged(f"Input changed since admission: {path.name}")


class Transaction:
    """Contrastar contenido e identidad en ambos extremos y metadatos durante el proceso."""

    def __init__(self, cfg, profile, directory):
        self.cfg = cfg
        self.profile = profile
        self.directory = directory

    def __enter__(self):
        check_product(self.cfg)
        check_admitted(self.cfg, self.profile)
        write(self.directory / "before.json", self.profile.entries)
        return self

    def poll(self):
        for name, entry in self.profile.entries.items():
            if signature(self.profile.data_path / name) != entry["identity_size_mtime_links"]:
                raise IntegrityChanged(f"Input changed during audit: {name}")

    def __exit__(self, kind, value, tb):
        check_admitted(self.cfg, self.profile)
        check_product(self.cfg)
        write(self.directory / "after.json", self.profile.entries)


def transaction(cfg, profile, directory):
    return Transaction(cfg, profile, directory)
