"""El curso partido en dos, y lo que se puede sacar de él.

Overview y Settings eran una sola pantalla con módulos, gente, permisos,
vigencia, certificado y opiniones apilados. Son dos trabajos distintos —mirar
cómo va el curso y cambiar cómo está armado— y juntos obligaban a bajar por
media pantalla de formularios para llegar a una lista de personas.

Lo demás son las dos salidas: el paquete de certificados, que convierte una
tarde de clics en una descarga, y la hoja de cálculo, que contesta la pregunta
que la plataforma no puede contestar sola —a quién le FALTA el curso—, porque
eso se hace restando listas y restar listas es lo que una hoja hace bien.
"""
import csv
import io
import zipfile

from comun import ADMIN, APRENDIZ, ejecutar, entrar, revisar, terminar, todas, una

import certificados as cert
import config
import database
from app import app

curso = una("SELECT * FROM cursos WHERE activo = 1 LIMIT 1")
OVERVIEW = f"/admin/courses/{curso['id']}"
SETTINGS = f"/admin/courses/{curso['id']}/settings"

print("1) Cada pestaña enseña lo suyo, y solo lo suyo")
with app.test_client() as c:
    entrar(c, ADMIN)
    vista = c.get(OVERVIEW)
    revisar("Overview responde", vista.status_code == 200, vista.status_code)
    o = vista.get_data(as_text=True)
    ajustes = c.get(SETTINGS)
    revisar("Settings responde", ajustes.status_code == 200, ajustes.status_code)
    s = ajustes.get_data(as_text=True)

revisar("Overview trae el panel", "Completion rate" in o)
revisar("con la gente asignada", "People assigned" in o)
revisar("y las opiniones", "Learner feedback" in o)
revisar("Overview NO trae el formulario de módulos", "Add module" not in o)
revisar("ni el de vigencia y certificado", "Course details and certificate" not in o)

revisar("Settings trae los módulos", "Add module" in s)
revisar("quién puede editar", "Who can edit this course" in s)
revisar("y la vigencia y el certificado", "Course details and certificate" in s)
revisar("Settings NO repite la lista de personas", "People assigned" not in s)

print("\n   y se puede saltar de una a otra")
for pagina, nombre in ((o, "Overview"), (s, "Settings")):
    revisar(f"{nombre} enlaza a la otra pestaña",
            OVERVIEW in pagina and SETTINGS in pagina)
revisar("Overview se marca como la actual", 'class="actual"' in o)

print("\n2) El panel cuenta lo que hay, no lo que había")
gente = todas("SELECT * FROM asignaciones WHERE curso_id = ?", (curso["id"],))
assert gente, "la base sembrada necesita asignaciones en este curso"
ejecutar("UPDATE asignaciones SET estado = 'aprobado', avance = 100, completado_en = ?"
         " WHERE id = ?", (database.ahora(), gente[0]["id"]))
if len(gente) > 1:
    ejecutar("UPDATE asignaciones SET estado = 'reprobado', avance = 100 WHERE id = ?",
             (gente[1]["id"],))

from administrador import _gente_del_curso, _panorama_curso  # noqa: E402

with app.app_context():
    _, cuenta = _gente_del_curso(curso["id"])
    panel = _panorama_curso(curso["id"], cuenta)

esperada = round(100 * cuenta["aprobados"] / cuenta["total"], 1)
revisar("la tasa es completados sobre asignados", panel["tasa"] == esperada,
        f"{panel['tasa']} vs {esperada}")
con_gente = sum(1 for clave in ("aprobados", "en_curso", "sin_empezar", "reprobados")
                if cuenta[clave])
revisar("hay un tramo de anillo por cada estado con gente",
        len(panel["tramos"]) == con_gente, f"{len(panel['tramos'])} vs {con_gente}")
revisar("y ninguno vacío", all(t["cuantos"] for t in panel["tramos"]))
revisar("los tramos llenan el arco sin huecos",
        abs(sum(t["largo"] for t in panel["tramos"]) - panel["arco"]) < 0.5,
        sum(t["largo"] for t in panel["tramos"]))
revisar("cada tramo empieza donde acabó el anterior",
        all(abs(panel["tramos"][i]["desde"]
                - (panel["tramos"][i - 1]["desde"] + panel["tramos"][i - 1]["largo"])) < 0.5
            for i in range(1, len(panel["tramos"]))))
revisar("la actividad trae doce semanas", len(panel["actividad"]["filas"]) == 12,
        len(panel["actividad"]["filas"]))

