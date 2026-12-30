"""El reloj de la plataforma: hace correr el recordatorio sin cron del servidor.

Durante meses esto vivió en el `crontab` del droplet, y falló dos veces por la
misma razón: el cron es invisible. No está en el repositorio, no se despliega
con el código, no sube con `docker compose up -d`, y cuando no se dispara no
avisa a nadie. La segunda vez la línea estaba instalada y aun así pasaron siete
días sin una sola ejecución.

Así que el reloj se mudó aquí dentro. Es un servicio más del stack: se levanta
con los demás, `restart: unless-stopped` lo revive si el servidor se reinicia,
y viaja en el repositorio como cualquier otro archivo. Para moverlo de hora se
cambia una variable en .env, no un crontab por SSH.

No duerme hasta la hora exacta: se despierta cada pocos minutos y pregunta «¿ya
le tocaba hoy?». Eso es lo que lo hace tolerante a fallos. Dormir ocho horas
seguidas es apostar a que nadie va a reiniciar el contenedor en ese rato; si la
apuesta se pierde, el despertador se cae con él y el día se salta en silencio.
Preguntando seguido, un contenedor que vuelve a la vida a las 3 de la tarde ve
que hoy todavía no se ha corrido y corre en ese momento.

    python planificador.py              # queda corriendo (es lo que hace Docker)
    python planificador.py --una-vez    # evalúa una sola vez y sale
"""
import os
import sys
import time
import traceback
from datetime import datetime

import config
import database
import recordatorios

# Hora local de la organización a partir de la cual se puede enviar. Las 8 de
# la mañana: temprano para que esté en la bandeja al llegar, pero no de
# madrugada, que es cuando un correo del trabajo se lee peor.
HORA = int(os.environ.get("RECORDATORIOS_HORA", "8"))

# Cada cuánto se despierta a preguntar. Cinco minutos no cuesta nada —es una
# consulta a SQLite— y acota a cinco minutos lo que se pierde en un reinicio.
CHEQUEO = int(os.environ.get("RECORDATORIOS_CHEQUEO", "300"))

# Lunes a viernes. El recordatorio está anclado al lunes, así que el fin de
# semana no hay nada que hacer: un correo que llega el sábado se entierra bajo
# lo del lunes antes de que alguien lo abra.
HABILES = {0, 1, 2, 3, 4}


def ultima_corrida(con):
    """El día local en que el trabajo corrió por última vez, o None."""
    fila = con.execute("SELECT valor FROM configuracion"
                       " WHERE clave = 'recordatorios_corrida'").fetchone()
    momento = database.en_zona(fila["valor"], con) if fila else None
    return momento.strftime("%Y-%m-%d") if momento else None


def toca(ahora: datetime, ultima: str | None) -> tuple[bool, str]:
    """¿Hay que correr el recordatorio en este instante?

    Devuelve también el motivo, que es lo que se escribe en el registro del
    contenedor: cuando alguien se pregunte por qué no llegó un correo, el
    registro tiene que contestarle sin que haya que leer este archivo.

    El guardia de verdad —a quién se le escribe y cada cuánto— vive en
    recordatorios.py y está anclado al lunes. Aquí solo se decide cuándo
    arrancar el trabajo, y se deja que él decida a quién. Por eso basta con
    «una vez al día»: si hoy ya corrió, no hay nada que ganar corriendo otra
    vez; y si el lunes el servidor estaba apagado, el martes esto arranca
    igual y el guardia ve que a esa persona aún le falta el de esta semana.
    """
    if ahora.weekday() not in HABILES:
        return False, "fin de semana"
    if ahora.hour < HORA:
        return False, f"aún no son las {HORA}:00"
    hoy = ahora.strftime("%Y-%m-%d")
    if ultima == hoy:
        return False, "ya corrió hoy"
    return True, ("se recupera: hoy todavía no había corrido" if ultima
                  else "primera corrida")


LATIDO = config.DATA_DIR / ".planificador_vivo"


def _latido():
    """Deja constancia de que el bucle acaba de dar una vuelta.

    Es lo que mira el chequeo de salud del contenedor (`despliegue/vivo.py`).
    Sin esto Docker usaría el chequeo de la aplicación —pedirle el login a
    gunicorn—, que aquí falla siempre porque este contenedor no sirve páginas,
    y dejaría el contenedor en rojo permanente aunque estuviera perfecto.
    """
    LATIDO.touch()


def _momento() -> str:
    """La hora de la organización, no la del contenedor (que trabaja en UTC).

    Si el registro dijera 22:30 mientras el reloj de la pared dice 17:30, cada
    vez que alguien compare el log con lo que ve en pantalla tendría que restar
    cinco horas de cabeza, y a la tercera se equivoca.
    """
    con = database.conectar()
    try:
        return datetime.now(database.zona_horaria(con)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S UTC")
    finally:
        con.close()


def evaluar(verboso=False) -> bool:
    """Mira si toca y, si toca, corre. Devuelve si corrió."""
    con = database.conectar()
    try:
        ahora = datetime.now(database.zona_horaria(con))
        hay_que, motivo = toca(ahora, ultima_corrida(con))
    finally:
        con.close()

    if not hay_que:
        if verboso:
            print(f"[{_momento()}] en reposo: {motivo}", flush=True)
        return False

    print(f"[{_momento()}] corriendo el recordatorio ({motivo})", flush=True)
    recordatorios.main()
    return True


def main() -> int:
    # La base la crea y migra el contenedor de la aplicación. Este servicio
    # solo la lee y escribe, así que espera a que exista en vez de crear una
    # vacía al lado y dejar al administrador mirando una plataforma sin datos.
    while not config.DB_PATH.exists():
        _latido()   # esperar no es estar muerto
        print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] esperando a que la aplicación "
              "cree la base...", flush=True)
        time.sleep(10)

    print(f"[{_momento()}] planificador en marcha: días hábiles desde las "
          f"{HORA}:00 (hora de la organización), revisando cada "
          f"{CHEQUEO // 60} min", flush=True)

    while True:
        try:
            _latido()
            evaluar()
        except Exception:
            # Un fallo de una corrida —la base trancada, el proveedor de
            # correo caído— no puede llevarse el reloj por delante. Se anota
            # entero y se sigue: mañana es otro día y lo volverá a intentar.
            print(f"[{_momento()}] ERROR en la corrida:", flush=True)
            traceback.print_exc()
        time.sleep(CHEQUEO)


if __name__ == "__main__":
    if "--una-vez" in sys.argv:
        sys.exit(0 if evaluar(verboso=True) else 0)
    sys.exit(main())
