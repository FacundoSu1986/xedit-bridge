# xEdit Bridge 2.0.0 · Skyrim SE/AE para una IA, con SSEEdit

Conectá Codex, Claude, Cursor u otro cliente MCP a **SSEEdit 4.1.5f** para inspeccionar un perfil de Skyrim, resolver conflictos y preparar parches. También podés trabajar desde PowerShell.

La instalación comienza con 34 herramientas para consultas, análisis, vistas privadas y administración de trabajos. La consola puede habilitar la confirmación de parches, su alias y la recaptura del perfil. En total hay **37 herramientas MCP**.

- Para empezar, seguí la [guía con ejemplos ejecutables](docs/CONTROL_IA.md).
- Para escribir un ESP, revisá el [formato del plan y la aprobación](docs/PARCHES.md).
- Para verificar tu equipo, usá el [diagnóstico local y la lista de pruebas](docs/PRUEBAS.md).
- Para saber qué acciones cubre el puente, consultá el [inventario de la ventana principal](docs/INTERFAZ-xEdit.csv) y las [referencias al adaptador de xEdit](docs/COBERTURA-xEdit.csv).

El puente trabaja sobre copias privadas y publica en una carpeta elegida por la persona. La activación en MO2 y la validación en el juego siguen siendo manuales. La versión 2.0 requiere validación con tu instalación real antes de usarla con una partida importante.

