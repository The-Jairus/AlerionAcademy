"""Reiniciar un curso no puede borrar que la persona ya lo tuvo y lo perdió.

Antes, el reinicio borraba los intentos del examen: la asignación volvía a
«Not started» y de alguien que presentó tres veces y perdió no quedaba rastro.
Ahora la vuelta que se cierra se guarda con cómo terminó, y los intentos se
quedan marcados con el número de vuelta en lugar de desaparecer.

Se verifica además que las personas que terminaron y NO pasaron se vean
resaltadas, y que el curso muestre quién lo tiene asignado.
"""
from comun import ADMIN, APRENDIZ, ejecutar, entrar, revisar, terminar, todas, token, una

import database
from database import ahora
from app import app

print("1) Alguien presenta dos veces y pierde")
# La asignación del aprendiz con el que se entra más abajo: así la prueba
# comprueba de verdad lo que esa persona ve, y no la de otra cualquiera.
a = una("SELECT a.*, u.nombre, u.email, c.titulo FROM asignaciones a"
        " JOIN usuarios u ON u.id = a.usuario_id JOIN cursos c ON c.id = a.curso_id"
        " WHERE u.email = ? LIMIT 1", (APRENDIZ[0],))
assert a is not None, f"la base sembrada no tiene asignaciones para {APRENDIZ[0]}"
quiz = una("SELECT id FROM quices LIMIT 1")
modulo = una("SELECT id FROM modulos WHERE curso_id = ? LIMIT 1", (a["curso_id"],))
for nota in (45, 58):
    ejecutar("INSERT INTO intentos (asignacion_id, modulo_id, quiz_id, usuario_id, puntaje,"
             " aprobado, ciclo, finalizado_en) VALUES (?, ?, ?, ?, ?, 0, 1, ?)",
             (a["id"], modulo["id"], quiz["id"], a["usuario_id"], nota, ahora()))
ejecutar("UPDATE asignaciones SET estado = 'reprobado', avance = 100 WHERE id = ?", (a["id"],))
print(f"   {a['nombre']} · «{a['titulo']}» · mejor 58/100")

revisar("la asignación arranca en la vuelta 1",
        una("SELECT ciclo FROM asignaciones WHERE id = ?", (a["id"],))["ciclo"] == 1)

print("\n2) Se resalta a quien terminó y no pasó")
with app.test_client() as c:
    entrar(c, ADMIN)
    html = c.get("/admin/assignments").get_data(as_text=True)
    revisar("la fila lleva la marca de reprobado", "fila-reprobada" in html)
    revisar("y la cabecera del curso lo avisa sin abrirlo", "1 not passed" in html)
    ficha = c.get(f"/admin/users/{a['usuario_id']}").get_data(as_text=True)
    revisar("también en la ficha de la persona", "fila-reprobada" in ficha)
css = (database.config.BASE_DIR / "static" / "css" / "app.css").read_text(encoding="utf-8") \
    if hasattr(database, "config") else open("static/css/app.css", encoding="utf-8").read()
revisar("y el estilo existe y la pinta de rojo claro",
        "tr.fila-reprobada td" in css and "--pending-red" in
        css.split("tr.fila-reprobada td")[1][:80])

print("\n3) La lista de cursos resume el estado de la gente")
with app.test_client() as c:
    entrar(c, ADMIN)
    lista = c.get("/admin/courses").get_data(as_text=True)
    revisar("el título del curso es un enlace a su detalle",
            f'href="/admin/courses/{a["curso_id"]}">{a["titulo"]}' in lista
            or f'/admin/courses/{a["curso_id"]}"' in lista)
    revisar("hay una columna de estado de la capacitación", "Training status" in lista)
    revisar("con el reparto de la gente", "assigned" in lista and "done" in lista)
    revisar("y avisa de quien no pasó, sin entrar al curso", "1 not passed" in lista)

print("\n4) El curso muestra quién lo tiene asignado")
with app.test_client() as c:
    entrar(c, ADMIN)
    html = c.get(f"/admin/courses/{a['curso_id']}").get_data(as_text=True)
    revisar("hay una sección de personas", "People assigned" in html)
    revisar("y está abierta de entrada, no escondida",
            'class="card plegable" open>' in
            html[:html.index("People assigned")][-80:] + "People assigned"
            or 'plegable" open' in html)
    revisar("con el nombre", a["nombre"] in html)
    revisar("su avance", "100%" in html)
    revisar("su nota", "58" in html)
    revisar("y el resumen cuenta a los reprobados", "not passed" in html)

print("\n5) El administrador reinicia el curso")
with app.test_client() as c:
    entrar(c, ADMIN)
    c.post(f"/admin/assignments/{a['id']}/reopen",
           data={"csrf_token": token(c, "/admin/assignments")}, follow_redirects=True)

