"""Casos de borde de lectura y publicación de copias privadas."""

import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.fixtures import Mo2Fixture, plugin
from xedit_bridge import admission, config, labgate


class Lectura(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def cabecera(self, subregistros):
        archivo = self.root / "Prueba.esp"
        archivo.write_bytes(
            struct.pack("<4sIIIIHH", b"TES4", len(subregistros), 0, 0, 0, 44, 0) + subregistros
        )
        return archivo

    def test_xxxx_grande_con_master_posterior(self):
        cantidad = 65540
        prefijo = struct.pack("<4sHI4sH", b"XXXX", 4, cantidad, b"ONAM", 0)
        mast = b"MAST\x06\x00A.esm\x00"
        archivo = self.cabecera(prefijo + bytes(cantidad) + mast)
        self.assertEqual(admission.masters(archivo), ["A.esm"])

    def test_tes4_comprimida_o_demasiado_grande(self):
        for raw in (plugin(flags=0x40000), b"TES4" + struct.pack("<I", 1024**2 + 1) + bytes(16)):
            with self.subTest(cabecera=raw[:12]):
                archivo = self.root / "Prueba.esp"
                archivo.write_bytes(raw)
                with self.assertRaises(ValueError):
                    admission.masters(archivo)

    def test_subregistros_truncados_o_con_tamanos_contradictorios(self):
        prefijo = struct.pack("<4sHI", b"XXXX", 4, 4)
        for sub in (
            b"MAST",
            b"MAST\x09\x00A.esm\x00",
            b"XXXX\x02\x00\x01\x00ONAM\x00\x00",
            prefijo,
            prefijo + prefijo + b"ONAM\x00\x00",
            prefijo + b"ONAM\x01\x00" + bytes(4),
            prefijo + b"ONAM\x00\x00" + bytes(3),
        ):
            with self.subTest(sub=sub), self.assertRaises(ValueError):
                admission.masters(self.cabecera(sub))

    def test_cadena_mas_larga_que_la_pila_de_python(self):
        nombres = [f"M{i}.esm" for i in range(sys.getrecursionlimit() + 1)]
        tabla = {n.lower(): ("data", Path(n)) for n in [*admission.CORE, *nombres]}
        padres = {n: [anterior] for anterior, n in zip(nombres, nombres[1:])}
        with patch.object(admission, "masters", side_effect=lambda p: padres.get(p.name, [])):
            self.assertEqual(admission.closure(tabla, nombres[-1]), [*admission.CORE, *nombres])
            padres[nombres[0]] = [nombres[-1]]
            with self.assertRaisesRegex(ValueError, "cycle"):
                admission.closure(tabla, nombres[-1])

    def test_ini_bom_comillas_y_gamepath_con_base_personalizada(self):
        mo2 = Mo2Fixture(self.root)
        mo2.put_mod("Prueba", "M.esp", plugin())
        mo2.modlist(["+Prueba"])
        archivo = mo2.base / "modorganizer.ini"
        for game in (
            '"%BASE_DIR%/Game"',
            '@ByteArray("%BASE_DIR%/Game")',
            '"@ByteArray(%BASE_DIR%/Game)"',
        ):
            with self.subTest(game=game):
                archivo.write_text(
                    f"[General]\ngamePath={game}\n[Settings]\n"
                    f'base_directory="{self.root}"\n'
                    'mod_directory="%BASE_DIR%/MO2/mods"\n'
                    'profiles_directory="%BASE_DIR%/MO2/profiles"\n',
                    encoding="utf-8-sig",
                )
                vista = admission.read_instance(mo2.base)
                self.assertEqual(vista.game_data, mo2.game / "Data")
                self.assertEqual(admission.sources(vista, "P")["m.esp"][0], "mod:Prueba")

    def test_entrada_vacia_no_habilita_carpeta_raiz_y_ruta_relativa_se_rechaza(self):
        mo2 = Mo2Fixture(self.root)
        mo2.modlist(["+    "])
        vista = admission.read_instance(mo2.base)
        with self.assertRaisesRegex(ValueError, "mod"):
            admission.sources(vista, "P")
        (mo2.base / "modorganizer.ini").write_text(
            '[General]\ngamePath="Carpeta relativa"\n', encoding="utf8"
        )
        with self.assertRaisesRegex(ValueError, "gamePath"):
            admission.read_instance(mo2.base)


@unittest.skipUnless(sys.platform == "win32", "Controles de identidad de Windows")
class Publicacion(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.mo2 = Mo2Fixture(self.root)
        self.mo2.put_game("M.esp", plugin())
        self.app = self.root / "app"
        self.app.mkdir()
        self.motor = self.root / "SSEEdit.exe"
        self.motor.write_bytes(b"motor simulado")
        self.enterContext(patch.object(labgate, "ENGINE_SHA", labgate.sha(self.motor)))
        self.enterContext(patch.object(labgate, "check_platform"))

    def preparar(self):
        return config.load(config.setup(self.motor, self.app))

    def admitir(self, cfg):
        return admission.admit(self.mo2.base, "P", "M.esp", cfg)

    def test_setup_no_deja_instancias_parciales_y_permite_reintentar(self):
        def copiar(_, salida):
            salida.write(b"parcial")
            raise OSError("sin espacio")

        for fallo in (
            patch.object(config.shutil, "copyfileobj", side_effect=copiar),
            patch.object(os, "rename", side_effect=OSError("error al publicar")),
        ):
            with self.subTest(fallo=fallo):
                with fallo, self.assertRaises(OSError):
                    self.preparar()
                self.assertFalse((self.app / "config.json").exists())
                self.assertFalse((self.app / "codex-mcp.example.toml").exists())
                self.assertEqual(list((self.app / ".bridge").glob("*")), [])
                self.assertEqual(self.motor.read_bytes(), b"motor simulado")
        self.assertTrue(self.preparar().xedit_exe.is_file())

    def test_setup_preserva_un_ejemplo_ya_existente(self):
        ejemplo = self.app / "codex-mcp.example.toml"
        ejemplo.write_bytes(b"original")
        with self.assertRaises(FileExistsError):
            self.preparar()
        self.assertEqual(ejemplo.read_bytes(), b"original")
        self.assertEqual(list((self.app / ".bridge").glob("*")), [])

    def test_fallo_de_setup_preserva_un_ejemplo_sustituido_por_otro_proceso(self):
        ejemplo = self.app / "codex-mcp.example.toml"
        ajeno = self.app / "ejemplo-externo"
        ajeno.write_bytes(b"contenido ajeno")

        def sustitucion(_origen, _destino):
            os.replace(ajeno, ejemplo)
            raise OSError("publicación rechazada")

        with patch.object(os, "rename", side_effect=sustitucion), self.assertRaises(OSError):
            self.preparar()
        self.assertEqual(ejemplo.read_bytes(), b"contenido ajeno")
        self.assertEqual(list((self.app / ".bridge").glob("*")), [])

    def test_interrupcion_tras_publicar_el_indice_conserva_la_admision(self):
        cfg = self.preparar()
        reemplazar = os.replace

        def publicar(origen, destino):
            reemplazar(origen, destino)
            raise KeyboardInterrupt

        with (
            patch.object(os, "replace", side_effect=publicar),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.admitir(cfg)
        perfil = admission.profile_for(cfg)
        self.assertEqual(perfil.target, "M.esp")
        labgate.check_admitted(cfg, perfil)

    def test_falla_de_copia_o_publicacion_deja_solo_la_version_anterior(self):
        cfg = self.preparar()
        self.admitir(cfg)
        anterior = admission.profile_for(cfg)
        self.mo2.put_game("M.esp", plugin(seed=88))
        copiar = admission._copy

        def falla_segunda(src, dst):
            if src.name == admission.CORE[1]:
                dst.write(b"parcial")
                raise OSError("sin espacio")
            return copiar(src, dst)

        for fallo in (
            patch.object(admission, "_copy", side_effect=falla_segunda),
            patch.object(os, "replace", side_effect=OSError("archivo en uso")),
        ):
            with self.subTest(fallo=fallo):
                with fallo, self.assertRaises(OSError):
                    self.admitir(cfg)
                self.assertEqual(admission.profile_for(cfg), anterior)
                labgate.check_admitted(cfg, anterior)
                self.assertEqual(
                    list((cfg.root / "admissions").iterdir()), [anterior.data_path.parent]
                )
                self.assertEqual(list(cfg.root.glob("index-*.tmp")), [])
        self.admitir(cfg)
        self.assertNotEqual(admission.profile_for(cfg), anterior)

    def test_fallo_de_reuso_no_elimina_la_copia_vigente(self):
        cfg = self.preparar()
        self.admitir(cfg)
        anterior = admission.profile_for(cfg)
        with (
            patch.object(os, "replace", side_effect=OSError("bloqueado")),
            self.assertRaises(OSError),
        ):
            self.admitir(cfg)
        labgate.check_admitted(cfg, anterior)
        self.assertEqual(admission.profile_for(cfg), anterior)
        self.assertEqual(list(cfg.root.glob("index-*.tmp")), [])

    def test_indice_exige_ultimo_objetivo_y_punteros_validos(self):
        cfg = self.preparar()
        self.admitir(cfg)
        ruta = cfg.root / "admissions.json"
        indice = labgate.read(ruta)
        for defectuoso in (
            {"targets": indice["targets"]},
            {**indice, "last": "Otro.esp"},
            {**indice, "last": []},
            {"targets": {}, "last": None},
            {**indice, "targets": {"m.esp": {}}},
            {**indice, "targets": {**indice["targets"], "otro.esm": {"id": ".."}}},
            {**indice, "targets": {"m.esp": {"id": "0" * 16, "sha256": None}}},
        ):
            with self.subTest(defectuoso=defectuoso):
                ruta.write_text(json.dumps(defectuoso), encoding="utf8")
                for accion in [
                    cfg.status,
                    lambda: admission.profile_for(cfg),
                    lambda: self.admitir(cfg),
                ]:
                    with self.assertRaises(ValueError):
                        accion()

    def test_manifiesto_incompleto_se_rechaza_antes_de_usar_las_entradas(self):
        cfg = self.preparar()
        resultado = self.admitir(cfg)
        ruta = Path(resultado["manifest"])
        original = labgate.read(ruta)
        indice = cfg.root / "admissions.json"
        punteros = labgate.read(indice)
        for defectuoso in (
            {k: v for k, v in original.items() if k != "closure"},
            {**original, "closure": None},
            {**original, "files": {}},
            {**original, "files": {**original["files"], "M.esp": []}},
            {**original, "files": {**original["files"], "M.esp": {}}},
        ):
            with self.subTest(claves=list(defectuoso)):
                ruta.write_text(json.dumps(defectuoso), encoding="utf8")
                punteros["targets"]["m.esp"]["sha256"] = labgate.sha(ruta)
                indice.write_text(json.dumps(punteros), encoding="utf8")
                with self.assertRaises(ValueError):
                    admission.profile_for(cfg)
