"""Resolución de plugins y masters de Skyrim SE en MO2 o una carpeta Data."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import struct
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from . import config as cfgmod
from . import labgate, localization, locks

PROFILE = "admitted"
CORE = ("Skyrim.esm", "Update.esm", "Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm")
HEADER_LIMIT = 1024 * 1024
#: Nombres de dispositivo que Windows no admite como archivo (con o sin extensión).
_DEVICE = re.compile(
    r"(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9\u00b9\u00b2\u00b3])", re.I
)
PLUGIN = re.compile(r'[^\\/:*?"<>|\x00-\x1f]+\.(?:esm|esp|esl)', re.I)


@dataclass(frozen=True)
class Mo2:
    base: Path
    game_data: Path
    mods: Path
    overwrite: Path
    profiles: Path


def _reserved(name: str) -> bool:
    return _DEVICE.fullmatch(name.split(".")[0].rstrip()) is not None


def _plugin_name(name: str) -> str:
    if (
        not isinstance(name, str)
        or not PLUGIN.fullmatch(name)
        or Path(name).name != name
        or name.strip() != name
        or _reserved(name)
        or name.startswith("-")
    ):
        raise ValueError(f"invalid plugin name: {name!r}")
    return name


def _component(kind: str, name: str) -> str:
    if (
        not name
        or name.endswith(".")
        or _reserved(name)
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


def _lines(path: Path) -> list[str]:
    """MO2 guarda ``modlist.txt`` en UTF-8 y ``plugins.txt`` en la página de códigos del sistema."""
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="strict").splitlines()


def enabled_mods(view: Mo2, profile: str) -> list[str]:
    """Enabled mods of an MO2 profile, highest priority first (top of ``modlist.txt``)."""
    modlist = view.profiles / _component("profile", profile) / "modlist.txt"
    if not modlist.is_file():
        raise ValueError(f"MO2 profile not found: {profile!r}")
    return [_component("mod", line[1:].strip()) for line in _lines(modlist) if line.startswith("+")]


def _folders(view: Mo2, profile: str) -> list[Path]:
    """Carpetas que ve el juego a través de MO2, de mayor a menor prioridad."""
    mods = [view.mods / mod for mod in enabled_mods(view, profile)]
    return [folder for folder in (view.overwrite, *mods, view.game_data) if folder.is_dir()]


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


def loads_first(path: Path) -> bool:
    """El motor carga antes los ``.esm``/``.esl`` y todo plugin con el indicador ESM."""
    if path.suffix.lower() in (".esm", ".esl"):
        return True
    with path.open("rb") as stream:
        head = stream.read(12)
    return len(head) == 12 and head[:4] == b"TES4" and bool(head[8] & 1)


def creation_club(game: Path) -> list[str]:
    """Plugins de ``Skyrim.ccc``: el juego los carga siempre que estén en Data."""
    path = game / "Skyrim.ccc"
    if not path.is_file():
        return []
    return [name for name in (line.strip() for line in _lines(path)) if PLUGIN.fullmatch(name)]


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


def _table(folder: Path) -> dict[str, tuple[str, Path]]:
    return {
        p.name.lower(): ("data", p)
        for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in (".esp", ".esm", ".esl")
    }


def _game_inis(view: Mo2 | None, profile: str | None) -> list[Path]:
    """INI que pueden fijar el idioma, del más al menos específico."""
    names = ("skyrimcustom.ini", "skyrim.ini")
    found = []
    if view is not None and profile:
        folder = view.profiles / _component("profile", profile)
        found += [folder / name for name in names]
    home = Path(os.path.expanduser("~"))
    for documents in ("Documents", "OneDrive/Documents", "OneDrive/Documentos"):
        folder = home / documents / "My Games" / "Skyrim Special Edition"
        found += [folder / name for name in names]
    return found


@dataclass(frozen=True)
class Texts:
    """Textos localizados que acompañan a una copia."""

    language: str
    files: dict[str, bytes]
    missing: list[str]
    notes: list[str]

    def manifest(self, entries: dict[str, dict]) -> dict:
        return {
            "language": self.language,
            "strings": entries,
            "missing_strings": self.missing,
        }

    def same_as(self, profile: cfgmod.Profile) -> bool:
        return (
            profile.language == self.language
            and profile.missing_strings == self.missing
            and {name: entry["sha256"] for name, entry in profile.strings.items()}
            == {name: hashlib.sha256(raw).hexdigest() for name, raw in self.files.items()}
        )

    def copy(self, pending: cfgmod.PendingFiles, data: Path) -> dict[str, dict]:
        entries: dict[str, dict] = {}
        if self.files:
            folder = data / labgate.STRINGS
            pending.mkdir(folder)
            for name, raw in self.files.items():
                target = folder / name
                with pending.open(target) as output:
                    output.write(raw)
                os.chmod(target, stat.S_IREAD)
                entries[name] = labgate.capture(target)
        return entries


def _texts(
    folders: list[Path], inputs: dict[str, Path], language: str | None, inis: list[Path]
) -> Texts:
    """Buscar los ``Strings`` de los plugins localizados. Si faltan se avisa, no se inventa."""
    chosen = (
        localization.normalize_language(language)
        if language
        else localization.language_from_ini(inis) or "english"
    )
    plugins = list(inputs.items())
    files, missing, notes = localization.collect(folders, plugins, chosen)
    if missing and not files and not language:
        # El INI puede faltar o no coincidir con el idioma instalado del juego.
        for other in localization.LANGUAGES:
            if other != chosen:
                found = localization.collect(folders, plugins, other)
                if found[0]:
                    chosen, (files, missing, notes) = other, found
                    break
    return Texts(chosen, files, missing, notes)


def _manifest_texts(manifest: dict) -> dict:
    """Campos de textos de un manifiesto. Los anteriores a 1.6 no los tienen."""
    language = manifest.get("language", "english")
    strings = manifest.get("strings", {})
    missing = manifest.get("missing_strings", [])
    if (
        not isinstance(language, str)
        or not isinstance(strings, dict)
        or not all(
            isinstance(name, str)
            and re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]+\.(?:strings|dlstrings|ilstrings)', name)
            and _valid_entry(entry)
            for name, entry in strings.items()
        )
        or not isinstance(missing, list)
        or not all(isinstance(name, str) for name in missing)
    ):
        raise ValueError("Invalid localized text entries in manifest")
    return {
        "language": localization.normalize_language(language),
        "strings": strings,
        "missing_strings": missing,
    }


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
    return cfgmod.Profile(name, root / "Data", names, files, **_manifest_texts(manifest))


def admit(
    instance,
    profile,
    target,
    cfg: cfgmod.Config,
    *,
    data_dir: Path | None = None,
    language: str | None = None,
):
    """Publicar una copia completa por objetivo. Una falla deja vigente la copia anterior."""
    target = _plugin_name(target)
    labgate.check_product(cfg)
    if data_dir is not None:
        if instance or profile or not data_dir.is_dir():
            raise ValueError("Use a Data folder or an MO2 instance and profile")
        table = _table(data_dir)
        folders, inis = [data_dir], _game_inis(None, None)
    else:
        if not instance or not profile:
            raise ValueError("--mo2 requires --profile")
        view = read_instance(instance)
        table = sources(view, profile)
        folders, inis = _folders(view, profile), _game_inis(view, profile)
    if target.lower() not in table:
        raise ValueError(f"{target} not found in the selected source")
    target = _plugin_name(table[target.lower()][1].name)
    mutex = locks.ProcessMutex(locks.name_for(cfg.root))
    if not mutex.acquire(locks.ADMISSION_TIMEOUT):
        raise RuntimeError("Another admission is in progress")
    try:
        names = [_plugin_name(n) for n in closure(table, target)]
        inputs = {n: table[n.lower()][1] for n in names}
        return _publish(cfg, inputs, target, _texts(folders, inputs, language, inis))
    finally:
        mutex.release()


def _publish(cfg, inputs, target, texts):
    names = list(inputs)
    original = {n: labgate.capture(path) for n, path in inputs.items()}
    index = _index(cfg)
    key = target.lower()
    previous = profile_for(cfg, target) if key in index["targets"] else None
    reuse = (
        previous
        and previous.plugins == names
        and all(previous.entries[n]["sha256"] == original[n]["sha256"] for n in names)
        and texts.same_as(previous)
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
            strings = texts.copy(pending, data)
            labgate.check_admitted(
                cfg, cfgmod.Profile(target, data, names, entries, strings=strings)
            )
            pending.write_json(
                root / "manifest.json",
                {
                    "target": target,
                    "closure": names,
                    "files": entries,
                    **texts.manifest(strings),
                },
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
        "language": texts.language,
        "warnings": _text_warnings(texts),
        "data": str(root / "Data"),
        "manifest": str(manifest),
    }


# ---------------------------------------------------------------------------
# Fase 1: snapshot completo del perfil (load order efectivo, no solo closure)
# ---------------------------------------------------------------------------


def read_plugins_txt(view: Mo2, profile: str) -> list[str]:
    """Enabled plugins in load order from ``plugins.txt`` (``*`` prefix).

    Disabled entries (no ``*``) are ignored. Duplicates (case-insensitive)
    are rejected because the effective order would be ambiguous.
    """
    path = view.profiles / _component("profile", profile) / "plugins.txt"
    if not path.is_file():
        raise ValueError(f"MO2 profile plugins.txt not found: {profile!r}")
    enabled: list[str] = []
    for line in _lines(path):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("*"):
            enabled.append(_plugin_name(stripped[1:].strip()))
    seen: set[str] = set()
    for name in enabled:
        key = name.lower()
        if key in seen:
            raise ValueError(f"duplicate plugin in plugins.txt: {name}")
        seen.add(key)
    if not enabled:
        raise ValueError(f"plugins.txt has no enabled plugins: {profile!r}")
    return enabled


def _masters_map(table: dict[str, tuple[str, Path]], names: list[str]) -> dict[str, list[str]]:
    """Map each plugin (table filename) to its declared masters (table filenames)."""
    result: dict[str, list[str]] = {}
    for name in names:
        path = table[name.lower()][1]
        declared = masters(path)
        resolved: list[str] = []
        for parent in declared:
            key = parent.lower()
            if key not in table:
                raise ValueError(
                    f"missing masters (not in overwrite, enabled mods or game Data): {parent}"
                )
            resolved.append(table[key][1].name)
        result[name] = resolved
    return result


def _priority(names: list[str], cc: list[str], table: dict[str, tuple[str, Path]]) -> list[str]:
    """Reordenar como el motor: oficiales, Creation Club, masters y después el resto."""
    official = {name.lower(): i for i, name in enumerate(CORE)}
    club = {name.lower(): i for i, name in enumerate(cc)}

    def key(name: str) -> tuple[int, int]:
        lower = name.lower()
        if lower in official:
            return 0, official[lower]
        if lower in club:
            return 1, club[lower]
        return (2 if loads_first(table[lower][1]) else 3), 0

    # sorted es estable: dentro de cada grupo se respeta el orden recibido.
    return sorted(names, key=key)


def _with_masters(
    table: dict[str, tuple[str, Path]], names: list[str]
) -> tuple[list[str], dict[str, list[str]]]:
    """Masters antes que sus dependientes (postorden iterativo) y el mapa de masters."""
    known = _masters_map(table, names)
    order: list[str] = []
    done: set[str] = set()
    active: dict[str, None] = {}
    stack = [(name, False) for name in reversed(names)]
    while stack:
        name, exiting = stack.pop()
        key = name.lower()
        if exiting:
            del active[key]
            done.add(key)
            order.append(name)
            continue
        if key in done:
            continue
        if key in active:
            raise ValueError("master cycle: " + " -> ".join([*active, key]))
        active[key] = None
        stack.append((name, True))
        if name not in known:
            known[name] = _masters_map(table, [name])[name]
        stack.extend((parent, False) for parent in reversed(known[name]))
    return order, known


def _check_masters_first(order: list[str], known: dict[str, list[str]]) -> None:
    position = {name.lower(): i for i, name in enumerate(order)}
    for name in order:
        for parent in known[name]:
            if position[parent.lower()] >= position[name.lower()]:
                raise ValueError(
                    f"load order conflict: master {parent} must load before {name} "
                    f"(positions {position[parent.lower()]} > {position[name.lower()]})"
                )


def validate_load_order(
    table: dict[str, tuple[str, Path]], plugins: list[str], cc: list[str] | None = None
) -> list[str]:
    """Validate ``plugins.txt`` order and return the effective load order.

    Rules:
    - every entry must exist in ``table`` (winning file per MO2 precedence);
    - the official masters and the Creation Club plugins present in ``table``
      are always loaded, listed or not, exactly like the game does;
    - ``.esm``/``.esl`` files and ESM-flagged plugins load before the rest;
    - every declared master must exist in ``table`` and, after that ordering,
      must come *before* its dependent, otherwise the snapshot is blocked with
      the disputed position;
    - masters absent from ``plugins.txt`` but present in ``table`` are
      implicit: they are inserted before the first dependent that needs them.

    Returns filenames with the case from ``table`` (the winning file).
    """
    if not plugins:
        raise ValueError("load order is empty")
    cc = [name for name in cc or [] if name.lower() in table]
    ordered: list[str] = []
    seen: set[str] = set()
    always = [name for name in (*CORE, *cc) if name.lower() in table]
    for name in plugins:
        key = name.lower()
        if key not in table:
            raise ValueError(f"plugins.txt lists plugins not found in sources: {name}")
        if key in seen:
            raise ValueError("duplicate plugin in load order")
        seen.add(key)
    for name in [*always, *plugins]:
        actual = table[name.lower()][1].name
        if actual not in ordered:
            ordered.append(actual)

    listed = {name.lower() for name in ordered}
    known = _masters_map(table, ordered)
    base = _priority(ordered, cc, table)
    # Entre los plugins que el usuario activó, su orden manda: un master después de su
    # dependiente se informa. Solo los masters implícitos se pueden colocar solos.
    position = {name.lower(): i for i, name in enumerate(base)}
    for name in base:
        for parent in known[name]:
            if parent.lower() in listed and position[parent.lower()] >= position[name.lower()]:
                raise ValueError(
                    f"load order conflict: master {parent} must load before {name} "
                    f"(positions {position[parent.lower()]} > {position[name.lower()]})"
                )
    expanded, known = _with_masters(table, base)
    effective = _priority(expanded, cc, table)
    _check_masters_first(effective, known)
    return effective


def load_order_from_data(
    table: dict[str, tuple[str, Path]], cc: list[str] | None = None
) -> list[str]:
    """Effective order for a plain Data folder (no plugins.txt).

    Same grouping as the engine (official, Creation Club, masters, rest) with a
    topological sort inside it. Deterministic: ties break alphabetically.
    """
    if not table:
        raise ValueError("Data folder contains no plugins")
    names = sorted((path.name for _origin, path in table.values()), key=str.lower)
    cc = [name for name in cc or [] if name.lower() in table]
    expanded, known = _with_masters(table, _priority(names, cc, table))
    effective = _priority(expanded, cc, table)
    _check_masters_first(effective, known)
    return effective


def _snapshot_index(cfg):
    path = cfg.root / "snapshots.json"
    labgate.physical(path)
    if not path.exists():
        return {"snapshots": {}, "last": None}
    index = labgate.read(path)
    if not isinstance(index, dict) or not isinstance(index.get("snapshots"), dict):
        raise ValueError("Invalid snapshots index")
    snapshots = index["snapshots"]
    last = index.get("last")
    if last is not None and (not isinstance(last, str) or last not in snapshots):
        raise ValueError("Invalid last snapshot in snapshots index")
    for sid, pointer in snapshots.items():
        if (
            not isinstance(sid, str)
            or not re.fullmatch(r"[0-9a-f]{16}", sid)
            or not isinstance(pointer, dict)
            or not _valid_digest(pointer.get("sha256"))
        ):
            raise ValueError(f"Invalid snapshot pointer for {sid!r}")
    return index


def snapshot_for(cfg: cfgmod.Config, snapshot_id: str | None = None) -> cfgmod.Profile:
    """Nunca seleccionar una captura de procedencia ambigua."""
    profile, verified_origin = _snapshot_and_origin(cfg, snapshot_id)
    if not verified_origin:
        raise labgate.IntegrityChanged(
            "Snapshot origin mismatch. Repeat admit-snapshot with the intended profile."
        )
    return profile


def _snapshot_and_origin(
    cfg: cfgmod.Config, snapshot_id: str | None
) -> tuple[cfgmod.Profile, bool]:
    """Al migrar se comprueban los archivos incluso si se debe retirar la selección previa."""
    index = _snapshot_index(cfg)
    requested = snapshot_id if snapshot_id is not None else index.get("last")
    if requested not in index["snapshots"]:
        raise ValueError(f"{snapshot_id or 'Snapshot'} not found. Run admit-snapshot first.")
    pointer = index["snapshots"][requested]
    root = cfg.root / "snapshots" / requested
    path = root / "manifest.json"
    labgate.physical(path)
    if labgate.sha(path) != pointer.get("sha256"):
        raise labgate.IntegrityChanged("Snapshot manifest changed")
    manifest = labgate.read(path)
    if (
        not isinstance(manifest, dict)
        or not isinstance(manifest.get("files"), dict)
        or not isinstance(manifest.get("load_order"), list)
        or not isinstance(manifest.get("masters"), dict)
    ):
        raise ValueError("Invalid snapshot manifest")
    # Una captura antigua puede tener el índice de B y el manifiesto de A.
    if manifest.get("snapshot_id") != requested:
        raise labgate.IntegrityChanged("Snapshot ID mismatch")
    origin_ok = all(
        k not in pointer or pointer[k] == manifest.get(k) for k in ("profile", "instance", "source")
    )
    names = [_plugin_name(n) for n in manifest["load_order"]]
    if not names or len(names) != len({n.lower() for n in names}):
        raise ValueError("Inconsistent snapshot load order")
    files = manifest["files"]
    if set(names) != set(files) or not all(_valid_entry(e) for e in files.values()):
        raise ValueError("Invalid snapshot file entries")
    masters_map = manifest["masters"]
    if not isinstance(masters_map, dict) or set(masters_map) != set(names):
        raise ValueError("Invalid snapshot masters map")
    for plugin_name, parents in masters_map.items():
        if not isinstance(parents, list) or not all(
            isinstance(p, str) and _plugin_name(p) in names for p in parents
        ):
            raise ValueError(f"Invalid masters for {plugin_name}")
    return cfgmod.Profile(
        names[-1],
        root / "Data",
        names,
        files,
        snapshot_id=requested,
        load_order=names,
        masters=masters_map,
        **_manifest_texts(manifest),
    ), origin_ok


def snapshot_info(cfg: cfgmod.Config, snapshot_id: str | None = None) -> dict:
    """Reproducible inventory of a snapshot (order, hashes, masters)."""
    profile = snapshot_for(cfg, snapshot_id)
    manifest_path = profile.data_path.parent / "manifest.json"
    manifest = labgate.read(manifest_path)
    return {
        "snapshot_id": profile.snapshot_id,
        "target": profile.target,
        "load_order": profile.load_order,
        "count": len(profile.load_order or []),
        "masters": profile.masters,
        "files": {name: {"sha256": entry["sha256"]} for name, entry in profile.entries.items()},
        "instance": manifest.get("instance"),
        "profile": manifest.get("profile"),
        "source": manifest.get("source"),
        "language": profile.language,
        "missing_strings": profile.missing_strings,
        "data": str(profile.data_path),
        "manifest": str(manifest_path),
    }


def _text_warnings(texts: Texts) -> list[str]:
    warnings = [f"No se pudo leer {note}" for note in texts.notes]
    if texts.missing:
        warnings.append(
            f"Faltan los textos en {texts.language} de: {', '.join(texts.missing)}. "
            "Sus nombres se verán como error y no se podrán copiar a un parche."
        )
    return warnings


def admit_snapshot(
    instance,
    profile,
    cfg: cfgmod.Config,
    *,
    data_dir: Path | None = None,
    language: str | None = None,
    _guard: Callable[[], None] | None = None,
) -> dict:
    """Publish a coherent copy of the *whole* effective load order.

    Unlike :func:`admit` (closure of one target), this captures every enabled
    plugin from ``plugins.txt`` (MO2) or every plugin in a Data folder, with
    hashes and masters, as one identifiable snapshot.
    """
    labgate.check_product(cfg)
    if data_dir is not None:
        if instance or profile or not data_dir.is_dir():
            raise ValueError("Use a Data folder or an MO2 instance and profile")
        table = _table(data_dir)
        load_order = load_order_from_data(table, creation_club(data_dir.absolute().parent))
        folders, inis = [data_dir], _game_inis(None, None)
        listed = load_order
        instance_name: str | None = str(data_dir.resolve())
        profile_name: str | None = None
        source = "data"
    else:
        if not instance or not profile:
            raise ValueError("--mo2 requires --profile")
        view = read_instance(instance)
        table = sources(view, profile)
        listed = read_plugins_txt(view, profile)
        cc = creation_club(view.game_data.parent)
        load_order = validate_load_order(table, listed, cc)
        folders, inis = _folders(view, profile), _game_inis(view, profile)
        listed = [*listed, *CORE, *cc]
        instance_name = str(Path(instance).resolve())
        profile_name = profile
        source = "mo2"
    mutex = locks.ProcessMutex(locks.name_for(cfg.root))
    if not mutex.acquire(locks.ADMISSION_TIMEOUT):
        raise RuntimeError("Another admission is in progress")
    try:
        if _guard is not None:
            _guard()
        inputs = {n: table[n.lower()][1] for n in load_order}
        texts = _texts(folders, inputs, language, inis)
        result = _publish_snapshot(
            cfg, table, load_order, instance_name, profile_name, source, texts, _guard
        )
    finally:
        mutex.release()
    active = {name.lower() for name in listed}
    implicit = [name for name in load_order if name.lower() not in active]
    result["warnings"] = _text_warnings(texts)
    if implicit:
        result["warnings"].append(
            "Se incluyeron masters que no están activos en MO2 y el juego los necesita: "
            + ", ".join(implicit)
        )
    return result


def recapture(cfg: cfgmod.Config, *, validate: Callable[[], None] | None = None) -> dict:
    """Repetir el último snapshot desde el mismo origen que eligió la persona."""
    current = snapshot_for(cfg)
    manifest = labgate.read(current.data_path.parent / "manifest.json")
    origin, source = manifest.get("instance"), manifest.get("source")
    if not isinstance(origin, str) or source not in ("mo2", "data"):
        raise ValueError(
            "El último snapshot no registró su origen. Repetí 'bridge.py admit-snapshot' una vez."
        )

    def guard() -> None:
        # Se ejecuta dentro del mutex de la instalación al entrar y antes del
        # cambio atómico. No sustituir una selección más reciente de la persona.
        if _snapshot_index(cfg)["last"] != current.snapshot_id:
            raise labgate.IntegrityChanged("Cambió la captura seleccionada durante la recaptura")
        if validate is not None:
            validate()

    if source == "data":
        return admit_snapshot(
            None, None, cfg, data_dir=Path(origin), language=current.language, _guard=guard
        )
    return admit_snapshot(
        Path(origin), manifest.get("profile"), cfg, language=current.language, _guard=guard
    )


def _publish_snapshot(
    cfg,
    table,
    load_order,
    instance_name,
    profile_name,
    source,
    texts,
    guard: Callable[[], None] | None = None,
) -> dict[str, Any]:
    names = [_plugin_name(n) for n in load_order]
    inputs = {n: table[n.lower()][1] for n in names}
    original = {n: labgate.capture(path) for n, path in inputs.items()}
    masters_map = _masters_map(table, names)
    index = _snapshot_index(cfg)
    previous = None
    if index.get("last") in index["snapshots"]:
        try:
            previous = snapshot_for(cfg, index["last"])
        except (ValueError, OSError, RuntimeError):
            previous = None
    # El origen forma parte de la identidad aunque plugins y textos coincidan byte a byte.
    origin = labgate.read(previous.data_path.parent / "manifest.json") if previous else {}
    reuse = (
        previous is not None
        and origin.get("source") == source
        and origin.get("instance") == instance_name
        and origin.get("profile") == profile_name
        and previous.load_order == names
        and previous.masters == masters_map
        and all(previous.entries[n]["sha256"] == original[n]["sha256"] for n in names)
        and texts.same_as(previous)
    )
    with cfgmod.PendingFiles() as pending:
        if previous is not None and reuse:
            labgate.check_admitted(cfg, previous)
            root = previous.data_path.parent
            snapshot_id = previous.snapshot_id or root.name
        else:
            snapshot_id = uuid.uuid4().hex[:16]
            root = cfg.root / "snapshots" / snapshot_id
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
            if _masters_map(copied, names) != masters_map:
                raise labgate.IntegrityChanged("Load order changed during snapshot")
            strings = texts.copy(pending, data)
            labgate.check_admitted(
                cfg,
                cfgmod.Profile(
                    names[-1],
                    data,
                    names,
                    entries,
                    snapshot_id=snapshot_id,
                    load_order=names,
                    masters=masters_map,
                    strings=strings,
                ),
            )
            pending.write_json(
                root / "manifest.json",
                {
                    "snapshot_id": snapshot_id,
                    "instance": instance_name,
                    "profile": profile_name,
                    "source": source,
                    "load_order": names,
                    "files": entries,
                    "masters": masters_map,
                    **texts.manifest(strings),
                },
            )
        if any(
            labgate.signature(src) != original[n]["identity_size_mtime_links"]
            for n, src in inputs.items()
        ):
            raise labgate.IntegrityChanged("Source changed during snapshot")
        labgate.check_product(cfg)
        manifest = root / "manifest.json"
        index["snapshots"][snapshot_id] = {
            "sha256": labgate.sha(manifest),
            "source": source,
            "profile": profile_name,
            "instance": instance_name,
        }
        index["last"] = snapshot_id
        temp = cfg.root / f"snapshots-{uuid.uuid4().hex}.tmp"
        pending.write_json(temp, index)
        if guard is not None:
            guard()
        pending.publish(temp, cfg.root / "snapshots.json", replace=True)
    return {
        "ok": True,
        "snapshot_id": snapshot_id,
        "load_order": names,
        "count": len(names),
        "copied": [] if reuse else names,
        "reused": names if reuse else [],
        "replaced": [] if previous is None or reuse else [previous.snapshot_id],
        "language": texts.language,
        "data": str(root / "Data"),
        "manifest": str(manifest),
    }