print("\n   un curso sin nadie no divide por cero")
ejecutar("INSERT INTO cursos (titulo, activo, vigencia_meses, horas, creado_en)"
         " VALUES ('Curso Vacío', 1, 12, 1, ?)", (database.ahora(),))
vacio = una("SELECT * FROM cursos WHERE titulo = 'Curso Vacío'")
with app.app_context():
    _, sin_nadie = _gente_del_curso(vacio["id"])
    panel_vacio = _panorama_curso(vacio["id"], sin_nadie)
revisar("la tasa es cero", panel_vacio["tasa"] == 0.0, panel_vacio["tasa"])
revisar("y no hay tramos", panel_vacio["tramos"] == [])
with app.test_client() as c:
    entrar(c, ADMIN)
    revisar("la pantalla abre igual",
            c.get(f"/admin/courses/{vacio['id']}").status_code == 200)

print("\n3) Filtrar la lista de personas")
import re  # noqa: E402


def mirar(c, consulta=""):
    html = c.get(OVERVIEW + consulta).get_data(as_text=True)
    cabecera = re.search(r"Showing <strong>(\d+)</strong> of (\d+)", html)
    return {"html": html,
            "visibles": int(cabecera.group(1)) if cabecera else None,
            "de": int(cabecera.group(2)) if cabecera else None,
            "vacio": "Nobody matches that filter" in html}


quien = una("SELECT u.nombre, u.email FROM asignaciones a JOIN usuarios u ON u.id = a.usuario_id"
            " WHERE a.curso_id = ? LIMIT 1", (curso["id"],))
with app.test_client() as c:
    entrar(c, ADMIN)
    sin_filtro = mirar(c)
    revisar("sin filtro no se anuncia ningún recorte", sin_filtro["visibles"] is None)

    por_nombre = mirar(c, f"?q={quien['nombre'].split()[0]}")
    revisar("buscar por nombre recorta la lista",
            por_nombre["visibles"] == 1, por_nombre["visibles"])
    revisar("y dice sobre cuántos", por_nombre["de"] == cuenta["total"], por_nombre["de"])
    revisar("la persona buscada está", quien["nombre"] in por_nombre["html"])

    revisar("buscar por correo también funciona",
            mirar(c, f"?q={quien['email']}")["visibles"] == 1)

    aprobados = mirar(c, "?estado=aprobado")
    revisar("filtrar por estado da los aprobados",
            aprobados["visibles"] == cuenta["aprobados"], aprobados["visibles"])
    reprobados = mirar(c, "?estado=reprobado")
    revisar("y por no aprobados",
            reprobados["visibles"] == cuenta["reprobados"], reprobados["visibles"])

    print("\n   el panel de arriba NO se mueve con el filtro")
    # Si el anillo cambiara, dejaría de decir cómo va el curso y pasaría a
    # decir cómo va lo que uno está mirando: se leería 100% donde hay 25%.
    anillo = r'class="anillo-cifra">([\d.]+)%'
    tasa = re.search(anillo, sin_filtro["html"])
    tasa_filtrada = re.search(anillo, aprobados["html"])
    revisar("la tasa es la misma con y sin filtro",
            tasa and tasa_filtrada and tasa.group(1) == tasa_filtrada.group(1),
            f"{tasa.group(1) if tasa else '?'} vs "
            f"{tasa_filtrada.group(1) if tasa_filtrada else '?'}")
    revisar("y se avisa de que las cifras cubren el curso entero",
            "still cover the whole course" in aprobados["html"])

    print("\n   por fecha límite")
    limites = [f["fecha_limite"][:10] for f in todas(
        "SELECT fecha_limite FROM asignaciones WHERE curso_id = ?"
        " AND fecha_limite IS NOT NULL", (curso["id"],))]
    if limites:
        revisar("desde una fecha posterior a todas, no queda nadie",
                mirar(c, "?desde=2099-01-01")["vacio"])
        revisar("desde una anterior, quedan todos",
                mirar(c, "?desde=2000-01-01")["visibles"] == len(limites),
                mirar(c, "?desde=2000-01-01")["visibles"])
        revisar("y hasta una anterior a todas, nadie",
                mirar(c, "?hasta=2000-01-01")["vacio"])
    else:
        print("  (nadie tiene fecha límite en la base sembrada, se omite)")

    print("\n   cuando no queda nadie, lo dice y ofrece volver")
    nadie = mirar(c, "?q=noexistenadieasi")
    revisar("avisa", nadie["vacio"])
    revisar("y ofrece limpiar el filtro", "Clear it" in nadie["html"])

    print("\n   el filtro viaja en la dirección, así que se puede compartir")
    revisar("los valores vuelven puestos en el formulario",
            'value="zzz"' in c.get(OVERVIEW + "?q=zzz").get_data(as_text=True))
    revisar("y el estado elegido queda seleccionado",
            'value="aprobado" selected' in aprobados["html"]
            or 'value="aprobado"  selected' in aprobados["html"])

