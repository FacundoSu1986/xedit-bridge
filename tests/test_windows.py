"""Control de diálogos, exclusión y errores Win32 sin abrir ventanas."""

import ctypes
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from xedit_bridge import dialogs, locks, procs, win32gui

ROOT = Path(__file__).resolve().parents[1]
SELECTOR = (10, "TfrmModuleSelect", "Module Selection")
BOTONES = [(i, "TButton", t) for i, t in enumerate(["Load", "Save", "Delete", "&OK"], start=20)]


class Importacion(unittest.TestCase):
    def test_importar_logica_sin_dll_y_leer_un_log(self):
        codigo = """
import ctypes, sys
for name in ("windll","WinDLL","WINFUNCTYPE"):
    if hasattr(ctypes,name):
        delattr(ctypes,name)
sys.platform = 'linux'
from xedit_bridge import native, safety, pascal, admission
assert native.parse_log(b'', 'A.esp', 0)['clean'] is False
assert pascal.pliteral("xx") == "'xx'"
assert safety.clean_text("xyz") == "xyz"
"""
        proceso = subprocess.run(
            [sys.executable, "-B", "-c", codigo], cwd=ROOT, capture_output=True, timeout=20
        )
        self.assertEqual(proceso.returncode, 0, proceso.stderr)


@unittest.skipUnless(sys.platform == "win32", "Primitivas Win32")
class Exclusión(unittest.TestCase):
    def test_memoria_del_job_sin_impedir_el_cierre_si_no_hay_medida(self):
        def informar(handle, clase, destino, size, length):
            self.assertEqual(handle, 42)
            self.assertEqual(clase, procs.JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS)
            self.assertEqual(size, ctypes.sizeof(procs._ExtendedLimits))
            ctypes.cast(
                destino, ctypes.POINTER(procs._ExtendedLimits)
            ).contents.PeakJobMemoryUsed = 2**35
            return True

        for obtener, esperado in (
            (informar, 2**35),
            (lambda *_: False, None),
            (OSError("sin datos"), None),
        ):
            with patch.object(procs, "_k32") as api:
                api.CreateJobObjectW.return_value = 42
                api.QueryInformationJobObject.side_effect = obtener
                job = procs.KillOnCloseJob()
                self.assertEqual(job.close(), esperado)
                self.assertIsNone(job.close())
                api.CloseHandle.assert_called_once_with(42)

    def test_job_vacio_win32_cierra_sin_una_medicion_ficticia(self):
        job = procs.KillOnCloseJob()
        self.assertIsNone(job.close())

    def test_error_de_espera_se_recuerda_antes_de_cerrar(self):
        with patch.object(locks, "_k32") as api:
            api.CreateMutexW.return_value = 42
            api.WaitForSingleObject.return_value = locks.WAIT_FAILED
            api.CloseHandle.side_effect = lambda h: ctypes.set_last_error(99)
            ctypes.set_last_error(5)
            with self.assertRaises(OSError) as error:
                locks.ProcessMutex("test").acquire(1)
            self.assertEqual(error.exception.errno, 5)
            api.CloseHandle.assert_called_once_with(42)

    def test_abandono_corta_la_operacion_y_libera_la_tenencia(self):
        with patch.object(locks, "_k32") as api:
            api.CreateMutexW.return_value = 42
            api.WaitForSingleObject.return_value = locks.WAIT_ABANDONED
            mutex = locks.ProcessMutex("test")
            with self.assertRaisesRegex(RuntimeError, "abandon"):
                mutex.acquire(0)
            mutex.release()
            api.ReleaseMutex.assert_called_once_with(42)
            api.CloseHandle.assert_called_once_with(42)

    def test_win32_usa_prototipos_y_falla_si_el_mensaje_no_llega(self):
        for nombre in (
            "EnumWindows",
            "EnumChildWindows",
            "GetWindowTextLengthW",
            "GetWindowTextW",
            "GetClassNameW",
            "IsWindowVisible",
            "GetWindowThreadProcessId",
            "GetClientRect",
            "ClientToScreen",
            "PostMessageW",
        ):
            with self.subTest(nombre=nombre):
                funcion = getattr(win32gui.user32, nombre)
                self.assertTrue(funcion.argtypes)
                self.assertIsNotNone(funcion.restype)
        with (
            patch.object(win32gui, "children", return_value=BOTONES),
            patch.object(win32gui, "user32") as api,
        ):
            api.PostMessageW.return_value = 0
            with self.assertRaises(OSError):
                win32gui.press_button(10, {"ok"})

    def test_enumeracion_real_sin_efectos(self):
        self.assertIsInstance(win32gui.windows(os.getpid()), list)


