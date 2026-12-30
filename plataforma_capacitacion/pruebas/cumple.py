"""Cumplimiento: estar al día no es lo mismo que haber aprobado.

(El archivo se llama `cumple` y no `cumplimiento` a propósito: con el mismo
nombre que el módulo que prueba, un `import cumplimiento` desde esta carpeta
podría cargar la prueba en vez del módulo.)

El panel contaba aprobados, y por eso mentía. Quien aprobó hace catorce meses
un curso con vigencia de doce está tan fuera de norma como quien nunca lo hizo,
pero aparecía en la columna verde. Lo que se comprueba aquí es que cada caso
cae donde debe, y sobre todo ese: el aprobado que ya caducó.
"""
from datetime import date, timedelta

from comun import ADMIN, ejecutar, entrar, revisar, terminar, todas, una

import cumplimiento
import database
from database import ahora, sumar_meses
from app import app

HOY = database.hoy_local()


def dia(delta):
    return (date.fromisoformat(HOY) + timedelta(days=delta)).isoformat()


def curso(titulo, vigencia=12, one_time=0):
    ejecutar("INSERT INTO cursos (titulo, activo, vigencia_meses, one_time, horas, creado_en)"
             " VALUES (?, 1, ?, ?, 1, ?)", (titulo, vigencia, one_time, ahora()))
    return una("SELECT * FROM cursos WHERE titulo = ?", (titulo,))["id"]


def persona(nombre):
    email = nombre.lower().replace(" ", ".") + "@flyalerion.com"
    ejecutar("INSERT INTO usuarios (nombre, email, password_hash, rol, activo, creado_en)"
             " VALUES (?, ?, 'x', 'learner', 1, ?)", (nombre, email, ahora()))
    return una("SELECT * FROM usuarios WHERE email = ?", (email,))["id"]


def asignar(usuario_id, curso_id, estado="pendiente", avance=0, limite=None,
            completado=None, certificado_en=None):
    ejecutar("INSERT INTO asignaciones (usuario_id, curso_id, asignado_en, fecha_limite,"
             " avance, estado, completado_en) VALUES (?, ?, ?, ?, ?, ?, ?)",
             (usuario_id, curso_id, ahora(), limite, avance, estado, completado))
    if certificado_en:
        ejecutar("INSERT INTO certificados (codigo, usuario_id, curso_id, curso_titulo,"
                 " puntaje, archivo, origen, emitido_en)"
                 " VALUES (?, ?, ?, '', 100, 'x.pdf', 'plataforma', ?)",
                 (f"ALR-T-{usuario_id}-{curso_id}", usuario_id, curso_id, certificado_en))


# Base limpia de asignaciones: las sembradas estorban para contar.
ejecutar("DELETE FROM certificados")
ejecutar("DELETE FROM asignaciones")

anual = curso("Recurrent Ground Training", vigencia=12)
unica = curso("Company Induction", one_time=1)

print("1) Cada situación cae en su estado")

# El caso que no existía: aprobó hace 14 meses un curso que vale 12.
caducado = persona("Expired Pilot")
asignar(caducado, anual, estado="aprobado", avance=100,
        completado=sumar_meses(HOY, -14), certificado_en=sumar_meses(HOY, -14))

# Aprobó hace 11 meses y medio: todavía vale, pero ya hay que convocarlo.
pronto = persona("Expiring Mechanic")
asignar(pronto, anual, estado="aprobado", avance=100,
        completado=sumar_meses(HOY, -12), certificado_en=dia(-345))

# Aprobó hace dos meses: tranquilo.
aldia = persona("Current Dispatcher")
asignar(aldia, anual, estado="aprobado", avance=100,
        completado=sumar_meses(HOY, -2), certificado_en=sumar_meses(HOY, -2))

# No aprobó y se le pasó la fecha.
atrasado = persona("Late Rampie")
asignar(atrasado, anual, limite=dia(-9), avance=20)

# Empezó, va a tiempo.
andando = persona("Working Agent")
asignar(andando, anual, limite=dia(10), avance=45)

# Asignado, ni lo ha abierto, pero aún le queda plazo.
quieto = persona("New Hire")
asignar(quieto, anual, limite=dia(20), avance=0)

# Un curso one time aprobado hace años: no caduca nunca.
veterano = persona("Old Timer")
asignar(veterano, unica, estado="aprobado", avance=100,
        completado=sumar_meses(HOY, -60), certificado_en=sumar_meses(HOY, -60))


def estado(usuario_id):
    fila = una(cumplimiento.CONSULTA + " AND u.id = ?", (usuario_id,))
    return cumplimiento.estado_de(fila, HOY)


esperado = [
    (caducado, "vencido_recurrente", "aprobó hace 14 meses un curso que vale 12"),
    (pronto, "por_vencer", "le quedan menos de 30 días de vigencia"),
    (aldia, "vigente", "aprobó hace dos meses"),
    (atrasado, "atrasado", "no aprobó y la fecha ya pasó"),
    (andando, "en_curso", "empezó y va a tiempo"),
    (quieto, "sin_iniciar", "asignado y sin tocar, pero a tiempo"),
    (veterano, "vigente", "one time no caduca nunca"),
]
for usuario_id, debe, porque in esperado:
    visto = estado(usuario_id)["cumple_estado"]
    revisar(porque, visto == debe, f"{visto} (se esperaba {debe})")

