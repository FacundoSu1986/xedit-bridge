# Probar los scripts con el intérprete

Estas pruebas ejecutan los programas Pascal que genera el puente. Usan el intérprete JVCL de SSEEdit 4.1.5f, revisión `16808338a8a8b8d2c07eefe088fe251679486a89`, adaptado a Free Pascal. `modelo.py` simula archivos, registros, referencias y operaciones de xEdit. `host.pas` comunica el intérprete con el modelo.

Se verifican la sintaxis, las llamadas, las respuestas y los rechazos del puente. El modelo tiene menos tipos de campo y menos efectos secundarios que el motor. La serialización de un ESP de Skyrim, los diálogos y la integración con una instalación real requieren pruebas aparte.

## Linux x86-64

Ejecutá desde la raíz del repo con Python 3.11 o posterior, Git y Free Pascal 3.2.2. El primer comando instala las dependencias en Debian o Ubuntu. El constructor descarga la revisión indicada sin tocar tu instalación de xEdit.

```bash
sudo apt-get install git fp-compiler fp-units-base fp-units-fcl
python tests/simulador/construir.py /tmp/xedit-sim
export XEDIT_SIM_HOST=/tmp/xedit-sim/build/host
python -B -m unittest discover -s tests -t . -v
```

Si ya tenés la revisión de JVCL, agregá `--jvcl /ruta/al/clon` al constructor para trabajar sin red. Sin `XEDIT_SIM_HOST`, la suite omite los casos del intérprete. Los casos específicos de Win32 requieren además el Python de Windows.

## Compilación cruzada para Windows x64

En Linux x86-64 instalá también `fpc-source` de la misma versión. Verificá la ubicación de las fuentes en tu distribución. El resultado es un programa de prueba de consola, sin archivos del juego.

```bash
sudo apt-get install fpc-source
version="$(fpc -iV)"
ppc="$(command -v "ppcx64-$version" || command -v ppcx64)"
python tests/simulador/construir.py /tmp/xedit-sim --jvcl /tmp/xedit-sim/jvcl --win64-src "/usr/share/fpcsrc/$version" --ppc "$ppc"
```

Copiá `/tmp/xedit-sim/win64/build/host.exe` a un directorio de pruebas en Windows, abrí PowerShell en la raíz del repo y ajustá la ruta.

```powershell
$env:XEDIT_SIM_HOST = 'D:\Pruebas\host.exe'
py -3.12 -X utf8 -B -m unittest discover -s tests -t . -v
```

## Cliente MCP

Con el intérprete configurado, instalá las dependencias del cliente en un entorno virtual de pruebas. El puente distribuido sigue funcionando con la biblioteca estándar.

```bash
python -m pip install -r tests/requirements-sdk.txt
python -B -m tests.protocolo
```

El cliente abre un servidor por entrada y salida estándar y prueba cada herramienta anunciada. El servidor de prueba usa un perfil sintético y un directorio temporal. La prueba comprueba también los esquemas, los permisos y la posibilidad de retomar respuestas paginadas.
