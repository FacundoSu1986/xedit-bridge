# Cómo verificar xEdit Bridge 2.0

## Qué demuestra cada prueba

El flujo [Tests](../.github/workflows/tests.yml) compila el intérprete en Linux para Linux y Windows x64. En Windows la matriz con intérprete exige que no se omita ningún caso en las tres versiones de Python. El cliente MCP se ejecuta en ambos sistemas. Otro trabajo contrasta los inventarios con las fuentes de la revisión exacta de SSEEdit. Estas verificaciones se pueden reproducir a partir de la guía del simulador y los comandos que siguen.

| Capa | Qué ejercita | Qué queda para una instalación real |
| --- | --- | --- |
| Pruebas unitarias y de archivos | Contratos, capturas, permisos, reemplazos, interrupciones y parser del log | Permisos locales, antivirus y comportamiento de tu instalación |
| Proceso de Windows | Lanzamiento suspendido de un hijo de prueba, asignación al Job Object, directorios privados, lectura progresiva del resultado y cierre del proceso | El proceso lanzado en esta prueba es Python. Faltan SSEEdit y sus ventanas |
| Intérprete JVCL compilado | Ejecuta los programas Pascal generados contra un modelo de registros, enlaces y archivos | El motor de Bethesda de xEdit, la escritura binaria de ESP y los diálogos reales |
| SDK oficial de MCP por stdio | Inicialización, catálogo, esquemas, llamadas, trabajos, errores, páginas, permisos, recuperación y ejemplos de la guía | Configuración de tu cliente, tiempos y salida de SSEEdit real |
| Inventario estático | Referencias en las plantillas, enlaces a acciones de la ventana y procedencia de campos | Ejecución efectiva de cada función en cada tipo de registro |
| Diagnóstico local | Orden, identidad, esquema, comparación y una vista privada sobre tu instalación | Activación del parche, otros tipos de registro y resultado en el juego |

El modelo usa datos inventados. Su escritor conserva estructuras de prueba. No instales sus archivos en Skyrim. Ejecutar el intérprete de Windows mediante Wine ejercita ese binario y el entorno Python para Windows. La validación del editor de 32 bits en Windows nativo sigue siendo una prueba independiente.

## Repetir los controles portables

Desde la raíz del repositorio, con Python 3.11 a 3.13, ejecutá estos comandos en un entorno virtual de desarrollo. Para compilar el intérprete consultá [la guía del simulador](../tests/simulador/README.md). Si falta `XEDIT_SIM_HOST`, unittest omite las pruebas que dependen del intérprete. En Linux también omite las pruebas exclusivas de Windows.

```bash
python -m pip install -r requirements-dev.txt -r tests/requirements-sdk.txt
ruff check .
ruff format --check .
mypy xedit_bridge bridge.py run_admit.py run_mcp.py
export XEDIT_SIM_HOST=$(python -B tests/simulador/construir.py /tmp/xedit-sim | tail -1)
python -B -m unittest discover -s tests -t . -v
python -B -m tests.protocolo
python -B -m tests.test_diagnostico
```

`tests.protocolo` arranca un servidor local de prueba. Con los permisos en su estado inicial ofrece 34 herramientas. Con creación y recaptura habilitadas ofrece 37, incluido el alias de confirmación. El ensayo exige igualdad entre el texto JSON y `structuredContent`, valida los argumentos con JSON Schema y comprueba que `sin_probar` quede vacío. Prueba el rechazo de las operaciones sin permiso. La configuración del servidor de prueba es temporal.

## Regresiones del informe sobre 1.6

Cada fila identifica una prueba de referencia. Hay pruebas adicionales para variantes y fallos durante la recuperación.

