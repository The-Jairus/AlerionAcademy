"""La dirección de una persona, y avisarle a un tercero de lo que se le mandó.

Dos cosas que vienen del uso real. La primera: el correo con el que se dio de
alta a alguien estaba mal, y hasta ahora el único arreglo era borrar la cuenta
y volver a crearla, lo que se llevaba por delante su historial y sus
certificados. La segunda: el jefe quiere saber que el recordatorio ya salió,
para que quede claro que la pelota está en la cancha de su gente.

Lo delicado del reenvío es que el aviso original está escrito en segunda
persona —«tienes capacitación vencida»—, así que mandarlo tal cual haría creer
al jefe que el atrasado es él. Aquí se comprueba que va dentro de un sobre.
"""
import re
import time

from comun import (ADMIN, APRENDIZ, ejecutar, entrar, revisar, terminar,
                   todas, token, una)

import json

import database
import mailer
from app import app


def correos_a(direccion):
    return todas("SELECT * FROM correos WHERE destinatario = ? ORDER BY id DESC",
                 (direccion,))


yo = una("SELECT * FROM usuarios WHERE email = ?", (APRENDIZ[0],))

print("1) Se puede corregir la dirección de una persona")
with app.test_client() as c:
    entrar(c, ADMIN)
    r = c.post(f"/admin/users/{yo['id']}/edit",
               data={"csrf_token": token(c, "/admin/users"), "nombre": yo["nombre"],
                     "email": "James.Carter@FlyAlerion.com", "rol": yo["rol"]},
               follow_redirects=True)
    revisar("la pantalla responde", r.status_code == 200, r.status_code)
    revisar("y dice con qué dirección entra ahora",
            "They now sign in with" in r.get_data(as_text=True))

ahora = una("SELECT * FROM usuarios WHERE id = ?", (yo["id"],))
revisar("quedó guardada", ahora["email"] == "james.carter@flyalerion.com", ahora["email"])
revisar("en minúsculas, aunque se escribiera con mayúsculas",
        ahora["email"] == ahora["email"].lower())

print("\n   y la persona conserva lo suyo")
revisar("sigue siendo el mismo registro", ahora["id"] == yo["id"])
revisar("con sus asignaciones intactas",
        una("SELECT COUNT(*) AS n FROM asignaciones WHERE usuario_id = ?",
            (yo["id"],))["n"] > 0)

print("\n   entra con la nueva y ya no con la vieja")
with app.test_client() as c:
    entrar(c, ("james.carter@flyalerion.com", APRENDIZ[1]))
    revisar("la nueva funciona", c.get("/my-training").status_code == 200)
with app.test_client() as c:
    entrar(c, APRENDIZ)
    revisar("la vieja ya no", c.get("/my-training").status_code in (302, 401, 403))

print("\n2) Queda en la bitácora, con el valor anterior")
# Es un cambio de identidad, no un dato más: sin el valor viejo nadie puede
# reconstruir qué pasó si alguien pregunta dentro de seis meses.
registro = una("SELECT * FROM bitacora WHERE accion = 'usuario.correo' ORDER BY id DESC")
revisar("hay registro", registro is not None)
revisar("y dice de dónde a dónde",
        registro and APRENDIZ[0] in registro["detalle"]
        and "james.carter@flyalerion.com" in registro["detalle"],
        registro["detalle"] if registro else "—")
with app.test_client() as c:
    entrar(c, ADMIN)
    revisar("se lee en el Activity log",
            "changed the sign-in email of" in c.get("/admin/activity").get_data(as_text=True))

print("\n3) Dos cuentas no pueden compartir dirección")
otro = una("SELECT * FROM usuarios WHERE id <> ? AND activo = 1 LIMIT 1", (yo["id"],))
with app.test_client() as c:
    entrar(c, ADMIN)
    r = c.post(f"/admin/users/{otro['id']}/edit",
               data={"csrf_token": token(c, "/admin/users"), "nombre": otro["nombre"],
                     "email": "james.carter@flyalerion.com", "rol": otro["rol"]},
               follow_redirects=True)
    revisar("lo rechaza", "already belongs to" in r.get_data(as_text=True))
