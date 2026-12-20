"""Mantenimiento explícito de las copias locales. Solo se invoca desde la consola."""

import os
import re
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import admission, config, labgate, locks

_ID = re.compile("[a-f0-9]{16}")
_SESSION_FILES = {
    "owner.json",
    "plugins.txt",
    "ini/game.ini",
    "scripts/XBTask.pas",
    "cmd.txt",
    "command.json",
    "identity.json",
    "windows.json",
    "result.json",
    "run.log",
    "plugins.sseviewsettings",
    "integrity/before.json",
    "integrity/after.json",
}
_SESSION_DIRS = {"ini", "scripts", "settings", "backups", "temp", "saves", "cache", "integrity"}


@contextmanager
def _exclusive(root: Path):
    mutex = locks.ProcessMutex(locks.name_for(root))
    if not mutex.acquire(0):
        raise RuntimeError("Instalación ocupada. Reintentá al terminar la admisión.")
    try:
        yield
    finally:
        mutex.release()


def refresh(path: Path) -> dict:
    """Revalidar la instalación antes de aceptar explícitamente el código actualizado."""
    path = path.absolute()
    before = labgate.capture(path)
    old = config._read_settings(path)
    with _exclusive(old.root):
        current = config.Config(old.root, labgate.product_identity())
        labgate.check_product(current)
        for target in admission._index(current)["targets"]:
            profile = admission.profile_for(current, target)
            with _exclusive(profile.data_path):
                labgate.check_admitted(current, profile)
        if old.identity != current.identity:
            temp = old.root / f"refresh-{uuid.uuid4().hex}.tmp"
            with config.PendingFiles() as pending:
                pending.write_json(temp, config._settings(old.root.name, current.identity))
                labgate.check_product(current)
                if labgate.capture(path) != before:
                    raise labgate.IntegrityChanged(
                        "La configuración cambió durante la actualización"
                    )
                pending.publish(temp, path, replace=True)
    return {"ok": True, "updated": old.identity != current.identity, "config": str(path)}


class CleanupError(RuntimeError):
    """La retirada comenzó y puede quedar material pendiente."""


def _validate_copy(cfg: config.Config, folder: Path) -> tuple[set[str], set[str]]:
    manifest = folder / "manifest.json"
    labgate.physical(manifest)
    data = labgate.read(manifest)
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("closure"), list)
        or not isinstance(data.get("files"), dict)
    ):
        raise ValueError("Manifiesto inválido")
    names = [admission._plugin_name(n) for n in data["closure"]]
    target = admission._plugin_name(data.get("target", ""))
    if (
        target not in names
        or len(names) != len(set(names))
        or {p.name for p in folder.iterdir()} != {"Data", "manifest.json"}
    ):
        raise ValueError("Copia desconocida")
    # Si un intento se interrumpió, volver a comprobar cada copia restante.
    # El manifiesto es el último archivo que se retira.
    remaining = folder / "Data"
    labgate.physical(remaining)
    present = [f.name for f in remaining.iterdir()]
    if not set(present).issubset(names) or set(names) != set(data["files"]):
        raise ValueError("El contenido difiere del manifiesto")
    entries = {n: data["files"][n] for n in present}
    labgate.check_admitted(cfg, config.Profile(target, remaining, present, entries))
    return {"manifest.json", *("Data/" + name for name in names)}, {"Data"}


def _clear(folder: Path, allowed: set[str], directories: set[str], apply: bool) -> int:
    # Inventariar primero. Ante un archivo ajeno se conserva la carpeta entera.
    pending = [folder]
    files = {}
    dirs = []
    while pending:
        current = pending.pop()
        labgate.physical(current)
        dirs.append(current)
        for child in current.iterdir():
            labgate.physical(child)
            name = child.relative_to(folder).as_posix()
            if child.is_dir() and name in directories:
                pending.append(child)
            elif name in allowed and child.is_file() and child.stat().st_nlink == 1:
                files[child] = labgate.signature(child)
            else:
                raise ValueError(f"Elemento inesperado en {folder.name}")
    if apply:
        marker = folder / ("manifest.json" if "manifest.json" in allowed else "owner.json")
        try:
            for item in sorted(files, key=lambda p: p == marker):
                labgate.physical(item)
                if labgate.signature(item) != files[item]:
                    raise labgate.IntegrityChanged("La copia cambió durante la limpieza")
                attributes = item.stat()
                readonly = attributes.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
                if readonly:
                    item.chmod(stat.S_IWRITE)
                try:
                    item.unlink()
                except OSError:
                    labgate.physical(item)
                    if readonly and item.exists() and os.path.samestat(attributes, item.stat()):
                        item.chmod(stat.S_IREAD)
                    raise
            for directory in reversed(dirs):
                labgate.physical(directory)
                directory.rmdir()
        except (OSError, labgate.IntegrityChanged) as exc:
            raise CleanupError(f"Limpieza incompleta en {folder.name}: {exc}") from exc
    return sum(entry[2] for entry in files.values())


def _folders(root: Path) -> list[Path]:
    labgate.physical(root)
    if not root.exists():
        return []
    result = []
    for folder in root.iterdir():
        if _ID.fullmatch(folder.name):
            labgate.physical(folder)
            if folder.is_dir():
                result.append(folder)
    return sorted(result, key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)


def _owner(session: Path) -> str:
    marker = session / "owner.json"
    labgate.physical(marker)
    data = labgate.read(marker)
    if (
        not isinstance(data, dict)
        or data.get("session_id") != session.name
        or not isinstance(data.get("admission_id"), str)
        or not _ID.fullmatch(data["admission_id"])
    ):
        raise ValueError("Sesión sin identificación válida")
    return data["admission_id"]


def clean(cfg: config.Config, keep_last: int, unused_admissions: bool, apply: bool) -> dict:
    """Respetar el índice de admisiones y el mutex de cada sesión en curso."""
    if keep_last < 0:
        raise ValueError("--keep-last debe ser cero o mayor")
    candidates, skipped, errors = [], [], []
    with _exclusive(cfg.root):
        labgate.check_product(cfg)
        copies = cfg.root / "admissions"
        sessions = _folders(cfg.work_dir / "runs")[keep_last:]
        expired = []
        if unused_admissions:
            index = admission._index(cfg)
            if not index["targets"]:
                raise ValueError("Falta el índice de admisiones. Se conservan todas las copias.")
            for name in index["targets"]:
                labgate.check_admitted(cfg, admission.profile_for(cfg, name))
            referenced = {entry["id"] for entry in index["targets"].values()}
            expired = [folder for folder in _folders(copies) if folder.name not in referenced]
        for folder in [*sessions, *expired]:
            relative = folder.relative_to(cfg.root).as_posix()
            try:
                is_copy = folder.parent == copies
                version = folder.name if is_copy else _owner(folder)
                with _exclusive(copies / version / "Data"):
                    if is_copy:
                        files, dirs = _validate_copy(cfg, folder)
                    else:
                        files, dirs = _SESSION_FILES, _SESSION_DIRS
                    size = _clear(folder, files, dirs, apply)
                candidates.append({"path": relative, "bytes": size})
            except CleanupError as exc:
                errors.append({"path": relative, "reason": str(exc)})
            except (ValueError, RuntimeError, OSError) as exc:
                skipped.append({"path": relative, "reason": str(exc)})
    return {
        "ok": not errors,
        "errors": errors,
        "dry_run": not apply,
        "candidates": candidates,
        "skipped": skipped,
        "bytes": sum(item["bytes"] for item in candidates),
    }
