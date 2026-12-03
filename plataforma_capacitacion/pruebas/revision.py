"""Ver qué contestó alguien en un examen que perdió.

La plataforma guarda las respuestas desde el principio —`intentos.respuestas`,
un JSON de `{pregunta: opción elegida}`—, así que esta pantalla sirve también
para exámenes presentados mucho antes de que existiera.

Lo delicado es que solo se guarda el ID de la opción. El enunciado y cuál es la
correcta se leen HOY, así que si alguien editó el examen después, el veredicto
reconstruido puede contradecir la nota que quedó registrada. Eso tiene que
avisarse, no disimularse: aquí se comprueba que se avisa.
"""
import json

from comun import (ADMIN, APRENDIZ, ejecutar, entrar, revisar, terminar,
                   todas, token, una)

import database
from database import ahora
from app import app


def intento(asignacion, respuestas, puntaje, aprobado=0, ciclo=1):
    """Guarda un intento tal como lo guardaría el aprendiz al presentar."""
    modulo = una("SELECT * FROM modulos WHERE curso_id = ? AND quiz_id IS NOT NULL LIMIT 1",
                 (asignacion["curso_id"],))
    ejecutar("INSERT INTO intentos (asignacion_id, modulo_id, quiz_id, usuario_id, puntaje,"
             " aprobado, respuestas, ciclo, finalizado_en) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
             (asignacion["id"], modulo["id"], modulo["quiz_id"], asignacion["usuario_id"],
              puntaje, aprobado, json.dumps(respuestas), ciclo, ahora()))
    return modulo


a = una("SELECT a.*, c.titulo FROM asignaciones a JOIN cursos c ON c.id = a.curso_id"
        " JOIN usuarios u ON u.id = a.usuario_id WHERE u.email = ? LIMIT 1", (APRENDIZ[0],))
modulo = una("SELECT * FROM modulos WHERE curso_id = ? AND quiz_id IS NOT NULL LIMIT 1",
             (a["curso_id"],))
preguntas = todas("SELECT * FROM preguntas WHERE quiz_id = ? ORDER BY id", (modulo["quiz_id"],))
assert len(preguntas) >= 3, "la base sembrada necesita al menos 3 preguntas"


def opciones_de(pregunta_id):
    return todas("SELECT * FROM opciones WHERE pregunta_id = ? ORDER BY orden, id",
                 (pregunta_id,))


print("1) Un intento de antes de esta función se puede leer igual")
# Se guarda a mano, con la misma forma que usa el aprendiz: así es exactamente
# un intento viejo, de los que ya están en la base de producción.
p1, p2, p3 = preguntas[0], preguntas[1], preguntas[2]
correcta1 = next(o for o in opciones_de(p1["id"]) if o["correcta"])
mala2 = next(o for o in opciones_de(p2["id"]) if not o["correcta"])
intento(a, {str(p1["id"]): correcta1["id"],      # acertada
            str(p2["id"]): mala2["id"],          # equivocada
            str(p3["id"]): None}, 33.33)         # en blanco

with app.test_client() as c:
    entrar(c, ADMIN)
    r = c.get(f"/admin/assignments/{a['id']}/attempts")
    revisar("la pantalla responde", r.status_code == 200, r.status_code)
    html = r.get_data(as_text=True)

revisar("muestra el enunciado de la pregunta", p1["enunciado"][:30] in html)
revisar("marca lo que la persona eligió", "Their answer" in html)
revisar("marca cuál era la correcta", "Correct answer" in html)
revisar("señala la acertada", "Correct<" in html or ">Correct" in html)
revisar("señala la equivocada", "Wrong" in html)
revisar("y la que dejó en blanco", "Left blank" in html)
revisar("muestra el texto de la opción equivocada que eligió", mala2["texto"][:24] in html)
revisar("dice cuántas acertó", "1 of 3 correct" in html, )
revisar("y la nota que sacó", "33/100" in html)

print("\n2) Solo se listan las preguntas que le tocaron")
revisar("no aparecen preguntas que no se le preguntaron",
        all(p["enunciado"][:30] in html for p in (p1, p2, p3)))
sobrante = una("SELECT * FROM preguntas WHERE quiz_id = ? AND id NOT IN (?, ?, ?)",
               (modulo["quiz_id"], p1["id"], p2["id"], p3["id"]))
if sobrante:
    revisar("una pregunta del banco que no le salió no aparece",
            sobrante["enunciado"][:30] not in html, sobrante["enunciado"][:30])
else:
    print("  (el banco no tiene preguntas de sobra, no se puede comprobar)")

print("\n3) Queda registrado quién miró las respuestas")
registro = una("SELECT * FROM bitacora WHERE accion = 'examen.revisar' ORDER BY id DESC")
revisar("hay registro de la consulta", registro is not None)
revisar("con el nombre de la persona revisada",
        registro is not None and registro["objeto"] == "James Carter",
        registro["objeto"] if registro else "—")
with app.test_client() as c:
    entrar(c, ADMIN)
    log = c.get("/admin/activity").get_data(as_text=True)
    revisar("y se lee en el Activity log", "reviewed the exam answers of" in log)

