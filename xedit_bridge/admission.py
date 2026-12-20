"""Resolución de plugins y masters de Skyrim SE en MO2 o una carpeta Data."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import struct
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from . import config as cfgmod
from . import labgate, locks

PROFILE = "admitted"
CORE = ("Skyrim.esm", "Update.esm", "Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm")
HEADER_LIMIT = 1024 * 1024
PLUGIN = re.compile(r'[^\\/:*?"<>|\x00-\x1f]+\.(?:esm|esp|esl)', re.I)


@dataclass(frozen=True)
class Mo2:
    base: Path
    game_data: Path
    mods: Path
    overwrite: Path
    profiles: Path


def _plugin_name(name: str) -> str:
    if (
        not isinstance(name, str)
        or not PLUGIN.fullmatch(name)
        or Path(name).name != name
        or name.strip() != name
        or Path(name).is_reserved()
        or name.startswith("-")
    ):
        raise ValueError(f"invalid plugin name: {name!r}")
    return name


def _component(kind: str, name: str) -> str:
    if (
        not name
        or name.endswith(".")
        or Path(name).is_reserved()
        or name in (".", "..")
        or any(c in name for c in "\\/:")
        or name.strip() != name
    ):
        raise ValueError(f"unsafe MO2 {kind} name: {name!r}")
    return name


def _ini_value(raw: str) -> str:
    def unquote(value: str) -> str:
        if len(value) >= 2 and value[0] == value[-1] == '"':
            return value[1:-1]
        return value

    value = unquote(raw.strip())
    if value.startswith("@ByteArray(") and value.endswith(")"):
        value = unquote(value[len("@ByteArray(") : -1])
    return value.replace("\\\\", "\\")


def read_instance(instance: str | os.PathLike[str]) -> Mo2:
    """Read-only view of a (portable) MO2 instance from its ``ModOrganizer.ini``."""
    base = Path(os.path.abspath(instance))
    ini = (
        next(
            (p for p in base.iterdir() if p.name.lower() == "modorganizer.ini" and p.is_file()),
            None,
        )
        if base.is_dir()
        else None
    )
    if ini is None:
        raise ValueError(f"not an MO2 instance (no ModOrganizer.ini): {base}")
    values: dict[str, str] = {}
    section = ""
    for line in ini.read_text(encoding="utf-8-sig", errors="strict").splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
        elif "=" in line and not line.startswith((";", "#")):
            key, raw = line.split("=", 1)
            values[f"{section}/{key.strip().lower()}"] = _ini_value(raw)
    root = Path(values.get("settings/base_directory") or base)
    if not root.is_absolute():
        raise ValueError("Expected an absolute MO2 base directory")
    game = values.get("general/gamepath", "").replace("%BASE_DIR%", str(root))
    if not game or not Path(game).is_absolute():
        raise ValueError(f"Expected an absolute MO2 gamePath: {ini}")

    def setting(key: str, default: str) -> Path:
        path = Path((values.get(f"settings/{key}") or default).replace("%BASE_DIR%", str(root)))
        if not path.is_absolute():
            raise ValueError(f"Expected an absolute path for {key}")
        return path

    return Mo2(
        base=Path(os.path.abspath(root)),
        game_data=Path(os.path.abspath(game)) / "Data",
        mods=setting("mod_directory", "%BASE_DIR%/mods"),
        overwrite=setting("overwrite_directory", "%BASE_DIR%/overwrite"),
        profiles=setting("profiles_directory", "%BASE_DIR%/profiles"),
    )


def enabled_mods(view: Mo2, profile: str) -> list[str]:
    """Enabled mods of an MO2 profile, highest priority first (top of ``modlist.txt``)."""
    modlist = view.profiles / _component("profile", profile) / "modlist.txt"
    if not modlist.is_file():
        raise ValueError(f"MO2 profile not found: {profile!r}")
    return [
        _component("mod", line[1:].strip())
        for line in modlist.read_text(encoding="utf-8-sig", errors="strict").splitlines()
        if line.startswith("+")
    ]


def sources(view: Mo2, profile: str) -> dict[str, tuple[str, Path]]:
    """Winning file per plugin name (lower-case key), with MO2's precedence: overwrite, mods (top first), game Data."""
    locations = [
        ("overwrite", view.overwrite),
        *((f"mod:{mod}", view.mods / mod) for mod in enabled_mods(view, profile)),
        ("game", view.game_data),
    ]
    table: dict[str, tuple[str, Path]] = {}
    for origin, folder in locations:
        if not folder.is_dir():
            continue
        for path in folder.iterdir():
            if path.is_file() and path.suffix.lower() in (".esm", ".esp", ".esl"):
                table.setdefault(path.name.lower(), (origin, path))
    return table


