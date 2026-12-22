"""Textos localizados (``Strings``) para los plugins que los necesitan.

Skyrim.esm y las expansiones guardan nombres y descripciones en archivos
``Strings`` separados. Si la copia auditada no los incluye, SSEEdit devuelve
``<Error: No strings file for lstring ID ...>`` y, al copiar el registro a un
parche, escribe ese texto como si fuera el nombre del objeto. Este módulo busca
los archivos sueltos o dentro de los ``.bsa``, siempre en modo lectura.
"""

from __future__ import annotations

import re
import struct
import zlib
from collections.abc import Iterable, Iterator
from pathlib import Path

#: Texto que emite el motor cuando falta un archivo de textos.
MISSING_TEXT = "<Error: No strings file for lstring ID"
KINDS = ("strings", "dlstrings", "ilstrings")
LANGUAGES = (
    "english",
    "french",
    "german",
    "italian",
    "spanish",
    "polish",
    "russian",
    "japanese",
    "chinese",
    "portuguese",
    "czech",
)
#: Archivos del juego base que contienen textos, por prioridad.
BASE_ARCHIVES = ("Skyrim - Patch.bsa", "Skyrim - Interface.bsa")
MAX_STRINGS = 64 * 1024 * 1024
MAX_ENTRIES = 500_000
LOCALIZED = 0x80


def is_localized(path: Path) -> bool:
    """El indicador 0x80 de la cabecera TES4 marca un plugin localizado."""
    with Path(path).open("rb") as stream:
        head = stream.read(12)
    return len(head) == 12 and head[:4] == b"TES4" and bool(head[8] & LOCALIZED)


def wanted(plugin: str, language: str) -> list[str]:
    stem = plugin.rsplit(".", 1)[0]
    return [f"{stem}_{language}.{kind}".lower() for kind in KINDS]


def normalize_language(value: str) -> str:
    language = value.strip().lower()
    if not re.fullmatch(r"[a-z]{2,20}", language):
        raise ValueError(f"idioma inválido: {value!r}")
    return language


def language_from_ini(paths: Iterable[Path]) -> str | None:
    """Primer ``sLanguage`` de la sección ``[General]`` en los INI indicados."""
    for path in paths:
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        text = raw.decode("utf-8-sig", errors="replace")
        section = ""
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("[") and line.endswith("]"):
                section = line[1:-1].strip().lower()
            elif section == "general" and "=" in line:
                key, value = line.split("=", 1)
                if key.strip().lower() == "slanguage" and value.strip():
                    return normalize_language(value.split(";", 1)[0])
    return None


