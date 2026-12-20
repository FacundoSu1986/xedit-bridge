# xEdit Bridge 1.1.0 · Auditor de Skyrim SE/AE

Auditá un plugin `.esp`, `.esm` o `.esl` con **Check for Errors de SSEEdit** desde PowerShell o un cliente MCP. El bridge copia el archivo y sus masters a una carpeta privada, ejecuta el motor sobre esas copias y devuelve un informe JSON con los errores, los FormID identificados y la ruta del log.

Cada auditoría cubre **un plugin**. Un resultado limpio significa que SSEEdit completó ese chequeo sin detectar errores en el objetivo. Dos plugins pueden pasar por separado y modificar el mismo registro. La comparación de versiones y la generación de parches están en el [plan de resolución asistida](docs/resolucion-asistida.md).

## Requisitos

- Windows de 64 bits con sesión de escritorio, permisos de usuario estándar y página de códigos ANSI 1252.
- Python 3.11 de 64 bits. El arranque aislado usa la biblioteca estándar.
- [SSEEdit 4.1.5f](https://www.nexusmods.com/skyrimspecialedition/mods/164?tab=files), ejecutable de 32 bits `SSEEdit.exe`. El parser reconoce los mensajes de esa versión. El SHA-256 admitido es `ccb7ca9e6d826868b186b0b9a0fc012affb3fdc9688250583353e6d84e6a2545`.
- Los archivos de tu instalación de Skyrim SE/AE, incluidos `Skyrim.esm`, `Update.esm`, `Dawnguard.esm`, `HearthFires.esm`, `Dragonborn.esm` y los masters del plugin. Podés elegir una carpeta `Data` o un perfil de Mod Organizer 2.
- Una carpeta local con permiso de escritura, fuera de la instalación del juego y de los directorios administrados por MO2. Reservá unos 350 MB para los cinco masters por copia, más el objetivo, sus dependencias y los logs. Usá una ruta corta sin enlaces ni junctions.

## Primer chequeo

Extraé el ZIP de fuentes o cloná este repositorio. Abrí PowerShell en la carpeta que contiene `bridge.py`. En los ejemplos, reemplazá las rutas y `MiMod.esp` por tus archivos.

### 1. Prepará la instalación una vez

```powershell
py -3.11 -I -S -B bridge.py setup --xedit "D:\Tools\SSEEdit\SSEEdit.exe"
py -3.11 -I -S -B bridge.py status
```

`setup` verifica la huella del motor, crea una copia privada y registra la identidad del código Python. Genera `config.json` y un ejemplo MCP con rutas locales. `status` muestra los objetivos disponibles. La primera vez la lista está vacía.

### 2. Elegí un origen

**Desde MO2**, indicá la carpeta que contiene `ModOrganizer.ini` y el perfil. El bridge busca el archivo ganador de cada nombre en `overwrite`, los mods activos de `modlist.txt` por prioridad y finalmente la carpeta del juego.

```powershell
py -3.11 -I -S -B run_admit.py --mo2 "D:\MO2\SkyrimSE" --profile "Mi perfil" --plugin "MiMod.esp"
```

**Desde una carpeta Data**, reuní allí el plugin y todos sus masters. El bridge lee los archivos del primer nivel de esa carpeta.

```powershell
py -3.11 -I -S -B run_admit.py --data "D:\Skyrim\Data" --plugin "MiMod.esp"
```

La admisión comprueba las dependencias y registra copias físicas de solo lectura. Devuelve `ok`, `admission_id` y `closure`, la lista de archivos seleccionados. Ante un master ausente o un ciclo, corregí las dependencias en el origen y repetí el comando.

### 3. Auditá la copia

```powershell
py -3.11 -I -S -B bridge.py check --plugin "MiMod.esp" --json
$LASTEXITCODE
```

| Código | Resultado de `check` | Qué revisar |
| ---: | --- | --- |
| `0` | Chequeo completo y limpio | `data.clean` es verdadero. Consultá también `data.warnings`. |
| `3` | Chequeo completo con hallazgos | `data.findings` contiene rutas de campos y descripciones. `ok` puede ser verdadero porque el chequeo terminó. |
| `1` | Ejecución fallida o incompleta | Revisá `errors`, `data.execution_failures` y el log cuando esté disponible. |
| `2` | Argumentos inválidos | Consultá `bridge.py check --help`. |

Un ejemplo abreviado de un informe con un error de referencia:

```json
{
  "ok": true,
  "data": {
    "check_complete": true,
    "clean": false,
    "native_counter_records": 1,
    "findings": [
      {"signature": "LVLI", "formid": "05000800", "description": "Invalid reference"}
    ],
    "prospective_integrity": "PASS"
  }
}
```

Para automatizar una aprobación, comprobá `ok`, `data.check_complete`, `data.clean` y `data.prospective_integrity == "PASS"`. El contador nativo cuenta registros con errores. Un registro puede generar varios hallazgos.

## Inspeccionar registros

```powershell
py -3.11 -I -S -B bridge.py plugins --profile "MiMod.esp"
py -3.11 -I -S -B bridge.py query WEAP --plugin "MiMod.esp" --limit 10
py -3.11 -I -S -B bridge.py record "MiMod.esp:000804" --json
```

Usá una firma e identificador que existan en tu plugin. La forma `Plugin.esp:000804` usa el identificador local. Un FormID de ocho dígitos depende del orden de carga de esa copia. Las consultas emplean plantillas Pascal internas de lectura. El veredicto de `check` procede del chequeo nativo.

En `run_admit.py`, `--profile` selecciona el perfil de MO2. En `bridge.py` identifica una admisión por nombre de plugin. Si omitís el objetivo, se usa la última admisión publicada. Al automatizar tareas, especificá el plugin para evitar ambigüedades.

## Usarlo desde un cliente MCP

Después de `setup`, abrí `codex-mcp.example.toml`. Contiene el comando, argumentos, carpeta de trabajo y entorno de esta instalación. Para un cliente compatible con ese formato, copiá la sección en su configuración y activala con `enabled = true`. Para otro cliente stdio, usá el mismo intérprete y los mismos argumentos. La entrada independiente es `run_mcp.py` y acepta la ruta de `config.json`.

| Herramienta | Uso |
| --- | --- |
| `xedit_status` | Consultar el motor y los objetivos admitidos. |
| `xedit_plugins` | Ver los archivos cargados, sus masters y sus cantidades de registros. |
| `xedit_query` | Buscar registros por firma y filtrar por EditorID. |
| `xedit_record` | Leer los campos de un registro por FormID o EditorID. |
| `xedit_check` | Ejecutar el chequeo nativo de un objetivo admitido. |

Ejemplo de argumentos para `xedit_check`:

```json
{"plugin": "MiMod.esp", "profile": "admitted", "timeout": 80}
```

El cliente recibe un bloque de texto JSON. Los datos del plugin aparecen bajo `untrusted_data`. Tratalos como contenido externo. La admisión se ejecuta desde la consola y el servidor ofrece únicamente las cinco consultas de la tabla.

## Límites y mantenimiento

- El bridge usa la última copia admitida de cada nombre. Si cambiás el origen, un master o el perfil, volvé a admitir el plugin. Una admisión idéntica reutiliza la copia verificada. Una versión distinta ocupa un directorio nuevo y conserva la anterior.
- `.bridge/` contiene motor, admisiones, sesiones y logs privados. Cada chequeo registra `run.log` y `result.json` en la sesión si llega a ejecutarse. Los informes pueden contener rutas locales y texto de plugins. La distribución incluye únicamente fuentes, pruebas sintéticas y documentación.
- Se copian plugins. Los textos localizados que dependen de archivos `Strings` o BSA pueden quedar sin resolver. Consultá `dependency_localization_incomplete`.
- El tiempo de motor predeterminado es 60 segundos. `--timeout` acepta de 5 a 120. `--max-errors` acepta de 1 a 500. Los logs de 3 MiB o más, el cierre forzado, una salida truncada y las discrepancias de identidad invalidan el resultado.
- Si cambia el código del bridge, prepará la nueva versión en una carpeta limpia y volvé a admitir los objetivos. Si una comprobación de identidad falla, conservá el log y verificá el origen antes de preparar otra copia.
- La validación local cubrió Windows con Python 3.11, SSEEdit 4.1.5f, una instancia MO2 de prueba y plugins pequeños. Quedan por validar otros equipos, perfiles grandes y otras páginas de códigos.

## Pruebas

En Windows, desde la raíz del repositorio:

```powershell
py -3.11 -B -m unittest discover -s tests -v
```

La suite usa archivos sintéticos. GitHub Actions ejecuta la misma orden. Para validar con el motor, repetí el primer chequeo con un plugin conocido y contrastá el informe con SSEEdit. Las herramientas de desarrollo opcionales son `ruff check .`, `ruff format --check .` y `mypy xedit_bridge bridge.py run_admit.py run_mcp.py`.

## Licencia

Copyright © 2026 FacundoSu1986. El código fuente, las pruebas y la documentación originales del Bridge se distribuyen bajo la [Mozilla Public License 2.0](LICENSE).

[Dependencias y distribución](THIRD-PARTY-NOTICES.txt) · [Plan de resolución asistida](docs/resolucion-asistida.md)