| Caso | Garantía | Módulo y prueba de unittest |
| --- | --- | --- |
| 01 | Dos perfiles con archivos idénticos conservan su origen | `test_contexto.Procedencia.test_perfiles_identicos_se_recapturan_desde_el_elegido` |
| 02 | La diferencia se mide contra el ganador anterior y el parche se coloca después | `test_integridad_parche.IntegridadParche.test_restaurar_una_fuente_compara_y_carga_despues_del_ganador` |
| 03 | Un mensaje repetido en otro registro bloquea el parche | `test_integridad_parche.IntegridadParche.test_el_error_de_la_espada_no_autoriza_un_error_identico_en_la_daga` |
| 04 | Cambiar de captura invalida la confirmación | `test_confirmacion.Confirmacion.test_otra_captura_invalida_la_vista` |
| 05 | Se conserva la edición externa del destino | `test_publicacion_segura.PublicacionSegura.test_reemplazo_respeta_edicion_externa_durante_la_verificacion` |
| 06 | Se revalida el permiso al publicar | `test_publicacion_segura.PublicacionSegura.test_revocar_permiso_detiene_la_publicacion_en_curso` |
| 07 | Se rechaza la pérdida de la marca ESL | `test_integridad_parche.IntegridadParche.test_no_se_publica_un_parche_que_perdio_la_marca_esl` |
| 08 | Se protege la identidad y se rechazan tipos incorrectos y asignaciones contradictorias | `test_integridad_parche.IntegridadParche.test_no_se_renombra_un_override_por_ruta_o_indice` |
| 09 | Una vista recortada requiere recuperar las páginas | `test_confirmacion.Confirmacion.test_recorte_no_entrega_token_hasta_completar_las_paginas` |
| 10 | Se compara por tipo y se conserva el orden significativo | `test_integridad_parche.Diferencias.test_permutar_condiciones_si_cambia_el_registro` |
| 11 | El EditorID y la versión deben coincidir | `test_contexto.Identidad.test_editor_id_con_version_explicita_no_cae_en_un_master` |
| 12 | Se reconcilia un ESP ya instalado tras una interrupción | `test_publicacion_segura.PublicacionSegura.test_corte_tras_instalar_esp_reconcilia_sin_reescribir` |
| 13 | Un registro nuevo carece de antecedentes propios | `test_integridad_parche.IntegridadParche.test_un_registro_nuevo_no_hereda_los_errores_de_su_modelo` |
| 14 | Un reemplazo conserva las identidades ya publicadas | `test_publicacion_segura.PublicacionSegura.test_rehacer_admite_altas_al_final_y_rechaza_intercambiar_formids` |
| 15 | Cada antecedente cubre una sola ocurrencia con la misma ruta e identidad | `test_integridad_parche.IntegridadParche.test_no_se_reutiliza_un_antecedente_para_dos_rutas_del_log` |

## Reproducir el inventario

