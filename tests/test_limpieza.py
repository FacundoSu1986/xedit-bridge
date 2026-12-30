"""Comprobar la limpieza de copias de trabajo sin tocar archivos compartidos."""

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from xedit_bridge import fsx


class LimpiezaDeCopia(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.base / "Data"
        self.data.mkdir()
        self.copia = self.data / "Prueba.esp"
        self.copia.write_bytes(b"copia")
        os.chmod(self.copia, stat.S_IREAD)

    def test_retira_solo_lectura_sin_abrir_un_descriptor_para_escritura(self):
        # En Windows, Path.chmod sigue enlaces y puede fallar con WinError 5
        # desde Python 3.13 incluso para una copia propia de solo lectura.
        with patch.object(Path, "chmod", side_effect=PermissionError(5, "acceso denegado")):
            fsx.remove_tree(self.data)
        self.assertFalse(self.data.exists())

    def test_un_archivo_con_otro_nombre_bloquea_inventario_y_retiro(self):
        otro = self.base / "archivo_original.esp"
        otro.write_bytes(b"original")
        subcarpeta = self.data / "Strings"
        subcarpeta.mkdir()
        alias = subcarpeta / "algo.strings"
        os.link(otro, alias)
        for apply in (False, True):
            with self.subTest(apply=apply), self.assertRaises(fsx.IntegrityChanged):
                fsx.remove_tree(self.data, apply=apply)
            self.assertTrue(self.copia.exists())
            self.assertTrue(alias.samefile(otro))
            self.assertEqual(otro.read_bytes(), b"original")

    def test_inventario_de_copias_refleja_los_bytes_que_se_retiraran(self):
        (self.data / "Dos.esm").write_bytes(b"123")
        self.assertEqual(fsx.remove_tree(self.data, apply=False), 8)
        self.assertTrue(self.copia.exists())
        self.assertEqual(fsx.remove_tree(self.data), 8)
        self.assertFalse(self.data.exists())

    @unittest.skipUnless(os.name == "nt", "El atributo de solo lectura es de Windows")
    def test_si_falla_el_borrado_se_restaura_el_atributo(self):
        with patch.object(Path, "unlink", side_effect=OSError("en uso")):
            with self.assertRaisesRegex(OSError, "en uso"):
                fsx.remove_tree(self.data)
        self.assertTrue(self.copia.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
        fsx.remove_tree(self.data)
