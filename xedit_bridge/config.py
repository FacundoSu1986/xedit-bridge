"""Preparación de la copia local de SSEEdit y configuración de solo lectura."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from . import labgate

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"


def order_matches(loaded: object, expected: list[str]) -> bool:
    """Solo se admite, como extra, una instancia del módulo interno SkyrimSE.exe."""
    if not isinstance(loaded, list) or not all(isinstance(n, str) for n in loaded):
        return False
    names = [n.lower() for n in loaded]
    if "skyrimse.exe" in names:
        names.remove("skyrimse.exe")
    return names == [n.lower() for n in expected]


class PendingFiles:
    """Conservar únicamente las copias que se llegaron a publicar."""

    def __init__(self) -> None:
        self.created: list[tuple[Path, os.stat_result]] = []
        self.publishing: Path | None = None

    def __enter__(self):
        return self

    def mkdir(self, path: Path) -> None:
        labgate.physical(path)
        path.mkdir(parents=True, exist_ok=False)
        self.created.append((path, path.stat()))

    def open(self, path: Path) -> BinaryIO:
        labgate.physical(path)
        stream = path.open("xb")
        try:
            self.created.append((path, os.fstat(stream.fileno())))
        except BaseException:
            stream.close()
            raise
        return stream

    def write_json(self, path: Path, value: dict) -> None:
        with self.open(path) as output:
            output.write((json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf8"))

    def publish(self, temporary: Path, destination: Path, *, replace: bool) -> None:
        labgate.physical(destination)
        self.publishing = temporary
        if replace:
            os.replace(temporary, destination)
        else:
            # En Windows falla si otra instalación acaba de publicar config.json.
            os.rename(temporary, destination)

    def __exit__(self, kind, error, tb) -> None:
        if error is None or (self.publishing is not None and not self.publishing.exists()):
            # Una interrupción posterior al rename no debe retirar datos ya publicados.
            return
        for path, original in reversed(self.created):
            try:
                labgate.physical(path)
                current = path.stat()
                if not os.path.samestat(original, current):
                    continue
                if stat.S_ISDIR(current.st_mode):
                    path.rmdir()
                elif current.st_nlink == 1:
                    if current.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY:
                        path.chmod(stat.S_IWRITE)
                    path.unlink()
            except FileNotFoundError:
                continue
            except (OSError, labgate.IntegrityChanged) as exc:
                error.add_note(f"No se pudo retirar el archivo temporal {path}: {exc}")


@dataclass(frozen=True)
class Profile:
    target: str
    data_path: Path
    plugins: list[str]
    entries: dict
    # Snapshot (Fase 1): when this profile comes from a full load-order
    # snapshot, these carry the snapshot identity and the effective order.
    # Admissions leave them None for backward compatibility.
    snapshot_id: str | None = None
    load_order: list[str] | None = None
    masters: dict | None = None
    # Textos localizados (Data/Strings) que acompañan a los plugins del snapshot.
    strings: dict = field(default_factory=dict)
    language: str = "english"
    missing_strings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Config:
    root: Path
    identity: dict

    @property
    def audit_only(self) -> bool:
        from . import publication

        return publication.settings(self) is None

    game = "sse"
    game_flag = "-SSE"
    # Un orden de carga grande tarda varios minutos en abrirse: el límite tiene que cubrirlo.
    timeout = 300
    max_timeout = 1800
    max_field_chars = 1024
    max_response_chars = 200_000

    @property
    def xedit_exe(self) -> Path:
        return self.root / "engine" / "SSEEdit.exe"

    @property
    def work_dir(self) -> Path:
        return self.root / "work"

    def status(self):
        from . import authoring, publication, win32uia
        from .admission import _index, _snapshot_index

        index = _index(self)
        snapshots = _snapshot_index(self)
        writing = authoring.settings(self)
        return {
            "game": self.game,
            "engine": "SSEEdit 4.1.5f",
            "audit_only": writing is None,
            "permissions": publication.permissions(self),
            "dialog_preference": "uia" if win32uia.preferred() else "ctypes",
            "profiles": sorted(index["targets"]),
            "last": index["last"],
            "snapshots": sorted(snapshots["snapshots"]),
            "last_snapshot": snapshots["last"],
            "default_timeout_s": self.timeout,
            "max_timeout_s": self.max_timeout,
            "ai_writing": {
                "enabled": writing is not None,
                "output": writing["output"] if writing else None,
            },
        }

    def bound_timeout(self, timeout: int | None) -> int:
        value = self.timeout if timeout is None else timeout
        if type(value) is not int or not 5 <= value <= self.max_timeout:
            raise ValueError(f"timeout must be between 5 and {self.max_timeout} seconds")
        return value

    def environment(self, *, pending: PendingFiles | None = None) -> dict[str, str]:
        # También los procesos iniciados desde un cliente MCP reciben carpetas propias.
        user = self.work_dir / "User"
        paths = {
            "TEMP": self.work_dir / "Temp",
            "TMP": self.work_dir / "Temp",
            "USERPROFILE": user,
            "APPDATA": user / "AppData/Roaming",
            "LOCALAPPDATA": user / "AppData/Local",
        }
        for path in paths.values():
            labgate.physical(path)
            if pending is None:
                path.mkdir(parents=True, exist_ok=True)
            else:
                # El trabajo y sus subcarpetas nacen después de crear la raíz exclusiva.
                directory = self.root
                for component in path.relative_to(self.root).parts:
                    directory /= component
                    if not directory.is_dir():
                        pending.mkdir(directory)
        return {k: str(v) for k, v in paths.items()}


def _settings(instance: str, identity: dict) -> dict:
    return {
        "format": 1,
        "instance": instance,
        "audit_only": True,
        "allow_run_pascal": False,
        "product_identity": identity,
    }


def _mcp_args(directory: Path) -> list[str]:
    return ["-I", "-S", "-B", str(directory / "run_mcp.py"), str(directory / "config.json")]


def _mcp_json(directory: Path, cfg: Config, pending: PendingFiles) -> dict:
    """Bloque ``mcpServers`` que usan Claude Desktop, Claude Code, Cursor y otros clientes."""
    server = {
        "command": sys.executable,
        "args": _mcp_args(directory),
        "env": cfg.environment(pending=pending),
    }
    return {"mcpServers": {"xedit-bridge": server}}


def _mcp_example(directory: Path, cfg: Config, pending: PendingFiles) -> str:
    # Las rutas son propias de esta instalación. Los literales JSON también son cadenas TOML.
    def quote(value):
        return json.dumps(str(value), ensure_ascii=False)

    args = _mcp_args(directory)
    lines = [
        "[mcp_servers.xedit_bridge_local]",
        f"command = {quote(sys.executable)}",
        f"args = {json.dumps(args, ensure_ascii=False)}",
        f"cwd = {quote(directory)}",
        "startup_timeout_sec = 30",
        f"tool_timeout_sec = {cfg.max_timeout}",
        "enabled = false",
        "",
        "[mcp_servers.xedit_bridge_local.env]",
    ]
    lines.extend(f"{key} = {quote(path)}" for key, path in cfg.environment(pending=pending).items())
    return "\n".join(lines) + "\n"


def setup(exe: Path, directory: Path = ROOT) -> Path:
    """Publicar la configuración al final, una vez verificada la copia privada."""
    labgate.check_platform()
    directory = directory.absolute()
    config = directory / "config.json"
    labgate.physical(directory)
    if config.exists():
        raise ValueError("Already configured. Use status or prepare a fresh checkout.")
    if not exe.is_file() or labgate.sha(exe) != labgate.ENGINE_SHA:
        raise ValueError("Expected SSEEdit.exe 4.1.5f (32-bit) with the documented SHA-256")
    example_path = directory / "codex-mcp.example.toml"
    labgate.physical(example_path)
    if example_path.exists():
        raise FileExistsError(f"Ya existe el ejemplo MCP: {example_path}")
    json_path = directory / "mcp.example.json"
    labgate.physical(json_path)
    if json_path.exists():
        raise FileExistsError(f"Ya existe el ejemplo MCP: {json_path}")
    instance = uuid.uuid4().hex[:12]
    root = directory / ".bridge" / instance
    with PendingFiles() as pending:
        pending.mkdir(root)
        cfg = Config(root, labgate.product_identity())
        pending.mkdir(cfg.xedit_exe.parent)
        with exe.open("rb") as source, pending.open(cfg.xedit_exe) as output:
            shutil.copyfileobj(source, output)
        example = _mcp_example(directory, cfg, pending)
        labgate.check_product(cfg)
        temporary = root / "setup.json"
        pending.write_json(temporary, _settings(instance, cfg.identity))
        with pending.open(example_path) as stream:
            stream.write(example.encode("utf8"))
        pending.write_json(json_path, _mcp_json(directory, cfg, pending))
        pending.publish(temporary, config, replace=False)
    return config


def load(path: Path | None = None) -> Config:
    cfg = _read_settings(Path(path or CONFIG_PATH).absolute())
    labgate.check_product(cfg)
    return cfg


def _read_settings(path: Path) -> Config:
    if sys.platform != "win32":
        raise RuntimeError("xEdit Bridge requiere Windows x64 para ejecutar el motor")
    labgate.physical(path)
    if not path.is_file():
        raise ValueError("Run bridge.py setup --xedit <SSEEdit.exe> first.")
    raw = labgate.read(path)
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("instance"), str)
        or not re.fullmatch("[0-9a-f]{12}", str(raw.get("instance", "")))
    ):
        raise ValueError("Invalid installation identifier")
    identity = raw.get("product_identity")
    if (
        not isinstance(identity, dict)
        or raw != _settings(raw["instance"], identity)
        or raw["audit_only"] is not True
        or raw["allow_run_pascal"] is not False
        or type(raw["format"]) is not int
    ):
        raise ValueError("Expected an unmodified audit-only configuration")
    return Config(path.parent / ".bridge" / raw["instance"], identity)
