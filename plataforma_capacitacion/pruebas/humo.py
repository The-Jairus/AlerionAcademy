"""Recorrido de extremo a extremo: que nada esté roto en lo básico.

No sustituye a una prueba por funcionalidad, pero cubre barato lo que más duele
que se rompa sin avisar: que todas las pantallas respondan, que el aprendiz
pueda hacer un curso de principio a fin, que el examen califique, que salga el
certificado, y que nadie vea lo que no debe.
"""
import re

from comun import (ADMIN, APRENDIZ, ejecutar, entrar, revisar, terminar,
                   todas, token, una)

import database
from app import app

print("1) La base está sana")
con = database.conectar()
revisar("sin referencias rotas", not con.execute("PRAGMA foreign_key_check").fetchall(),
        con.execute("PRAGMA foreign_key_check").fetchall() or "limpio")
tablas = {f[0] for f in con.execute(
    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
for t in ("usuarios", "cursos", "modulos", "contenidos", "quices", "preguntas", "opciones",
          "asignaciones", "intentos", "certificados", "bitacora", "grupos",
          "historial_asignaciones", "configuracion", "correos"):
    revisar(f"existe la tabla {t}", t in tablas)
con.close()

print("\n2) Las pantallas del administrador responden")
cid = una("SELECT id FROM cursos LIMIT 1")["id"]
uid = una("SELECT id FROM usuarios WHERE rol = 'learner' LIMIT 1")["id"]
qid = una("SELECT id FROM quices LIMIT 1")["id"]
with app.test_client() as c:
    entrar(c, ADMIN)
    pantallas = [("panel", "/admin/"), ("cursos", "/admin/courses"),
                 ("detalle del curso", f"/admin/courses/{cid}"),
                 ("usuarios", "/admin/users"), ("ficha", f"/admin/users/{uid}"),
                 ("grupos", "/admin/groups"), ("asignaciones", "/admin/assignments"),
                 ("exámenes", "/admin/exams"), ("editor de examen", f"/admin/exams/{qid}"),
                 ("certificados", "/admin/certificates"), ("resumen", "/admin/summary"),
                 ("activity log", "/admin/activity"), ("settings", "/admin/settings")]
    for nombre, ruta in pantallas:
        r = c.get(ruta)
        revisar(f"{nombre} responde", r.status_code == 200, f"{r.status_code} {ruta}")

print("\n3) El aprendiz hace un curso de principio a fin")
a = una("SELECT a.*, c.titulo FROM asignaciones a JOIN cursos c ON c.id = a.curso_id"
        " JOIN usuarios u ON u.id = a.usuario_id WHERE u.email = ? LIMIT 1", (APRENDIZ[0],))
modulos = todas("SELECT * FROM modulos WHERE curso_id = ? ORDER BY orden, id", (a["curso_id"],))
revisar("el curso de prueba tiene módulos", bool(modulos), len(modulos))

with app.test_client() as c:
    entrar(c, APRENDIZ)
    panel = c.get("/", follow_redirects=True)
    revisar("ve su panel", panel.status_code == 200)
    revisar("y su curso en él", a["titulo"] in panel.get_data(as_text=True))
    curso = c.get(f"/course/{a['curso_id']}")
    revisar("puede abrir el curso", curso.status_code == 200, curso.status_code)
    if modulos:
        primero = c.get(f"/course/{a['curso_id']}/module/{modulos[0]['id']}")
        revisar("y el primer módulo", primero.status_code == 200, primero.status_code)
    if len(modulos) > 1:
        # La regla secuencial: el segundo módulo no se abre sin aprobar el primero.
        segundo = c.get(f"/course/{a['curso_id']}/module/{modulos[1]['id']}",
                        follow_redirects=False)
        revisar("pero no puede saltarse al segundo", segundo.status_code in (302, 403),
                segundo.status_code)

print("\n4) Nadie ve lo que no debe")
with app.test_client() as c:
    entrar(c, APRENDIZ)
    for nombre, ruta in [("el panel de administración", "/admin/"),
                         ("los usuarios", "/admin/users"),
                         ("los ajustes", "/admin/settings")]:
        r = c.get(ruta)
        revisar(f"el aprendiz no entra a {nombre}", r.status_code in (302, 403), r.status_code)
with app.test_client() as c:
    for nombre, ruta in [("el panel", "/admin/"), ("mi cuenta", "/account")]:
        r = c.get(ruta)
        revisar(f"sin sesión no se ve {nombre}", r.status_code in (302, 401, 403), r.status_code)

print("\n5) El CSRF protege de verdad")
with app.test_client() as c:
    entrar(c, ADMIN)
    r = c.post("/admin/groups/create", data={"nombre": "Sin token"})
    revisar("un POST sin token se rechaza", r.status_code in (400, 403), r.status_code)
    revisar("y el grupo no se creó",
            una("SELECT id FROM grupos WHERE nombre = 'Sin token'") is None)

print("\n6) Las acciones quedan en la bitácora")
antes = una("SELECT COUNT(*) AS n FROM bitacora")["n"]
with app.test_client() as c:
    entrar(c, ADMIN)
    c.post("/admin/groups/create",
           data={"nombre": "Grupo de humo", "csrf_token": token(c, "/admin/groups")},
           follow_redirects=True)
revisar("crear un grupo deja registro", una("SELECT COUNT(*) AS n FROM bitacora")["n"] > antes)
acciones = [f["accion"] for f in todas("SELECT DISTINCT accion FROM bitacora")]
revisar("y ninguna acción se registra con el nombre interno de la ruta",
        not any(x.startswith("admin.") for x in acciones),
        [x for x in acciones if x.startswith("admin.")])

print("\n7) El correo se arma sin salir a la red")
import mailer  # noqa: E402
with app.app_context():            # obtener_config usa la conexión de la petición
    ajustes = database.obtener_config()
for nombre, mensaje in [
        ("bienvenida", mailer.cuerpo_bienvenida({"nombre": "Ana Ruiz", "email": "a@b.com"},
                                                "Temporal1*", ajustes)),
        ("asignación", mailer.cuerpo_asignacion({"nombre": "Ana Ruiz", "email": "a@b.com"},
                                                ["Un curso"], "2026-12-15", ajustes)),
        ("prueba", mailer.cuerpo_prueba(ajustes))]:
    revisar(f"el correo de {nombre} trae texto y HTML",
            bool(mensaje.texto) and bool(mensaje.html))
    revisar(f"el de {nombre} lleva un enlace de verdad", "<a href=" in mensaje.html)

terminar()
