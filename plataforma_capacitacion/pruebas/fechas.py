"""Todas las fechas se escriben Mmm/dd/yyyy, con el mes en inglés.

El mes en letras no es un capricho de estilo. En números, 03/04/2026 dice el 3
de abril para media Europa y el 4 de marzo para Estados Unidos, y aquí las
fechas deciden si alguien llegó tarde a una capacitación obligatoria o si un
certificado seguía vigente. Tiene que decir lo mismo en la pantalla, en el
correo y en el PDF, sin depender del idioma del servidor ni del país de quien
lo lee.
"""
import re
from datetime import datetime, timezone

from comun import ADMIN, APRENDIZ, entrar, revisar, terminar, una

import certificados as cert
import database
import mailer
from app import app

FORMATO = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)/\d{2}/\d{4}\b")
# Lo que NO puede quedar: una fecha enteramente en números.
EN_NUMEROS = re.compile(r"\b\d{1,2}/\d{1,2}/\d{4}\b")

print("1) El formateador")
casos = [("2026-11-30", "Nov/30/2026"),
         ("2026-01-05", "Jan/05/2026"),
         ("2026-03-04T15:22:01+00:00", "Mar/04/2026"),
         ("2026-12-31T23:59:59+00:00", "Dec/31/2026")]
for crudo, esperado in casos:
    revisar(f"{crudo} -> {esperado}", database.fecha_texto(crudo) == esperado,
            database.fecha_texto(crudo))
revisar("una fecha vacía no inventa un día", database.fecha_texto("") == "—")
revisar("ni None", database.fecha_texto(None) == "—")
revisar("lo que no entiende lo deja como está",
        database.fecha_texto("sin fecha") == "sin fecha")
revisar("acepta un datetime", database.fecha_texto(datetime(2026, 7, 4)) == "Jul/04/2026")

print("\n2) Los meses salen de la aplicación, no del idioma del servidor")
revisar("hay doce", len(database.MESES) == 12)
revisar("están en inglés y abreviados a tres letras",
        database.MESES[0] == "Jan" and database.MESES[11] == "Dec"
        and all(len(m) == 3 for m in database.MESES))
fuente = (database.Path(__file__).resolve().parent.parent / "database.py").read_text(encoding="utf-8") \
    if hasattr(database, "Path") else open(database.__file__, encoding="utf-8").read()
revisar("fecha_texto no usa %b, que depende del sistema operativo",
        "%b" not in fuente.split("def fecha_texto")[1].split("def ")[0])

print("\n3) En las pantallas")
con = database.conectar()
con.execute("UPDATE asignaciones SET fecha_limite = '2026-03-04'")
con.commit()
uid = con.execute("SELECT id FROM usuarios WHERE rol = 'learner' LIMIT 1").fetchone()[0]
cid = con.execute("SELECT id FROM cursos LIMIT 1").fetchone()[0]
con.close()

with app.test_client() as c:
    entrar(c, ADMIN)
    for nombre, ruta in [("assignments", "/admin/assignments"),
                         ("ficha de la persona", f"/admin/users/{uid}"),
                         ("detalle del curso", f"/admin/courses/{cid}"),
                         ("panel", "/admin/"),
                         ("certificados", "/admin/certificates"),
                         ("activity log", "/admin/activity")]:
        html = c.get(ruta).get_data(as_text=True)
        # El cuerpo sin los campos de formulario: un <input type="date"> tiene
        # que seguir llevando la fecha ISO, que es lo que el navegador entiende.
        visible = re.sub(r"<input[^>]*>", "", html)
        revisar(f"{nombre}: ninguna fecha en números",
                not EN_NUMEROS.search(visible),
                (EN_NUMEROS.search(visible) or [""])[0] if EN_NUMEROS.search(visible) else "")
    html = c.get("/admin/assignments").get_data(as_text=True)
    revisar("y la fecha límite se ve con el mes en letras", "Mar/04/2026" in html)

with app.test_client() as c:
    entrar(c, APRENDIZ)
    for nombre, ruta in [("panel del aprendiz", "/"), ("mi cuenta", "/account")]:
        visible = re.sub(r"<input[^>]*>", "", c.get(ruta).get_data(as_text=True))
        revisar(f"{nombre}: ninguna fecha en números", not EN_NUMEROS.search(visible))

print("\n4) En los campos de formulario sigue el formato que entiende el navegador")
with app.test_client() as c:
    entrar(c, ADMIN)
    html = c.get("/admin/assignments").get_data(as_text=True)
    campos = re.findall(r'<input[^>]*type="date"[^>]*>', html)
    revisar("hay un campo de fecha", bool(campos))
    revisar("y ninguno trae el formato de pantalla",
            not any(FORMATO.search(campo) for campo in campos))

print("\n5) En los correos")
ajustes = {"org_name": "Alerion Aviation", "org_short": "Alerion",
           "org_area": "Training", "admin_email": "training@flyalerion.com",
           "site_url": "https://alerionacademy.com"}
asignacion = mailer.cuerpo_asignacion({"nombre": "Jairo Quintero", "email": "j@x.com"},
                                      ["OSHAs"], "2026-03-04", ajustes)
revisar("el correo de curso asignado, en texto", "Mar/04/2026" in asignacion.texto)
revisar("y en HTML", "Mar/04/2026" in asignacion.html)
revisar("sin dejar la fecha cruda", "2026-03-04" not in asignacion.texto)


class Fila(dict):
    pass


vencidos = mailer.cuerpo_vencidos(
    {"nombre": "Jairo Quintero", "email": "j@x.com"},
    [Fila(curso="OSHAs", fecha_limite="2026-03-04", dias=9, avance=0.0)], ajustes)
revisar("el recordatorio de vencidos, en texto", "Mar/04/2026" in vencidos.texto)
revisar("y en HTML", "Mar/04/2026" in vencidos.html)
revisar("sin dejar la fecha cruda", "2026-03-04" not in vencidos.html)

print("\n6) En el PDF del certificado")
with app.app_context():
    ruta = cert.generar({"nombre": "James Carter", "email": "j@x.com"},
                        {"titulo": "Ramp Safety", "horas": 4, "vigencia_meses": 12,
                         "one_time": 0, "cert_tipo": "unsigned"},
                        92, "ALR-TEST-FECHA", database.obtener_config(),
                        emitido_en="2026-03-04T12:00:00+00:00",
                        completado_en="2026-03-04T12:00:00+00:00")
try:
    from pypdf import PdfReader
    texto = "\n".join(p.extract_text() or "" for p in PdfReader(str(ruta)).pages)
    revisar("la fecha de emisión va con el mes en letras", bool(FORMATO.search(texto)),
            (FORMATO.search(texto) or [""])[0] if FORMATO.search(texto) else "no aparece")
    revisar("y ninguna queda en números", not EN_NUMEROS.search(texto),
            (EN_NUMEROS.search(texto) or [""])[0] if EN_NUMEROS.search(texto) else "")
except ImportError:
    print("  (sin pypdf, no se lee el PDF)")
ruta.unlink(missing_ok=True)

terminar()
