"""El envío de lanzamiento: una contraseña nueva para quien nunca ha entrado.

Lo que decide el diseño de todo esto es que **las contraseñas no se pueden
leer**: la plataforma guarda un hash, no la clave. Así que «mándale a cada
quien su usuario y su contraseña» no es consultar un dato, es poner una
contraseña nueva. Y poner una contraseña nueva a quien ya está usando la
plataforma lo echa de su propia cuenta el día del estreno.

De ahí la regla que se comprueba aquí antes que ninguna otra: a quien ya entró
no se le toca la clave.
"""
import subprocess
import sys

from comun import ejecutar, revisar, terminar, todas, una

import database
import lanzamiento
from app import app
from auth import hash_password
from werkzeug.security import check_password_hash

RAIZ = "/home/claude/plataforma_capacitacion"


def correr(*argumentos, escribe=None):
    return subprocess.run([sys.executable, "lanzamiento.py", *argumentos],
                          cwd=RAIZ, input=escribe, capture_output=True, text=True)


def hash_de(email):
    return una("SELECT password_hash FROM usuarios WHERE email = ?", (email,))["password_hash"]


print("1) La contraseña temporal se puede dictar por teléfono")
# La mitad de las llamadas a soporte el día de un lanzamiento son por una
# clave mal leída, no por un fallo del sistema.
claves = [lanzamiento.clave_nueva() for _ in range(300)]
revisar("tiene diez caracteres", all(len(c) == 10 for c in claves))
revisar("sin caracteres que se confundan al leerlos",
        not any(set(c) & set("O0lI1") for c in claves),
        next((c for c in claves if set(c) & set("O0lI1")), "ninguna"))
revisar("siempre lleva un dígito", all(any(x.isdigit() for x in c) for c in claves))
revisar("y un símbolo", all(any(x in "!@#$%*" for x in c) for c in claves))
revisar("y nunca se repite", len(set(claves)) == len(claves))

print("\n2) Nadie recibe nada en una prueba en seco")
ejecutar("DELETE FROM correos")
ejecutar("DELETE FROM bitacora WHERE accion = 'usuario.lanzamiento'")
antes = {u["email"]: u["password_hash"] for u in todas("SELECT email, password_hash FROM usuarios")}
salida = correr("--probar", "--incluir-admins")
revisar("termina bien", salida.returncode == 0, salida.stderr[-200:])
revisar("dice que fue una prueba", "no se envió nada" in salida.stdout)
revisar("no mandó ningún correo", una("SELECT COUNT(*) AS n FROM correos")["n"] == 0)
revisar("y no tocó ninguna contraseña",
        all(hash_de(e) == h for e, h in antes.items()))

print("\n3) A quien ya entró NO se le cambia la contraseña")
# Es la regla que protege a quien más ha usado la plataforma, empezando por
# los administradores.
veterano = una("SELECT * FROM usuarios WHERE rol = 'admin' LIMIT 1")
novato = una("SELECT * FROM usuarios WHERE rol = 'learner' LIMIT 1")
ejecutar("UPDATE usuarios SET password_hash = ?, ultimo_ingreso = ? WHERE id = ?",
         (hash_password("MiClavePropia9*"), database.ahora(), veterano["id"]))
ejecutar("UPDATE usuarios SET ultimo_ingreso = NULL WHERE id = ?", (novato["id"],))
hash_veterano = hash_de(veterano["email"])
hash_novato = hash_de(novato["email"])

salida = correr("--enviar", "--incluir-admins", "--pausa", "0", escribe="ENVIAR\n")
revisar("el envío termina bien", salida.returncode == 0, salida.stdout[-300:] + salida.stderr[-200:])

revisar("al que ya entró no se le tocó la clave",
        hash_de(veterano["email"]) == hash_veterano)
revisar("y su clave de siempre le sigue sirviendo",
        check_password_hash(hash_de(veterano["email"]), "MiClavePropia9*"))
revisar("al que nunca entró sí se le puso una nueva",
        hash_de(novato["email"]) != hash_novato)

print("\n   y a los dos les llegó su correo")
revisar("al veterano", una("SELECT COUNT(*) AS n FROM correos WHERE destinatario = ?",
                           (veterano["email"],))["n"] == 1)
revisar("al novato", una("SELECT COUNT(*) AS n FROM correos WHERE destinatario = ?",
                         (novato["email"],))["n"] == 1)

print("\n   pero dicen cosas distintas")
cuerpo_veterano = una("SELECT cuerpo_texto FROM correos WHERE destinatario = ?",
                      (veterano["email"],))["cuerpo_texto"] or ""
cuerpo_novato = una("SELECT cuerpo_texto FROM correos WHERE destinatario = ?",
                    (novato["email"],))["cuerpo_texto"] or ""
revisar("al veterano no se le manda ninguna contraseña",
        "Temporary password" not in cuerpo_veterano)
revisar("se le dice que la suya sigue valiendo",
        "the one you already use" in cuerpo_veterano)
revisar("al novato sí se le manda la temporal",
        "Temporary password" in cuerpo_novato)
revisar("y se le avisa de que tendrá que poner la suya",
        "set your own password" in cuerpo_novato.lower())

