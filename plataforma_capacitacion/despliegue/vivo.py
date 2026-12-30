"""¿Sigue latiendo el planificador? Es el chequeo de salud de su contenedor.

El contenedor del planificador no sirve páginas, así que el chequeo de la
aplicación —pedirle el login a gunicorn— siempre le falla y lo deja en rojo
permanente. Un semáforo que siempre está en rojo no avisa de nada: es
exactamente el problema que ya teníamos con el cron, repetido en otro sitio.

Así que aquí se comprueba lo que de verdad importa de ese contenedor: que el
bucle siga dando vueltas. El planificador toca un archivo en cada vuelta; si
esa marca se enfría, el bucle se trancó —una consulta colgada, un hilo muerto—
y Docker reinicia el contenedor solo.

El margen son tres vueltas, con un mínimo de diez minutos: una vuelta perdida
puede ser un pico de carga, tres seguidas ya es que no vuelve.
"""
import os
import sys
import time
from pathlib import Path

LATIDO = Path(os.environ.get("DATA_DIR", "/datos")) / ".planificador_vivo"
CHEQUEO = int(os.environ.get("RECORDATORIOS_CHEQUEO", "300"))
MARGEN = max(3 * CHEQUEO, 600)

if not LATIDO.exists():
    print(f"sin latido: {LATIDO} no existe todavía")
    sys.exit(1)

edad = time.time() - LATIDO.stat().st_mtime
if edad > MARGEN:
    print(f"latido frío: {int(edad)}s sin señal (el margen son {MARGEN}s)")
    sys.exit(1)

print(f"vivo: última vuelta hace {int(edad)}s")
sys.exit(0)