def masters(path: str | os.PathLike[str]) -> list[str]:
    """Masters declared in the TES4 header, in order. Bounded and strict: anything unexpected is refused."""
    with Path(path).open("rb") as stream:
        head = stream.read(24)
        if len(head) < 24 or head[:4] != b"TES4":
            raise ValueError(f"not a plugin (no TES4 header): {Path(path).name}")
        size, flags = struct.unpack_from("<II", head, 4)
        if size > HEADER_LIMIT:
            raise ValueError(f"TES4 header too large: {Path(path).name}")
        if flags & 0x40000:
            raise ValueError(f"compressed TES4 header refused: {Path(path).name}")
        data = stream.read(size)
    if len(data) != size:
        raise ValueError(f"truncated TES4 header: {Path(path).name}")
    found: list[str] = []
    pos = 0
    large: int | None = None
    while pos < len(data):
        if pos + 6 > len(data):
            raise ValueError(f"truncated TES4 subrecord: {Path(path).name}")
        kind, length = data[pos : pos + 4], struct.unpack_from("<H", data, pos + 4)[0]
        if kind == b"XXXX":
            # A subrecord over 64 KiB (e.g. USSEP's ONAM): XXXX carries its uint32 size; the next one declares 0.
            if length != 4 or large is not None or pos + 10 + 6 > len(data):
                raise ValueError(f"malformed XXXX size prefix in {Path(path).name}")
            large = struct.unpack_from("<I", data, pos + 6)[0]
            pos += 10
            continue
        if large is not None:
            if length != 0:
                raise ValueError(f"XXXX followed by a sized subrecord in {Path(path).name}")
            length, large = large, None
        if pos + 6 + length > len(data):
            raise ValueError(f"truncated TES4 subrecord: {Path(path).name}")
        if kind == b"MAST":
            name = data[pos + 6 : pos + 6 + length].split(b"\0")[0].decode("cp1252")
            try:
                found.append(_plugin_name(name))
            except ValueError as exc:
                raise ValueError(f"unsafe master name in {Path(path).name}: {name!r}") from exc
        pos += 6 + length
    return found


def closure(table: dict[str, tuple[str, Path]], target: str) -> list[str]:
    """Load order to audit ``target``: the five core masters, then every other master before its dependents."""
    order: list[str] = []
    done: set[str] = set()
    missing: set[str] = set()

    # Postorden iterativo para que la profundidad de los masters no agote la pila.
    active: dict[str, None] = {}
    stack = [(name, False) for name in reversed((*CORE, target))]
    while stack:
        name, exiting = stack.pop()
        key = name.lower()
        if exiting:
            del active[key]
            done.add(key)
            order.append(table[key][1].name)
            continue
        if key in done:
            continue
        if key in active:
            raise ValueError("master cycle: " + " -> ".join([*active, key]))
        if key not in table:
            missing.add(name)
            continue
        active[key] = None
        stack.append((name, True))
        stack.extend((parent, False) for parent in reversed(masters(table[key][1])))
    if missing:
        raise ValueError(
            "missing masters (not in overwrite, enabled mods or game Data): "
            + ", ".join(sorted(missing))
        )
    core = {name.lower() for name in CORE}
    return sorted(order, key=lambda n: n.lower() not in core)


def _copy(src: Path, writer: BinaryIO) -> str:
    """Physical copy (never a link); returns the SHA-256 of the bytes written."""
    digest = hashlib.sha256()
    with src.open("rb") as reader:
        for chunk in iter(lambda: reader.read(1024 * 1024), b""):
            digest.update(chunk)
            writer.write(chunk)
    return digest.hexdigest()


def _valid_digest(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) is not None


def _index(cfg):
    path = cfg.root / "admissions.json"
    labgate.physical(path)
    if not path.exists():
        return {"targets": {}, "last": None}
    index = labgate.read(path)
    if not isinstance(index, dict) or not isinstance(index.get("targets"), dict):
        raise ValueError("Invalid admissions index")
    targets = index["targets"]
    last = index.get("last")
    if not isinstance(last, str) or _plugin_name(last).lower() not in targets:
        raise ValueError("Invalid last target in admissions index")
    ids: set[str] = set()
    for name, pointer in targets.items():
        if (
            _plugin_name(name).lower() != name
            or not isinstance(pointer, dict)
            or not isinstance(pointer.get("id"), str)
            or not re.fullmatch(r"[0-9a-f]{16}", pointer["id"])
            or pointer["id"] in ids
            or not _valid_digest(pointer.get("sha256"))
        ):
            raise ValueError(f"Invalid admission pointer for {name}")
        ids.add(pointer["id"])
    return index


def _valid_entry(entry: object) -> bool:
    if not isinstance(entry, dict) or not _valid_digest(entry.get("sha256")):
        return False
    signature = entry.get("identity_size_mtime_links")
    return (
        isinstance(signature, list)
        and len(signature) == 5
        and all(type(n) is int for n in signature)
    )