print("\n   la clave que se le mandó al novato es la que de verdad abre")
# Si el correo dijera una y la base guardara otra, el estreno se convierte en
# doscientas llamadas a soporte.
linea = [l for l in cuerpo_novato.split("\n") if "Temporary password" in l][0]
enviada = linea.split(":", 1)[1].strip()
revisar("entra con ella", check_password_hash(hash_de(novato["email"]), enviada), enviada)
with app.test_client() as c:
    import re
    pagina = c.get("/login").get_data(as_text=True)
    ficha = re.search(r'name="csrf_token" value="([^"]+)"', pagina).group(1)
    r = c.post("/login", data={"email": novato["email"], "password": enviada,
                               "csrf_token": ficha}, follow_redirects=True)
    revisar("y la plataforma lo deja pasar de verdad",
            "Sign out" in r.get_data(as_text=True))

print("\n   y al entrar con ella, la plataforma le exige poner la suya")
# Una clave temporal que nadie cambia deja de ser temporal, y mientras viva,
# cualquiera con ese correo delante puede entrar como su dueño y hacerle el
# curso. En una plataforma que emite certificados a nombre de alguien, eso es
# exactamente lo que no puede pasar.
revisar("queda marcada como prestada",
        una("SELECT debe_cambiar_clave FROM usuarios WHERE id = ?",
            (novato["id"],))["debe_cambiar_clave"] == 1)
revisar("y al veterano no se le exige nada",
        una("SELECT debe_cambiar_clave FROM usuarios WHERE id = ?",
            (veterano["id"],))["debe_cambiar_clave"] == 0)

with app.test_client() as c:
    import re
    ficha = re.search(r'name="csrf_token" value="([^"]+)"',
                      c.get("/login").get_data(as_text=True)).group(1)
    r = c.post("/login", data={"email": novato["email"], "password": enviada,
                               "csrf_token": ficha}, follow_redirects=True)
    revisar("lo lleva derecho a poner su contraseña",
            "Set your password" in r.get_data(as_text=True))
    for ruta in ("/my-training", "/account"):
        revisar(f"y no lo deja pasar a {ruta}",
                c.get(ruta).headers.get("Location", "").endswith("/set-password"),
                c.get(ruta).headers.get("Location"))

    ficha = re.search(r'name="csrf_token" value="([^"]+)"',
                      c.get("/set-password").get_data(as_text=True)).group(1)
    r = c.post("/change-password",
               data={"csrf_token": ficha, "actual": enviada, "nueva": enviada},
               follow_redirects=True)
    revisar("no vale poner la misma de nuevo", "has to be different" in r.get_data(as_text=True))
    r = c.post("/change-password",
               data={"csrf_token": ficha, "actual": enviada, "nueva": "LaMiaDeVerdad1"},
               follow_redirects=True)
    revisar("con una propia, entra", "Welcome to the platform" in r.get_data(as_text=True))
    revisar("y ya puede usar la plataforma", c.get("/my-training").status_code == 200)

revisar("la marca queda limpia",
        una("SELECT debe_cambiar_clave FROM usuarios WHERE id = ?",
            (novato["id"],))["debe_cambiar_clave"] == 0)

print("\n4) Correrlo dos veces no le escribe dos veces a nadie")
# Si se cae la red a mitad del envío hay que poder relanzarlo sin spamear a
# los que ya recibieron.
cuantos = una("SELECT COUNT(*) AS n FROM correos")["n"]
salida = correr("--probar", "--incluir-admins")
revisar("la segunda vez no queda nadie", "0 persona(s) recibirán" in salida.stdout)
revisar("y dice por qué", "saltada(s)" in salida.stdout)
correr("--enviar", "--incluir-admins", "--pausa", "0", escribe="ENVIAR\n")
revisar("no salió ni un correo más",
        una("SELECT COUNT(*) AS n FROM correos")["n"] == cuantos, cuantos)

print("\n5) El envío no se dispara sin confirmar a mano")
ejecutar("DELETE FROM bitacora WHERE accion = 'usuario.lanzamiento'")
ejecutar("DELETE FROM correos")
salida = correr("--enviar", "--pausa", "0", escribe="si\n")
revisar("un «sí» no basta", "Cancelado" in salida.stdout)
revisar("y no mandó nada", una("SELECT COUNT(*) AS n FROM correos")["n"] == 0)
salida = correr("--enviar", "--pausa", "0", escribe="")
revisar("sin terminal tampoco se dispara", "Cancelado" in salida.stdout)
revisar("sigue sin mandar nada", una("SELECT COUNT(*) AS n FROM correos")["n"] == 0)

print("\n6) Se puede ensayar con una sola persona")
salida = correr("--probar", "--solo", novato["email"], "--incluir-admins")
revisar("sale una sola", "1 persona(s) recibirán" in salida.stdout, salida.stdout[:200])
revisar("y es la pedida", novato["email"] in salida.stdout)

print("\n7) Con el aviso apagado no sale nada")
ejecutar("UPDATE configuracion SET valor = '0' WHERE clave = 'email_bienvenida'")
salida = correr("--probar")
revisar("se niega", salida.returncode == 1, salida.returncode)
revisar("y explica por qué", "APAGADO en Settings" in salida.stdout)
ejecutar("UPDATE configuracion SET valor = '1' WHERE clave = 'email_bienvenida'")

print("\n8) --reiniciar-a-todos avisa de lo que va a hacer")
salida = correr("--probar", "--incluir-admins", "--otra-vez", "--reiniciar-a-todos")
revisar("advierte que también toca a los que ya entraron",
        "incluidos los administradores" in salida.stdout)
revisar("y que quedarán fuera de su cuenta",
        "fuera de su" in salida.stdout)

terminar()
