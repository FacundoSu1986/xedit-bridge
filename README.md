# xEdit Bridge 1.1.1 · Auditor de Skyrim SE/AE

Auditá un plugin `.esp`, `.esm` o `.esl` con **Check for Errors de SSEEdit** desde PowerShell o un cliente MCP. El bridge copia el archivo y sus masters a una carpeta privada, ejecuta el motor sobre esas copias y devuelve un informe JSON con los errores, los FormID identificados y la ruta del log.

Cada auditoría cubre **un plugin**. Un resultado limpio significa que SSEEdit completó ese chequeo sin detectar errores en el objetivo. Dos plugins pueden pasar por separado y modificar el mismo registro. La comparación de versiones y la generación de parches están en el [plan de resolución asistida](docs/resolucion-asistida.md).

## Requisitos

- Windows de 64 bits con sesión de escritorio, permisos de usuario estándar y página de códigos ANSI 1252.
- Python de 64 bits. Las pruebas automáticas cubren 3.11, 3.12 y 3.13 en Windows. El arranque aislado usa la biblioteca estándar.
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

**Desde MO2**, indicá la carpeta que contiene `ModOrganizer.ini` y el perfil. El bridge busca cada nombre en el primer nivel de `overwrite`, de los mods activos de `modlist.txt` por prioridad y por último de la carpeta del juego. El chequeo incluye el objetivo y sus dependencias. Podés pedir un plugin desactivado en `plugins.txt` si su archivo está disponible en esas carpetas. Para comparar los ganadores del orden de carga completo hace falta el [inspector previsto en el plan](docs/resolucion-asistida.md).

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

El contador de SSEEdit cuenta registros distintos. Si faltan detalles de un registro, la auditoría queda incompleta. Un byte CP1252 indefinido en un texto descriptivo se muestra como `�` y genera un aviso `cp1252_replacement`. Si altera el protocolo se conserva el log y se rechaza el chequeo.

Para automatizar una aprobación, comprobá `ok`, `data.check_complete`, `data.clean` y `data.prospective_integrity == "PASS"`. Un registro puede generar varios hallazgos.

## Inspeccionar registros

```powershell
py -3.11 -I -S -B bridge.py plugins --profile "MiMod.esp"
py -3.11 -I -S -B bridge.py query WEAP --plugin "MiMod.esp" --limit 10
py -3.11 -I -S -B bridge.py record "MiMod.esp:000804" --json
```

Usá una firma e identificador que existan en tu plugin. El identificador local admite de uno a seis dígitos hexadecimales. Para un FormID ligero `FE`, el campo `local_id` representa los últimos 12 bits y corresponde al módulo de origen, que puede ser un master. Un FormID de siete dígitos es ambiguo. La forma `Plugin.esp:000804` usa el identificador local. Un FormID de ocho dígitos depende del orden de carga de esa copia. Las consultas emplean plantillas Pascal internas de lectura. El veredicto de `check` procede del chequeo nativo.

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

Las cuatro herramientas que ejecutan el motor aceptan `timeout` de 5 a 120 segundos. Cada campo tiene un límite de 1024 caracteres y el presupuesto de texto es de 200 000 por respuesta. Si aparece `mcp_response_truncated`, revisá el informe de la sesión local. En un `xedit_check` recortado, `untrusted_data.native_verdict` conserva el resumen del motor para diagnóstico. La entrega incompleta queda marcada como error y bloquea una aprobación automática.

## Actualizar y administrar las copias

Si actualizaste una instalación anterior en la misma carpeta, cerrá el cliente MCP y verificá que las fuentes sean las esperadas. Para aceptar la versión nueva y reutilizar las copias, ejecutá

```powershell
py -3.11 -I -S -B bridge.py --version
py -3.11 -I -S -B bridge.py setup --refresh
py -3.11 -I -S -B bridge.py status
py -3.11 -I -S -B bridge.py selftest --profile "MiMod.esp" --json
```

`setup --refresh` verifica el motor y las copias vigentes antes de registrar la identidad nueva. `selftest` ejecuta un script breve sobre un objetivo ya admitido. Si el origen del cambio es dudoso o falla la verificación, prepará otra carpeta con fuentes conocidas y volvé a admitir los objetivos.

La limpieza es local y manual. El primer comando muestra los candidatos por ruta, el tamaño en bytes y los elementos omitidos. El segundo elimina los candidatos que sigan cumpliendo los criterios al volver a examinarlos.

```powershell
py -3.11 -I -S -B bridge.py clean --keep-last 10
py -3.11 -I -S -B bridge.py clean --keep-last 10 --apply
```