print("\n2) El vencido sabe desde cuándo, y el que está por vencer hasta cuándo")
v = estado(caducado)
revisar("el vencido trae su fecha de caducidad", bool(v["vence_en"]), v["vence_en"])
revisar("y cuántos días lleva fuera de norma", v["dias"] and v["dias"] > 0, v["dias"])
p = estado(pronto)
revisar("el que está por vencer dice cuántos días le quedan",
        0 <= p["dias"] <= cumplimiento.AVISO_DIAS, p["dias"])
revisar("y no pasa del aviso", p["dias"] <= cumplimiento.AVISO_DIAS)

print("\n3) La tasa de cumplimiento cuenta vigentes y por vencer")
from administrador import consultar as _c  # noqa: E402

with app.app_context():
    cuadro = cumplimiento.panorama(_c, hoy=HOY)
revisar("las siete asignaciones están contadas", cuadro["total"] == 7, cuadro["total"])
# vigente(2) + por_vencer(1) = 3 de 7
revisar("la tasa son 3 de 7", cuadro["tasa"] == 42.9, cuadro["tasa"])
revisar("dos en falta: el caducado y el atrasado", cuadro["en_falta"] == 2, cuadro["en_falta"])
revisar("y son dos personas distintas", cuadro["personas_en_falta"] == 2,
        cuadro["personas_en_falta"])

print("\n   lo urgente va primero")
revisar("el primero de la lista es el vencido",
        cuadro["atencion"][0]["cumple_estado"] == "vencido_recurrente",
        cuadro["atencion"][0]["cumple_estado"])
revisar("y el atrasado va después",
        cuadro["atencion"][1]["cumple_estado"] == "atrasado")

print("\n4) Un curso aprobado por todos pero caducado NO sale al 100%")
# Esta es la mentira que se está corrigiendo: contar aprobados daba 100%.
aprobados = sum(1 for u, _, _ in esperado if estado(u)["estado"] == "aprobado")
revisar("hay 4 aprobados de 7", aprobados == 4, aprobados)
revisar("pero el cumplimiento NO es 4 de 7", cuadro["tasa"] != 57.1, cuadro["tasa"])

print("\n5) El reparto por curso ordena por lo que peor está")
cursos = {c["nombre"]: c for c in cuadro["por_curso"]}
revisar("el curso anual aparece", "Recurrent Ground Training" in cursos)
revisar("con sus seis asignaciones", cursos["Recurrent Ground Training"]["total"] == 6,
        cursos["Recurrent Ground Training"]["total"])
revisar("y dos de ellas en falta", cursos["Recurrent Ground Training"]["en_falta"] == 2)
revisar("el curso con gente en falta va primero",
        cuadro["por_curso"][0]["nombre"] == "Recurrent Ground Training")

print("\n6) Por grupo, quien está en dos áreas cuenta en las dos")
ejecutar("INSERT INTO grupos (nombre, creado_en) VALUES ('Ramp', ?)", (ahora(),))
ejecutar("INSERT INTO grupos (nombre, creado_en) VALUES ('Maintenance', ?)", (ahora(),))
rampa = una("SELECT id FROM grupos WHERE nombre = 'Ramp'")["id"]
mantto = una("SELECT id FROM grupos WHERE nombre = 'Maintenance'")["id"]
for grupo_id in (rampa, mantto):
    ejecutar("INSERT INTO usuario_grupos (usuario_id, grupo_id) VALUES (?, ?)",
             (caducado, grupo_id))
with app.app_context():
    cuadro = cumplimiento.panorama(_c, hoy=HOY)
grupos = {g["nombre"]: g for g in cuadro["por_grupo"]}
revisar("Ramp tiene a alguien en falta", grupos["Ramp"]["en_falta"] == 1)
revisar("y Maintenance también, porque es la misma persona",
        grupos["Maintenance"]["en_falta"] == 1)

print("\n7) La pantalla lo muestra")
with app.test_client() as c:
    entrar(c, ADMIN)
    r = c.get("/admin/")
    revisar("el panel responde", r.status_code == 200, r.status_code)
    html = r.get_data(as_text=True)
revisar("se ve la tasa de cumplimiento", "42.9" in html)
revisar("aparece el que está fuera de norma", "Expired Pilot" in html)
revisar("con su etiqueta", "Expired</span>" in html)
revisar("y el que está por vencer, en su lista", "Expiring Mechanic" in html)
revisar("se ve el reparto por curso", "Recurrent Ground Training" in html)
revisar("y el reparto por área", "Maintenance" in html)
revisar("no se le dice 'aprobados' a lo que no está al día",
        "Completed</span>" not in html)

print("\n8) Un instructor solo ve lo suyo")
instructor = una("SELECT * FROM usuarios WHERE rol = 'instructor' AND activo = 1")
if instructor:
    ejecutar("UPDATE cursos SET creado_por = ? WHERE id = ?", (instructor["id"], unica))
    with app.test_client() as c:
        entrar(c, (instructor["email"], "Course123*"))
        html = c.get("/admin/").get_data(as_text=True)
    revisar("ve su curso", "Company Induction" in html)
    revisar("y no el ajeno", "Recurrent Ground Training" not in html)
else:
    print("  (no hay instructor en la base sembrada, se omite)")

terminar()