revisar("y no lo cambió",
        una("SELECT email FROM usuarios WHERE id = ?", (otro["id"],))["email"] == otro["email"])

print("\n   ni se puede dejar cualquier cosa")
for malo in ("sin-arroba", "@flyalerion.com", "dos arrobas@@x.com"):
    with app.test_client() as c:
        entrar(c, ADMIN)
        r = c.post(f"/admin/users/{otro['id']}/edit",
                   data={"csrf_token": token(c, "/admin/users"), "nombre": otro["nombre"],
                         "email": malo, "rol": otro["rol"]}, follow_redirects=True)
        revisar(f"rechaza «{malo}»", "not a valid email" in r.get_data(as_text=True))

print("\n4) La contraseña nueva va a la dirección NUEVA")
# Si se corrigió el correo justamente porque el viejo no existía, mandar la
# clave al viejo es mandarla a nadie.
ejecutar("DELETE FROM correos")
with app.test_client() as c:
    entrar(c, ADMIN)
    c.post(f"/admin/users/{yo['id']}/edit",
           data={"csrf_token": token(c, "/admin/users"), "nombre": yo["nombre"],
                 "email": "jcarter@flyalerion.com", "rol": yo["rol"],
                 "password": "Nueva1234*", "avisar": "1"}, follow_redirects=True)
time.sleep(1)
revisar("le llegó a la nueva", len(correos_a("jcarter@flyalerion.com")) == 1)
revisar("y no a la anterior", not correos_a("james.carter@flyalerion.com"))

print("\n5) Desde ahora el registro guarda qué decía el correo")
# Sin el cuerpo no se puede contestar «¿qué le llegó exactamente?», que en una
# auditoría es la pregunta, ni reenviarle a un jefe lo que su equipo recibió.
guardado = una("SELECT * FROM correos WHERE destinatario = 'jcarter@flyalerion.com'")
revisar("el cuerpo quedó guardado", bool(guardado["cuerpo_texto"]))
revisar("y es el texto de verdad, no un resumen",
        "password" in (guardado["cuerpo_texto"] or "").lower(),
        (guardado["cuerpo_texto"] or "")[:60])

print("\n6) Reenviar el aviso a un tercero")
ejecutar("DELETE FROM correos")
with app.app_context():
    mailer._registrar("jcarter@flyalerion.com", "Overdue training reminder", "enviado",
                      "Brevo", None,
                      mailer.Mensaje("You have 1 overdue course: Ramp Safety.", ""))
original = una("SELECT * FROM correos ORDER BY id DESC")

with app.test_client() as c:
    entrar(c, ADMIN)
    revisar("la pantalla ofrece reenviar",
            "Forward</summary>" in c.get("/admin/settings").get_data(as_text=True))
    r = c.post(f"/admin/settings/emails/{original['id']}/forward",
               data={"csrf_token": token(c, "/admin/settings"),
                     "para": "boss@flyalerion.com; hr@flyalerion.com",
                     "nota": "Please follow up this week."}, follow_redirects=True)
    revisar("responde bien", "Forwarded to" in r.get_data(as_text=True))
time.sleep(2)

print("\n   el reenvío NO ensucia el registro")
# Un reenvío a tres personas metía tres filas en un registro que ya crece
# solo: doscientas personas asignadas son doscientos correos cada lunes.
revisar("no aparece una fila por cada destinatario",
        not correos_a("boss@flyalerion.com") and not correos_a("hr@flyalerion.com"))
revisar("el registro sigue teniendo un solo correo",
        una("SELECT COUNT(*) AS n FROM correos")["n"] == 1,
        una("SELECT COUNT(*) AS n FROM correos")["n"])