Agregá `--unused-admissions` a ambos comandos para incluir las copias de plugins reemplazadas. `--keep-last` cuenta sesiones de toda la instalación. La herramienta conserva las admisiones vigentes, las sesiones en uso y las carpetas sin identificación verificable, incluidas las sesiones antiguas sin `owner.json`. Revisá `skipped` y `errors`. Si una retirada parcial falla por un archivo ocupado, cerrá la sesión que lo usa y repetí la vista previa. MCP expone únicamente las cinco consultas de lectura.

## Límites y mantenimiento

- El bridge usa la última copia admitida de cada nombre. Si cambiás el origen, un master o el perfil, volvé a admitir el plugin. Una admisión idéntica reutiliza la copia verificada. Una versión distinta ocupa un directorio nuevo y conserva la anterior.
- `.bridge/` contiene motor, admisiones, sesiones y logs privados. Cada chequeo registra `run.log` y `result.json` en la sesión si llega a ejecutarse. Los informes pueden contener rutas locales y texto de plugins. La distribución incluye únicamente fuentes, pruebas sintéticas y documentación.
- El tiempo de motor predeterminado es 60 segundos. `--timeout` acepta de 5 a 120. `--max-errors` acepta de 1 a 500. Los logs de 3 MiB o más, el cierre forzado, una salida truncada y las discrepancias de identidad invalidan el resultado.
- Si una dependencia usa archivos de idioma externos (`Strings` o BSA), `dependency_localization_incomplete` indica que faltó texto localizado. Comprobá los nombres y descripciones afectados en tu instalación completa.
- Los comandos de consulta devuelven `0` en éxito, `1` ante fallos de ejecución y `2` ante sintaxis inválida. Solo `check` usa `3` para una auditoría completa con hallazgos.
- La validación local cubrió Windows con Python 3.11, SSEEdit 4.1.5f, una instancia MO2 de prueba y plugins pequeños. Quedan por validar otros equipos, perfiles grandes y otras páginas de códigos.

### Problemas de inicio y diálogos

- **Permisos y rutas.** Usá una consola sin elevación. El motor requiere una sesión de escritorio, página de códigos ANSI 1252 y rutas locales sin enlaces ni junctions. La página de códigos de la consola y la del sistema pueden diferir.
- **Copia ocupada.** Esperá a que termine la otra consulta. Ante un mutex abandonado, verificá el estado y reintentá para que se vuelvan a comprobar las huellas.
- **Ventanas.** El chequeo nativo se detiene si aparece un diálogo. Las consultas Pascal pueden confirmar el selector de módulos reconocido. El modo aislado `-I -S` usa `ctypes`. `status` indica la preferencia en `dialog_preference`.

Para habilitar UI Automation en consultas Pascal, instalá la dependencia opcional en un entorno virtual y permití cargar sus paquetes al omitir `-S` en ese entorno.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-uia.txt
.\.venv\Scripts\python.exe -I -B bridge.py status
.\.venv\Scripts\python.exe -I -B bridge.py plugins --profile "MiMod.esp"
```

En un cliente MCP, elegí ese intérprete y quitá `-S` de sus argumentos para usar la misma opción. Si falla UI Automation, configurá `$env:XEDIT_BRIDGE_NO_UIA = "1"` en PowerShell antes de iniciar el proceso para usar `ctypes`.

Para desinstalar, cerrá las consultas y quitá la entrada del cliente MCP. Conservá los informes que quieras revisar. Los archivos de trabajo residen en `.bridge/` junto al código, con copias de plugins de solo lectura. Al retirar esa carpeta local y los archivos `config.json` y `codex-mcp.example.toml` se pierde la configuración de esa instalación.

## Pruebas

Desde la raíz del repositorio en Windows, ejecutá la suite con esta orden.

```powershell
py -3.11 -B -m unittest discover -s tests -v
```

La suite usa archivos sintéticos. GitHub Actions ejecuta las pruebas de Windows en Python 3.11, 3.12 y 3.13 y las pruebas portables en Linux con Python 3.11. Para validar con el motor real, repetí el primer chequeo con un plugin conocido y contrastá el informe con SSEEdit.

Para repetir los controles de calidad de CI en tu entorno de desarrollo, ejecutá

```powershell
python -m pip install -r requirements-dev.txt
ruff check .
ruff format --check .
mypy xedit_bridge bridge.py run_admit.py run_mcp.py
```

## Licencia

Copyright © 2026 FacundoSu1986. El código fuente, las pruebas y la documentación originales del Bridge se distribuyen bajo la [Mozilla Public License 2.0](LICENSE).

[Dependencias y distribución](THIRD-PARTY-NOTICES.txt) · [Plan de resolución asistida](docs/resolucion-asistida.md)
