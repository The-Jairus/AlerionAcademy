"""El recordatorio de cursos vencidos: a quién, cuándo y una sola vez por semana.

La semana empieza el lunes. Si el lunes tienes algo vencido, el lunes te llega;
el resto de la semana el guardia calla. El trabajo sigue corriendo todos los
días hábiles, y eso importa por dos motivos que se comprueban aquí: un lunes
perdido se recupera al día siguiente, y a quien vence un miércoles se le avisa
ese miércoles.

También se comprueba que cada ejecución quede anotada —porque una tarea que
nadie instaló en el servidor falla en silencio— y que una prueba en seco no
cuente como ejecución.
"""
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone

from comun import ADMIN, APRENDIZ, ejecutar, entrar, revisar, terminar, todas, una

import database
import planificador
import recordatorios
from app import app


def limpiar():
    ejecutar("DELETE FROM correos")
    ejecutar("DELETE FROM configuracion WHERE clave IN"
             " ('recordatorios_corrida', 'recordatorios_resultado')")


def marcar_envio(email, dia, hora=8):
    """Deja constancia de un recordatorio enviado ese día local, a esa hora."""
    con = database.conectar()
    zona = database.zona_horaria(con)
    cuando = (datetime.strptime(dia, "%Y-%m-%d").replace(hour=hora, tzinfo=zona)
              .astimezone(timezone.utc).isoformat())
    con.execute("INSERT INTO correos (destinatario, asunto, estado, creado_en)"
                " VALUES (?, ?, 'enviado', ?)", (email, recordatorios.ASUNTO, cuando))
    con.commit()
    con.close()


def ajuste(clave):
    fila = una("SELECT valor FROM configuracion WHERE clave = ?", (clave,))
    return fila["valor"] if fila else None


CORREO = "prueba@flyalerion.com"
# Una semana cualquiera, con sus días nombrados, para no depender de hoy.
LUNES, MARTES, MIERCOLES, VIERNES = "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-11"
LUNES_SIGUIENTE, DOMINGO = "2026-12-14", "2026-12-13"

print("1) La semana empieza el lunes")
for dia, esperado in [(LUNES, LUNES), (MARTES, LUNES), (VIERNES, LUNES),
                      (DOMINGO, LUNES), (LUNES_SIGUIENTE, LUNES_SIGUIENTE)]:
    revisar(f"el lunes de {dia} es {esperado}", recordatorios._lunes_de(dia) == esperado,
            recordatorios._lunes_de(dia))

print("\n2) Una sola vez por semana, el lunes")
con = database.conectar()
limpiar()
revisar("el lunes, sin nada previo, le toca",
        not recordatorios._ya_le_escribimos_esta_semana(con, CORREO, LUNES))
con.close()

marcar_envio(CORREO, LUNES)
con = database.conectar()
for dia, nombre in [(LUNES, "ese mismo lunes"), (MARTES, "el martes"),
                    (MIERCOLES, "el miércoles"), (VIERNES, "el viernes"),
                    (DOMINGO, "el domingo")]:
    revisar(f"ya escrito: {nombre} calla",
            recordatorios._ya_le_escribimos_esta_semana(con, CORREO, dia))
revisar("y el lunes siguiente vuelve a tocarle",
        not recordatorios._ya_le_escribimos_esta_semana(con, CORREO, LUNES_SIGUIENTE))
con.close()

print("\n3) Un lunes perdido se recupera al día siguiente")
limpiar()
con = database.conectar()
revisar("si el lunes no corrió, el martes le toca igual",
        not recordatorios._ya_le_escribimos_esta_semana(con, CORREO, MARTES))
con.close()
marcar_envio(CORREO, MARTES)
con = database.conectar()
revisar("y una vez enviado el martes, el resto de la semana calla",
        recordatorios._ya_le_escribimos_esta_semana(con, CORREO, VIERNES))
con.close()

print("\n4) A quien vence a mitad de semana se le avisa ese día")
limpiar()
con = database.conectar()
revisar("vence el miércoles: se le escribe el miércoles",
        not recordatorios._ya_le_escribimos_esta_semana(con, CORREO, MIERCOLES))
con.close()

print("\n5) El guardia aguanta a última hora del día local")
# Un correo de las 20:00 en Bogotá es, en UTC, la 1 de la mañana del día
# siguiente. Recortando la marca UTC el guardia veía otra semana.
limpiar()
marcar_envio(CORREO, DOMINGO, hora=20)
con = database.conectar()
zona = database.zona_horaria(con)
en_utc = (datetime.strptime(DOMINGO, "%Y-%m-%d").replace(hour=20, tzinfo=zona)
          .astimezone(timezone.utc).isoformat())
