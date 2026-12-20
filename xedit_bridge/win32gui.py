"""Minimal Win32 window helpers (ctypes only) to keep xEdit head-less.

xEdit is a VCL application: even with -autoload it can stop on the
``TfrmModuleSelect`` dialog. This module finds that window and posts a click on
its OK button, and it can also read the text of any dialog for diagnostics.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

if sys.platform == "win32":
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.EnumChildWindows.argtypes = [wintypes.HWND, WNDENUMPROC, wintypes.LPARAM]
    user32.EnumChildWindows.restype = wintypes.BOOL
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetClientRect.restype = wintypes.BOOL
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ClientToScreen.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL

BM_CLICK = 0x00F5
WM_CLOSE = 0x0010


def _text(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def windows(pid: int, visible_only: bool = True) -> list[tuple[int, str, str]]:
    found: list[tuple[int, str, str]] = []

    def cb(hwnd, _):
        if _pid(hwnd) == pid and (not visible_only or user32.IsWindowVisible(hwnd)):
            found.append((hwnd, _class(hwnd), _text(hwnd)))
        return True

    if not user32.EnumWindows(WNDENUMPROC(cb), 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return found


def request_main_close(pid: int) -> bool:
    """Request normal shutdown only on this PID's known main form, never modals."""
    for hwnd, cls, _title in windows(pid, visible_only=False):
        if cls == "TfrmMain":
            return bool(user32.PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0))
    return False


def children(hwnd: int) -> list[tuple[int, str, str]]:
    found: list[tuple[int, str, str]] = []

    def cb(ch, _):
        found.append((ch, _class(ch), _text(ch)))
        return True

    user32.EnumChildWindows(hwnd, WNDENUMPROC(cb), 0)
    return found


def dialog_text(pid: int) -> list[str]:
    """Human readable dump of every visible window of the process."""
    out = []
    for hwnd, cls, title in windows(pid):
        if cls in ("TfrmMain", "TApplication"):
            continue
        out.append(f"{cls} :: {title}")
        for _ch, ccls, ctext in children(hwnd)[:20]:
            if ctext.strip():
                out.append(f"    {ccls}: {ctext}")
    return out


def client_rect_on_screen(hwnd: int) -> tuple[int, int, int, int] | tuple[()]:
    """Client area of *hwnd* in screen coordinates, or () on failure.

    Used to tell the dialog's own buttons from the window frame decorations
    (minimize/maximize/close), which UIA also reports as Button elements.
    """
    try:
        rect = wintypes.RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
            return ()
        origin = wintypes.POINT(0, 0)
        if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
            return ()
        return (
            origin.x,
            origin.y,
            origin.x + rect.right,
            origin.y + rect.bottom,
        )
    except Exception:
        return ()


def press_button(hwnd: int, labels: set[str]) -> str | None:
    """BM_CLICK the first child button whose caption is in *labels*.

    Returns the caption that was pressed, or None. Works for any VCL form, not
    just the module-selection dialog.
    """
    for ch, ccls, ctext in children(hwnd):
        label = ctext.replace("&", "").strip().lower()
        if ccls in ("TButton", "Button") and label in labels:
            if not user32.PostMessageW(ch, BM_CLICK, 0, 0):
                raise ctypes.WinError(ctypes.get_last_error())
            return ctext
    return None
