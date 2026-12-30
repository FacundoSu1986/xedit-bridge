"""El cliente de diagnóstico se limita a lectura y comprueba la entrega completa."""

import json
import unittest
from types import SimpleNamespace

from scripts import comprobar_mcp as prueba


def exito(datos):
    return {"ok": True, "untrusted_data": datos}


class Cliente:
    def __init__(self, *respuestas):
        self.respuestas = iter(respuestas)
        self.llamadas = []

    async def call_tool(self, nombre, args):
        self.llamadas.append((nombre, args))
        datos = next(self.respuestas)
        return SimpleNamespace(
            content=[SimpleNamespace(text=json.dumps(datos))],
            structuredContent=datos,
            isError=not datos["ok"],
        )


class Transporte(unittest.IsolatedAsyncioTestCase):
    async def test_espera_y_recupera_paginas_sin_perder_acentos(self):
        resultado = exito({"cadena": "español"})
        texto = json.dumps(resultado, ensure_ascii=False)
        primera = {
            "result_id": "a" * 32,
            "offset": 0,
            "chunk": texto[:-4],
            "total_chars": len(texto),
            "next_cursor": "b",
        }
        c = Cliente(
            {"ok": True, "status": "running", "job_id": "1" * 12, "tool": "xedit_batch_read"},
            {"ok": False, "error_code": "RESPONSE_TRUNCATED", "result_id": "a" * 32},
            exito(primera),
            exito({**primera, "offset": len(texto) - 4, "chunk": texto[-4:], "next_cursor": None}),
        )
        r = await prueba.leer(c, "xedit_batch_read", {})
        self.assertEqual(r, resultado["untrusted_data"])
        self.assertEqual(
            c.llamadas,
            [
                ("xedit_batch_read", {}),
                ("xedit_job", {"job_id": "1" * 12}),
                ("xedit_result", {"result_id": "a" * 32}),
                ("xedit_result", {"result_id": "a" * 32, "cursor": "b"}),
            ],
        )

    async def test_una_pagina_perdida_o_de_otro_resultado_invalida_la_prueba(self):
        parte = {
            "result_id": "a" * 32,
            "offset": 0,
            "chunk": "{}",
            "total_chars": 2,
            "next_cursor": None,
        }
        for cambio in ({"offset": 1}, {"result_id": "c" * 32}, {"total_chars": 7}, {"chunk": ""}):
            with self.subTest(cambio=cambio), self.assertRaises(ValueError):
                c = Cliente(
                    {"ok": False, "error_code": "RESPONSE_TRUNCATED", "result_id": "a" * 32},
                    exito({**parte, **cambio}),
                )
                await prueba.leer(c, "xedit_batch_read", {})

    async def test_no_se_reanuda_una_herramienta_ajena(self):
        c = Cliente(
            {"ok": True, "status": "running", "job_id": "1" * 12, "tool": "xedit_patch_commit"}
        )
        with self.assertRaises(ValueError):
            await prueba.leer(c, "xedit_batch_read", {})
        self.assertEqual(len(c.llamadas), 1)

    async def test_no_solicita_publicaciones_refrescos_ni_vistas_previas(self):
        c = Cliente()
        for nombre in (
            "xedit_patch_preview",
            "xedit_patch_commit",
            "xedit_refresh",
            "xedit_session",
        ):
            with self.subTest(nombre=nombre), self.assertRaises(ValueError):
                await prueba.leer(c, nombre, {})
        self.assertEqual(c.llamadas, [])

    async def test_una_captura_distinta_impide_abrir_el_motor(self):
        c = Cliente(exito({"last_snapshot": "1" * 16}))
        with self.assertRaisesRegex(ValueError, "captura"):
            await prueba.comprobar(c, "2.0.0", set(), snapshot="2" * 16)
        self.assertEqual(c.llamadas, [("xedit_status", {})])