revisar("el caso es real: en UTC ya es otro día", en_utc[:10] != DOMINGO,
        f"{en_utc[:10]} vs {DOMINGO}")
revisar("aun así cuenta como de esta semana",
        recordatorios._ya_le_escribimos_esta_semana(con, CORREO, DOMINGO))
revisar("y no se cuela en la semana siguiente",
        not recordatorios._ya_le_escribimos_esta_semana(con, CORREO, LUNES_SIGUIENTE))
con.close()

print("\n6) De punta a punta: encuentra al vencido y le escribe una sola vez")
limpiar()
a = una("SELECT a.id, u.email FROM asignaciones a JOIN usuarios u ON u.id = a.usuario_id"
        " WHERE u.email = ? LIMIT 1", (APRENDIZ[0],))
hoy = database.hoy_local()
vencio = (datetime.strptime(hoy, "%Y-%m-%d") - timedelta(days=9)).strftime("%Y-%m-%d")
ejecutar("UPDATE asignaciones SET fecha_limite = NULL")
ejecutar("UPDATE asignaciones SET fecha_limite = ?, estado = 'pendiente', avance = 0"
         " WHERE id = ?", (vencio, a["id"]))
con = database.conectar()
encontrados = recordatorios.vencidos(con, hoy)
con.close()
revisar("lo encuentra", len(encontrados) == 1, f"{len(encontrados)} persona(s)")
if encontrados:
    fila = list(encontrados.values())[0][0]
    revisar("con los días de atraso bien contados", fila["dias"] == 9, fila["dias"])

recordatorios.main()
enviados = una("SELECT COUNT(*) AS n FROM correos WHERE asunto = ?",
               (recordatorios.ASUNTO,))["n"]
revisar("la primera corrida escribe", enviados == 1, enviados)
recordatorios.main()
revisar("la segunda del mismo día no duplica",
        una("SELECT COUNT(*) AS n FROM correos WHERE asunto = ?",
            (recordatorios.ASUNTO,))["n"] == enviados)

print("\n7) Cada ejecución queda anotada")
revisar("quedó cuándo corrió", bool(ajuste("recordatorios_corrida")))
revisar("y qué hizo", bool(ajuste("recordatorios_resultado")), ajuste("recordatorios_resultado"))

limpiar()
ejecutar("UPDATE asignaciones SET fecha_limite = NULL")
recordatorios.main()
revisar("también cuando no había nada vencido", bool(ajuste("recordatorios_corrida")))
revisar("diciéndolo", ajuste("recordatorios_resultado") == "nothing overdue",
        ajuste("recordatorios_resultado"))

limpiar()
ejecutar("UPDATE asignaciones SET fecha_limite = ?, estado = 'pendiente' WHERE id = ?",
         (vencio, a["id"]))
recordatorios.main(probar=True)
revisar("pero una prueba en seco NO cuenta como ejecución",
        ajuste("recordatorios_corrida") is None, ajuste("recordatorios_corrida") or "sin marca")
revisar("ni envía nada", una("SELECT COUNT(*) AS n FROM correos")["n"] == 0)

print("\n8) Settings avisa si el trabajo no da señales")
with app.test_client() as c:
    entrar(c, ADMIN)
    limpiar()
    pagina = c.get("/admin/settings").get_data(as_text=True)
    revisar("nunca ejecutado: lo dice", "has never run" in pagina)
    revisar("y dice cómo levantarlo", "docker compose up -d" in pagina)
    revisar("sin mandar a nadie al cron del servidor", "crontab" not in pagina)

    recordatorios.main()
    pagina = c.get("/admin/settings").get_data(as_text=True)
    revisar("tras correr ya no alarma", "has never run" not in pagina)
    revisar("y dice cuándo fue", "last ran" in pagina)

    ejecutar("UPDATE configuracion SET valor = ? WHERE clave = 'recordatorios_corrida'",
             ((datetime.now(timezone.utc) - timedelta(days=5)).isoformat(),))
    revisar("si lleva días sin correr, vuelve a avisar",
            "has not run in" in c.get("/admin/settings").get_data(as_text=True))

    ejecutar("UPDATE configuracion SET valor = ? WHERE clave = 'recordatorios_corrida'",
             ((datetime.now(timezone.utc) - timedelta(hours=60)).isoformat(),))
    revisar("pero un fin de semana no la dispara",
            "has not run in" not in c.get("/admin/settings").get_data(as_text=True))

    limpiar()
    ejecutar("UPDATE configuracion SET valor = '0' WHERE clave = 'email_vencidos'")
    revisar("y con el recordatorio apagado no alarma de nada",
            "has never run" not in c.get("/admin/settings").get_data(as_text=True))
