"""Lo que todas las pruebas necesitan: entrar, mirar la base y anotar fallas."""
import re
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

import database  # noqa: E402

FALLOS = []

ADMIN = ("admin@flyalerion.com", "Admin123*")
APRENDIZ = ("james@flyalerion.com", "Course123*")


def revisar(etiqueta, condicion, visto=""):
    """Anota un resultado. El formato lo lee el lanzador para contar fallas."""
    print(f"  {'ok  ' if condicion else 'FALLA'} {etiqueta}" + (f"  ->  {visto}" if visto else ""))
    if not condicion:
        FALLOS.append(etiqueta)
    return bool(condicion)


def token(cliente, ruta="/login"):
    pagina = cliente.get(ruta).get_data(as_text=True)
    encontrado = re.search(r'name="csrf_token" value="([^"]+)"', pagina)
    return encontrado.group(1) if encontrado else ""


def entrar(cliente, credenciales=ADMIN):
    email, clave = credenciales
    cliente.post("/login", data={"email": email, "password": clave,
                                 "csrf_token": token(cliente)})
    return cliente


def una(sql, params=()):
    con = database.conectar()
    fila = con.execute(sql, params).fetchone()
    con.close()
    return fila


def todas(sql, params=()):
    con = database.conectar()
    filas = con.execute(sql, params).fetchall()
    con.close()
    return filas


def ejecutar(sql, params=()):
    con = database.conectar()
    con.execute(sql, params)
    con.commit()
    con.close()


def terminar():
    print(f"\n{len(FALLOS)} FALLAS" + (f": {FALLOS}" if FALLOS else ""))
    sys.exit(1 if FALLOS else 0)
