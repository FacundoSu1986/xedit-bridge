"""Textos localizados: archivos sueltos, BSA de Skyrim SE/LE e idioma del juego."""

import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from tests.fixtures import plugin
from xedit_bridge import localization as textos


def lz4(crudo: bytes, comprimido: bool = False) -> bytes:
    """Contenedor LZ4. ``comprimido`` usa una coincidencia que se superpone a sí misma."""
    if comprimido:
        assert len(crudo) > 40 and len(set(crudo[:-5])) == 1
        largo = len(crudo) - 1 - 5 - 4
        bloque = bytes([0x1F]) + crudo[:1] + b"\x01\x00"
        resto = largo - 15
        bloque += b"\xff" * (resto // 255) + bytes([resto % 255])
        bloque += bytes([5 << 4]) + crudo[-5:]
        cuerpo = struct.pack("<I", len(bloque)) + bloque
    else:
        cuerpo = struct.pack("<I", len(crudo) | 0x80000000) + crudo
    return b"\x04\x22\x4d\x18\x60\x40\x00" + cuerpo + struct.pack("<I", 0)


def bsa(archivos: dict[str, bytes], version=105, comprimir=None) -> bytes:
    """Un BSA con la carpeta strings y otra que no interesa."""
    marcas = 3 | (4 if comprimir else 0)
    carpetas = [("meshes", {"a.nif": b"x"}), ("strings", archivos)]
    ancho = 24 if version == 105 else 16
    nombres = b"".join(n.encode() + b"\0" for _, fs in carpetas for n in fs)
    total = sum(len(fs) for _, fs in carpetas)
    inicio = 36 + ancho * len(carpetas)
    inicio += sum(len(c) + 2 + 16 * len(fs) for c, fs in carpetas) + len(nombres)
    indice, bloques, datos = b"", b"", b""
    for carpeta, fs in carpetas:
        indice += struct.pack("<QI", 1, len(fs)).ljust(ancho, b"\0")
        bloques += bytes([len(carpeta) + 1]) + carpeta.encode() + b"\0"
        for contenido in fs.values():
            guardado = contenido
            if comprimir:
                guardado = struct.pack("<I", len(contenido)) + comprimir(contenido)
            bloques += struct.pack("<QII", 1, len(guardado), inicio + len(datos))
            datos += guardado
    cabecera = struct.pack(
        "<4s8I", b"BSA\0", version, 36, marcas, len(carpetas), total, 0, len(nombres), 0
    )
    return cabecera + indice + bloques + nombres + datos


class Archivos(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.raiz = Path(temporal.name)

    def guardar(self, nombre, crudo):
        ruta = self.raiz / nombre
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_bytes(crudo)
        return ruta

    def test_lee_bsa_de_se_y_le_con_y_sin_compresion(self):
        contenido = {"skyrim_english.strings": b"a" * 600 + b"final", "otro.txt": b"no"}
        for version, comprimir in [
            (105, None),
            (105, lz4),
            (105, lambda c: lz4(c, len(c) > 40)),
            (104, zlib.compress),
        ]:
            with self.subTest(version=version, comprimir=comprimir):
                ruta = self.guardar("x.bsa", bsa(contenido, version, comprimir))
                leido = textos.read_bsa(ruta, ["Skyrim_English.STRINGS", "falta.strings"])
                self.assertEqual(
                    leido, {"skyrim_english.strings": contenido["skyrim_english.strings"]}
                )

    def test_un_bsa_danado_se_informa_y_no_interrumpe_la_captura(self):
        ruta = self.guardar("Skyrim.esm", plugin(flags=0x81))
        bueno = bsa({"skyrim_english.strings": b"abc"})
        for crudo in (b"", b"BSA\0", bueno[:60], b"XX" + bueno[2:]):
            with self.subTest(largo=len(crudo)):
                self.guardar("Skyrim - Interface.bsa", crudo)
                archivos, faltan, avisos = textos.collect(
                    [self.raiz], [("Skyrim.esm", ruta)], "english"
                )
                self.assertEqual((archivos, faltan), ({}, ["Skyrim.esm"]))
                self.assertEqual(len(avisos), 1)

    def test_el_archivo_suelto_de_mayor_prioridad_gana(self):
        base = self.guardar("Data/Skyrim.esm", plugin(flags=0x81))
        self.guardar("Data/Skyrim - Interface.bsa", bsa({"skyrim_english.strings": b"bsa"}))
        self.guardar("Data/Strings/Skyrim_English.STRINGS", b"suelto")
        self.guardar("mod/strings/skyrim_english.strings", b"mod")
        for carpetas, esperado in [(["mod", "Data"], b"mod"), (["Data"], b"suelto")]:
            archivos, faltan, _ = textos.collect(
                [self.raiz / c for c in carpetas], [("Skyrim.esm", base)], "english"
            )
            self.assertEqual(archivos, {"skyrim_english.strings": esperado})
            self.assertEqual(faltan, [])

    def test_un_plugin_sin_textos_externos_no_busca_nada(self):
        ruta = self.guardar("Mod.esp", plugin())
        self.assertEqual(textos.collect([self.raiz], [("Mod.esp", ruta)], "english"), ({}, [], []))

    def test_idioma_del_ini(self):
        ini = self.guardar(
            "Skyrim.ini",
            b"\xef\xbb\xbf[Display]\r\nsLanguage=x\r\n[General]\r\nsLanguage = SPANISH\r\n",
        )
        falta = self.raiz / "no.ini"
        self.assertEqual(textos.language_from_ini([falta, ini]), "spanish")
        self.assertIsNone(textos.language_from_ini([falta]))
        with self.assertRaises(ValueError):
            textos.normalize_language("../x")

    def test_lz4_invalido_se_rechaza(self):
        for crudo in (b"", lz4(b"abc")[:-6], lz4(b"abc")):
            with self.assertRaises((ValueError, struct.error, IndexError)):
                textos.lz4_frame(crudo, 99)
        with self.assertRaises(ValueError):
            textos.lz4_block(b"\x00\x05\x00", bytearray(), 10)


if __name__ == "__main__":
    unittest.main()
