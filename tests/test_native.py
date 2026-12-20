"""Contratos del parser con logs sintéticos del chequeo nativo."""

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from tests.test_auditor import informe
from xedit_bridge import config, native

OBJETIVO = "Prueba.esp"
DUENO = "Ejemplo [LVLI:05000800]"
DETALLE = r"    LVLI \ elemento -> referencia inválida"
LATIDO = "still checking for Errors in [05] Prueba.esp"
AVISO = r"<Warning: Unused data in:  \ [05] Prueba.esp \ Otro [KYWD:05000811] \ Campo>"


def con_lineas(*lineas, errores=0, procesados=2):
    contenido = "\r\n".join(f"[00:00] {linea}" for linea in lineas)
    return (
        informe()
        .replace(b"Done: Checking", (contenido + "\r\n[00:00] Done: Checking").encode("cp1252"))
        .replace(b"Processed Records: 2", f"Processed Records: {procesados}".encode())
        .replace(b"Errors found: 0", f"Errors found: {errores}".encode())
    )


class Codificacion(unittest.TestCase):
    def test_byte_indefinido_preserva_detalle_huella_y_protocolo(self):
        for byte in (0x81, 0x8D, 0x8F, 0x90, 0x9D):
            with self.subTest(byte=byte):
                raw = informe(True).replace(b"Ejemplo", b"Ejem" + bytes([byte]) + b"plo")
                r = native.parse_log(raw, OBJETIVO, 1)
                self.assertTrue(r["check_complete"], r["execution_failures"])
                self.assertFalse(r["clean"])
                self.assertIn("Ejem\ufffdplo", r["raw_text"])
                self.assertEqual(r["raw_log_sha256"], hashlib.sha256(raw).hexdigest())
                self.assertEqual(r["raw_log_bytes"], len(raw))
                self.assertEqual(r["findings"][0]["description"], "referencia inválida")
                self.assertEqual(r["findings"][0]["formid"], "05000800")
                self.assertEqual(r["warnings"][0]["kind"], "cp1252_replacement")

    def test_aviso_con_nombre_ilegible_conserva_el_chequeo_limpio(self):
        raw = con_lineas(AVISO).replace(b"Otro", b"Ot\x81ro")
        r = native.parse_log(raw, OBJETIVO, 0)
        self.assertTrue(r["clean"], r["execution_failures"])
        self.assertEqual(r["check_warning_count"], 1)
        self.assertIn("cp1252_replacement", {w["kind"] for w in r["warnings"]})
        self.assertIn("check_unused_data", {w["kind"] for w in r["warnings"]})

    def test_no_se_aprueba_protocolo_o_diagnostico_ilegible(self):
        for raw in (
            informe().replace(b"Errors found", b"Err\x81rs found"),
            informe().replace(b"Elapsed Time: 1", b"Elapsed Time: \x81"),
            informe().replace(b"[05]", b"[\x815]"),
            con_lineas(AVISO).replace(b"in:  \\ [05]", b"in:  \\ [\x815]"),
            con_lineas(AVISO).replace(b"[00:00]", b"[00:\x81]", 1),
            informe().replace(
                b"Background Loader: finished", b"Fa\x81tal\r\nBackground Loader: finished"
            ),
        ):
            with self.subTest(raw=raw):
                r = native.parse_log(raw, OBJETIVO, 0)
                self.assertFalse(r["check_complete"])
                self.assertFalse(r["clean"])
                self.assertIn("All Done", r["raw_text"])


