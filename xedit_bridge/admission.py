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
    value = raw.strip()
    if value.startswith("@ByteArray(") and value.endswith(")"):
        value = value[len("@ByteArray(") : -1]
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
    game = values.get("general/gamepath")
    if not game or not Path(game).is_absolute():
        raise ValueError(f"MO2 instance without gamePath: {ini}")
    root = Path(values.get("settings/base_directory") or base)

    if not root.is_absolute():
        raise ValueError("Expected an absolute MO2 base directory")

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

    def visit(name: str, chain: tuple[str, ...]) -> None:
        key = name.lower()
        if key in done:
            return
        if key in chain:
            raise ValueError("master cycle: " + " -> ".join([*chain, key]))
        if key not in table:
            missing.add(name)
            return
        for master in masters(table[key][1]):
            visit(master, (*chain, key))
        done.add(key)
        order.append(table[key][1].name)

    for core in CORE:
        visit(core, ())
    visit(target, ())
    if missing:
        raise ValueError(
            "missing masters (not in overwrite, enabled mods or game Data): "
            + ", ".join(sorted(missing))
        )
    core_files = [n for n in order if n.lower() in {c.lower() for c in CORE}]
    return [*core_files, *(n for n in order if n.lower() not in {c.lower() for c in CORE})]


def _copy(src: Path, dst: Path) -> str:
    """Physical copy (never a link); returns the SHA-256 of the bytes written."""
    digest = hashlib.sha256()
    with src.open("rb") as reader, dst.open("xb") as writer:
        for chunk in iter(lambda: reader.read(1024 * 1024), b""):
            digest.update(chunk)
            writer.write(chunk)
    return digest.hexdigest()


def _index(cfg):
    path = cfg.root / "admissions.json"
    labgate.physical(path)
    if not path.exists():
        return {"targets": {}, "last": None}
    index = labgate.read(path)
    if not isinstance(index, dict) or not isinstance(index.get("targets"), dict):
        raise ValueError("Invalid admissions index")
    return index


def profile_for(cfg: cfgmod.Config, target: str | None = None) -> cfgmod.Profile:
    index = _index(cfg)
    requested = target if target is not None else index.get("last")
    key = _plugin_name(requested).lower() if requested is not None else None
    if key not in index["targets"]:
        raise ValueError(f"{target or 'Plugin'} not admitted. Run run_admit.py first.")
    pointer = index["targets"][key]
    if (
        not isinstance(pointer, dict)
        or not isinstance(pointer.get("id"), str)
        or not re.fullmatch(r"[0-9a-f]{16}", str(pointer.get("id", "")))
    ):
        raise ValueError("Invalid admission ID")
    root = cfg.root / "admissions" / pointer["id"]
    path = root / "manifest.json"
    labgate.physical(path)
    if labgate.sha(path) != pointer.get("sha256"):
        raise labgate.IntegrityChanged("Admission manifest changed")
    manifest = labgate.read(path)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
        raise ValueError("Invalid admission manifest")
    name = _plugin_name(manifest.get("target", ""))
    names = [_plugin_name(n) for n in manifest["closure"]]
    if name.lower() != key or name not in names or len(names) != len(set(n.lower() for n in names)):
        raise ValueError("Inconsistent admission target")
    return cfgmod.Profile(name, root / "Data", names, manifest["files"])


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
    if not mutex.acquire(120):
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
    if previous is not None and reuse:
        labgate.check_admitted(cfg, previous)
        root = previous.data_path.parent
    else:
        root = cfg.root / "admissions" / uuid.uuid4().hex[:16]
        data = root / "Data"
        labgate.physical(data)
        data.mkdir(parents=True, exist_ok=False)
        entries = {}
        for name, src in inputs.items():
            dst = data / name
            digest = _copy(src, dst)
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
        labgate.write(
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
    labgate.write(temp, index)
    os.replace(temp, cfg.root / "admissions.json")
    return {
        "ok": True,
        "admission_id": root.name,
        "target": target,
        "closure": names,
        "copied": [] if reuse else names,
        "reused": names if reuse else [],
        "replaced": [],
        "data": str(root / "Data"),
        "manifest": str(manifest),
    }
