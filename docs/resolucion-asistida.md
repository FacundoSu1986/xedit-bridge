# Plan histórico de resolución asistida de conflictos

> Este documento conserva el diseño de la consola y las etapas de las versiones anteriores. Para administrar los permisos y confirmar una vista en 2.0, usá [Control por MCP](CONTROL_IA.md) y [Crear parches con una IA](PARCHES.md).

**Propuesta posterior al auditor 1.1.0 · Skyrim SE/AE · Windows · MO2**

El usuario elige qué valores conservar en un registro que varios plugins modifican. El bridge muestra el efecto esperado de cada elección, crea un ESP separado y comprueba los valores que realmente ganan al recargarlo.

> **Estado (1.6.0):** las cinco etapas están implementadas. La versión 1.6 agrega un camino más amplio, los [planes de parche](PARCHES.md), que cubre cualquier tipo de registro y se puede usar por MCP con permiso expreso (`enable-ai`). Este documento conserva el diseño original del circuito con aprobación.
>
> **Estado en 1.3.0:** las etapas 1, 2 y 3 estaban **implementadas** — captura de snapshot (`run_admit.py --snapshot`, `bridge.py admit-snapshot`), inspector de conflictos (`bridge.py conflict` / `conflicts` / `snapshot`, tools MCP `xedit_conflict`, `xedit_conflicts`, `xedit_snapshot`) y propuestas de decisiones (`bridge.py propose` / `proposal --approve`, tool MCP `xedit_proposal` en modo lectura). Las etapas 4 y 5 (exportación del ESP y aceptación) seguían pendientes.

## Ejemplo que define la primera entrega

Un arma de `Base.esm` tiene daño 10 y valor 100. En el orden de carga `Base.esm → A.esp → B.esp`, A cambia el daño y B cambia el valor. Ambos plugins son válidos para `CheckForErrors`.

| Campo del mismo registro WEAP | Base | A | B, ganador actual | Elección | Resultado esperado |
| --- | ---: | ---: | ---: | --- | ---: |
| Daño | 10 | 15 | 10 | Conservar A | 15 |
| Valor | 100 | 100 | 140 | Conservar B | 140 |

La previsualización debe mostrar un solo cambio respecto del ganador. Tras la aprobación, el ESP contiene un override de ese registro. Se carga al final en la copia de prueba. La lectura posterior debe confirmar daño 15, valor 140 y el resto de campos idénticos a B. Una prueba invierte el orden de A y B y exige recalcular el ganador.

## Alcance y esfuerzo

Estimación de **10 a 15 días de trabajo de una persona** para el primer recorrido completo. Incluye consola, consultas por MCP y pruebas reales con SSEEdit 4.1.5f. Supone un perfil pequeño de MO2 y archivos propios de prueba. Una interfaz gráfica, soporte para otros motores y reglas por familias complejas requieren estimaciones aparte.

| Etapa | Esfuerzo | Resultado verificable |
| --- | ---: | --- |
| 1. Capturar el perfil | 2–3 días | Inventario reproducible de plugins activos, versiones, masters, orden efectivo y SHA-256. — **hecho en 1.2.0** |
| 2. Comparar registros | 2–3 días | Informe con todas las versiones de un registro, ganador y diferencias por campo. — **hecho en 1.2.0** |
| 3. Preparar decisiones | 1–2 días | Propuesta reproducible y revisable con las elecciones del usuario y su alcance exacto. — **hecho en 1.3.0** |
| 4. Exportar un parche | 3–4 días | ESP nuevo y comprobado en una carpeta de salida elegida por el usuario. |
| 5. Aceptación | 2–3 días | Reapertura, comprobación semántica, pruebas de fallos y ejemplos de uso. |

### 1. Separar prioridad de archivos y orden de plugins — implementado en 1.2.0