print("\n   queda anotado sobre el correo del que habla")
anotado = una("SELECT * FROM correos WHERE id = ?", (original["id"],))
reenvios = json.loads(anotado["reenvios"] or "[]")
revisar("hay una anotación", len(reenvios) == 1, len(reenvios))
revisar("con los dos destinatarios",
        sorted(reenvios[0]["a"]) == ["boss@flyalerion.com", "hr@flyalerion.com"],
        reenvios[0]["a"])
revisar("y con la fecha", bool(reenvios[0]["cuando"]))

with app.test_client() as c:
    entrar(c, ADMIN)
    pantalla = c.get("/admin/settings").get_data(as_text=True)
revisar("la pantalla lo muestra colgando del correo", "Forwarded to" in pantalla)
revisar("con los destinatarios", "boss@flyalerion.com" in pantalla)
revisar("y no hay asuntos apilados", "FYI · FYI" not in pantalla)

print("\n   y un segundo reenvío se suma al primero, sin crear otra fila")
with app.test_client() as c:
    entrar(c, ADMIN)
    c.post(f"/admin/settings/emails/{original['id']}/forward",
           data={"csrf_token": token(c, "/admin/settings"), "para": "ops@flyalerion.com"},
           follow_redirects=True)
time.sleep(1.5)
reenvios = json.loads(una("SELECT reenvios FROM correos WHERE id = ?",
                          (original["id"],))["reenvios"] or "[]")
revisar("ahora hay dos anotaciones", len(reenvios) == 2, len(reenvios))
revisar("y el registro sigue con un solo correo",
        una("SELECT COUNT(*) AS n FROM correos")["n"] == 1)

print("\n   lo que salió es un sobre, no una copia del original")
# El aviso de vencidos está escrito en segunda persona: reenviado tal cual, el
# jefe cree que el atrasado es él.
with app.app_context():
    sobre = mailer.cuerpo_reenvio(original, {"nombre": "James Carter"},
                                  "Please follow up this week.",
                                  database.obtener_config())
revisar("el asunto avisa de que es algo ajeno",
        mailer.asunto_reenvio(original).startswith("FYI ·"))
revisar("y dice a quién se le escribió",
        "jcarter@flyalerion.com" in mailer.asunto_reenvio(original))
revisar("el cuerpo nombra a la persona, no al que lo recibe",
        "sent the notification below to James Carter" in sobre.texto)
revisar("le dice que él no tiene que hacer nada en la plataforma",
        "no action is needed" in sobre.texto)
revisar("lleva la nota del administrador", "Please follow up this week." in sobre.texto)
revisar("y cita el original, marcado como tal",
        "What they received" in sobre.texto and "Ramp Safety" in sobre.texto)

print("\n   y dice en qué anda esa persona HOY")
# Lo que el jefe realmente quiere saber no son las palabras del aviso sino
# qué le debe su gente. Se calcula al reenviar, así que vale igual para un
# aviso de hace un mes y para los anteriores a que se guardara el texto.
from administrador import _situacion_de  # noqa: E402
with app.app_context():
    quien = una("SELECT id, nombre FROM usuarios WHERE email = ?",
                ("jcarter@flyalerion.com",))
    situacion = _situacion_de(quien)
    con_cursos = mailer.cuerpo_reenvio(original, quien, "", database.obtener_config(),
                                       situacion=situacion)
revisar("trae los cursos de la persona", len(situacion) > 0, len(situacion))
revisar("con su estado", all(f["estado"] for f in situacion))
revisar("y sale en el mensaje", "stands today" in con_cursos.texto)
revisar("con el nombre del curso",
        situacion[0]["curso"] in con_cursos.texto, situacion[0]["curso"])

print("\n   para alguien de fuera de la plataforma, no se inventa nada")
revisar("sin cuenta, sin bloque de situación", _situacion_de(None) == [])