asg = una("SELECT estado, avance, ciclo FROM asignaciones WHERE id = ?", (a["id"],))
revisar("la persona vuelve a empezar", asg["estado"] == "pendiente" and asg["avance"] == 0)
revisar("y pasa a la vuelta 2", asg["ciclo"] == 2, asg["ciclo"])

print("\n6) Pero el registro NO se pierde")
intentos = todas("SELECT * FROM intentos WHERE asignacion_id = ?", (a["id"],))
revisar("los intentos del examen siguen ahí", len(intentos) == 2, len(intentos))
revisar("marcados con la vuelta vieja", all(i["ciclo"] == 1 for i in intentos))

h = una("SELECT * FROM historial_asignaciones WHERE usuario_id = ? AND curso_id = ?",
        (a["usuario_id"], a["curso_id"]))
revisar("quedó la vuelta cerrada en el historial", h is not None)
if h:
    revisar("dice que la perdió", h["estado"] == "reprobado", h["estado"])
    revisar("con su mejor nota", h["mejor_puntaje"] == 58, h["mejor_puntaje"])
    revisar("cuántas veces presentó", h["intentos"] == 2, h["intentos"])
    revisar("el avance que llevaba", h["avance"] == 100, h["avance"])
    revisar("el título del curso, por si lo borran después",
            h["curso_titulo"] == a["titulo"], h["curso_titulo"])
    revisar("y quién lo reinició", bool(h["cerrado_por"]), h["cerrado_por"])

print("\n7) Y se ve en pantalla")
with app.test_client() as c:
    entrar(c, ADMIN)
    ficha = c.get(f"/admin/users/{a['usuario_id']}").get_data(as_text=True)
    revisar("la ficha muestra la vuelta anterior", "Round 1" in ficha)
    revisar("con el resultado", "Not passed" in ficha)
    revisar("y la mejor nota", "best 58/100" in ficha)
    curso = c.get(f"/admin/courses/{a['curso_id']}").get_data(as_text=True)
    revisar("el curso también la muestra", "Round 1" in curso)

print("\n8) La vuelta nueva empieza limpia")
revisar("la nota de la vuelta en curso está vacía",
        una("SELECT MAX(i.puntaje) AS mejor FROM intentos i"
            " JOIN asignaciones a ON a.id = i.asignacion_id"
            " WHERE i.asignacion_id = ? AND i.ciclo = a.ciclo", (a["id"],))["mejor"] is None)
with app.test_client() as c:
    entrar(c, ADMIN)
    html = c.get("/admin/assignments").get_data(as_text=True)
    revisar("y en Assignments ya no aparece como reprobada",
            "Not started" in html)

print("\n9) El aprendiz vuelve a verlo desde cero")
with app.test_client() as c:
    entrar(c, APRENDIZ)
    # follow_redirects: «/» manda al panel según el rol, no lo pinta.
    panel = c.get("/", follow_redirects=True).get_data(as_text=True)
    revisar("el curso le aparece otra vez", a["titulo"] in panel, a["titulo"])
    revisar("y sin avance", "Not started" in panel)

print("\n10) Dos reinicios dejan dos vueltas")
ejecutar("UPDATE asignaciones SET estado = 'reprobado', avance = 60 WHERE id = ?", (a["id"],))
with app.test_client() as c:
    entrar(c, ADMIN)
    c.post(f"/admin/assignments/{a['id']}/reopen",
           data={"csrf_token": token(c, "/admin/assignments")}, follow_redirects=True)
vueltas = todas("SELECT * FROM historial_asignaciones WHERE usuario_id = ? AND curso_id = ?"
                " ORDER BY ciclo", (a["usuario_id"], a["curso_id"]))
revisar("hay dos vueltas guardadas", len(vueltas) == 2, len(vueltas))
revisar("numeradas 1 y 2", [v["ciclo"] for v in vueltas] == [1, 2],
        [v["ciclo"] for v in vueltas])
revisar("la asignación va por la 3",
        una("SELECT ciclo FROM asignaciones WHERE id = ?", (a["id"],))["ciclo"] == 3)

print("\n11) El historial sobrevive al borrado del curso")
with app.test_client() as c:
    entrar(c, ADMIN)
    c.post(f"/admin/courses/{a['curso_id']}/delete",
           data={"csrf_token": token(c, "/admin/courses")}, follow_redirects=True)
quedan = todas("SELECT * FROM historial_asignaciones WHERE usuario_id = ?", (a["usuario_id"],))
revisar("las vueltas siguen ahí", len(quedan) == 2, len(quedan))
revisar("sin curso al que apuntar", all(v["curso_id"] is None for v in quedan))
revisar("pero conservan el título", all(v["curso_titulo"] == a["titulo"] for v in quedan))

terminar()