def profile_for(cfg: cfgmod.Config, target: str | None = None) -> cfgmod.Profile:
    index = _index(cfg)
    requested = target if target is not None else index.get("last")
    key = _plugin_name(requested).lower() if requested is not None else None
    if key not in index["targets"]:
        raise ValueError(f"{target or 'Plugin'} not admitted. Run run_admit.py first.")
    pointer = index["targets"][key]
    root = cfg.root / "admissions" / pointer["id"]
    path = root / "manifest.json"
    labgate.physical(path)
    if labgate.sha(path) != pointer.get("sha256"):
        raise labgate.IntegrityChanged("Admission manifest changed")
    manifest = labgate.read(path)
    if (
        not isinstance(manifest, dict)
        or not isinstance(manifest.get("files"), dict)
        or not isinstance(manifest.get("closure"), list)
    ):
        raise ValueError("Invalid admission manifest")
    name = _plugin_name(manifest.get("target", ""))
    names = [_plugin_name(n) for n in manifest["closure"]]
    if name.lower() != key or name not in names or len(names) != len(set(n.lower() for n in names)):
        raise ValueError("Inconsistent admission target")
    files = manifest["files"]
    if set(names) != set(files) or not all(_valid_entry(entry) for entry in files.values()):
        raise ValueError("Invalid admission file entries")
    return cfgmod.Profile(name, root / "Data", names, files)


def admit(instance, profile, target, cfg: cfgmod.Config, *, data_dir: Path | None = None):
    """Publicar una copia completa por objetivo. Una falla deja vigente la copia anterior."""
    target = _plugin_name(target)
    labgate.check_product(cfg)
    if data_dir is not None:
        if instance or profile or not data_dir.is_dir():
            raise ValueError("Use a Data folder or an MO2 instance and profile")
        table = {
            p.name.lower(): ("data", p)
            for p in data_dir.iterdir()
            if p.is_file() and p.suffix.lower() in (".esp", ".esm", ".esl")
        }
    else:
        if not instance or not profile:
            raise ValueError("--mo2 requires --profile")
        table = sources(read_instance(instance), profile)
    if target.lower() not in table:
        raise ValueError(f"{target} not found in the selected source")
    target = _plugin_name(table[target.lower()][1].name)
    mutex = locks.ProcessMutex(locks.name_for(cfg.root))
    if not mutex.acquire(locks.ADMISSION_TIMEOUT):
        raise RuntimeError("Another admission is in progress")
    try:
        return _publish(cfg, table, target)
    finally:
        mutex.release()


def _publish(cfg, table, target):
    names = [_plugin_name(n) for n in closure(table, target)]
    inputs = {n: table[n.lower()][1] for n in names}
    original = {n: labgate.capture(path) for n, path in inputs.items()}
    index = _index(cfg)
    key = target.lower()
    previous = profile_for(cfg, target) if key in index["targets"] else None
    reuse = (
        previous
        and previous.plugins == names
        and all(previous.entries[n]["sha256"] == original[n]["sha256"] for n in names)
    )
    with cfgmod.PendingFiles() as pending:
        if previous is not None and reuse:
            labgate.check_admitted(cfg, previous)
            root = previous.data_path.parent
        else:
            root = cfg.root / "admissions" / uuid.uuid4().hex[:16]
            pending.mkdir(root)
            data = root / "Data"
            pending.mkdir(data)
            entries = {}
            for name, src in inputs.items():
                dst = data / name
                with pending.open(dst) as output:
                    digest = _copy(src, output)
                if digest != original[name]["sha256"] or dst.samefile(src):
                    raise labgate.IntegrityChanged(f"Invalid copy of {name}")
                os.chmod(dst, stat.S_IREAD)
                entries[name] = labgate.capture(dst)
                if entries[name]["sha256"] != digest:
                    raise labgate.IntegrityChanged(f"Copy changed: {name}")
            copied = {n.lower(): ("copy", data / n) for n in names}
            if closure(copied, target) != names:
                raise labgate.IntegrityChanged("Master list changed during admission")
            labgate.check_admitted(cfg, cfgmod.Profile(target, data, names, entries))
            pending.write_json(
                root / "manifest.json", {"target": target, "closure": names, "files": entries}
            )
        if any(
            labgate.signature(src) != original[n]["identity_size_mtime_links"]
            for n, src in inputs.items()
        ):
            raise labgate.IntegrityChanged("Source changed during admission")
        labgate.check_product(cfg)
        manifest = root / "manifest.json"
        index["targets"][key] = {"id": root.name, "sha256": labgate.sha(manifest)}
        index["last"] = target
        temp = cfg.root / f"index-{uuid.uuid4().hex}.tmp"
        pending.write_json(temp, index)
        pending.publish(temp, cfg.root / "admissions.json", replace=True)
    return {
        "ok": True,
        "admission_id": root.name,
        "target": target,
        "closure": names,
        "copied": [] if reuse else names,
        "reused": names if reuse else [],
        # Se reemplaza la referencia del índice y se conserva la copia anterior.
        "replaced": [] if previous is None or reuse else [previous.data_path.parent.name],
        "data": str(root / "Data"),
        "manifest": str(manifest),
    }