print("\n7) Un correo viejo, sin cuerpo guardado, se reenvía igual")
# Los correos anteriores al cambio no tienen cuerpo. Eso se dice, no se
# disimula: el jefe tiene que saber que no está viendo el texto completo.
ejecutar("INSERT INTO correos (destinatario, asunto, estado, creado_en)"
         " VALUES ('jcarter@flyalerion.com', 'Old notice', 'enviado', ?)",
         (database.ahora(),))
viejo = una("SELECT * FROM correos WHERE asunto = 'Old notice'")
with app.test_client() as c:
    entrar(c, ADMIN)
    r = c.post(f"/admin/settings/emails/{viejo['id']}/forward",
               data={"csrf_token": token(c, "/admin/settings"),
                     "para": "boss@flyalerion.com"}, follow_redirects=True)
    revisar("también se puede reenviar", "Forwarded to" in r.get_data(as_text=True))
time.sleep(1.5)
revisar("y queda anotado en él",
        bool(una("SELECT reenvios FROM correos WHERE id = ?", (viejo["id"],))["reenvios"]))
with app.app_context():
    sobre = mailer.cuerpo_reenvio(viejo, None, "", database.obtener_config())
revisar("el mensaje dice por qué no va el texto",
        "before the platform started keeping" in sobre.texto)

print("\n8) Las direcciones se separan como las escriba quien sea")
from administrador import _direcciones  # noqa: E402
revisar("por comas", _direcciones("a@x.com, b@x.com") == ["a@x.com", "b@x.com"])
revisar("por punto y coma", _direcciones("a@x.com; b@x.com") == ["a@x.com", "b@x.com"])
revisar("por espacios", _direcciones("a@x.com b@x.com") == ["a@x.com", "b@x.com"])
revisar("sin repetir", _direcciones("a@x.com, A@X.com") == ["a@x.com"])

print("\n   y se revisan antes de mandar nada")
ejecutar("DELETE FROM correos WHERE destinatario LIKE '%@x.com'")
antes = una("SELECT COUNT(*) AS n FROM correos")["n"]
with app.test_client() as c:
    entrar(c, ADMIN)
    r = c.post(f"/admin/settings/emails/{original['id']}/forward",
               data={"csrf_token": token(c, "/admin/settings"), "para": "esto-no-es-correo"},
               follow_redirects=True)
    revisar("rechaza una dirección inválida",
            "Not a valid email address" in r.get_data(as_text=True))
    r = c.post(f"/admin/settings/emails/{original['id']}/forward",
               data={"csrf_token": token(c, "/admin/settings"), "para": "   "},
               follow_redirects=True)
    revisar("y el campo vacío", "at least one email address" in r.get_data(as_text=True))
time.sleep(0.5)
revisar("sin mandar nada en ninguno de los dos casos",
        una("SELECT COUNT(*) AS n FROM correos")["n"] == antes)

print("\n9) Queda registrado quién reenvió qué, y a quién")
registro = una("SELECT * FROM bitacora WHERE accion = 'correo.reenviar' ORDER BY id DESC")
revisar("hay registro", registro is not None)
revisar("con los destinatarios",
        registro and "boss@flyalerion.com" in registro["detalle"],
        registro["detalle"] if registro else "—")
with app.test_client() as c:
    entrar(c, ADMIN)
    revisar("y se lee en el Activity log",
            "forwarded a notification sent to"
            in c.get("/admin/activity").get_data(as_text=True))

print("\n10) El registro se recorre por páginas")
# Con doscientas personas asignadas, un solo lunes de recordatorios se come
# una ventana de 25 filas y el correo de la semana pasada deja de existir para
# la pantalla, justo cuando alguien pregunta por él.
ejecutar("DELETE FROM correos")
con = database.conectar()
for i in range(230):
    con.execute("INSERT INTO correos (destinatario, asunto, estado, creado_en)"
                " VALUES (?, ?, 'enviado', ?)",
                (f"p{i}@flyalerion.com", f"Notice {i}", database.ahora()))