print("\n4) Descargar todos los certificados de un curso")
# Con cien personas, bajarlos de a uno es una tarde entera y un error humano
# garantizado.
con = database.conectar()
ajustes_app = database.obtener_config(con)
con.close()
emitidos = []
for persona in todas("SELECT * FROM usuarios WHERE rol = 'learner' LIMIT 3"):
    codigo = cert.nuevo_codigo()
    with app.app_context():
        cert.generar(persona, curso, 95, codigo, ajustes_app)
    ejecutar("INSERT INTO certificados (codigo, usuario_id, curso_id, curso_titulo, puntaje,"
             " archivo, origen, emitido_en) VALUES (?, ?, ?, ?, 95, ?, 'plataforma', ?)",
             (codigo, persona["id"], curso["id"], curso["titulo"], f"{codigo}.pdf",
              database.ahora()))
    emitidos.append((persona["nombre"], codigo))

with app.test_client() as c:
    entrar(c, ADMIN)
    r = c.get(f"{OVERVIEW}/certificates.zip")
    revisar("responde un archivo", r.status_code == 200, r.status_code)
    revisar("y se baja, no se abre", "attachment" in r.headers.get("Content-Disposition", ""))
    paquete = zipfile.ZipFile(io.BytesIO(r.data))

dentro = paquete.namelist()
revisar("trae un PDF por certificado",
        sum(1 for n in dentro if n.endswith(".pdf")) == len(emitidos),
        sum(1 for n in dentro if n.endswith(".pdf")))
revisar("con el nombre de la persona en el archivo, no solo el código",
        all(any(nombre.split()[0] in n for n in dentro) for nombre, _ in emitidos))
revisar("los PDF no vienen vacíos",
        all(paquete.getinfo(n).file_size > 1000 for n in dentro if n.endswith(".pdf")))

print("\n   y un índice, porque cien PDF sueltos no se cruzan con nada")
revisar("el paquete trae índice", "index.csv" in dentro)
indice = list(csv.reader(io.StringIO(paquete.read("index.csv").decode("utf-8-sig"))))
revisar("con cabecera y una fila por certificado", len(indice) == len(emitidos) + 1,
        len(indice))
revisar("y el código de cada uno",
        all(any(codigo in fila for fila in indice) for _, codigo in emitidos))

print("\n   un certificado anulado NO entra en el paquete")
# Un anulado no es evidencia de nada; colarlo en una auditoría es peor que
# no entregarlo.
ejecutar("UPDATE certificados SET anulado_en = ?, anulado_por = 'prueba' WHERE codigo = ?",
         (database.ahora(), emitidos[0][1]))
with app.test_client() as c:
    entrar(c, ADMIN)
    paquete = zipfile.ZipFile(io.BytesIO(c.get(f"{OVERVIEW}/certificates.zip").data))
revisar("queda fuera", not any(emitidos[0][1] in n for n in paquete.namelist()))
revisar("y los demás siguen", sum(1 for n in paquete.namelist()
                                  if n.endswith(".pdf")) == len(emitidos) - 1)

print("\n   un curso sin certificados lo dice, no baja un ZIP vacío")
with app.test_client() as c:
    entrar(c, ADMIN)
    r = c.get(f"/admin/courses/{vacio['id']}/certificates.zip", follow_redirects=True)
    revisar("avisa", "no certificates to download" in r.get_data(as_text=True))

print("\n   el expediente de una persona: lo mismo, mirado desde el otro lado")
# En una auditoría no preguntan por un curso, preguntan por alguien.
quien = una("SELECT u.* FROM usuarios u JOIN certificados ce ON ce.usuario_id = u.id"
            " WHERE ce.anulado_en IS NULL LIMIT 1")
with app.test_client() as c:
    entrar(c, ADMIN)
    r = c.get(f"/admin/users/{quien['id']}/certificates.zip")
    revisar("responde un archivo", r.status_code == 200, r.status_code)
    suyos = zipfile.ZipFile(io.BytesIO(r.data))
mios = una("SELECT COUNT(*) AS n FROM certificados WHERE usuario_id = ?"
           " AND anulado_en IS NULL", (quien["id"],))["n"]