ejecutar("UPDATE configuracion SET valor = '1' WHERE clave = 'email_vencidos'")

print("\n9) El reloj decide bien cuándo arrancar")
# El reloj vive en su propio contenedor y se despierta cada pocos minutos a
# preguntar «¿ya tocaba hoy?». Lo que se comprueba aquí es esa pregunta.
con = database.conectar()
zona = database.zona_horaria(con)
con.close()


def momento(dia, hora):
    return datetime.strptime(dia, "%Y-%m-%d").replace(hour=hora, tzinfo=zona)


SABADO = "2026-12-12"
for dia, nombre in [(SABADO, "sábado"), (DOMINGO, "domingo")]:
    toca, motivo = planificador.toca(momento(dia, 10), None)
    revisar(f"el {nombre} no arranca", not toca, motivo)

toca, motivo = planificador.toca(momento(LUNES, 7), None)
revisar("el lunes a las 7 todavía no", not toca, motivo)
toca, motivo = planificador.toca(momento(LUNES, 8), None)
revisar("el lunes a las 8 sí", toca, motivo)
toca, _ = planificador.toca(momento(LUNES, 8), LUNES)
revisar("pero no dos veces el mismo día", not toca)

print("\n   y se recupera de una caída sin saltarse el día")
# Es la razón de preguntar cada rato en vez de dormir hasta la hora exacta: un
# despertador que duerme ocho horas se cae con el contenedor y el día se salta
# en silencio. Volviendo a la vida a media tarde, este ve que aún no corrió.
toca, motivo = planificador.toca(momento(LUNES, 15), None)
revisar("un contenedor que revive a las 3 de la tarde corre enseguida", toca, motivo)
toca, motivo = planificador.toca(momento(LUNES, 20), VIERNES)
revisar("si la última señal es del viernes, el lunes arranca", toca, motivo)

print("\n10) Y al arrancar, corre de verdad una sola vez al día")
limpiar()
ejecutar("UPDATE asignaciones SET fecha_limite = ?, estado = 'pendiente', avance = 0"
         " WHERE id = ?", (vencio, a["id"]))
hora_local = datetime.now(zona).hour
if hora_local < planificador.HORA or datetime.now(zona).weekday() > 4:
    print(f"  (son las {hora_local}:00 de un día no hábil o antes de las "
          f"{planificador.HORA}:00; se fuerza la ventana para poder comprobarlo)")
    planificador.HORA = 0
    planificador.HABILES = set(range(7))
revisar("la primera evaluación del día corre", planificador.evaluar())
revisar("y deja el correo", una("SELECT COUNT(*) AS n FROM correos WHERE asunto = ?",
                                (recordatorios.ASUNTO,))["n"] == 1)
revisar("la siguiente, cinco minutos después, se queda quieta",
        not planificador.evaluar())
revisar("sin mandar nada más", una("SELECT COUNT(*) AS n FROM correos WHERE asunto = ?",
                                   (recordatorios.ASUNTO,))["n"] == 1)

print("\n11) El contenedor del reloj dice si está vivo")
# Su chequeo de salud no puede ser el de la aplicación: este contenedor no
# sirve páginas, así que pedirle el login lo dejaría en rojo para siempre.
import config as _cfg  # noqa: E402

entorno = dict(os.environ, DATA_DIR=str(_cfg.DATA_DIR))
guardia = ["python3", "despliegue/vivo.py"]

planificador.LATIDO.unlink(missing_ok=True)
r = subprocess.run(guardia, capture_output=True, text=True, env=entorno)
revisar("sin latido, el chequeo falla", r.returncode == 1, r.stdout.strip())

planificador._latido()
r = subprocess.run(guardia, capture_output=True, text=True, env=entorno)
revisar("con el bucle girando, pasa", r.returncode == 0, r.stdout.strip())

viejo = time.time() - (4 * planificador.CHEQUEO) - 1200
os.utime(planificador.LATIDO, (viejo, viejo))
r = subprocess.run(guardia, capture_output=True, text=True, env=entorno)
revisar("si el bucle se tranca, lo delata", r.returncode == 1, r.stdout.strip())
planificador._latido()

print("\n12) El registro habla en hora de la organización")
# Si el log dijera 22:30 mientras el reloj de pared dice 17:30, cada vez que
# alguien lo compare con la pantalla tendría que restar cinco horas de cabeza.
marca = planificador._momento()
revisar("la marca tiene forma de fecha y hora", len(marca) >= 19, marca)
revisar("y es la hora local, no la del contenedor",
        marca[:16] == datetime.now(zona).strftime("%Y-%m-%d %H:%M"),
        f"{marca} vs {datetime.now(zona):%Y-%m-%d %H:%M}")

terminar()