con.commit()
con.close()


def mirar(c, consulta=""):
    html = c.get("/admin/settings" + consulta).get_data(as_text=True)
    rango = re.search(r"Showing <strong>(\d+)–(\d+)</strong>\s*of (\d+)", html)
    pagina = re.search(r"Page (\d+) of (\d+)", html)
    return {"html": html,
            "desde": int(rango.group(1)) if rango else None,
            "hasta": int(rango.group(2)) if rango else None,
            "total": int(rango.group(3)) if rango else None,
            "pagina": int(pagina.group(1)) if pagina else 1,
            "paginas": int(pagina.group(2)) if pagina else 1,
            "filas": html.count('<summary class="btn small secondary">Forward</summary>')}


with app.test_client() as c:
    entrar(c, ADMIN)

    v = mirar(c)
    revisar("por defecto enseña 100", v["filas"] == 100, v["filas"])
    revisar("dice cuántos hay en total", v["total"] == 230, v["total"])
    revisar("y en qué tramo va", (v["desde"], v["hasta"]) == (1, 100), (v["desde"], v["hasta"]))
    revisar("con tres páginas", v["paginas"] == 3, v["paginas"])

    v = mirar(c, "?por=25&pagina=3")
    revisar("se puede pedir otro tamaño", v["filas"] == 25, v["filas"])
    revisar("y otra página", (v["desde"], v["hasta"]) == (51, 75), (v["desde"], v["hasta"]))
    revisar("la sección queda abierta al navegar", 'id="correos" open' in v["html"])

    v = mirar(c, "?por=250")
    revisar("el tamaño mayor los trae todos", v["filas"] == 230, v["filas"])
    revisar("y entonces no hay pasos de página", v["paginas"] == 1)

    print("\n   y no se le puede pedir cualquier cosa")
    v = mirar(c, "?por=99999")
    revisar("un tamaño fuera de la lista cae al de siempre", v["filas"] == 100, v["filas"])
    v = mirar(c, "?por=100&pagina=999")
    revisar("pedir una página que no existe da la última", v["pagina"] == 3, v["pagina"])
    revisar("con las filas que queden", v["filas"] == 30, v["filas"])
    v = mirar(c, "?por=abc&pagina=-5")
    revisar("y la basura no rompe nada", v["filas"] == 100 and v["pagina"] == 1,
            f"{v['filas']} filas, página {v['pagina']}")

print("\n   reenviar desde la página 3 devuelve a la página 3")
# Si al reenviar volviera a la primera, con 230 correos habría que buscar
# dónde estaba uno cada vez.
lejano = una("SELECT * FROM correos ORDER BY id DESC LIMIT 1 OFFSET 220")
with app.test_client() as c:
    entrar(c, ADMIN)
    r = c.post(f"/admin/settings/emails/{lejano['id']}/forward",
               data={"csrf_token": token(c, "/admin/settings"),
                     "para": "boss@flyalerion.com", "pagina": "3", "por": "100"})
    revisar("redirige", r.status_code in (302, 303), r.status_code)
    destino = r.headers.get("Location", "")
    revisar("a la misma página", "pagina=3" in destino, destino)
    revisar("con el mismo tamaño", "por=100" in destino, destino)
    revisar("y directo a la sección", destino.endswith("#correos"), destino)

print("\n11) Nada de esto lo puede hacer quien no es administrador")
with app.test_client() as c:
    entrar(c, ("jcarter@flyalerion.com", "Nueva1234*"))
    revisar("el aprendiz no reenvía",
            c.post(f"/admin/settings/emails/{original['id']}/forward",
                   data={"para": "x@y.com"}).status_code in (302, 400, 403))
    revisar("ni cambia correos ajenos",
            c.post(f"/admin/users/{otro['id']}/edit",
                   data={"email": "robado@x.com"}).status_code in (302, 400, 403))

terminar()
