# Crear parches con una IA

El bridge puede crear plugins **nuevos** a partir de un pedido en lenguaje común. Conserva intactos los plugins de origen. Si querés cambiar un arma de otro mod, crea un parche que la sobrescribe. Es la práctica recomendada en Skyrim, porque se desactiva desde Mod Organizer 2 sin tocar los originales.

## Habilitarlo (una vez)

De fábrica la IA puede leer y ensayar en privado. El permiso lo da una persona desde la consola y elige la carpeta. Lo más cómodo es un mod vacío de MO2:

```powershell
py -3.11 -I -S -B bridge.py enable-ai --output "D:\MO2\SkyrimSE\mods\Parches IA"
```

Reiniciá el cliente de IA para que vea las herramientas nuevas. Para volver al modo de lectura: `bridge.py disable-ai`.

La carpeta no puede tener plugins de otro origen, y no se acepta la carpeta `Data` del juego.

## Qué podés pedir

- "Buscá todas las espadas de hierro y subiles el daño un 20 %."
- "Creá una variante de la Espada de hierro llamada *Filo del Alba*, con más velocidad, y una receta en la forja."
- "Agregá esa espada a la lista nivelada de los comerciantes."
- "Mostrame qué mods pisan los cambios de *USSEP* en las armas y armá un parche que los recupere."
- "Traducí al español los nombres de los objetos de `Mod.esp`."

## Qué pasa con cada parche

1. **Entrada.** Se valida el plan completo. Un error indica el registro y la edición exactos.
2. **Creación.** SSEEdit arma el plugin en una copia privada del orden de carga.
3. **Verificación.** Otra sesión lee el archivo escrito y lo compara, campo por campo, con lo planeado.
4. **Check for Errors.** Un error nuevo cancela el parche. Los que ya traía el registro original se informan aparte.
5. **Publicación.** Recién entonces el plugin aparece en tu carpeta.

## Confirmar desde MCP

1. Pedí `xedit_patch_preview` con el plan y el `snapshot_id`. El puente guarda el ESP verificado en privado. La vista vence al cabo de una hora. Una vista realizada sin permiso o sobre una captura histórica sirve para ensayo y requiere una nueva vista para publicar.
2. Leé `records`, `warnings` y `must_load_after`. `changes` compara con el ganador anterior. `source_changes` compara con la versión elegida como base. Si aparece `RESPONSE_TRUNCATED`, pedí `xedit_patch_details` con `preview_id`. Concatená los `chunk` en orden, usando cada `next_cursor` como `cursor`, y leé el JSON completo. Solo la última página trae `review_token`.
3. Para exigir aprobación humana en cada envío, usá `enable-ai --require-approval` al habilitar. La persona revisa el plan y el informe con `bridge.py preview-info --id ID` y aprueba por consola con `bridge.py approve-preview --id ID --review-token HUELLA`. Esta acción no está expuesta por MCP.
4. Con `publishable=true` y la vista revisada, enviá a `xedit_patch_commit` los valores recibidos de `preview_id`, `snapshot_id`, `artifact_sha256`, `expected_target_sha256` y `review_token`. Sumá una `idempotency_key` nueva por operación. El destino libre se indica con el valor JSON `null`. Repetí exactamente el mismo pedido si se cortó la conexión. `xedit_patch_create` acepta este mismo contrato desde 2.0.
5. **Activá el plugin en MO2** después de todos los indicados por `must_load_after`. Volvé a capturar con `bridge.py refresh-snapshot` o autorizá `xedit_refresh` con `bridge.py enable-refresh`. Comprobá el orden y el ganador.

El permiso se vuelve a validar al entrar en la publicación. Una revocación anterior a ese punto invalida la vista aunque se vuelva a autorizar la misma carpeta. Si la publicación ya tiene el bloqueo, la revocación espera a que termine. Ante un cierre abrupto, `bridge.py recover-publication` reconcilia los archivos con el historial. También ocurre antes del siguiente envío. Ante una edición externa, conservá ambos archivos y revisá el diagnóstico.

## Formato del plan

Lo escribe la IA. También lo podés escribir a mano y usarlo desde la consola:

```powershell
py -3.11 -I -S -B bridge.py patch plan.json --preview
py -3.11 -I -S -B bridge.py patch plan.json
```