def lz4_block(source: bytes, out: bytearray, limit: int) -> None:
    """Descomprimir un bloque LZ4 al final de ``out`` (puede referir a bloques previos)."""
    pos, end = 0, len(source)
    while pos < end:
        token = source[pos]
        pos += 1
        length = token >> 4
        if length == 15:
            while True:
                extra = source[pos]
                pos += 1
                length += extra
                if extra != 255:
                    break
        if pos + length > end or len(out) + length > limit:
            raise ValueError("bloque LZ4 inválido")
        out += source[pos : pos + length]
        pos += length
        if pos == end:
            return
        offset = source[pos] | source[pos + 1] << 8
        pos += 2
        length = token & 15
        if length == 15:
            while True:
                extra = source[pos]
                pos += 1
                length += extra
                if extra != 255:
                    break
        length += 4
        if not 0 < offset <= len(out) or len(out) + length > limit:
            raise ValueError("bloque LZ4 inválido")
        start = len(out) - offset
        if offset >= length:
            out += out[start : start + length]
        else:
            chunk = bytes(out[start:])
            out += (chunk * (length // offset + 1))[:length]


def lz4_frame(data: bytes, size: int) -> bytes:
    """Contenedor LZ4 que usan los ``.bsa`` de Skyrim SE (versión 105)."""
    if len(data) < 7 or data[:4] != b"\x04\x22\x4d\x18":
        raise ValueError("cabecera LZ4 desconocida")
    flags = data[4]
    pos = 6 + (8 if flags & 0x08 else 0) + (4 if flags & 0x01 else 0) + 1
    out = bytearray()
    while True:
        (block,) = struct.unpack_from("<I", data, pos)
        pos += 4
        if block == 0:
            break
        length = block & 0x7FFFFFFF
        chunk = data[pos : pos + length]
        if len(chunk) != length:
            raise ValueError("archivo LZ4 truncado")
        if block & 0x80000000:
            out += chunk
        else:
            lz4_block(chunk, out, size)
        pos += length + (4 if flags & 0x10 else 0)
        if len(out) > size:
            raise ValueError("el archivo LZ4 supera el tamaño declarado")
    if len(out) != size:
        raise ValueError("tamaño LZ4 inesperado")
    return bytes(out)


def _entries(stream, folder: str) -> Iterator[tuple[str, int, int, int, int]]:
    """(nombre, tamaño, posición, versión, indicadores) de una carpeta del ``.bsa``."""
    header = stream.read(36)
    if len(header) != 36 or header[:4] != b"BSA\0":
        raise ValueError("no es un archivo BSA")
    version, offset, flags, folders, files, _, names = struct.unpack_from("<7I", header, 4)
    if version not in (104, 105) or flags & 3 != 3 or offset != 36:
        raise ValueError(f"BSA no compatible (versión {version})")
    if folders > MAX_ENTRIES or files > MAX_ENTRIES:
        raise ValueError("BSA con demasiadas entradas")
    width = 24 if version == 105 else 16
    counts = []
    table = stream.read(width * folders)
    if len(table) != width * folders:
        raise ValueError("BSA truncado")
    for index in range(folders):
        counts.append(struct.unpack_from("<QI", table, index * width)[1])
    records: list[tuple[bool, int, int]] = []
    for count in counts:
        length = stream.read(1)
        if not length:
            raise ValueError("BSA truncado")
        name = stream.read(length[0]).rstrip(b"\0").decode("cp1252", "replace")
        chosen = name.lower().replace("/", "\\") == folder
        if len(records) + count > files:
            raise ValueError("BSA inconsistente")
        block = stream.read(16 * count)
        if len(block) != 16 * count:
            raise ValueError("BSA truncado")
        for index in range(count):
            _, size, position = struct.unpack_from("<QII", block, index * 16)
            records.append((chosen, size, position))
    raw_names = stream.read(names).split(b"\0")
    if len(raw_names) < len(records):
        raise ValueError("BSA sin nombres completos")
    for (chosen, size, position), raw in zip(records, raw_names, strict=False):
        if chosen:
            yield raw.decode("cp1252", "replace").lower(), size, position, version, flags


def read_bsa(path: Path, names: Iterable[str]) -> dict[str, bytes]:
    """Extraer de ``strings\\`` los archivos pedidos. Los ausentes no se informan."""
    missing = {name.lower() for name in names}
    found: dict[str, bytes] = {}
    with Path(path).open("rb") as stream:
        for name, size, position, version, flags in list(_entries(stream, "strings")):
            if name not in missing or name in found:
                continue
            compressed = bool(flags & 4) != bool(size & 0x40000000)
            length = size & 0x3FFFFFFF
            if length > MAX_STRINGS:
                raise ValueError(f"archivo de textos demasiado grande: {name}")
            stream.seek(position)
            data = stream.read(length)
            if len(data) != length:
                raise ValueError(f"BSA truncado: {name}")
            if flags & 0x100 and data:
                data = data[1 + data[0] :]
            if compressed:
                (original,) = struct.unpack_from("<I", data)
                if original > MAX_STRINGS:
                    raise ValueError(f"archivo de textos demasiado grande: {name}")
                body = data[4:]
                data = lz4_frame(body, original) if version == 105 else zlib.decompress(body)
                if len(data) != original:
                    raise ValueError(f"tamaño inesperado en el BSA: {name}")
            found[name] = data
    return found


def _iter_dir(folder: Path) -> list[Path]:
    try:
        return sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []


def _loose(folder: Path) -> dict[str, Path]:
    for child in _iter_dir(folder):
        if child.name.lower() == "strings" and child.is_dir():
            return {p.name.lower(): p for p in _iter_dir(child) if p.is_file()}
    return {}


def _bsa_table(folder: Path) -> dict[str, Path]:
    return {p.name.lower(): p for p in _iter_dir(folder) if p.suffix.lower() == ".bsa"}


def _archives(files: dict[str, Path], plugin: str) -> list[Path]:
    stem = plugin.rsplit(".", 1)[0].lower()
    # El juego asocia "<plugin>.bsa" y "<plugin> - Textures.bsa"; las texturas no traen textos.
    chosen = [files[f"{stem}.bsa"]] if f"{stem}.bsa" in files else []
    chosen += [files[name.lower()] for name in BASE_ARCHIVES if name.lower() in files]
    return chosen


def collect(
    folders: list[Path], plugins: Iterable[tuple[str, Path]], language: str
) -> tuple[dict[str, bytes], list[str], list[str]]:
    """Textos de los plugins localizados.

    ``folders`` va de mayor a menor prioridad (overwrite, mods, Data). Un archivo
    suelto gana sobre los comprimidos, como en el juego. Devuelve (archivos,
    plugins localizados sin textos, avisos).
    """
    localized = [name for name, path in plugins if is_localized(path)]
    if not localized:
        return {}, [], []
    loose = [_loose(folder) for folder in folders]
    packed = [table for table in map(_bsa_table, folders) if table]
    cache: dict[Path, dict[str, bytes]] = {}
    every = [name for plugin in localized for name in wanted(plugin, language)]
    result: dict[str, bytes] = {}
    missing: list[str] = []
    notes: list[str] = []
    for plugin in localized:
        names = wanted(plugin, language)
        for name in names:
            source = next((table[name] for table in loose if name in table), None)
            if source is not None:
                if source.stat().st_size > MAX_STRINGS:
                    raise ValueError(f"archivo de textos demasiado grande: {name}")
                result[name] = source.read_bytes()
                continue
            for table in packed:
                for archive in _archives(table, plugin):
                    if archive not in cache:
                        try:
                            cache[archive] = read_bsa(archive, every)
                        except (ValueError, OSError, IndexError, struct.error, zlib.error) as exc:
                            cache[archive] = {}
                            notes.append(f"{archive.name}: {exc}")
                    if name in cache[archive]:
                        result[name] = cache[archive][name]
                        break
                if name in result:
                    break
        if not any(name in result for name in names):
            missing.append(plugin)
    return result, missing, notes
