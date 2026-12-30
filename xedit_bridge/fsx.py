"""Operaciones sobre archivos propios de una instalación Windows."""

import hashlib
import json
import os
import stat
import uuid
from pathlib import Path


def read(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write(path: Path, value) -> None:
    path = Path(path)
    physical(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as output:
        json.dump(value, output, indent=2, ensure_ascii=False)
        output.write("\n")


def replace(path: Path, value) -> None:
    """Reescritura atómica: un corte deja el archivo anterior o el nuevo, nunca uno a medias."""
    path = Path(path)
    physical(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        write(temporary, value)
        with temporary.open("r+b") as handle:
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def sha(path: Path) -> str:
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class IntegrityChanged(RuntimeError):
    """Cambió un archivo, una carpeta o una condición de integridad."""


def physical(path: Path) -> None:
    # lstat también reconoce un enlace cuyo destino ya desapareció.
    for part in [path, *path.parents]:
        try:
            state = part.lstat()
        except FileNotFoundError:
            continue
        # st_file_attributes only exists on Windows; elsewhere there are no
        # reparse points to reject.
        if stat.S_ISLNK(state.st_mode) or getattr(state, "st_file_attributes", 0) & 0x400:
            raise IntegrityChanged(f"Reparse point: {part}")


def unlink_copy(path: Path, original: os.stat_result) -> None:
    """Quitar el atributo Windows de solo lectura únicamente de una copia propia."""
    physical(path)
    current = path.lstat()
    if (
        not os.path.samestat(original, current)
        or not stat.S_ISREG(current.st_mode)
        or current.st_nlink != 1
    ):
        raise IntegrityChanged(f"La copia cambió durante la limpieza: {path.name}")
    readonly = getattr(current, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY
    if readonly:
        # En Windows, os.chmod evita seguir enlaces por defecto. Path.chmod
        # puede requerir acceso de escritura al abrir la copia en Python 3.13.
        os.chmod(path, stat.S_IWRITE)
    try:
        path.unlink()
    except OSError:
        physical(path)
        if readonly and path.exists() and os.path.samestat(current, path.lstat()):
            os.chmod(path, stat.S_IREAD)
        raise


def remove_tree(folder: Path, *, apply: bool = True) -> int:
    """Inventariar toda la copia de trabajo antes de retirar su primer archivo."""
    physical(folder)
    if not folder.exists():
        return 0
    directories = [folder]
    files: dict[Path, os.stat_result] = {}
    for directory in directories:
        physical(directory)
        for item in directory.iterdir():
            physical(item)
            state = item.lstat()
            if stat.S_ISDIR(state.st_mode):
                directories.append(item)
            elif stat.S_ISREG(state.st_mode) and state.st_nlink == 1:
                files[item] = state
            else:
                raise IntegrityChanged(f"Archivo inesperado o compartido: {item.name}")
    if apply:
        for path, original in files.items():
            unlink_copy(path, original)
        for directory in reversed(directories):
            physical(directory)
            directory.rmdir()
    return sum(state.st_size for state in files.values())


def signature(path: Path) -> list[int]:
    state = path.stat()
    return [state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, state.st_nlink]
