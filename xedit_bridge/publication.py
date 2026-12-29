"""Permisos locales, procedencia y recuperación de publicaciones verificadas.

Orden de los bloqueos: instalación y después carpeta del mod. Ninguno se
mantiene al ejecutar xEdit. Un segundo cliente no puede mezclar dos registros
del historial ni ganar una carrera con disable-ai.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import fsx, labgate, locks
from .config import Config
from .patch import publish

SETTINGS = "authoring.json"
LEDGER = "authored.json"
PENDING = "publication.pending.json"
_RUN = re.compile("[a-f0-9]{16}")


def settings(cfg: Config) -> dict[str, Any] | None:
    path = cfg.root / SETTINGS
    fsx.physical(path)
    if not path.is_file():
        return None
    data = fsx.read(path)
    # Un permiso antiguo carece de identidad y de alcance. La actualización vuelve a lectura.
    if (
        isinstance(data, dict)
        and data.get("format") == 1
        and isinstance(data.get("output"), str)
        and Path(data["output"]).is_absolute()
    ):
        return None
    if (
        not isinstance(data, dict)
        or data.get("format") != 2
        or not isinstance(data.get("output"), str)
        or not Path(data["output"]).is_absolute()
        or not isinstance(data.get("replace"), bool)
        or not isinstance(data.get("approval"), bool)
        or not re.fullmatch("[0-9a-f]{32}", str(data.get("grant", "")))
    ):
        raise ValueError("Permiso de escritura inválido. Ejecutá 'bridge.py enable-ai' otra vez.")
    output = Path(data["output"])
    fsx.physical(output)
    if not output.is_dir() or data.get("directory_id") != fsx.signature(output)[:2]:
        return None  # Una carpeta nueva en la misma ruta necesita su propio permiso.
    return data


def ledger(cfg: Config) -> dict[str, dict]:
    path = cfg.root / LEDGER
    fsx.physical(path)
    data = fsx.read(path) if path.is_file() else {}
    if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
        raise ValueError(f"{LEDGER} inválido")
    return data


def digest(path: Path) -> str | None:
    fsx.physical(path)
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError(f"Se requiere un archivo independiente en {path}")
    return labgate.capture(path)["sha256"]


def published(cfg: Config, target: Path) -> dict | None:
    entry = ledger(cfg).get(target.name.lower())
    if (
        entry
        and Path(entry.get("path", "")) == target
        and entry.get("sha256")
        and digest(target) == entry["sha256"]
    ):
        return entry
    return None


def _folder(cfg: Config, output: Path) -> None:
    if not output.is_absolute():
        raise ValueError("La carpeta de salida debe ser una ruta absoluta")
    fsx.physical(output)
    if output.resolve().is_relative_to(cfg.root.resolve()):
        raise ValueError("La carpeta de salida no puede estar dentro de .bridge")
    if output.is_dir() and any(p.name.lower() == "skyrim.esm" for p in output.iterdir()):
        raise ValueError(
            "Esa es la carpeta Data del juego. Elegí una carpeta propia para los parches."
        )


def _owned_folder(cfg: Config, output: Path) -> None:
    """Mantener la carpeta autorizada dedicada a los plugins publicados aquí."""
    known = ledger(cfg)
    for p in output.iterdir():
        if p.suffix.lower() not in (".esp", ".esm", ".esl"):
            continue
        entry = known.get(p.name.lower())
        if (
            not entry
            or Path(entry.get("path", "")) != p
            or not entry.get("sha256")
            or digest(p) != entry["sha256"]
        ):
            raise ValueError(
                f"La carpeta ya tiene plugins de otro origen o editados ({p.name}). Elegí una carpeta vacía."
            )


def enable(
    cfg: Config, output: Path, *, allow_replace: bool = False, approval: bool = False
) -> dict:
    output = Path(output)
    _folder(cfg, output)
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with locks.exclusive(cfg.root):
        _recover(cfg)
        with locks.exclusive(output):
            _owned_folder(cfg, output)
            fsx.replace(
                cfg.root / SETTINGS,
                {
                    "format": 2,
                    "output": str(output),
                    "grant": uuid4().hex,
                    "directory_id": fsx.signature(output)[:2],
                    "replace": allow_replace,
                    "approval": approval,
                },
            )
    return {
        "ok": True,
        "enabled": True,
        "output": str(output),
        "replace": allow_replace,
        "approval": approval,
    }


def disable(cfg: Config) -> dict:
    with locks.exclusive(cfg.root):
        path = cfg.root / SETTINGS
        fsx.physical(path)
        path.unlink(missing_ok=True)
        fsx.physical(cfg.root / REFRESH)
        (cfg.root / REFRESH).unlink(missing_ok=True)
    return {"ok": True, "enabled": False}


def identities(report: dict) -> dict:
    return {
        r["key"]: [r["record"], r["signature"], r["editor_id"]]
        for r in report["records"]
        if r["op"] != "override"
    }


def compatible(cfg: Config, previous: dict | None, report: dict) -> None:
    """Los FormID locales de una partida guardada nunca se reasignan."""
    if previous is None:
        return
    if "identities" in previous:
        old, light = previous["identities"], previous["light"]
    else:
        # Migración de 1.6. La ausencia de evidencia no autoriza renumerar.
        run = str(previous.get("run", ""))
        if not _RUN.fullmatch(run):
            raise ValueError("No se puede validar la identidad de la publicación anterior")
        path = cfg.work_dir / "patches" / run / "report.json"
        fsx.physical(path)
        data = fsx.read(path)
        if (
            not data.get("ok")
            or data.get("patch", {}).get("sha256") != previous["sha256"]
            or not data.get("records")
            or "light" not in data
        ):
            raise ValueError("El informe anterior no corresponde al parche")
        old, light = identities(data), data["light"]
    new = identities(report)
    if light != report["light"] or any(new.get(k) != v for k, v in old.items()):
        raise ValueError(
            "No se permite cambiar ESL, FormID, firma, clave o EditorID de registros ya publicados"
        )


def _held(target: Path, run: str) -> Path:
    return target.with_name(f".{target.name}.{run}.previous.tmp")


def _move(source: Path, target: Path) -> None:
    """Sin sustituir un destino que apareció mientras se publicaba."""
    if os.name == "nt":
        os.rename(source, target)
    else:
        os.link(source, target)
        source.unlink()


def _complete(cfg: Config, target: Path, entry: dict, previous: dict | None) -> None:
    held = _held(target, entry["run"])
    if held.exists():
        if previous is None or digest(held) != previous["sha256"]:
            raise fsx.IntegrityChanged(f"El archivo anterior cambió. Se conserva en {held}")
        held.unlink()
    (cfg.root / PENDING).unlink(missing_ok=True)


def _recover(cfg: Config) -> None:
    """Bajo el mutex raíz. Un corte deja bytes nuevos comprobables o se revierte."""
    pending = cfg.root / PENDING
    fsx.physical(pending)
    if not pending.is_file():
        return
    intent = fsx.read(pending)
    entry, previous = intent["entry"], intent["previous"]
    target = Path(entry["path"])
    if not _RUN.fullmatch(entry["run"]) or target.suffix.lower() != ".esp":
        raise ValueError("Registro de recuperación inválido")
    _folder(cfg, target.parent)
    if entry.get("directory_id") != fsx.signature(target.parent)[:2]:
        raise fsx.IntegrityChanged("La carpeta de publicación cambió de identidad")
    held = _held(target, entry["run"])
    with locks.exclusive(target.parent):
        entries = ledger(cfg)
        key = target.name.lower()
        if entries.get(key) not in (previous, entry):
            raise fsx.IntegrityChanged("Otro trabajo modificó el historial de la publicación")
        actual = digest(target)
        if actual == entry["sha256"] and (
            previous is None or held.exists() or entries.get(key) == entry
        ):
            entries[key] = entry
            fsx.replace(cfg.root / LEDGER, entries)
        elif entries.get(key) == entry:
            raise fsx.IntegrityChanged(f"El archivo publicado cambió fuera del puente: {target}")
        elif actual is None and previous is not None and held.exists():
            _move(held, target)
        elif held.exists():
            raise fsx.IntegrityChanged(f"Se detectó una edición externa. Revisá {target} y {held}")
        # Sin renombrado y sin archivo retenido no hay nada que recuperar.
        _complete(cfg, target, entry, previous)


def recover(cfg: Config) -> None:
    with locks.exclusive(cfg.root):
        _recover(cfg)


def commit(
    cfg: Config,
    root: Path,
    target: Path,
    sha256: str,
    previous: dict | None,
    permission: dict | None,
    report: dict,
    *,
    revalidate: Callable[[], None],
    receipt: dict | None = None,
) -> dict:
    """Publicar únicamente el archivo verificado y persistir su recibo."""
    _folder(cfg, target.parent)
    if permission is None:
        target.parent.mkdir(parents=True, exist_ok=True)
    name = target.name.lower()
    source = root / "written.esp"
    held = _held(target, root.name)
    entry = {
        "path": str(target),
        "directory_id": fsx.signature(target.parent)[:2],
        "sha256": sha256,
        "run": root.name,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "light": report["light"],
        "identities": identities(report),
        "records": {
            r.get("record_key") or r.get("record"): r["signature"]
            for r in [*report["records"], *report.get("container_records", [])]
        },
        "masters": report["masters"],
        "must_load_after": report["must_load_after"],
        "receipt": receipt,
    }
    compatible(cfg, previous, report)
    if not _RUN.fullmatch(root.name) or digest(source) != sha256:
        raise fsx.IntegrityChanged("Los bytes verificados del parche cambiaron")
    with locks.exclusive(cfg.root):
        _recover(cfg)
        with locks.exclusive(target.parent):
            _folder(cfg, target.parent)
            revalidate()
            if permission is not None and (
                settings(cfg) != permission
                or Path(permission["output"]) != target.parent
                or (previous is not None and not permission["replace"])
            ):
                raise ValueError("El permiso de publicación se revocó o cambió")
            if permission is not None:
                _owned_folder(cfg, target.parent)
            entries = ledger(cfg)
            if entries.get(name) != previous or digest(target) != (previous or {}).get("sha256"):
                raise ValueError("El destino cambió o ya existe otra publicación con ese nombre")
            if previous is not None:
                backup = root / "previous.esp"
                fsx.physical(backup)
                if not backup.exists():
                    with target.open("rb") as reader, backup.open("xb") as writer:
                        shutil.copyfileobj(reader, writer)
                        writer.flush()
                        os.fsync(writer.fileno())
                if digest(backup) != previous["sha256"]:
                    raise fsx.IntegrityChanged("El parche cambió durante el respaldo")
                report["backup"] = str(backup)
            if fsx.signature(target.parent)[:2] != entry["directory_id"] or (
                permission is not None and settings(cfg) != permission
            ):
                raise fsx.IntegrityChanged("Cambió la carpeta o el permiso antes de publicar")
            fsx.replace(cfg.root / PENDING, {"entry": entry, "previous": previous})
            moved = installed = False
            try:
                if previous is not None:
                    _move(target, held)
                    moved = True
                    if digest(held) != previous["sha256"]:
                        raise fsx.IntegrityChanged("El parche cambió durante el reemplazo")
                publish(source, target, sha256)
                installed = True
                if digest(target) != sha256:
                    raise fsx.IntegrityChanged("El archivo publicado cambió")
                entries[name] = entry
                try:
                    fsx.replace(cfg.root / LEDGER, entries)
                except (OSError, ValueError, RuntimeError):
                    # Si ya se hizo el cambio atómico, el parche queda publicado.
                    if ledger(cfg).get(name) != entry:
                        raise
                    report.setdefault("warnings", []).append(
                        "Registro confirmado tras un error al finalizar la escritura."
                    )
            except (OSError, ValueError, RuntimeError):
                # Un error al registrar no puede borrar una edición ajena.
                if installed and digest(target) == sha256:
                    target.unlink()
                if moved:
                    _move(held, target)
                (cfg.root / PENDING).unlink(missing_ok=True)
                raise
            try:
                _complete(cfg, target, entry, previous)
            except (OSError, RuntimeError) as exc:
                report.setdefault("warnings", []).append(f"Publicado. Limpieza pendiente: {exc}")
    return {"path": str(target), "sha256": sha256, "bytes": source.stat().st_size}


REFRESH = "refresh-permission.json"


def refresh_grant(cfg: Config) -> dict | None:
    path = cfg.root / REFRESH
    fsx.physical(path)
    if not path.exists():
        return None
    data = fsx.read(path)
    if (
        not isinstance(data, dict)
        or data.get("format") != 1
        or not isinstance(data.get("prune"), bool)
        or not re.fullmatch("[0-9a-f]{32}", str(data.get("grant", "")))
    ):
        raise ValueError("Permiso de recaptura inválido")
    return data


def allow_refresh(cfg: Config, enabled: bool, *, prune: bool = False) -> dict:
    with locks.exclusive(cfg.root):
        path = cfg.root / REFRESH
        fsx.physical(path)
        if enabled:
            fsx.replace(path, {"format": 1, "grant": uuid4().hex, "prune": prune})
        else:
            path.unlink(missing_ok=True)
    return {"ok": True, "refresh": enabled, "prune": enabled and prune}


def permissions(cfg: Config) -> dict:
    grant = settings(cfg)
    refresh = refresh_grant(cfg)
    return {
        "read": True,
        "preview": True,
        "create": bool(grant),
        "replace": bool(grant and grant["replace"]),
        "approval_required": bool(grant and grant["approval"]),
        "refresh": bool(refresh),
        "prune": bool(refresh and refresh["prune"]),
    }