**Migración desde 1.6.** Cerrá el cliente, verificá el origen de los archivos, ejecutá `bridge.py setup --refresh` y repetí la captura. Volvé a habilitar los permisos que quieras conceder. En 2.0, `xedit_patch_create` es un alias de `xedit_patch_commit` y rechaza planes enviados directamente. [Ver el protocolo de revisión](docs/PARCHES.md#confirmar-desde-mcp).

## Empezar en cinco pasos

Abrí PowerShell en la carpeta que contiene `bridge.py` y reemplazá las rutas por las tuyas.

```powershell
# 1. Preparar la instalación (una vez)
py -3.11 -I -S -B bridge.py setup --xedit "D:\Tools\SSEEdit\SSEEdit.exe"

# 2. Capturar tu orden de carga de Mod Organizer 2
py -3.11 -I -S -B bridge.py admit-snapshot --mo2 "D:\MO2\SkyrimSE" --profile "Mi perfil"

# 3. Comprobar que el motor responde
py -3.11 -I -S -B bridge.py selftest

# 4. Opcional: permitir que la IA cree parches en una carpeta propia
py -3.11 -I -S -B bridge.py enable-ai --output "D:\MO2\SkyrimSE\mods\Parches IA"
```

5. Copiá el contenido de `mcp.example.json` (Claude Desktop, Claude Code, Cursor) o de `codex-mcp.example.toml` (Codex) en la configuración de tu cliente y reinicialo. Pedile: *"Revisá el estado de xEdit"*.

La captura copia los plugins y textos necesarios. Un perfil grande puede tardar varios minutos en abrir. `xedit_batch_read` agrupa consultas en una apertura y `xedit_session` permite conservar la instancia para lotes sucesivos. Si el servidor devuelve `running`, consultá `xedit_job` con el identificador recibido.

Cuando instales o actives mods, repetí la captura con `bridge.py refresh-snapshot` o habilitá `bridge.py enable-refresh` y pedile a la IA que use `xedit_refresh`.

## Requisitos

- Windows de 64 bits con sesión de escritorio, permisos de usuario estándar y página de códigos ANSI 1252.
- Python de 64 bits. Las pruebas automáticas cubren 3.11, 3.12 y 3.13 en Windows. El arranque aislado usa la biblioteca estándar.
- [SSEEdit 4.1.5f](https://www.nexusmods.com/skyrimspecialedition/mods/164?tab=files), ejecutable de 32 bits `SSEEdit.exe`. El parser reconoce los mensajes de esa versión. El SHA-256 admitido es `ccb7ca9e6d826868b186b0b9a0fc012affb3fdc9688250583353e6d84e6a2545`.
- Los archivos de tu instalación de Skyrim SE/AE, incluidos `Skyrim.esm`, `Update.esm`, `Dawnguard.esm`, `HearthFires.esm`, `Dragonborn.esm` y los masters del plugin. Podés elegir una carpeta `Data` o un perfil de Mod Organizer 2.
- Una carpeta local con permiso de escritura, fuera de la instalación del juego y de los directorios administrados por MO2. Reservá unos 350 MB para los cinco masters por copia, más el objetivo, sus dependencias y los logs. Usá una ruta corta sin enlaces ni junctions.

## Auditar un solo plugin

Para revisar un plugin alcanza con copiar ese archivo y sus masters. En los ejemplos, reemplazá las rutas y `MiMod.esp` por tus archivos.

### 1. Prepará la instalación una vez

```powershell
py -3.11 -I -S -B bridge.py setup --xedit "D:\Tools\SSEEdit\SSEEdit.exe"
py -3.11 -I -S -B bridge.py status
```

`setup` verifica la huella del motor, crea una copia privada y registra la identidad del código Python. Genera `config.json` y dos ejemplos MCP con rutas locales. `status` muestra los objetivos disponibles. La primera vez la lista está vacía.

### 2. Elegí un origen

**Desde MO2**, indicá la carpeta que contiene `ModOrganizer.ini` y el perfil. El bridge busca cada nombre en el primer nivel de `overwrite`, de los mods activos de `modlist.txt` por prioridad y por último de la carpeta del juego. El chequeo incluye el objetivo y sus dependencias. Podés pedir un plugin desactivado en `plugins.txt` si su archivo está disponible en esas carpetas. Para comparar los ganadores del orden de carga completo, admití un snapshot con `--snapshot` (abajo).

```powershell
py -3.11 -I -S -B run_admit.py --mo2 "D:\MO2\SkyrimSE" --profile "Mi perfil" --plugin "MiMod.esp"
```

**Desde una carpeta Data**, reuní allí el plugin y todos sus masters. El bridge lee los archivos del primer nivel de esa carpeta.

```powershell
py -3.11 -I -S -B run_admit.py --data "D:\Skyrim\Data" --plugin "MiMod.esp"
```

La admisión comprueba las dependencias y registra copias físicas de solo lectura. Devuelve `ok`, `admission_id` y `closure`, la lista de archivos seleccionados. Ante un master ausente o un ciclo, corregí las dependencias en el origen y repetí el comando.

### Snapshot del orden de carga completo

Para trabajar en el contexto real del perfil, con todos los overrides instalados, capturá el orden de carga entero (`bridge.py admit-snapshot` hace lo mismo):

```powershell
py -3.11 -I -S -B run_admit.py --mo2 "D:\MO2\SkyrimSE" --profile "Mi perfil" --snapshot
py -3.11 -I -S -B run_admit.py --data "D:\Skyrim\Data" --snapshot
```

Lee los habilitados de `plugins.txt` (los `*`) y los ordena como el juego: archivos oficiales, Creation Club, masters (`.esm`, `.esl` y los marcados como ESM) y después el resto. Inserta los masters que falten y los informa. Ante un orden inválido o un archivo ausente, el comando falla sin copiar nada.

También copia los textos (`Strings`) de los plugins localizados, sueltos o dentro de un BSA, en el idioma del juego. Podés elegir otro con `--language spanish`. Si faltan, `warnings` dice de qué plugins: sus nombres se verían como un error, así que el bridge no permite copiarlos a un parche.
Devuelve `ok`, `snapshot_id`, `load_order` y `count`. Las copias quedan en `.bridge/<instancia>/snapshots/<id>/Data` con su `manifest.json`, verificadas con la misma huella que las admisiones. Las consultas usan el último snapshot; para fijar otro, pasá su `snapshot_id` como `--profile`.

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

Si el chequeo falla antes de abrir SSEEdit (por ejemplo, porque el plugin no está admitido), `ok` es falso y `errors` trae el motivo. En ese caso `data` (`untrusted_data` por MCP) no queda vacío: puede traer solo `"clean": false` y `"check_complete": false`. Esos valores indican que no hubo auditoría, no que el plugin tenga errores. Mostrá el motivo de `errors` y no exijas los demás campos del informe.

## Inspeccionar registros

```powershell
py -3.11 -I -S -B bridge.py plugins --profile "MiMod.esp"
py -3.11 -I -S -B bridge.py query WEAP --plugin "MiMod.esp" --limit 10
py -3.11 -I -S -B bridge.py query WEAP --name-like "hierro" --field "DATA - Game Data\Damage"
py -3.11 -I -S -B bridge.py contents "MiMod.esp"
py -3.11 -I -S -B bridge.py record "MiMod.esp:000804" --json
py -3.11 -I -S -B bridge.py record "Skyrim.esm:012EB7" --plugin "MiMod.esp"
py -3.11 -I -S -B bridge.py element "Skyrim.esm:012EB7" "DNAM - Data\Animation Type"
py -3.11 -I -S -B bridge.py references "Skyrim.esm:012EB7"
```

Con un snapshot, `query` sin `--plugin` busca en todo el orden de carga y devuelve la versión que gana. `contents` resume un plugin, `element` muestra las opciones válidas de un campo y `references` los registros que usan a otro. `record` con `--plugin` lee la versión que ese plugin tiene del registro.

Usá una firma e identificador que existan en tu plugin. El identificador local admite de uno a seis dígitos hexadecimales. Para un FormID ligero `FE`, el campo `local_id` representa los últimos 12 bits y corresponde al módulo de origen, que puede ser un master. Un FormID de siete dígitos es ambiguo. La forma `Plugin.esp:000804` usa el identificador local. Un FormID de ocho dígitos depende del orden de carga de esa copia. Las consultas emplean plantillas Pascal internas de lectura. El veredicto de `check` procede del chequeo nativo.

Al capturar, `--profile` selecciona el perfil de MO2. En las consultas identifica una admisión por nombre de plugin o un snapshot por `snapshot_id`. Si lo omitís se usa el último snapshot o, si no hay, la última admisión. Un pedido explícito que no existe es un error: nunca se responde con otra copia.

## Consultas de la versión 2.0

```powershell
py -3.11 -I -S -B bridge.py capabilities --json
py -3.11 -I -S -B bridge.py resolve "IronSword" --json
py -3.11 -I -S -B bridge.py schema --ident "Skyrim.esm:012EB7" --path "DATA - Game Data\Damage"
py -3.11 -I -S -B bridge.py scan WEAP --where filtros.json --limit 25 --offset 0
py -3.11 -I -S -B bridge.py references "Skyrim.esm:012EB7" --direction outgoing --offset 0
py -3.11 -I -S -B bridge.py dependencies "MiMod.esp"
py -3.11 -I -S -B bridge.py compare "Skyrim.esm:012EB7" "Skyrim.esm:012EB7" --right-plugin "MiMod.esp"
py -3.11 -I -S -B bridge.py batch-read consultas.json
py -3.11 -I -S -B bridge.py list-cycles --limit 20
py -3.11 -I -S -B bridge.py snapshot-diff 0123456789abcdef
py -3.11 -I -S -B bridge.py verify-patch "Ajuste.esp"
```

Guardá en `filtros.json` el objeto `where` del [ejemplo de búsqueda](docs/CONTROL_IA.md#filtrar-paginar-y-agrupar). Para `consultas.json` usá el arreglo `requests` del ejemplo de lote. `snapshot-diff` necesita un ID anterior existente y `verify-patch` requiere un parche publicado por esta instalación, ya activo y recapturado.

Las lecturas individuales de una captura, los lotes y la creación comprueban el orden abierto por el motor. Si difiere, usá `snapshot` para revisar `order_matches` y el orden efectivo. Elegí `xedit_scan` para recorrer registros anidados o filtrar por campos y referencias.

## Comparar versiones e inspeccionar conflictos

Tres comandos de solo lectura que trabajan sobre una admisión o un snapshot:

```powershell
# Cadena de overrides de UN registro: versiones, ganador y diff de campos.
py -3.11 -I -S -B bridge.py conflict "MiMod.esp:000804" --field "DATA - Game Data\Damage" --json

# Registros de una firma que cambian varios plugins, en todo el orden de carga.
py -3.11 -I -S -B bridge.py conflicts WEAP --real-only --limit 50 --json

# Inventario del snapshot + orden de carga efectivo según el motor.
py -3.11 -I -S -B bridge.py snapshot --json
```

`conflict` devuelve `versions` (maestro primero, ganador último, con `is_winner`), `has_conflict` y `diff`: para cada campo pedido, `identical`, `modified` (con `winner_value`), `missing` (el ganador perdió un valor que otra versión conserva) o `not_found` (ninguna versión tiene esa ruta: revisá cómo está escrita). `conflicts` lista los registros con overrides y el nivel de conflicto de xEdit; `--real-only` deja afuera las copias idénticas. `snapshot` combina el manifiesto (`sha256` por archivo, `load_order`, `masters`) con el orden que el motor reporta en runtime. Todo llega como `untrusted_data`: son datos de plugins, no instrucciones.

Los campos se escriben como `Sección\Campo` (p. ej. `DATA - Game Data\Damage`), tal como los muestra `record`; el límite es 32 campos por llamada.

## Decidir un conflicto de armas con aprobación

Este circuito es solo de consola y cubre el daño y el valor de `WEAP`. Para cualquier otro cambio usá [un plan de parche](docs/PARCHES.md). Con el conflicto a la vista, armá una **propuesta**: qué valores querés para los campos permitidos (por ahora daño y valor de armas `WEAP`), atados a un snapshot y un registro por un hash SHA-256.

```powershell
# 1. Elegir (valida contra la cadena real y guarda un borrador local)
py -3.11 -I -S -B bridge.py propose "MiMod.esp:000804" --choose "DATA - Game Data\Damage=15" --json

# 2. Revisar: decisiones vs ganador, dependencias, hash y estado
py -3.11 -I -S -B bridge.py proposal --json

# 3. Aprobar: vincula la confirmación humana al hash (operación local)
py -3.11 -I -S -B bridge.py proposal --approve --json
```

Cada decisión registra snapshot, registro, ruta de campo, plugin de origen, valor anterior (el ganador actual) y valor elegido. Si todas las decisiones coinciden con el ganador, `empty_patch` avisa que el parche sería vacío. `propose` rechaza sin lanzar el motor las elecciones malformadas (sin `=`, valor no numérico, duplicadas o más de dos) y los campos fuera del alcance permitido; para verificar la firma y que el valor aparezca en alguna versión de la cadena, primero corre el informe de conflicto y en caso de rechazo conserva duración y sesión en el resultado.

El borrador vive en `.bridge/<instancia>/proposals/<id>.json`: metadata local, nunca un plugin. La aprobación recalcula el hash y se rechaza si el archivo fue alterado. MCP expone el análisis con `xedit_proposal` en modo lectura (preview sin persistir ni aprobar); aprobar y exportar el parche son operaciones de la consola local.

### Exportar la decisión aprobada

Con la propuesta aprobada, `export` crea el ESP real, lo verifica con el motor y lo publica en la carpeta que elijas. Todo en local: este circuito no está disponible por MCP.

```powershell
# Requiere una propuesta aprobada; falla si ya existe un archivo con ese nombre
py -3.11 -I -S -B bridge.py export --output "D:\Parches" --json
# Opciones: --name Parche.esp (default XBProposal_<id8>.esp), --id <propuesta>
```

Cinco etapas, cada una con verificación propia:

1. **Insumos**: revalida la aprobación (hash), el orden de carga y todas las entradas del snapshot (solo lectura + SHA-256). Cualquier cambio invalida la aprobación.
2. **Creación**: en una sesión aislada con staging privado (`.bridge/<instancia>/work/patches/<run>/Data`), el script copia el ganador como override en un ESP nuevo, resuelve sus masters con xEdit, incluidos los de las referencias internas, aplica solo las decisiones aprobadas y escribe los bytes con `FileWriteToStream`; la sesión termina a *kill* en cuanto aparece `result.json`, así nunca se abre el diálogo de guardado de SSEEdit.
3. **Verificación**: segunda sesión con el mismo orden y el parche al final — confirma que el parche gana, que contiene exactamente el registro previsto, que los campos elegidos vuelven como se aprobaron y que ningún campo ajeno cambió (comparación de árboles de elementos; se excluyen `Version Control Info` —metadata de escritura de xEdit— y la etiqueta localizada de las referencias FormID).
4. **CheckForErrors**: sesión nativa sobre el parche; exige chequeo completo, cero errores e integridad de las fuentes (`prospective_integrity` PASS).
5. **Publicación**: copia temporal y cambio de nombre exclusivo, que falla si el nombre ya existe; el informe adjunta el SHA-256 del ESP publicado, sus masters y el orden de carga requerido. La incorporación a MO2 la decide la persona.

El informe completo queda en `.bridge/<instancia>/work/patches/<run>/report.json` (las sesiones de `work/patches` no las toca `clean`).

## Usarlo desde un cliente MCP

[Probá la conexión con el cliente de diagnóstico](docs/PRUEBAS.md#probar-un-cliente-mcp-con-tu-instalación) para comprobar la captura y los permisos antes de delegar ediciones.

`setup` crea dos ejemplos con las rutas de tu instalación: `mcp.example.json`, con el formato `mcpServers`, y `codex-mcp.example.toml`, que se activa con `enabled = true`. Para otro cliente stdio usá el mismo comando y los mismos argumentos.

| Herramienta | Uso |
| --- | --- |
| `xedit_status` | Por dónde empezar: copias disponibles y si se pueden crear parches. |
| `xedit_capabilities` | Identificar el motor, los permisos, el idioma y los límites de cada operación. |
| `xedit_resolve` | Buscar por FormID o EditorID y separar coincidencias ambiguas. |
| `xedit_schema` | Enumerar firmas, consultar opciones y distinguir definiciones documentadas de campos presentes. |
| `xedit_session` | Abrir una sesión supervisada de lectura para varios lotes y cerrarla verificando la integridad. |
| `xedit_batch_read` | Resolver hasta 32 consultas de lectura en una sola apertura del motor. |
| `xedit_compare` | Comparar los campos de dos versiones o dos registros del mismo tipo en una sesión. |
| `xedit_snapshot_diff` | Ver qué plugins, textos y posiciones relativas cambiaron entre dos capturas. |
| `xedit_dependencies` | Consultar los masters y los plugins dependientes directos e indirectos. |
| `xedit_scan` | Recorrer el índice por contenedor, coordenadas exteriores, banderas, texto de campos y enlaces estables. |
| `xedit_jobs` | Ver trabajos recientes y tiempos p50 y p95 de las llamadas completadas. |
| `xedit_cancel_job` | Solicitar la cancelación del trabajo activo antes de publicar o recapturar. |
| `xedit_result` | Recuperar por páginas una respuesta recortada, incluso tras reconectar el cliente. |
| `xedit_job` | Esperar el resultado de una operación larga. |
| `xedit_plugins` | Orden de carga: posición, masters, marcas y cantidad de registros. |
| `xedit_plugin_contents` | Autor, masters y tipos de registro de un plugin. |
| `xedit_query` | Buscar registros por tipo, EditorID o nombre, con los campos pedidos. |
| `xedit_record` | Leer un registro completo con la ruta de cada campo. |
| `xedit_element` | Un campo en detalle: valor entero, opciones, marcas y enlace. |
| `xedit_references` | Referencias entrantes de una identidad y salientes de una versión, con paginación. |
| `xedit_check` | *Check for Errors* de un plugin. |
| `xedit_conflict` | Todas las versiones de un registro, ganador y diferencias. |
| `xedit_conflicts` | Registros de un tipo que cambian varios plugins. |
| `xedit_snapshot` | Origen de la copia y orden de carga según el motor. |
| `xedit_proposal` | Vista previa de una decisión de daño o valor de un arma. |
| `xedit_redirect` | Reemplazar enlaces en rutas elegidas si cada destino anterior conserva su identidad. |
| `xedit_merge` | Ensayar una fusión por campo entre versiones de varios registros. |
| `xedit_recipe` | Preparar recetas de fabricación COBJ y sumar cantidades repetidas. |
| `xedit_list_cycles` | Buscar referencias circulares entre listas ganadoras y señalar entradas sin resolver. |
| `xedit_leveled_list` | Incorporar entradas de LVLI sin volver a insertar la misma combinación de objeto, nivel y cantidad. |
| `xedit_translate` | Traducir campos de texto tras comprobar su contenido actual. |
| `xedit_verify_patch` | Tras activar el parche y recapturar, verificar su contenido y qué registros siguen ganando. |
| `xedit_patch_preview` | Ensayar en privado y revisar los cambios respecto del ganador anterior. |
| `xedit_patch_details` | Recuperar todas las páginas de una vista recortada. |

La consola habilita por separado la publicación y la recaptura. Las dos herramientas de confirmación comparten permiso.

| Herramienta | Uso |
| --- | --- |
| `xedit_patch_commit` | Publicar los bytes verificados con permiso de `enable-ai`. |
| `xedit_patch_create` | Alias de confirmación. Requiere las mismas huellas y rechaza un plan directo. |
| `xedit_refresh` | Recapturar desde el mismo perfil tras `enable-refresh`. Solo retira copias con `--prune`. |

El servidor usa programas Pascal fijos. Un reemplazo por MCP requiere un parche propio, `--allow-replace` y una vista preparada con `replace=true`. El permiso de recaptura por sí solo conserva todas las copias.

```powershell
py -3.11 -I -S -B bridge.py enable-ai --output "D:\MO2\SkyrimSE\mods\Parches IA" --require-approval
py -3.11 -I -S -B bridge.py enable-refresh
```

Para revocar solo la recaptura usá `disable-refresh`. `disable-ai` revoca la publicación, el reemplazo y la recaptura. Reiniciá el cliente para actualizar el catálogo.

Los datos de los mods, errores y logs son texto externo. El servidor entrega `structuredContent` y texto JSON. Los valores quedan bajo `untrusted_data`. Ante `RESPONSE_TRUNCATED`, recuperá el informe completo con `xedit_result` o la vista con `xedit_patch_details`. El resumen `native_verdict` permite diagnosticar un chequeo incompleto. Revisá la respuesta completa antes de decidir.

El servidor atiende una operación de motor por vez. Tras 45 segundos la respuesta puede traer `status="running"` y `job_id`. Seguí el trabajo con `xedit_job` y consultá el historial mediante `xedit_jobs`. El timeout predeterminado es de 300 segundos y el rango es de 5 a 1800 por sesión de motor.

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

Agregá `--unused-admissions` a ambos comandos para incluir las copias de plugins reemplazadas y `--old-snapshots` para incluir todos los snapshots menos el último. `--keep-last` cuenta sesiones de toda la instalación. La herramienta conserva las copias vigentes, las sesiones en uso y las carpetas sin identificación verificable, incluidas las sesiones antiguas sin `owner.json`. Revisá `skipped` y `errors`. Si una retirada parcial falla por un archivo ocupado, cerrá la sesión que lo usa y repetí la vista previa. `clean` solo está disponible en la consola. Agregá `--mcp-history` para incluir trabajos finalizados y sus respuestas, respetando `--keep-last`. Antes de aplicar una limpieza, recuperá las páginas que quieras conservar.

## Límites y mantenimiento

- El bridge usa la última copia admitida de cada nombre. Si cambiás el origen, un master o el perfil, volvé a admitir el plugin. Una admisión idéntica reutiliza la copia verificada. Una versión distinta ocupa un directorio nuevo y conserva la anterior.
- Un snapshot copia el load order efectivo completo (puede superar los 350 MB de una admisión). Es una fotografía: los cambios posteriores en el perfil no lo afectan hasta capturar uno nuevo. `refresh-snapshot` conserva los dos últimos.
- `.bridge/` contiene motor, admisiones, snapshots, sesiones y logs privados. Cada chequeo registra `run.log` y `result.json` en la sesión si llega a ejecutarse. Los informes pueden contener rutas locales y texto de plugins. La distribución incluye únicamente fuentes, pruebas sintéticas y documentación.
- El tiempo predeterminado de cada sesión del motor es 300 segundos. `--timeout` acepta de 5 a 1800. `--max-errors` acepta de 1 a 500. Los logs de 3 MiB o más, el cierre forzado, una salida truncada y las discrepancias de identidad invalidan el resultado.
- Las copias anteriores a la versión 1.6 no incluyen los textos localizados: volvé a capturarlas para ver los nombres y poder crear parches.
- Los comandos de consulta devuelven `0` en éxito, `1` ante fallos de ejecución y `2` ante sintaxis inválida. Solo `check` usa `3` para una auditoría completa con hallazgos. `conflict`, `conflicts` y `snapshot` siguen esa misma escala.
- Los plugins de origen y la configuración de MO2 permanecen intactos. La salida admite ESP nuevos y reemplazos autorizados de los creados por el puente.
- La validación con el motor real cubrió hasta la versión 1.5, en Windows con Python 3.11, SSEEdit 4.1.5f, una instancia MO2 de prueba y plugins pequeños. Los cambios de 1.6 y 2.0 se ensayaron con el intérprete de SSEEdit sobre un modelo del motor. Antes de usarlos en una partida, probá una vista previa y revisá el primer parche en SSEEdit.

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

Para desinstalar, cerrá las consultas y quitá la entrada del cliente MCP. Conservá los informes que quieras revisar. Los archivos de trabajo residen en `.bridge/` junto al código, con copias de plugins de solo lectura. Al retirar esa carpeta local y los archivos `config.json`, `mcp.example.json` y `codex-mcp.example.toml` se pierde la configuración de esa instalación.

## Pruebas

Desde la raíz del repositorio en Windows, ejecutá la suite con esta orden.

```powershell
py -3.11 -B -m unittest discover -s tests -v
```

La suite usa archivos sintéticos. Los programas Pascal se prueban además en Linux con el intérprete que incluye SSEEdit, compilado desde su código fuente, sobre un modelo reducido del motor:

```bash
sudo apt-get install fp-compiler fp-units-base fp-units-fcl git
export XEDIT_SIM_HOST=$(python tests/simulador/construir.py /tmp/xedit-sim | tail -1)
python -B -m unittest discover -s tests
```
El flujo de GitHub Actions está configurado para ejecutar las pruebas de Windows en Python 3.11, 3.12 y 3.13 y las pruebas portables en Linux con Python 3.11. Para validar con el motor real, repetí el primer chequeo con un plugin conocido y contrastá el informe con SSEEdit.

Para repetir los controles de calidad de CI en tu entorno de desarrollo, ejecutá

```powershell
python -m pip install -r requirements-dev.txt
ruff check .
ruff format --check .
mypy xedit_bridge bridge.py run_admit.py run_mcp.py
```

## Licencia

Copyright © 2026 FacundoSu1986. El código fuente, las pruebas y la documentación originales del Bridge se distribuyen bajo la [Mozilla Public License 2.0](LICENSE).

[Dependencias y distribución](THIRD-PARTY-NOTICES.txt) · [Crear parches con una IA](docs/PARCHES.md) · [Plan de resolución asistida](docs/resolucion-asistida.md)