> Implementación: `admission.admit_snapshot` copia el load order efectivo a `snapshots/<16hex>/Data` con `manifest.json` (`snapshot_id`, `load_order`, `files`, `masters`) e índice `snapshots.json`. `read_plugins_txt` lee los habilitados (`*`) de `plugins.txt`; `validate_load_order` inserta masters implícitos, exige masters antes que dependientes y rechaza orden inválido, archivos ausentes y ciclos antes de copiar nada. `labgate.check_admitted` y `Config.status()` (`snapshots`, `last_snapshot`) validan y publican los snapshots. Quedan pendientes de la etapa: `loadorder.txt` de MO2 y la comparación con la lista que cargó SSEEdit en runtime (esta última se cubre parcialmente con `xedit_snapshot`, que contrasta el manifiesto con `GetLoadOrder` del motor).

- Reutilizar el lector MO2 y el parser de masters de `admission.py`. La precedencia de `overwrite`, mods y `Data` decide qué archivo físico aporta cada nombre.
- Leer los plugins habilitados y su orden del perfil, contrastar `plugins.txt`, `loadorder.txt` cuando corresponda y la lista que cargó SSEEdit. Incluir masters implícitos y plugins ligeros. Ante datos inconsistentes, identificar el archivo o la posición en disputa y bloquear la exportación.
- Armar una copia coherente de todo el conjunto. Las admisiones individuales actuales pueden provenir de perfiles o instantes distintos. Registrar la instancia, el perfil, los hashes y el orden como una instantánea identificable.
- Probar un mod desactivado, dos archivos homónimos, un master ausente, un ciclo, un cambio de perfil durante la copia y un plugin ESL. Comparar el orden resultante con una sesión de referencia iniciada desde MO2.

### 2. Mostrar quién gana y qué se pierde — implementado en 1.2.0

> Implementación: `pascal.body_conflict` recorre la cadena con `MasterOrSelf`/`OverrideCount`/`OverrideByIndex`, marca `is_winner` en la última versión y vuelca `winner_tree`; `ops.diff_versions` clasifica cada campo pedido como `identical`, `modified` (con `winner_value`) o `missing`. `pascal.body_conflicts_scan` lista registros con overrides por firma. Comandos: `bridge.py conflict|conflicts|snapshot` y tools MCP `xedit_conflict|xedit_conflicts|xedit_snapshot`. Quedan pendientes: filtrado de overrides idénticos, resolución FE/ligeros contra la tabla de masters de cada versión y el criterio de avance con SSEEdit real (los tests actuales son sintéticos).

Usar scripts de lectura fijos de xEdit para recorrer la cadena de overrides. Identificar un registro por plugin que lo define y FormID local, y mostrar la firma y el FormID de la sesión como contexto. Resolver las referencias con la tabla de masters de cada versión, incluidos los identificadores ligeros FE. Dos archivos pueden tener el mismo ID local para registros distintos.

El primer inspector muestra la cadena completa, el ganador real y el valor por plugin. Distingue valores ausentes, idénticos, modificados y eliminados. Los overrides idénticos se pueden filtrar. Un límite de tiempo, un registro ilegible o una respuesta recortada dejan el análisis incompleto y bloquean la propuesta afectada.

**Criterio de avance.** El ejemplo anterior y una cadena de tres overrides coinciden campo por campo con la vista de SSEEdit. La consola y MCP devuelven el mismo informe para la misma instantánea.

### 3. Elegir y previsualizar — implementado en 1.3.0

> Implementación: `xedit_bridge/proposal.py` valida el allowlist (WEAP · `DATA - Game Data\Damage` / `\Value`, hasta 2 elecciones numéricas), resuelve cada valor elegido contra la cadena real (`Ops.propose` reutiliza el reporte de Fase 2) y produce la propuesta con `decisions` (origen, valor previo del ganador, valor elegido), `changes`, `empty_patch`, `dependencies.patch_masters` y un `hash` SHA-256 sobre el alcance estable (snapshot, registro y elecciones). `bridge.py propose` guarda el borrador en `.bridge/<instance>/proposals/`, `bridge.py proposal` lo revisa y `--approve` vincula la confirmación humana al hash recalculado (falla si el archivo fue alterado). MCP expone `xedit_proposal` como preview de solo lectura, sin persistir ni aprobar. Quedan pendientes: la ruta de salida del parche (etapa 4) y ampliar el allowlist a más familias de registros.

