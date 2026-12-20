"""Seguimiento de los diálogos del motor para consultas de solo lectura."""

from __future__ import annotations

import time
from typing import Any

from . import win32gui, win32uia

MODULE_SELECT = "TfrmModuleSelect"
NEVER_TOUCH = {"TfrmMain", "TApplication"}

POLL_SECONDS = 0.35
SETTLE_SECONDS = 0.6
SETTLE_MAX_SECONDS = 5.0
VERIFY_SECONDS = 10.0


def watch(pid: int, stop: Any, events: list[str]) -> None:
    """Thread body: keep xEdit's modal dialogs from blocking the run."""
    session = None
    if win32uia.preferred():
        try:
            session = win32uia.Session()
        except Exception as exc:  # pragma: no cover - depends on the machine
            events.append(f"uia unavailable, using ctypes fallback: {exc}")
            session = None

    handled: dict[int, float] = {}
    pending: dict[int, tuple[tuple[str, ...], float, Any]] = {}
    stuck: set[int] = set()
    try:
        while not stop.wait(POLL_SECONDS):
            try:
                windows = win32gui.windows(pid)
            except Exception:
                events.append("fatal: dialog enumeration failed; audit observation incomplete")
                return
            # Un HWND puede asignarse a otra ventana cuando la anterior desaparece.
            visibles = {hwnd for hwnd, cls, _ in windows if cls == MODULE_SELECT}
            for registro in (pending, handled):
                for desaparecido in set(registro) - visibles:
                    registro.pop(desaparecido)
            stuck.intersection_update(visibles)
            for hwnd, cls, title in windows:
                if cls in NEVER_TOUCH:
                    continue
                if cls != MODULE_SELECT or title.strip() != "Module Selection":
                    events.append(f"fatal: unexpected dialog {cls} {title!r}; no action taken")
                    return

                if hwnd in handled:
                    if time.monotonic() - handled[hwnd] > VERIFY_SECONDS and hwnd not in stuck:
                        stuck.add(hwnd)
                        events.append(f"fatal: dialog did not close after action: {cls} {title!r}")
                    continue

                element = session.element_from_handle(hwnd) if session else None
                signature = _signature(hwnd, element, session)
                previous = pending.get(hwnd)
                if previous is None or previous[0] != signature:
                    pending[hwnd] = (signature, time.monotonic(), element)
                    continue
                waited = time.monotonic() - previous[1]
                if waited < SETTLE_SECONDS and waited < SETTLE_MAX_SECONDS:
                    continue

                if win32gui._pid(hwnd) != pid:
                    events.append("fatal: el selector cambió de proceso durante la observación")
                    return
                handled[hwnd] = time.monotonic()
                pending.pop(hwnd, None)
                try:
                    action = _act(hwnd, cls, title, element, session)
                    events.append(action)
                    if action.startswith("fatal:"):
                        return
                except Exception as exc:
                    events.append(f"fatal: dialog action failed ({cls}): {exc}")
                    return
    except Exception as exc:
        events.append(f"fatal: dialog observation failed: {exc}")
    finally:
        if session is not None:
            try:
                session.close()
            except Exception as exc:
                events.append(f"fatal: dialog observer cleanup failed: {exc}")


def _signature(hwnd: int, element: Any, session: win32uia.Session | None) -> tuple[str, ...]:
    """Stable fingerprint of the dialog's own buttons, used to wait for it to settle."""
    if element is not None and session is not None:
        try:
            return tuple(sorted(b["name"] for b in _dialog_buttons(hwnd, element, session)))
        except Exception:
            return ()
    try:
        return tuple(
            sorted(t for _h, c, t in win32gui.children(hwnd) if c in ("TButton", "Button"))
        )
    except Exception:
        return ()


def _dialog_buttons(hwnd: int, element: Any, session: win32uia.Session) -> list[dict[str, Any]]:
    """Buttons that live inside the client area (i.e. not the window frame).

    UIA reports minimize/maximize/close as Button elements of the same window;
    matching "Cerrar" there invokes a decoration that does nothing and the modal
    stays open. Filtering by geometry removes the ambiguity for every dialog.
    """
    buttons = session.buttons(element)
    client = win32gui.client_rect_on_screen(hwnd)
    if not client:
        return buttons
    inside = [b for b in buttons if _inside_client(b, client)]
    return inside or buttons


def _inside_client(button: dict[str, Any], client: tuple[int, int, int, int]) -> bool:
    rect = button.get("rect")
    if not rect or len(rect) < 4:
        return False
    cx = rect[0] + rect[2] / 2
    cy = rect[1] + rect[3] / 2
    return client[0] <= cx <= client[2] and client[1] <= cy <= client[3]


def _act(
    hwnd: int,
    cls: str,
    title: str,
    element: Any,
    session: win32uia.Session | None,
) -> str:
    # Only a source-known selection dialog may confirm the configured list.
    # Generic VCL forms and message boxes must remain untouched.
    if cls != MODULE_SELECT or title.strip() != "Module Selection":
        return f"fatal: unexpected dialog {cls} {title!r}; no action taken"
    labels = sorted(
        text.replace("&", "").strip().lower()
        for _handle, kind, text in win32gui.children(hwnd)
        if kind in ("TButton", "Button")
    )
    if labels != ["delete", "load", "ok", "save"]:
        return f"fatal: unexpected module selection controls {labels!r}; no action taken"
    if element is not None and session is not None:
        chosen = win32uia.pick_button(_dialog_buttons(hwnd, element, session), ["ok"])
        if chosen is None:
            return "fatal: selector de módulos sin botón OK disponible"
        result = session.invoke(chosen["element"])
        if result != "S_OK":
            return f"fatal: UI Automation no pudo confirmar el selector ({result})"
        return f"{cls} {title!r}: OK (UI Automation)"
    if not win32gui.press_button(hwnd, {"ok"}):
        return "fatal: el selector de módulos perdió su botón OK"
    return f"{cls} {title!r}: OK (BM_CLICK)"
