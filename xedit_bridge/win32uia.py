"""Soporte opcional de UI Automation para el selector de módulos de SSEEdit."""

from __future__ import annotations

import os
import sys
from importlib import import_module
from typing import Any

CLSID_CUIAUTOMATION = "{ff48dba4-60ef-4201-aa87-54103eef594e}"
CONTROL_TYPE_BUTTON = 50000
CONTROL_TYPE_TEXT = 50020

#: Priority order matters: xEdit's own buttons are English ("OK", "Close")
#: while the window frame is localized by Windows ("Cerrar"). Matching by
#: priority keeps the frame decoration from winning over the real button.
AFFIRMATIVE_ORDER = (
    "ok",
    "aceptar",
    "aplicar",
    "continuar",
    "continue",
    "run",
    "ejecutar",
    "yes",
    "si",
    "sí",
)
CLOSE_ORDER = ("close", "cerrar", "cancel", "cancelar", "salir", "exit", "no", "skip", "omitir")

BUTTON_OK = set(AFFIRMATIVE_ORDER)
BUTTON_CANCEL = set(CLOSE_ORDER)


class UiaUnavailable(RuntimeError):
    """Raised when UI Automation cannot be initialised on this machine."""


def preferred() -> bool:
    return os.environ.get("XEDIT_BRIDGE_NO_UIA") != "1" and available()


def available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import_module("comtypes.client")
    except Exception:
        return False
    return True


def _normalise(name: str) -> str:
    return name.replace("&", "").strip().lower()


class Session:
    """A UI Automation session bound to the thread that creates it.

    COM apartments are per-thread, so an instance must be created, used and
    closed inside the same thread (the dialog watcher thread does exactly that).
    """

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise UiaUnavailable(f"UI Automation is Windows-only (platform={sys.platform!r})")
        try:
            comtypes = import_module("comtypes")
            import_module("comtypes.client")
        except Exception as exc:  # pragma: no cover - depends on the machine
            raise UiaUnavailable(f"comtypes is not installed: {exc}") from exc

        self._comtypes: Any = comtypes
        self._mod: Any = None
        self._uia: Any = None
        self._open = False
        comtypes.CoInitialize()
        self._open = True
        try:
            self._mod = comtypes.client.GetModule("UIAutomationCore.dll")
            self._uia = comtypes.client.CreateObject(
                CLSID_CUIAUTOMATION, interface=self._mod.IUIAutomation
            )
        except Exception as exc:  # pragma: no cover - depends on the machine
            self.close()
            raise UiaUnavailable(f"cannot create IUIAutomation: {exc}") from exc

    # -- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        if not self._open:
            return
        self._open = False
        self._uia = None
        self._mod = None
        self._comtypes.CoUninitialize()

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # -- primitives --------------------------------------------------------
    def _prop(self, element: Any, name: str) -> Any:
        return element.GetCurrentPropertyValue(self._mod.__dict__[name])

    def _text(self, element: Any, name: str) -> str:
        value = self._prop(element, name)
        return "" if value is None else str(value)

    def windows(self, pid: int) -> list[dict[str, Any]]:
        root = self._uia.GetRootElement()
        condition = self._uia.CreatePropertyCondition(self._mod.UIA_ProcessIdPropertyId, pid)
        found = root.FindAll(self._mod.TreeScope_Children, condition)
        out: list[dict[str, Any]] = []
        for index in range(int(found.Length)):
            element = found.GetElement(index)
            try:
                hwnd = int(self._prop(element, "UIA_NativeWindowHandlePropertyId") or 0)
            except Exception:
                hwnd = 0
            out.append(
                {
                    "element": element,
                    "hwnd": hwnd,
                    "class": self._text(element, "UIA_ClassNamePropertyId"),
                    "name": self._text(element, "UIA_NamePropertyId"),
                }
            )
        return out

    def _descendants_of_type(self, window: Any, control_type: int) -> list[Any]:
        condition = self._uia.CreatePropertyCondition(
            self._mod.UIA_ControlTypePropertyId, control_type
        )
        found = window.FindAll(self._mod.TreeScope_Descendants, condition)
        return [found.GetElement(index) for index in range(int(found.Length))]

    def element_from_handle(self, hwnd: int) -> Any | None:
        """UIA element for a concrete HWND.

        Window discovery is done with EnumWindows (reliable); this turns a known
        handle into an automation element. ``FindAll`` from the UIA root misses
        some VCL forms, so handle-based lookup is the path that actually works.
        """
        if not hwnd:
            return None
        try:
            element = self._uia.ElementFromHandle(hwnd)
        except Exception:
            return None
        return element if element else None

    def buttons(self, window: Any) -> list[dict[str, Any]]:
        out = []
        for element in self._descendants_of_type(window, CONTROL_TYPE_BUTTON):
            try:
                enabled = bool(self._prop(element, "UIA_IsEnabledPropertyId"))
            except Exception:
                enabled = True
            try:
                rect = self._prop(element, "UIA_BoundingRectanglePropertyId")
                rect = tuple(rect) if rect else ()
            except Exception:
                rect = ()
            out.append(
                {
                    "element": element,
                    "name": self._text(element, "UIA_NamePropertyId"),
                    "automation_id": self._text(element, "UIA_AutomationIdPropertyId"),
                    "enabled": enabled,
                    "rect": rect,
                }
            )
        return out

    def texts(self, window: Any) -> list[str]:
        out = []
        for element in self._descendants_of_type(window, CONTROL_TYPE_TEXT):
            name = self._text(element, "UIA_NamePropertyId")
            if name.strip():
                out.append(name.strip())
        return out

    def invoke(self, element: Any) -> str:
        try:
            pattern = element.GetCurrentPattern(self._mod.UIA_InvokePatternId)
            if not pattern:
                return "NO_PATTERN"
            invoke = pattern.QueryInterface(self._mod.IUIAutomationInvokePattern)
            invoke.Invoke()
            return "S_OK"
        except Exception as exc:  # pragma: no cover - depends on the machine
            code = exc.args[0] if exc.args and isinstance(exc.args[0], int) else None
            return f"COMError {hex(code)}" if code is not None else f"COMError {type(exc).__name__}"


def pick_button(
    buttons: list[dict[str, Any]], wanted: tuple[str, ...] | list[str]
) -> dict[str, Any] | None:
    """First enabled button matching the highest-priority label in *wanted*.

    Labels are tried in the given order (English before localized), so a
    title-bar "Cerrar" never shadows the dialog's own "Close" button.
    """
    for label in wanted:
        for button in buttons:
            if button["enabled"] and _normalise(button["name"]) == label:
                return button
    for label in wanted:
        for button in buttons:
            if button["enabled"] and _normalise(button["automation_id"]) == label:
                return button
    return None