El primer conjunto permitido incluye los campos numéricos de daño y valor de `WEAP`. Cada decisión identifica instantánea, registro, ruta de campo, plugin fuente, valor anterior y valor elegido. Partir del registro ganador conserva los campos que el usuario dejó sin tocar. Si todas las decisiones coinciden con el ganador, informar que el parche sería vacío.

Los conflictos de NPC, quests, diálogos, navmeshes, listas niveladas, registros eliminados, scripts, referencias nuevas y arrays quedan disponibles para diagnóstico manual. Cada familia necesita reglas y ejemplos propios antes de incorporarse al exportador.

Mostrar el resumen, las dependencias previstas y la ruta de salida. Vincular la confirmación humana al hash de la propuesta completa. El usuario puede cancelar, revisar otra vez o aprobar desde la consola. MCP expone el análisis y la propuesta en modo lectura. La operación de exportar se invoca localmente.

### 4. Construir y validar el ESP — implementado en 1.4.0

1. Volver a comprobar las entradas, el orden y la propuesta aprobada. Cualquier cambio invalida la aprobación.
2. Crear un ESP con nombre nuevo en un directorio temporal privado. Resolver sus masters con xEdit. Copiar el ganador como override y aplicar solo las decisiones permitidas, con tipos y límites comprobados.
3. Abrir una segunda sesión de SSEEdit con el mismo orden y el parche al final. Confirmar que el parche gana, que incluye exactamente los registros previstos y que los campos ajenos a la propuesta conservan sus valores. Comparar identidades de referencias una vez resueltas.
4. Ejecutar `CheckForErrors` sobre el parche. Exigir un chequeo completo, cero errores y verificación de integridad de las fuentes. Guardar un informe que distinga la comprobación de valores y el chequeo nativo.
5. Publicar el archivo recién validado en una carpeta independiente mediante una operación que falle si el nombre ya existe. Adjuntar su hash y el orden requerido. El usuario decide cuándo incorporarlo a MO2 y puede desactivarlo desde el gestor.

### 5. Aceptación y orden de entrega — implementado en 1.5.0

- **Inspector primero.** Comprobar con fixtures sintéticos y SSEEdit real los órdenes normal e invertido, overrides idénticos, masters reordenados, plugins ligeros y dos plugins con el mismo ID local. Etiquetar los casos ambiguos.
- **Exportador después.** Probar el ejemplo del arma, rechazo del usuario, propuesta obsoleta, destino ocupado, operación concurrente, cierre forzado, falta de espacio, parche con master incorrecto y un valor alterado aunque el chequeo nativo dé limpio. Los fallos deben dejar la salida sin publicar y permitir un reintento.
- **Regresión del auditor.** Enumerar las herramientas de lectura, verificar que la vía MCP rechace toda escritura y repetir las auditorías limpia, con hallazgo e incompleta. Comparar hashes de los originales y de la configuración de MO2 antes y después. Conservar localmente los informes de validación y publicar solo ejemplos sintéticos.

> Implementación (1.5.0): los criterios del exportador quedaron cubiertos con fixtures sintéticos — rechazo, propuesta obsoleta, destino ocupado, operación concurrente (un solo ganador), cierre forzado, falta de espacio (retira el archivo parcial y permite el reintento), master incorrecto y valor alterado pese a chequeo nativo limpio — más la corrección de la publicación para que todo fallo deje la salida sin publicar. El inspector cubre en Python los órdenes, los ESL y la ambigüedad de identificadores; la matriz con SSEEdit real (órdenes normal e invertido, overrides idénticos, masters reordenados, ligeros, dos plugins con el mismo ID local) y la repetición de auditorías se ejecutan en la validación Windows. MCP sigue sin herramientas de escritura.

La primera versión asistida queda lista cuando otra persona puede reproducir el ejemplo desde una instalación nueva y verificar los dos valores en SSEEdit. El efecto dentro de Skyrim requiere una prueba de juego separada.