class Contadores(unittest.TestCase):
    def test_cada_registro_con_error_necesita_detalle(self):
        for lineas, cantidad in (
            ((DUENO, DETALLE), 2),
            ((DUENO, DETALLE, DETALLE), 2),
            ((DUENO, DETALLE, DUENO, DETALLE), 2),
            ((DUENO, DETALLE, "Otro [LVLI:05000801]", DETALLE), 1),
            ((DUENO, DETALLE), 0),
            ((DETALLE, DETALLE), 2),
        ):
            with self.subTest(lineas=lineas, cantidad=cantidad):
                r = native.parse_log(con_lineas(*lineas, errores=cantidad), OBJETIVO, cantidad)
                self.assertFalse(r["check_complete"])
                self.assertFalse(r["clean"])
                self.assertTrue(r["execution_failures"])
                self.assertGreaterEqual(r["error_count"], 1)

    def test_varios_campos_del_mismo_registro_cuentan_una_vez(self):
        raw = con_lineas(DUENO, DETALLE, "Otro campo -> [KYWD:00000001]", errores=1)
        r = native.parse_log(raw, OBJETIVO, 1)
        self.assertTrue(r["check_complete"], r["execution_failures"])
        self.assertEqual(r["native_counter_records"], 1)
        self.assertEqual(r["error_count"], 2)
        self.assertEqual([h["formid"] for h in r["findings"]], ["05000800"] * 2)

    def test_muchos_registros_y_limite_de_salida(self):
        for cantidad in (126, 127, 128, 130, 256):
            with self.subTest(cantidad=cantidad):
                lineas = [
                    linea
                    for i in range(cantidad)
                    for linea in (f"Registro_{i} [LVLI:{0x05000800 + i:08X}]", DETALLE)
                ]
                raw = con_lineas(*lineas, errores=cantidad, procesados=cantidad + 1)
                salida = min(cantidad, 127)
                r = native.parse_log(raw, OBJETIVO, salida)
                self.assertTrue(r["check_complete"], r["execution_failures"])
                self.assertFalse(r["clean"])
                self.assertEqual(r["native_counter_records"], cantidad)
                self.assertEqual(r["error_count"], cantidad)
                self.assertFalse(native.parse_log(raw, OBJETIVO, salida - 1)["ok"])
                corto = native.parse_log(raw, OBJETIVO, salida, max_errors=10)
                self.assertFalse(corto["check_complete"])
                self.assertTrue(corto["truncated"])
                self.assertEqual(len(corto["findings"]), 10)


class Propietarios(unittest.TestCase):
    def test_latido_conserva_el_dueno_del_registro(self):
        raw = con_lineas(DUENO, LATIDO, DETALLE, errores=1)
        r = native.parse_log(raw, OBJETIVO, 1)
        self.assertTrue(r["check_complete"])
        self.assertEqual(r["native_heartbeats"], 1)
        self.assertEqual(r["findings"][0]["formid"], "05000800")

    def test_aviso_de_otro_registro_interrumpe_la_herencia_del_dueno(self):
        raw = con_lineas(DUENO, AVISO, DETALLE, errores=1)
        r = native.parse_log(raw, OBJETIVO, 1)
        self.assertTrue(r["check_complete"])
        self.assertFalse(r["clean"])
        self.assertEqual(r["warnings"][0]["formid"], "05000811")
        self.assertIsNone(r["findings"][0]["formid"])

    def test_contexto_estructural_coloca_el_dueno_y_subregistros(self):
        raw = con_lineas(
            "Error: record KYWD dañado",
            "Error: record KYWD truncado",
            "Errors were found in: Otro [KYWD:05000801]",
            "Contained subrecords: EDID CNA",
        )
        r = native.parse_log(raw, OBJETIVO, 0)
        self.assertTrue(r["native_traversal_finished"])
        self.assertFalse(r["check_complete"])
        self.assertEqual([d["formid"] for d in r["diagnostics"]], ["05000801"] * 3)
        self.assertEqual(r["diagnostics"][-1]["contained_subrecords"], ["EDID", "CNA"])

    def test_contexto_estructural_no_cruza_una_advertencia(self):
        raw = con_lineas(
            DUENO,
            "Error: record KYWD dañado",
            AVISO,
            "Errors were found in: Otro [KYWD:05000801]",
            DETALLE,
            errores=1,
        )
        r = native.parse_log(raw, OBJETIVO, 1)
        self.assertFalse(r["check_complete"])
        self.assertIsNone(r["diagnostics"][0]["formid"])
        self.assertIsNone(r["findings"][0]["formid"])

    def test_formid_ligero_separa_indice_y_doce_bits_locales(self):
        for formid, local in (
            ("FE1AB800", "000800"),
            ("fe00100a", "00000A"),
            ("05ff0800", "FF0800"),
        ):
            with self.subTest(formid=formid):
                item = native.owner_of(f"Ejemplo [LVLI:{formid}] (detalle)")
                self.assertEqual(item["formid"], formid.upper())
                self.assertEqual(item["local_id"], local)
        self.assertNotIn("local_id", native.owner_of("ID desconocido"))


