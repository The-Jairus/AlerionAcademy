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
import time

from comun import (ADMIN, APRENDIZ, ejecutar, entrar, revisar, terminar,
                   todas, token, una)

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

revisar("le llegó al jefe", len(correos_a("boss@flyalerion.com")) == 1)
revisar("y a recursos humanos", len(correos_a("hr@flyalerion.com")) == 1)

enviado = correos_a("boss@flyalerion.com")[0]
texto = enviado["cuerpo_texto"] or ""
print("\n   y va dentro de un sobre, no como copia del original")
revisar("el asunto deja claro que es un aviso de algo ajeno",
        enviado["asunto"].startswith("FYI ·"), enviado["asunto"])
revisar("el asunto dice a quién se le escribió",
        "jcarter@flyalerion.com" in enviado["asunto"])
revisar("el cuerpo nombra a la persona, no al que lo recibe",
        "sent the notification below to James Carter" in texto)
revisar("y le dice que él no tiene que hacer nada en la plataforma",
        "no action is needed" in texto)
revisar("lleva la nota que escribió el administrador",
        "Please follow up this week." in texto)
revisar("cita el texto original, marcado como tal",
        "What they received" in texto and "Ramp Safety" in texto)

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
ultimo = correos_a("boss@flyalerion.com")[0]
revisar("y dice por qué no va el texto",
        "before the platform started keeping" in (ultimo["cuerpo_texto"] or ""))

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

print("\n10) Nada de esto lo puede hacer quien no es administrador")
with app.test_client() as c:
    entrar(c, ("jcarter@flyalerion.com", "Nueva1234*"))
    revisar("el aprendiz no reenvía",
            c.post(f"/admin/settings/emails/{original['id']}/forward",
                   data={"para": "x@y.com"}).status_code in (302, 400, 403))
    revisar("ni cambia correos ajenos",
            c.post(f"/admin/users/{otro['id']}/edit",
                   data={"email": "robado@x.com"}).status_code in (302, 400, 403))

terminar()