```json
{
  "name": "Filo del Alba.esp",
  "records": [
    {
      "op": "copy", "key": "espada",
      "record": "Skyrim.esm:012EB7", "editor_id": "FiloDelAlba",
      "edits": [
        {"path": "FULL - Name", "value": "Filo del Alba"},
        {"path": "DATA - Game Data\\Damage", "value": 14}
      ]
    },
    {
      "op": "new", "signature": "COBJ", "editor_id": "RecetaFiloDelAlba",
      "edits": [
        {"path": "CNAM - Created Object", "value": "@espada"},
        {"path": "BNAM - Workbench Keyword", "ref": "CraftingSmithingForge"},
        {"path": "NAM1 - Created Object Count", "value": 1},
        {"action": "add", "path": "Items",
         "fields": {"CNTO - Item\\Item": "Skyrim.esm:05ACE4", "CNTO - Item\\Count": 2}}
      ]
    }
  ]
}
```

**Plan:** `name`, `records` y, opcionales, `light` (verdadero por defecto: no ocupa uno de los 254 lugares), `author` y `description`.

**Registros (`op`):**

| `op` | Qué hace | Necesita |
| --- | --- | --- |
| `override` (por defecto) | Cambia un registro existente a partir de la versión que gana hoy. | `record` |
| `copy` | Crea un registro nuevo basado en otro. | `record`, `editor_id` |
| `new` | Crea un registro vacío. | `signature`, `editor_id` |

`from` parte de la versión de un plugin determinado. `key` permite usar el registro en otras partes del plan como `@key`.

**Ediciones (`action`):**

| `action` | Qué hace | Ejemplo |
| --- | --- | --- |
| `set` (por defecto) | Escribe un valor o una referencia. | `{"path": "DNAM - Data\\Speed", "value": 1.1}` |
| `default` | Restablece un campo escalar existente si su valor actual coincide con `expected`. | `{"action":"default","path":"DATA - Game Data\\Damage","expected":"9"}` |
| `flags` | Activa o desactiva opciones y conserva las demás. | `{"action": "flags", "path": "DNAM - Data\\Flags", "on": ["Non-playable"]}` |
| `add` | Agrega una entrada a una lista. | `{"action": "add", "path": "KWDA - Keywords", "ref": "WeapMaterialIron"}` |
| `remove` | Quita un elemento, o la entrada que apunta a un registro. | `{"action": "remove", "path": "KWDA - Keywords", "ref": "VendorItemWeapon"}` |
| `remove` por índice | Quita solo la segunda entrada de una lista. | `{"action": "remove", "path": "Leveled List Entries", "index": 1}` |
| `move` | Mueve la tercera respuesta al primer lugar si xEdit admite el cambio de orden. | `{"action": "move", "path": "Responses", "index": 2, "to_index": 0}` |
| `copy` | Trae un elemento desde otro plugin o registro. | `{"action": "copy", "path": "DATA - Game Data", "from": "USSEP.esp"}` |

Las rutas son las que muestra `xedit_record`. `xedit_element` lista las opciones válidas de un campo. Un registro se nombra `Plugin.esp:000804`, por su EditorID o con `@key`.

## Rehacer un parche

Con `enable-ai --allow-replace` y `replace=true` en la vista (o `patch --replace` desde la consola) se rehace un parche creado por el bridge. Hay que enviar el plan completo. La versión anterior queda guardada junto al informe. Si editaste el archivo con otra herramienta, el bridge no lo reemplaza.

**Agregá los registros nuevos al final** y mantené las claves anteriores. El puente bloquea cambios de FormID, firma, EditorID, condición ESL y eliminaciones de identidades publicadas.

## Fuera de alcance

- Mallas, texturas, sonidos y archivos BSA.
- Compilar scripts Papyrus. Sí se pueden asignar scripts ya compilados a un registro.
- Celdas, mundos y objetos colocados creados desde cero. Se pueden modificar los existentes o copiarlos.
- Ordenar plugins (usá LOOT) y probar dentro del juego.
- Borrar registros: rompe partidas y otros mods. Usá la opción `Initially Disabled`.
- Editar plugins de otros autores en el lugar.