class Protocolo(unittest.TestCase):
    def test_rechaza_marcadores_duplicados_y_fuera_de_orden(self):
        lineas = informe().split(b"\r\n")
        for i, linea in enumerate(lineas):
            if linea.startswith(b"Background Loader: [") or not i:
                continue
            with self.subTest(linea=linea):
                duplicado = lineas[:i] + [linea] + lineas[i:]
                invertido = lineas.copy()
                invertido[i - 1], invertido[i] = invertido[i], invertido[i - 1]
                for variante in (duplicado, invertido):
                    r = native.parse_log(b"\r\n".join(variante), OBJETIVO, 0)
                    self.assertFalse(r["check_complete"])
                    self.assertFalse(r["clean"])

    def test_marcador_malformado_o_referencia_ajena_invalida_el_chequeo(self):
        for linea in (
            LATIDO.replace(OBJETIVO, "Otro.esp"),
            LATIDO.replace("[05]", "[]"),
            AVISO.replace(OBJETIVO, "Otro.esp"),
            "Contained subrecords: EDID",
            "Start: Checking for Errors extra",
            "Checking for Errors in [] Prueba.esp",
            "Salida desconocida",
        ):
            with self.subTest(linea=linea):
                r = native.parse_log(con_lineas(linea), OBJETIVO, 0)
                self.assertFalse(r["check_complete"])
                self.assertFalse(r["clean"])

    def test_lectura_acotada_y_log_ausente(self):
        with tempfile.TemporaryDirectory() as tmp:
            ruta = Path(tmp) / "run.log"
            self.assertEqual(native.read_log(ruta), b"")
            ruta.write_bytes(b"x" * 100)
            self.assertEqual(native.read_log(ruta, limit=20), b"x" * 21)
        raw = informe().ljust(native.LOG_LIMIT)
        self.assertFalse(native.parse_log(raw, OBJETIVO, 0)["ok"])


@unittest.skipUnless(
    sys.platform == "win32", "La comprobación de carpetas físicas requiere Windows"
)
class SesionNativa(unittest.TestCase):
    def test_veredicto_y_evidencia_si_falla_la_integridad_al_cerrar(self):
        for cambio in (False, True):
            with self.subTest(cambio=cambio), tempfile.TemporaryDirectory() as tmp:
                sesion = Path(tmp) / "sesion"
                sesion.mkdir()
                bridge = MagicMock(cfg=config.Config(Path(tmp), {}))
                bridge._prepare.return_value = sesion
                perfil = config.Profile(
                    OBJETIVO,
                    Path(tmp) / "admissions" / "ejemplo" / "Data",
                    [*native.CORE, OBJETIVO],
                    {OBJETIVO: {"sha256": "a" * 64}},
                )
                proceso = MagicMock(returncode=0)
                proceso.poll.return_value = 0
                job = MagicMock()

                def ejecutar(comando, _argumentos):
                    self.assertIn("-CheckForErrors", comando)
                    self.assertIn(f"-R:{sesion / 'run.log'}", comando)
                    ruta = f"Using Skyrim Special Edition Data Path: {perfil.data_path}\\\r\n"
                    (sesion / "run.log").write_bytes(ruta.encode("cp1252") + informe())
                    return proceso, job

                bridge._launch.side_effect = ejecutar
                with (
                    patch.object(native.labgate, "check_product"),
                    patch.object(native.locks, "ProcessMutex") as mutex,
                    patch.object(native.win32gui, "windows", return_value=[]),
                    patch.object(native.labgate, "transaction") as transaccion,
                ):
                    if cambio:
                        transaccion.return_value.__exit__.side_effect = (
                            native.labgate.IntegrityChanged("La entrada cambió al finalizar")
                        )
                    resultado = native.check(bridge, perfil, OBJETIVO)

                job.close.assert_called_once()
                mutex.return_value.release.assert_called_once()
                self.assertEqual(resultado.session, sesion)
                self.assertEqual(resultado.data["log_path"], str(sesion / "run.log"))
                self.assertEqual(resultado.data, native.labgate.read(sesion / "result.json"))
                self.assertEqual(resultado.ok, not cambio)
                self.assertEqual(resultado.data["check_complete"], not cambio)
                self.assertEqual(resultado.data["clean"], not cambio)
                if cambio:
                    self.assertIn("entrada cambió", resultado.error)
                    self.assertNotEqual(resultado.data.get("prospective_integrity"), "PASS")
                else:
                    self.assertEqual(resultado.data["prospective_integrity"], "PASS")
