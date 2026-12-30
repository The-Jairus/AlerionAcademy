"""Recordatorio diario de la capacitación vencida.

Busca las asignaciones cuya fecha límite ya pasó y que la persona todavía no
aprueba, y le manda UN correo a cada una con todo lo que tiene pendiente (no un
correo por curso: eso sería ruido y la gente deja de leerlos).

El trabajo se ejecuta todos los días hábiles, porque tiene que detectar a quien
venció ayer. Pero a cada persona se le escribe **una vez por semana**, y la
semana empieza el lunes: si el lunes tienes algo vencido, el lunes te llega.
Un correo diario repitiendo lo mismo enseña a la gente a ignorarlo, y entonces
el recordatorio deja de servir justo cuando hace falta.

    python recordatorios.py              # envía
    python recordatorios.py --probar     # muestra a quién le escribiría, sin enviar
"""
import sys
from datetime import datetime, timedelta

import config
import database
import mailer

ASUNTO = "Overdue training reminder"


def _lunes_de(dia: str) -> str:
    """El lunes de la semana a la que pertenece ese día."""
    fecha = datetime.strptime(dia, "%Y-%m-%d")
    return (fecha - timedelta(days=fecha.weekday())).strftime("%Y-%m-%d")


def _ya_le_escribimos_esta_semana(con, email: str, hoy: str) -> bool:
    """¿Esta persona ya recibió su recordatorio en la semana en curso?

    La ventana va del lunes al día de hoy, en la zona de la organización. Antes
    se contaban siete días hacia atrás desde el último correo, y eso tenía dos
    defectos: el día de la semana iba cambiando según cuándo se escribió por
    primera vez, y nadie podía predecir cuándo le tocaba.

    Anclarlo al lunes lo arregla y además hace el trabajo tolerante a fallos.
    El lunes recibe quien tenga algo vencido; si ese lunes el servidor estaba
    caído o se estaba desplegando, el martes la persona sigue sin recordatorio
    de esta semana y lo recibe entonces, sin esperar siete días más. Y a quien
    vence un miércoles se le avisa el miércoles, no el lunes siguiente.

    El rango se calcula en UTC a partir de días locales. Recortar los diez
    primeros caracteres de `creado_en` —que está en UTC— no vale: durante las
    últimas cinco horas de cada día en Bogotá eso ya da la fecha de mañana, y
    el guardia dejaba pasar duplicados justo en esa franja.
    """
    desde, _ = database.limites_utc_del_dia(_lunes_de(hoy), con)
    _, hasta = database.limites_utc_del_dia(hoy, con)
    fila = con.execute(
        "SELECT 1 FROM correos WHERE destinatario = ? AND asunto = ?"
        " AND creado_en >= ? AND creado_en < ? AND estado <> 'error' LIMIT 1",
        (email, ASUNTO, desde, hasta)).fetchone()
    return fila is not None


def vencidos(con, hoy: str):
    """Asignaciones pasadas de fecha, agrupadas por persona."""
    filas = con.execute(
        "SELECT a.id, a.avance, a.fecha_limite, u.id AS usuario_id, u.nombre, u.email,"
        " c.titulo AS curso,"
        " CAST(julianday(?) - julianday(a.fecha_limite) AS INTEGER) AS dias"
        " FROM asignaciones a"
        " JOIN usuarios u ON u.id = a.usuario_id"
        " JOIN cursos c ON c.id = a.curso_id"
        " WHERE a.estado <> 'aprobado'"
        "   AND a.fecha_limite IS NOT NULL AND a.fecha_limite <> ''"
        "   AND a.fecha_limite < ?"
        "   AND u.activo = 1 AND c.activo = 1"
        " ORDER BY u.nombre, a.fecha_limite", (hoy, hoy)).fetchall()

    por_persona = {}
    for fila in filas:
        por_persona.setdefault(fila["usuario_id"], []).append(fila)
    return por_persona


def _anotar_corrida(con, resultado: str):
    """Deja constancia de que el trabajo diario corrió, y de qué hizo.

    Sin esto la única señal de que los recordatorios funcionan es que lleguen,
    y la única señal de que no funcionan es que no lleguen: una tarea que nunca
    se instaló en el servidor falla en silencio absoluto durante semanas. Con
    la marca, Settings puede decir «esto no se ha ejecutado» en vez de callar.

    Se anota siempre que el trabajo corra de verdad, incluso cuando no había
    nada que enviar: «corrió y no había vencidos» es un resultado sano, y es
    justo lo que hay que poder distinguir de «no corrió».
    """
    con.execute(
        "INSERT INTO configuracion (clave, valor) VALUES ('recordatorios_corrida', ?)"
        " ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor",
        (database.ahora(),))
    con.execute(
        "INSERT INTO configuracion (clave, valor) VALUES ('recordatorios_resultado', ?)"
        " ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor",
        (resultado,))
    con.commit()


def main(probar=False) -> int:
    con = database.conectar()
    ajustes = database.obtener_config(con)
    hoy = database.hoy_local(con)   # la fecha de la organización, no la UTC

    if not mailer.activo(ajustes, "email_vencidos"):
        print("El recordatorio de vencidos está apagado en Settings. No se envía nada.")
        if not probar:
            _anotar_corrida(con, "turned off in Settings")
        con.close()
        return 0

    por_persona = vencidos(con, hoy)
    if not por_persona:
        print(f"{hoy}: no hay capacitación vencida. Nada que enviar.")
        if not probar:
            _anotar_corrida(con, "nothing overdue")
        con.close()
        return 0

    enviados = omitidos = 0
    for filas in por_persona.values():
        persona = filas[0]
        if _ya_le_escribimos_esta_semana(con, persona["email"], hoy):
            omitidos += 1
            print(f"  omitido {persona['email']}: ya recibió el de esta semana")
            continue
        cursos = ", ".join(f["curso"] for f in filas)
        if probar:
            print(f"  [prueba] {persona['email']}: {len(filas)} vencido(s) — {cursos}")
            enviados += 1
            continue
        # En primer plano: el proceso termina enseguida y queremos el registro
        # escrito antes de salir.
        mailer.enviar(ajustes, persona["email"], ASUNTO,
                      mailer.cuerpo_vencidos(persona, filas, ajustes),
                      en_segundo_plano=False)
        enviados += 1
        print(f"  enviado a {persona['email']}: {len(filas)} vencido(s) — {cursos}")

    if not probar:
        _anotar_corrida(con, f"{enviados} sent"
                        + (f", {omitidos} already reminded this week" if omitidos else ""))
    con.close()
    etiqueta = "se habrían enviado" if probar else "enviados"
    print(f"{hoy}: {enviados} recordatorio(s) {etiqueta}"
          + (f", {omitidos} omitido(s) por tener ya el de esta semana."
             if omitidos else "."))
    if probar:
        print("Esto fue una prueba: no cuenta como ejecución del trabajo diario.")
    return 0


if __name__ == "__main__":
    sys.exit(main(probar="--probar" in sys.argv or "--dry-run" in sys.argv))