Usá una copia de las fuentes de [TES5Edit 4.1.5f](https://github.com/TES5Edit/TES5Edit/tree/f5c00f3fa3ee39511185515802647246c807f759). El comando verifica las huellas de los siete archivos de origen y los CSV existentes. Omití `--check` para regenerar los mapas durante el desarrollo.

```bash
python -B -m scripts.inventario /ruta/a/TES5Edit --check --jvcl /tmp/xedit-sim/jvcl
```

- ``--jvcl`` apunta al clon de la compilación. Con esta opción se cotejan las cantidades de argumentos de las 125 funciones registradas en el simulador con las declaraciones de xEdit y JVCL. También se contrastan 14 constantes con las enumeraciones del motor y los límites del tipo ``Integer``. Si omitís el clon se comprueban las 115 funciones para las que se dispone de registro en xEdit. Esto comprueba las formas de las llamadas. El comportamiento real de los adaptadores requiere SSEEdit.
- [COBERTURA-xEdit.csv](COBERTURA-xEdit.csv) reúne 290 identificadores distintos registrados por `xejviScriptAdapter.pas` o reconocidos por `xejviScriptHost.pas`. Se buscan referencias léxicas en 27 programas renderizados, incluidas funciones compartidas. Las 67 funciones auxiliares del adaptador Misc se cuentan aparte. Una referencia estática no demuestra que esa función se invoque en cada sesión ni que tenga una herramienta individual.
- [INTERFAZ-xEdit.csv](INTERFAZ-xEdit.csv) enumera 161 enlaces `OnClick` definidos en `xeMainForm.dfm`, asociados a 114 manejadores distintos. `datos` indica una tarea equivalente sobre datos. `parcial` identifica un subconjunto. `interfaz`, `manual` y `excluido` quedan fuera del control directo. Faltan los menús dinámicos, otros formularios y eventos distintos de `OnClick`. El puente no maneja con clics una ventana abierta por la persona.
- El script coteja la etiqueta y línea de origen de 141 campos documentados de 18 firmas. Los límites de esos campos se interpretan en `schema.py` y se prueban por separado. Otros registros pueden inspeccionarse mediante el motor aunque falten restricciones documentadas.

## Comprobar Windows, SSEEdit y MO2

Usá un perfil de pruebas separado y una carpeta vacía para el mod de salida. Mantené deshabilitada la publicación al principio. Cambiá las rutas de ejemplo. Cerrá el cliente MCP al actualizar o ejecutar los diagnósticos.

```powershell
py -3.11 -I -S -B bridge.py setup --xedit "D:\Tools\SSEEdit\SSEEdit.exe"
py -3.11 -I -S -B bridge.py admit-snapshot --mo2 "D:\MO2\SkyrimSE" --profile "Pruebas"
py -3.11 -I -S -B scripts\diagnostico.py --mo2 "D:\MO2\SkyrimSE" --perfil "Pruebas"
py -3.11 -I -S -B scripts\medir.py --repeticiones 3
```

En una instalación ya preparada omití `setup` o usá `setup --refresh` tras verificar una actualización. Para una captura de carpeta Data usá `scripts\diagnostico.py --data "D:\Skyrim\Data"`. El diagnóstico acepta `--ganador` para contrastar el plugin que debería ganar la espada de hierro. Ejecuta una vista privada con una variación de un punto en el daño. `OK` confirma ese ensayo. `REVISAR` indica avisos e `INCONCLUSO` requiere revisar los logs. Ninguno de los dos scripts habilita publicación.

`medir.py` compara el mismo lote de lectura en procesos independientes y en una sesión persistente. Admite `--snapshot`, `--lote` con un arreglo JSON de solicitudes y `--timeout`. Informa tiempo de apertura, p50 y p95 por lote, tiempo total y memoria máxima del proceso supervisado cuando esté disponible. El p95 con menos de 20 muestras equivale al máximo. Las cachés del sistema y el orden de ejecución afectan la medición.

### Probar un cliente MCP con tu instalación

Con la captura lista, podés comprobar el mismo punto de entrada por ``stdio`` que usaría la IA. Estos comandos de PowerShell crean un entorno de pruebas separado. El cliente usa el SDK oficial. El servidor sigue ejecutándose en modo aislado con la biblioteca estándar.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r tests\requirements-sdk.txt
.\.venv\Scripts\python.exe -B -m scripts.comprobar_mcp
```

El cliente usa ``run_mcp.py``, comprueba el catálogo y los permisos y hace un lote de lectura de plugins, identidad y conflicto de la espada de hierro. Espera trabajos y recompone respuestas largas. Podés indicar ``--config``, ``--snapshot``, ``--timeout`` y ``--ganador "Nombre.esp"``. El resultado incluye el daño efectivo, la versión del servidor y el estado de los permisos. El cliente no solicita una vista previa, recaptura ni publicación. Usá ``diagnostico.py`` para ensayar también la escritura privada.

## Criterios de aceptación en un perfil de prueba

1. Contrastá en MO2 y SSEEdit el perfil, los masters, los plugins ligeros, las traducciones y los ganadores. Repetí con dos perfiles que inicialmente tengan los mismos archivos. Cambiá uno y actualizá esa copia.
2. Conectá el cliente según [Control de SSEEdit por MCP](CONTROL_IA.md). Compará lecturas directas y por lotes. Revisá al menos una celda exterior, una referencia colocada, un diálogo y una lista nivelada. Verificá rutas y contenedores en SSEEdit.
3. Habilitá una carpeta vacía de prueba con aprobación por consola. Ensayá un solo cambio documentado. Revisá la diferencia, los archivos maestros y la huella. Cambiar de captura, permiso o destino debe impedir la publicación de una vista anterior.
4. Confirmá una vista vigente. Reabrí el ESP en SSEEdit, comprobá la cabecera y los FormID, y ejecutá `Check for Errors`. Compará los hallazgos con el informe. Repetir la misma confirmación debe recuperar el recibo sin generar otro archivo.
5. Activá el parche en el perfil aislado, respetá `must_load_after`, recapturá y ejecutá `xedit_verify_patch`. Contrastá el ganador en SSEEdit. Desactivá el parche y verificá que el valor anterior vuelva a ganar.
6. Probá el juego con una partida descartable. Revisá el comportamiento de los scripts y recursos del mod. Los controles del puente no evalúan esos efectos.
