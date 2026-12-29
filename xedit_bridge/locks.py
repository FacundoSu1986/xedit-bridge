"""Mutex de Windows para serializar las admisiones y el uso de cada copia."""

from __future__ import annotations

import ctypes
import hashlib
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

if sys.platform == "win32":
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.CreateMutexW.restype = wintypes.HANDLE
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.ReleaseMutex.argtypes = [wintypes.HANDLE]
    _k32.ReleaseMutex.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL

ADMISSION_TIMEOUT = 120
WAIT_OBJECT_0 = 0x0
WAIT_ABANDONED = 0x80
WAIT_TIMEOUT = 0x102
WAIT_FAILED = 0xFFFFFFFF


def name_for(data_path: str | os.PathLike[str]) -> str:
    """Stable mutex name for a Data directory (case/slash insensitive)."""
    # realpath expande también alias 8.3. Conservar el nombre de las rutas ordinarias.
    norm = os.path.normcase(os.path.realpath(data_path)).rstrip("\\/")
    if norm.startswith("\\\\?\\unc\\"):
        norm = "\\\\" + norm[8:]
    else:
        norm = norm.removeprefix("\\\\?\\")
    digest = hashlib.sha1(norm.encode("utf-8", "replace")).hexdigest()[:16]
    return f"Local\\xedit-bridge-{digest}"


class ProcessMutex:
    """Named mutex. ``acquire``/``release`` must run on the same thread."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.abandoned = False
        self._handle = None
        self._held = False

    def acquire(self, timeout_s: float | None) -> bool:
        if sys.platform != "win32":
            raise RuntimeError("El mutex de xEdit requiere Windows")
        handle = _k32.CreateMutexW(None, False, self.name)
        if not handle:
            raise OSError(ctypes.get_last_error(), f"CreateMutexW failed for {self.name}")
        self._handle = handle
        millis = 0xFFFFFFFF if timeout_s is None else max(0, int(timeout_s * 1000))
        state = _k32.WaitForSingleObject(handle, millis)
        if state in (WAIT_OBJECT_0, WAIT_ABANDONED):
            self._held = True
            self.abandoned = state == WAIT_ABANDONED
            if self.abandoned:
                # El dueño anterior terminó sin liberar la exclusión. Reintentar desde disco.
                self.release()
                raise RuntimeError("Mutex abandonado. Verificá la instalación y reintentá.")
            return True
        error = ctypes.get_last_error()
        self._close()
        if state == WAIT_TIMEOUT:
            return False
        raise OSError(error, f"WaitForSingleObject failed ({state:#x})")

    def release(self) -> None:
        if self._handle and self._held:
            _k32.ReleaseMutex(self._handle)
            self._held = False
        self._close()

    def _close(self) -> None:
        if self._handle:
            _k32.CloseHandle(self._handle)
            self._handle = None

    def __enter__(self) -> "ProcessMutex":
        if not self.acquire(None):  # pragma: no cover - infinite wait
            raise TimeoutError(self.name)
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


@contextmanager
def exclusive(folder: Path) -> Iterator[None]:
    """Sección crítica breve sobre una carpeta existente, también entre procesos.

    La instalación usa el mismo mutex que la admisión. Los ensayos portátiles
    toman el bloqueo sobre el propio directorio, sin dejar archivos en un mod.
    """
    if sys.platform == "win32":
        mutex = ProcessMutex(name_for(folder))
        if not mutex.acquire(ADMISSION_TIMEOUT):
            raise TimeoutError("Instalación ocupada. Reintentá al terminar el trabajo.")
        try:
            yield
        finally:
            mutex.release()
    else:
        import fcntl

        fd = os.open(folder, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


def busy(folder: Path) -> bool:
    """Comprobar un trabajo sin esperar a que termine."""
    if sys.platform == "win32":
        mutex = ProcessMutex(name_for(folder))
        try:
            if not mutex.acquire(0):
                return True
        except RuntimeError:
            if not mutex.abandoned:
                raise
        finally:
            mutex.release()
        return False
    else:
        import fcntl

        fd = os.open(folder, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True
        finally:
            os.close(fd)
