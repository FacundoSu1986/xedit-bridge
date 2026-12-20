"""Preparación de la copia local de SSEEdit y configuración de solo lectura."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import labgate

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"


@dataclass(frozen=True)
class Profile:
    target: str
    data_path: Path
    plugins: list[str]
    entries: dict


@dataclass(frozen=True)
class Config:
    root: Path
    identity: dict
    audit_only = True
    game = "sse"
    game_flag = "-SSE"
    timeout = 60
    max_timeout = 120
    max_field_chars = 1024
    max_response_chars = 200_000

    @property
    def xedit_exe(self) -> Path:
        return self.root / "engine" / "SSEEdit.exe"

    @property
    def work_dir(self) -> Path:
        return self.root / "work"

    def status(self):
        from .admission import _index

        index = _index(self)
        return {
            "game": self.game,
            "engine": "SSEEdit 4.1.5f",
            "audit_only": True,
            "profiles": sorted(index["targets"]),
            "last": index["last"],
        }

    def bound_timeout(self, timeout: int | None) -> int:
        value = self.timeout if timeout is None else timeout
        if type(value) is not int or not 5 <= value <= self.max_timeout:
            raise ValueError(f"timeout must be between 5 and {self.max_timeout} seconds")
        return value

    def environment(self) -> dict[str, str]:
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
            path.mkdir(parents=True, exist_ok=True)
        return {k: str(v) for k, v in paths.items()}


def _settings(instance: str, identity: dict) -> dict:
    return {
        "format": 1,
        "instance": instance,
        "audit_only": True,
        "allow_run_pascal": False,
        "product_identity": identity,
    }


def _mcp_example(directory: Path, cfg: Config) -> str:
    # Las rutas son propias de esta instalación. Los literales JSON también son cadenas TOML.
    def quote(value):
        return json.dumps(str(value), ensure_ascii=False)

    args = ["-I", "-S", "-B", str(directory / "run_mcp.py"), str(directory / "config.json")]
    lines = [
        "[mcp_servers.xedit_bridge_local]",
        f"command = {quote(sys.executable)}",
        f"args = {json.dumps(args, ensure_ascii=False)}",
        f"cwd = {quote(directory)}",
        "startup_timeout_sec = 30",
        "tool_timeout_sec = 300",
        "enabled = false",
        "",
        "[mcp_servers.xedit_bridge_local.env]",
    ]
    lines.extend(f"{key} = {quote(path)}" for key, path in cfg.environment().items())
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
    instance = uuid.uuid4().hex[:12]
    root = directory / ".bridge" / instance
    labgate.physical(root)
    root.mkdir(parents=True, exist_ok=False)
    cfg = Config(root, labgate.product_identity())
    cfg.xedit_exe.parent.mkdir()
    with exe.open("rb") as source, cfg.xedit_exe.open("xb") as output:
        shutil.copyfileobj(source, output)
    example = _mcp_example(directory, cfg)
    labgate.check_product(cfg)
    temporary = root / "setup.json"
    labgate.write(temporary, _settings(instance, cfg.identity))
    # En Windows rename falla si un segundo instalador acaba de publicar config.json.
    example_path = directory / "codex-mcp.example.toml"
    labgate.physical(example_path)
    with example_path.open("x", encoding="utf8") as stream:
        stream.write(example)
    os.rename(temporary, config)
    return config


def load(path: Path | None = None) -> Config:
    path = Path(path or CONFIG_PATH).absolute()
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
    cfg = Config(path.parent / ".bridge" / raw["instance"], identity)
    labgate.check_product(cfg)
    return cfg