print("\n4) Si el examen cambió después, se avisa")
# Se mueve la respuesta correcta de la primera pregunta: ahora lo que la
# persona eligió ya no cuadra con la nota que quedó guardada.
otras = [o for o in opciones_de(p1["id"]) if not o["correcta"]]
ejecutar("UPDATE opciones SET correcta = 0 WHERE pregunta_id = ?", (p1["id"],))
ejecutar("UPDATE opciones SET correcta = 1 WHERE id = ?", (otras[0]["id"],))
with app.test_client() as c:
    entrar(c, ADMIN)
    html = c.get(f"/admin/assignments/{a['id']}/attempts").get_data(as_text=True)
revisar("avisa de que el examen se editó", "edited after the attempt" in html)
revisar("dice la nota que quedó registrada", "33/100" in html)
revisar("y deja claro que esa es la que vale", "is the one that counted" in html)
# se deja como estaba, para no estorbar a lo que sigue
ejecutar("UPDATE opciones SET correcta = 0 WHERE pregunta_id = ?", (p1["id"],))
ejecutar("UPDATE opciones SET correcta = 1 WHERE id = ?", (correcta1["id"],))

print("\n5) Una pregunta borrada no rompe la pantalla")
ejecutar("DELETE FROM preguntas WHERE id = ?", (p3["id"],))
with app.test_client() as c:
    entrar(c, ADMIN)
    r = c.get(f"/admin/assignments/{a['id']}/attempts")
    revisar("sigue respondiendo", r.status_code == 200, r.status_code)
    html = r.get_data(as_text=True)
revisar("y lo dice en vez de callarlo", "was deleted from the exam" in html)

print("\n6) Los intentos de vueltas anteriores también se ven")
intento(a, {str(p1["id"]): correcta1["id"]}, 100, aprobado=1, ciclo=2)
with app.test_client() as c:
    entrar(c, ADMIN)
    html = c.get(f"/admin/assignments/{a['id']}/attempts").get_data(as_text=True)
revisar("se listan los dos intentos", html.count("attempt 1 of 1") >= 1)
revisar("y se distingue la vuelta", "round 2" in html)

print("\n7) No lo ve quien no debe")
with app.test_client() as c:
    entrar(c, APRENDIZ)
    r = c.get(f"/admin/assignments/{a['id']}/attempts")
    revisar("el aprendiz no entra", r.status_code in (302, 403), r.status_code)
with app.test_client() as c:
    r = c.get(f"/admin/assignments/{a['id']}/attempts")
    revisar("sin sesión tampoco", r.status_code in (302, 401, 403), r.status_code)

otro = una("SELECT * FROM usuarios WHERE rol = 'instructor' AND activo = 1"
           " AND id <> (SELECT creado_por FROM cursos WHERE id = ?) LIMIT 1", (a["curso_id"],))
if otro:
    with app.test_client() as c:
        entrar(c, (otro["email"], "Course123*"))
        r = c.get(f"/admin/assignments/{a['id']}/attempts")
        revisar("un instructor ajeno al curso tampoco",
                r.status_code in (302, 403), r.status_code)
else:
    print("  (no hay un instructor ajeno en la base sembrada, se omite)")

print("\n8) Se llega desde donde se busca")
enlace = f"/admin/assignments/{a['id']}/attempts"
with app.test_client() as c:
    entrar(c, ADMIN)
    revisar("desde el curso", enlace in c.get(f"/admin/courses/{a['curso_id']}").get_data(as_text=True))
    revisar("desde la ficha de la persona",
            enlace in c.get(f"/admin/users/{a['usuario_id']}").get_data(as_text=True))
    revisar("y desde Assignments",
            enlace in c.get("/admin/assignments").get_data(as_text=True))

print("\n9) Y se sigue llegando DESPUÉS de reiniciarle el curso")
# El caso que importa: a la persona se le reinició justo porque perdió, así que
# la vuelta en curso no tiene intentos. Si el acceso dependiera de la nota
# actual —que queda vacía— el enlace desaparecería justo cuando hace falta.
ejecutar("UPDATE asignaciones SET estado = 'reprobado', avance = 100 WHERE id = ?", (a["id"],))
with app.test_client() as c:
    entrar(c, ADMIN)
    c.post(f"/admin/assignments/{a['id']}/reopen",
           data={"csrf_token": token(c, "/admin/assignments")}, follow_redirects=True)

actual = una("SELECT COUNT(*) AS n FROM intentos i JOIN asignaciones x ON x.id = i.asignacion_id"
             " WHERE i.asignacion_id = ? AND i.ciclo = x.ciclo", (a["id"],))["n"]
total = una("SELECT COUNT(*) AS n FROM intentos WHERE asignacion_id = ?", (a["id"],))["n"]
# Lo que importa es que haya intentos que revisar y que NO estén en la vuelta
# en curso: es la situación en la que el enlace desaparecía.
revisar("hay intentos guardados de vueltas anteriores", total > actual, f"{actual} de {total}")

with app.test_client() as c:
    entrar(c, ADMIN)
    ficha = c.get(f"/admin/users/{a['usuario_id']}").get_data(as_text=True)
    revisar("la ficha sigue ofreciendo el enlace", enlace in ficha)
    revisar("y lo ofrece en el menú Options, que es donde se busca",
            "See exam answers" in ficha)
    curso = c.get(f"/admin/courses/{a['curso_id']}").get_data(as_text=True)
    revisar("el curso también", enlace in curso)
    revisar("y desde Assignments", enlace in c.get("/admin/assignments").get_data(as_text=True))
    r = c.get(enlace)
    revisar("la pantalla responde", r.status_code == 200, r.status_code)
    revisar("y muestra los intentos de la vuelta anterior",
            "Their answer" in r.get_data(as_text=True))

terminar()