revisar("trae todos los suyos",
        sum(1 for n in suyos.namelist() if n.endswith(".pdf")) == mios, mios)
revisar("y solo los suyos",
        all(quien["nombre"].split()[0] in n for n in suyos.namelist() if n.endswith(".pdf")))
indice_suyo = list(csv.reader(io.StringIO(suyos.read("index.csv").decode("utf-8-sig"))))
revisar("el índice dice de qué curso es cada uno", "Course" in indice_suyo[0])
revisar("la ficha de la persona ofrece la descarga",
        f"/admin/users/{quien['id']}/certificates.zip" in
        c.get(f"/admin/users/{quien['id']}").get_data(as_text=True))

print("\n   y a quien no tiene ninguno se le dice, no se le baja un ZIP vacío")
sin_nada = una("SELECT * FROM usuarios WHERE id NOT IN"
               " (SELECT usuario_id FROM certificados) AND activo = 1 LIMIT 1")
if sin_nada:
    with app.test_client() as c:
        entrar(c, ADMIN)
        r = c.get(f"/admin/users/{sin_nada['id']}/certificates.zip", follow_redirects=True)
        revisar("avisa", "no certificates to download" in r.get_data(as_text=True))
else:
    print("  (todos tienen certificado en la base sembrada, se omite)")

print("\n5) La hoja de cálculo: quién tiene qué y hasta cuándo")
with app.test_client() as c:
    entrar(c, ADMIN)
    r = c.get("/admin/export/training.csv")
    revisar("el CSV sale", r.status_code == 200, r.status_code)
    texto = r.get_data(as_text=True)
    excel = c.get("/admin/export/training.xlsx")
    revisar("el Excel también", excel.status_code == 200, excel.status_code)

filas = list(csv.reader(io.StringIO(texto.lstrip("\ufeff"))))
cabecera = filas[0]
revisar("lleva el correo, para poder cruzar con la nómina", "Email" in cabecera)
revisar("el curso", "Course" in cabecera)
revisar("el vencimiento", "Expires" in cabecera)
revisar("y cuántos días faltan, ya calculados", "Days to expiry" in cabecera)
revisar("una fila por persona y curso",
        len(filas) - 1 == una("SELECT COUNT(*) AS n FROM asignaciones a"
                              " JOIN usuarios u ON u.id = a.usuario_id"
                              " JOIN cursos c ON c.id = a.curso_id"
                              " WHERE u.activo = 1 AND c.activo = 1")["n"],
        len(filas) - 1)
revisar("el estado de cumplimiento va en su columna", "Compliance" in cabecera)

print("\n   el CSV lo abre Excel sin romper los acentos")
# Sin BOM, Excel en Windows parte los nombres con tilde.
revisar("empieza con BOM", texto.startswith("\ufeff"))

print("\n   el Excel es un Excel de verdad, no un CSV renombrado")
libro = zipfile.ZipFile(io.BytesIO(excel.data))
revisar("tiene la forma de un xlsx", "xl/workbook.xml" in libro.namelist())

print("\n   y por curso sale solo ese curso")
with app.test_client() as c:
    entrar(c, ADMIN)
    solo = list(csv.reader(io.StringIO(
        c.get(f"{OVERVIEW}/export.csv").get_data(as_text=True).lstrip("\ufeff"))))
columna = solo[0].index("Course")
revisar("no se cuela otro curso",
        {f[columna] for f in solo[1:]} == {curso["titulo"]},
        {f[columna] for f in solo[1:]})

print("\n6) Nada de esto lo ve quien no debe")
with app.test_client() as c:
    entrar(c, APRENDIZ)
    for ruta in (OVERVIEW, SETTINGS, f"{OVERVIEW}/export.csv",
                 f"{OVERVIEW}/certificates.zip", "/admin/export/training.csv"):
        revisar(f"el aprendiz no entra a {ruta.split('/')[-1]}",
                c.get(ruta).status_code in (302, 403))

print("\n7) Queda registrado quién se llevó los datos")
# Una descarga que saca de la plataforma los nombres y los correos de todo el
# personal no puede ser invisible.
registro = una("SELECT * FROM bitacora WHERE accion = 'datos.exportar' ORDER BY id DESC")
revisar("la exportación queda anotada", registro is not None)
revisar("con cuántas filas se llevó",
        registro and "rows" in (registro["detalle"] or ""),
        registro["detalle"] if registro else "—")
revisar("y la descarga de certificados también",
        una("SELECT * FROM bitacora WHERE accion = 'certificado.exportar'") is not None)

terminar()
