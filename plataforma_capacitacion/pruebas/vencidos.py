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
from datetime import datetime, timedelta, timezone

from comun import ADMIN, APRENDIZ, ejecutar, entrar, revisar, terminar, todas, una

import database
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
    revisar("y deja el comando para instalarlo", "crontab -" in pagina)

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

terminar()
