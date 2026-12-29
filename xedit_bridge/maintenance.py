"""Mantenimiento explícito de las copias locales. Solo se invoca desde la consola."""

import os
import re
import stat
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

from . import admission, config, fsx, jobs, labgate, locks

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
    "plan.json",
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
        index = admission._snapshot_index(current)
        last = index["last"]
        recapture = None
        if last is not None:
            # Las demás copias se vuelven a comprobar cada vez que se usan.
            profile, origin_ok = admission._snapshot_and_origin(current, last)
            with _exclusive(profile.data_path):
                labgate.check_admitted(current, profile)
            if not origin_ok:
                # En 1.6 se podía reutilizar la copia de A tras elegir B. Conservar los
                # bytes y la evidencia, sin inventar el perfil que la persona quiere.
                recapture = last
                index["last"] = None
                fsx.replace(current.root / "snapshots.json", index)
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
    response = {"ok": True, "updated": old.identity != current.identity, "config": str(path)}
    if recapture is not None:
        response.update(
            recapture_required=recapture,
            warning="El perfil de la última captura es ambiguo. Repetí admit-snapshot con el perfil deseado.",
        )
    return response


class CleanupError(RuntimeError):
    """La retirada comenzó y puede quedar material pendiente."""


def _validate_copy(cfg: config.Config, folder: Path) -> tuple[set[str], set[str]]:
    manifest = folder / "manifest.json"
    labgate.physical(manifest)
    data = labgate.read(manifest)
    # Una admisión guarda el cierre de un objetivo; un snapshot, el orden completo.
    listed = data.get("load_order", data.get("closure")) if isinstance(data, dict) else None
    if not isinstance(listed, list) or not listed or not isinstance(data.get("files"), dict):
        raise ValueError("Manifiesto inválido")
    names = [admission._plugin_name(n) for n in listed]
    target = admission._plugin_name(data.get("target") or names[-1])
    texts = admission._manifest_texts(data)["strings"]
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
    present = [f.name for f in remaining.iterdir() if f.name != labgate.STRINGS]
    if not set(present).issubset(names) or set(names) != set(data["files"]):
        raise ValueError("El contenido difiere del manifiesto")
    subfolder = remaining / labgate.STRINGS
    labgate.physical(subfolder)
    kept = [f.name for f in subfolder.iterdir()] if subfolder.is_dir() else []
    if not set(kept).issubset(texts):
        raise ValueError("El contenido difiere del manifiesto")
    labgate.check_admitted(
        cfg,
        config.Profile(
            target,
            remaining,
            present,
            {n: data["files"][n] for n in present},
            strings={n: texts[n] for n in kept},
        ),
    )
    files = {f"Data/{name}" for name in names}
    files |= {f"Data/{labgate.STRINGS}/{name}" for name in texts}
    return {"manifest.json", *files}, {"Data", f"Data/{labgate.STRINGS}"}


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
                readonly = (
                    getattr(attributes, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY
                )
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


def _owner(cfg: config.Config, session: Path) -> Path:
    """Carpeta Data que usó una sesión: su mutex indica si el motor sigue trabajando."""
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
    parents = {
        "admissions": cfg.root / "admissions",
        "snapshots": cfg.root / "snapshots",
        "patches": cfg.work_dir / "patches",
    }
    kind = data.get("kind", "admissions")
    if kind not in parents:
        raise ValueError("Sesión sin identificación válida")
    return parents[kind] / data["admission_id"] / "Data"


def _remove(cfg: config.Config, folder: Path, apply: bool) -> int:
    """Retirar una copia que ningún índice usa, con el mutex que toma el motor."""
    with _exclusive(folder / "Data"):
        files, dirs = _validate_copy(cfg, folder)
        return _clear(folder, files, dirs, apply)


def _drop_snapshots(cfg: config.Config, keep: int, apply: bool, report: dict) -> None:
    """Conservar los ``keep`` snapshots más recientes; el último siempre queda."""
    index = admission._snapshot_index(cfg)
    folders = _folders(cfg.root / "snapshots")
    if not folders:
        return
    if not index.get("last"):
        raise ValueError("Falta una captura activa. Repetí admit-snapshot antes de limpiar.")
    admission.snapshot_for(cfg, index["last"])
    known = [folder.name for folder in folders if folder.name in index["snapshots"]]
    kept = [index["last"], *(name for name in known if name != index["last"])][: max(keep, 1)]

    def remove(folder: Path) -> int:
        with _exclusive(folder / "Data"):
            files, dirs = _validate_copy(cfg, folder)
            if folder.name in index["snapshots"]:
                pointer = index["snapshots"][folder.name]
                if labgate.sha(folder / "manifest.json") != pointer["sha256"]:
                    raise labgate.IntegrityChanged("El manifiesto de la captura cambió")
                # Desvincular únicamente una vez que se pueda retirar esta copia.
                # Si la eliminación se interrumpe, el manifiesto permite retomarla.
                if apply:
                    updated = dict(index["snapshots"])
                    del updated[folder.name]
                    fsx.replace(cfg.root / "snapshots.json", {**index, "snapshots": updated})
                    index["snapshots"] = updated
            return _clear(folder, files, dirs, apply)

    for folder in folders:
        if folder.name not in kept:
            _attempt(cfg, folder, lambda f=folder: remove(f), report)


def _attempt(cfg: config.Config, folder: Path, action, report: dict) -> None:
    relative = folder.relative_to(cfg.root).as_posix()
    try:
        report["candidates"].append({"path": relative, "bytes": action()})
    except CleanupError as exc:
        report["errors"].append({"path": relative, "reason": str(exc)})
    except (ValueError, RuntimeError, OSError) as exc:
        report["skipped"].append({"path": relative, "reason": str(exc)})


def prune_snapshots(
    cfg: config.Config, keep: int = 2, *, validate: Callable[[], None] | None = None
) -> list[str]:
    """Retirar snapshots viejos después de una captura nueva. Cada uno ocupa varios GB."""
    report: dict = {"candidates": [], "skipped": [], "errors": []}
    with _exclusive(cfg.root):
        if validate is not None:
            validate()
        _drop_snapshots(cfg, keep, True, report)
    return [Path(item["path"]).name for item in report["candidates"]]


def _session(cfg: config.Config, folder: Path, apply: bool) -> int:
    with _exclusive(_owner(cfg, folder)):
        return _clear(folder, _SESSION_FILES, _SESSION_DIRS, apply)


def _staging(folder: Path, apply: bool) -> int:
    """Copia del orden de carga que dejó una exportación interrumpida."""
    data = folder / "Data"
    with _exclusive(data):
        labgate.physical(data)
        size = sum(p.stat().st_size for p in data.rglob("*") if p.is_file())
        if apply:
            fsx.remove_tree(data)
    return size


def _history(cfg: config.Config, keep: int, apply: bool, report: dict) -> None:
    """Retirar trabajos terminados. Cada respuesta paginada debe identificar a su dueño."""
    root = cfg.work_dir / "mcp_jobs"
    responses = cfg.work_dir / "responses"
    expired: set[tuple[str, str]] = set()
    for path in [root, responses]:
        labgate.physical(path)

    def remove_job(folder: Path) -> int:
        labgate.physical(folder)
        with _exclusive(folder):
            state_path, response_path = folder / "state.json", folder / "response.json"
            for path in [state_path, response_path]:
                labgate.physical(path)
            state = fsx.read(state_path)
            if (
                not isinstance(state, dict)
                or state.get("job_id") != folder.name
                or state.get("status") not in ("done", "failed", "cancelled")
                or not re.fullmatch(r"xedit_[a-z_]+", str(state.get("tool", "")))
            ):
                raise ValueError("Trabajo en curso, interrumpido o desconocido")
            result = fsx.read(response_path)
            if (
                not isinstance(result, dict)
                or result.get("job_id") != folder.name
                or type(result.get("ok")) is not bool
                or result.get("status") != state["status"]
            ):
                raise ValueError("La respuesta no corresponde al trabajo")
            count = _clear(folder, {"state.json", "response.json"}, set(), apply)
            if isinstance(result.get("result_id"), str):
                expired.add((folder.name, result["result_id"]))
            return count

    def remove_result(path: Path, identity: list[int]) -> int:
        labgate.physical(path)
        if not path.is_file() or identity[4] != 1 or fsx.signature(path) != identity:
            raise fsx.IntegrityChanged("La respuesta cambió durante la limpieza")
        if apply:
            path.unlink()
        return identity[2]

    def newest(path: Path):
        return path.lstat().st_mtime_ns, path.name

    if root.exists():
        folders = sorted(
            (p for p in root.iterdir() if jobs._JOB_ID.fullmatch(p.name)), key=newest, reverse=True
        )
        for folder in folders[keep:]:
            _attempt(cfg, folder, lambda f=folder: remove_job(f), report)
    if responses.exists():
        kept = 0
        paths = sorted(
            (
                p
                for p in responses.iterdir()
                if p.suffix == ".json" and jobs._RESULT_ID.fullmatch(p.stem)
            ),
            key=newest,
            reverse=True,
        )
        for path in paths:
            try:
                labgate.physical(path)
                signature = fsx.signature(path)
                data = fsx.read(path)
                if (
                    not isinstance(data, dict)
                    or data.get("id") != path.stem
                    or not jobs._RESULT_ID.fullmatch(str(data.get("nonce", "")))
                    or not isinstance(data.get("text"), str)
                    or "job_id" not in data
                ):
                    raise ValueError("Respuesta sin identificación válida")
                owner = data["job_id"]
                if owner is None:
                    # Las consultas inmediatas no tienen carpeta de trabajo.
                    if kept < keep:
                        kept += 1
                        continue
                elif not isinstance(owner, str) or (owner, path.stem) not in expired:
                    continue
                _attempt(cfg, path, lambda p=path, s=signature: remove_result(p, s), report)
            except (ValueError, RuntimeError, OSError) as exc:
                report["skipped"].append(
                    {"path": path.relative_to(cfg.root).as_posix(), "reason": str(exc)}
                )


def clean(
    cfg: config.Config,
    keep_last: int,
    unused_admissions: bool,
    apply: bool,
    old_snapshots: bool = False,
    *,
    mcp_history: bool = False,
) -> dict:
    """Respetar los índices de copias y el mutex de cada sesión en curso."""
    if keep_last < 0:
        raise ValueError("--keep-last debe ser cero o mayor")
    report: dict = {"candidates": [], "skipped": [], "errors": []}
    with _exclusive(cfg.root):
        labgate.check_product(cfg)
        expired = []
        if unused_admissions:
            index = admission._index(cfg)
            if not index["targets"]:
                raise ValueError("Falta el índice de admisiones. Se conservan todas las copias.")
            for name in index["targets"]:
                labgate.check_admitted(cfg, admission.profile_for(cfg, name))
            referenced = {entry["id"] for entry in index["targets"].values()}
            expired = [f for f in _folders(cfg.root / "admissions") if f.name not in referenced]
        for folder in _folders(cfg.work_dir / "runs")[keep_last:]:
            _attempt(cfg, folder, lambda f=folder: _session(cfg, f, apply), report)
        for folder in _folders(cfg.work_dir / "patches"):
            if (folder / "Data").exists():
                _attempt(cfg, folder, lambda f=folder: _staging(f, apply), report)
        for folder in expired:
            _attempt(cfg, folder, lambda f=folder: _remove(cfg, f, apply), report)
        if mcp_history:
            _history(cfg, keep_last, apply, report)
        if old_snapshots:
            _drop_snapshots(cfg, 1, apply, report)
    return {
        "ok": not report["errors"],
        "errors": report["errors"],
        "dry_run": not apply,
        "candidates": report["candidates"],
        "skipped": report["skipped"],
        "bytes": sum(item["bytes"] for item in report["candidates"]),
    }
