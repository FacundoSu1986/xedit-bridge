"""Control local de integridad de los archivos usados en cada ejecución."""

import ctypes
import stat
import sys
from collections.abc import Iterable
from pathlib import Path

from .fsx import IntegrityChanged, physical, sha, signature, write
from .fsx import read as read
from .fsx import replace as replace

#: Carpeta de textos localizados dentro de Data.
STRINGS = "Strings"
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


def inputs(profile) -> dict[str, dict]:
    """Todos los archivos declarados, con su ruta relativa a Data: plugins y textos."""
    texts = getattr(profile, "strings", None) or {}
    return {**profile.entries, **{f"{STRINGS}/{name}": entry for name, entry in texts.items()}}


def _listing(profile) -> set[str]:
    """Contenido real de Data. Una carpeta Strings no declarada cuenta como archivo ajeno."""
    data = profile.data_path
    physical(data)
    found = {item.name for item in data.iterdir()}
    if getattr(profile, "strings", None) and STRINGS in found and (data / STRINGS).is_dir():
        physical(data / STRINGS)
        found.remove(STRINGS)
        found |= {f"{STRINGS}/{item.name}" for item in (data / STRINGS).iterdir()}
    return found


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
    declared = inputs(profile)
    if set(profile.plugins) != set(profile.entries) or _listing(profile) != set(declared):
        raise IntegrityChanged("Admitted files differ from the manifest")
    for name, entry in declared.items():
        path = data / name
        physical(path)
        info = path.stat()
        if (
            not path.is_file()
            or info.st_nlink != 1
            or not (info.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
        ):
            raise IntegrityChanged(f"Expected an independent read-only copy: {path.name}")
        if capture(path) != entry:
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
        write(self.directory / "before.json", inputs(self.profile))
        return self

    def poll(self):
        for name, entry in inputs(self.profile).items():
            if signature(self.profile.data_path / name) != entry["identity_size_mtime_links"]:
                raise IntegrityChanged(f"Input changed during audit: {name}")

    def __exit__(self, kind, value, tb):
        check_admitted(self.cfg, self.profile)
        check_product(self.cfg)
        write(self.directory / "after.json", inputs(self.profile))


def transaction(cfg, profile, directory):
    return Transaction(cfg, profile, directory)


class PatchTransaction:
    """Integrity gate for the Fase 4 export staging area.

    Same content rules as :class:`check_admitted` -- every declared input must
    be the single physical, read-only, hash-matching file the manifest
    captured -- but the staging ``Data`` lives under ``work/patches/<run>``
    instead of ``root/admissions|snapshots``, and session A may legitimately
    contain the new patch file (``allowed_new``) before Python injects it into
    the manifest. Nothing outside the declared inputs may appear.
    """

    def __init__(self, cfg, profile, directory, allowed_new: Iterable[str] = ()) -> None:
        self.cfg = cfg
        self.profile = profile
        self.directory = Path(directory)
        self.allowed_new = {name.lower() for name in allowed_new}

    def __enter__(self) -> "PatchTransaction":
        check_product(self.cfg)
        self._verify()
        write(self.directory / "before.json", inputs(self.profile))
        return self

    def _verify(self) -> None:
        data = self.profile.data_path
        physical(data)
        if not data.is_dir() or data.name != "Data":
            raise IntegrityChanged(f"Staging is not a Data folder: {data}")
        declared = inputs(self.profile)
        listed = _listing(self.profile)
        expected = set(declared)
        missing = expected - listed
        extras = {item for item in listed - expected if item.lower() not in self.allowed_new}
        if missing or extras:
            raise IntegrityChanged(
                f"Staging differs from its manifest: missing={sorted(missing)} "
                f"unexpected={sorted(extras)}"
            )
        for extra in listed - expected:
            candidate = data / extra
            physical(candidate)
            if not candidate.is_file() or candidate.stat().st_nlink != 1:
                raise IntegrityChanged(f"Unexpected shared or invalid patch output: {extra}")
        for name, entry in declared.items():
            path = data / name
            physical(path)
            info = path.stat()
            if not path.is_file() or info.st_nlink != 1:
                raise IntegrityChanged(f"Input changed: {name}")
            # st_file_attributes only exists on Windows; on other platforms
            # there is no read-only attribute to enforce.
            attrs = getattr(info, "st_file_attributes", None)
            if attrs is not None and not attrs & stat.FILE_ATTRIBUTE_READONLY:
                raise IntegrityChanged(f"Input is not read-only: {name}")
            if capture(path) != entry:
                raise IntegrityChanged(f"Input changed: {name}")

    def poll(self) -> None:
        """Cheap signature check on every engine step (Transaction.poll)."""
        for name, entry in inputs(self.profile).items():
            if signature(self.profile.data_path / name) != entry["identity_size_mtime_links"]:
                raise IntegrityChanged(f"Input changed during audit: {name}")

    def __exit__(self, _type, _value, _traceback) -> None:
        check_product(self.cfg)
        self._verify()
        write(self.directory / "after.json", inputs(self.profile))


def patch_transaction(cfg, profile, directory, allowed_new: Iterable[str] = ()) -> PatchTransaction:
    """Factory mirroring :func:`transaction` for :class:`PatchTransaction`."""
    return PatchTransaction(cfg, profile, directory, allowed_new)