class Dialogos(unittest.TestCase):
    def test_desconocidos_y_botones_inesperados_se_dejan_intactos(self):
        with (
            patch.object(win32gui, "press_button") as press,
            patch.object(win32gui, "children", return_value=BOTONES[:-1]),
        ):
            for muestra in ((10, "#32770", "Error"), (10, "TfrmSave", "Save"), SELECTOR):
                with self.subTest(muestra=muestra):
                    self.assertTrue(dialogs._act(*muestra, None, None).startswith("fatal:"))
            press.assert_not_called()
        self.assertFalse(hasattr(win32gui, "dismiss_errors"))
        self.assertFalse(hasattr(win32gui, "click_ok"))

    def test_un_hwnd_que_desaparece_y_vuelve_se_examina_de_nuevo(self):
        ciclos = [[SELECTOR], [SELECTOR], [SELECTOR], [], [SELECTOR], [SELECTOR]]
        fin = Mock()
        fin.wait.side_effect = [False] * len(ciclos) + [True]
        with (
            patch.dict(os.environ, {"XEDIT_BRIDGE_NO_UIA": "1"}),
            patch.object(win32gui, "windows", side_effect=ciclos),
            patch.object(win32gui, "_pid", return_value=100),
            patch.object(win32gui, "children", return_value=BOTONES),
            patch.object(dialogs, "SETTLE_SECONDS", 0),
            patch.object(win32gui, "press_button", return_value="OK") as press,
        ):
            eventos = []
            dialogs.watch(100, fin, eventos)
            self.assertEqual(press.call_count, 2, eventos)

    def test_uia_sin_boton_o_invocacion_fallida_aborta_sin_cerrar(self):
        sesion = Mock()
        sesion.invoke.return_value = "NO_PATTERN"
        with (
            patch.object(win32gui, "children", return_value=BOTONES),
            patch.object(dialogs, "_dialog_buttons", return_value=[]) as controles,
        ):
            mensaje = dialogs._act(*SELECTOR, Mock(), sesion)
            self.assertTrue(mensaje.startswith("fatal:"))
            sesion.invoke.assert_not_called()
            controles.return_value = [{"enabled": True, "name": "OK", "element": Mock()}]
            mensaje = dialogs._act(*SELECTOR, Mock(), sesion)
            self.assertTrue(mensaje.startswith("fatal:"))

    def test_si_cambia_el_proceso_entre_muestras_no_hay_clic(self):
        fin = Mock()
        fin.wait.side_effect = [False, False, True]
        with (
            patch.dict(os.environ, {"XEDIT_BRIDGE_NO_UIA": "1"}),
            patch.object(win32gui, "windows", return_value=[SELECTOR]),
            patch.object(win32gui, "children", return_value=BOTONES),
            patch.object(dialogs, "SETTLE_SECONDS", 0),
            patch.object(win32gui, "_pid", return_value=202),
            patch.object(win32gui, "press_button") as press,
        ):
            eventos = []
            dialogs.watch(100, fin, eventos)
            press.assert_not_called()
            self.assertTrue(eventos[0].startswith("fatal:"))

    def test_status_anuncia_la_preferencia_real_de_dialogos(self):
        from xedit_bridge import admission, config, win32uia

        cfg = config.Config(Path("."), {})
        with (
            patch.object(admission, "_index", return_value={"targets": {}, "last": None}),
            patch.object(
                admission, "_snapshot_index", return_value={"snapshots": {}, "last": None}
            ),
            patch.object(win32uia, "available", return_value=True),
        ):
            for desactivar, esperado in (("1", "ctypes"), ("0", "uia")):
                with patch.dict(os.environ, {"XEDIT_BRIDGE_NO_UIA": desactivar}):
                    self.assertEqual(cfg.status()["dialog_preference"], esperado)
