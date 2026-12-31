"""Correo de bienvenida a todo el personal, para el día del lanzamiento.

    python lanzamiento.py --probar     # dice a quién le escribiría, sin enviar
    python lanzamiento.py --enviar     # envía de verdad

LO PRIMERO, PORQUE CAMBIA LO QUE ESTE SCRIPT PUEDE HACER: **las contraseñas no
se pueden leer.** La plataforma no las guarda, guarda un hash —una huella de
la que no se puede volver atrás—, que es la razón por la que ni un
administrador ni quien tenga el servidor pueden ver la clave de nadie. Así que
«mandarle a cada quien su usuario y su contraseña» no es consultar un dato: es
**poner una contraseña nueva** y mandar esa.

De ahí sale la regla más importante de este script:

    por defecto NO le toca la contraseña a quien ya entró alguna vez.

Quien ya entró puso su propia clave, o al menos ya sabe cuál es. Reiniciársela
el día del lanzamiento sería echar de su cuenta a la gente que más ha ayudado
a montar esto, y a los administradores los primeros. A esas personas se les
manda un correo de bienvenida sin contraseña, que les dice que la suya sigue
siendo la de siempre. Con `--reiniciar-a-todos` se fuerza lo contrario, y el
script lo avisa en grande antes de hacerlo.

El envío es lento a propósito: una pausa entre correos. Doscientos mensajes
idénticos saliendo del mismo dominio en diez segundos es exactamente el patrón
que los filtros de correo leen como spam, y el precio de equivocarse aquí es
que el dominio quede marcado justo el día del estreno.

Se puede correr dos veces sin miedo: lleva registro de a quién ya le escribió
y lo salta. Si a mitad del envío se cae la red, se vuelve a lanzar y sigue
donde iba.
"""
import argparse
import secrets
import string
import sys
import time

import database
import mailer
from auth import hash_password
from database import ahora, conectar

# Entre correo y correo. Con doscientas personas son unos tres minutos y medio
# en total: nada, comparado con que el dominio acabe en una lista negra.
PAUSA = 1.0

# Marca en la bitácora. Sirve para no escribirle dos veces a la misma persona
# si el script se corre otra vez.
ACCION = "usuario.lanzamiento"


def clave_nueva() -> str:
    """Una contraseña temporal legible por teléfono.

    Sin caracteres que se confundan al dictarla o al copiarla de un papel:
    ni O ni 0, ni l ni 1 ni I. La mitad de las llamadas a soporte el día de un
    lanzamiento son por una clave mal leída, no por un fallo del sistema.
    """
    letras = "ABCDEFGHJKMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz"
    digitos = "23456789"
    cuerpo = [secrets.choice(letras) for _ in range(6)]
    cuerpo += [secrets.choice(digitos) for _ in range(3)]
    cuerpo.append(secrets.choice("!@#$%*"))
    secrets.SystemRandom().shuffle(cuerpo)
    return "".join(cuerpo)


def destinatarios(con, incluir_admins: bool, solo: str | None):
    filtro = "" if incluir_admins else " AND rol = 'learner'"
    parametros = ()
    if solo:
        filtro += " AND email = ?"
        parametros = (solo.strip().lower(),)
    return con.execute(
        "SELECT id, nombre, email, rol, ultimo_ingreso FROM usuarios"
        " WHERE activo = 1" + filtro + " ORDER BY nombre", parametros).fetchall()


def ya_le_escribimos(con, usuario_id: int) -> bool:
    return con.execute("SELECT 1 FROM bitacora WHERE accion = ? AND objeto_id = ? LIMIT 1",
                       (ACCION, usuario_id)).fetchone() is not None


def _anotar(con, usuario, detalle):
    con.execute(
        "INSERT INTO bitacora (usuario_id, usuario_nombre, accion, objeto, objeto_id,"
        " detalle, creado_en) VALUES (NULL, 'launch script', ?, ?, ?, ?, ?)",
        (ACCION, usuario["nombre"], usuario["id"], detalle, ahora()))
    con.commit()


def main() -> int:
    opciones = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    grupo = opciones.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--probar", action="store_true",
                       help="enseña a quién le escribiría, sin enviar nada")
    grupo.add_argument("--enviar", action="store_true", help="envía de verdad")
    opciones.add_argument("--incluir-admins", action="store_true",
                          help="también a instructores y administradores")
    opciones.add_argument("--reiniciar-a-todos", action="store_true",
                          help="pone contraseña nueva incluso a quien ya entró")
    opciones.add_argument("--otra-vez", action="store_true",
                          help="no salta a quien ya recibió el correo de lanzamiento")
    opciones.add_argument("--solo", metavar="CORREO",
                          help="una sola persona: para probar con uno mismo primero")
    opciones.add_argument("--pausa", type=float, default=PAUSA,
                          help=f"segundos entre correos (por defecto {PAUSA})")
    args = opciones.parse_args()

    con = conectar()
    ajustes = database.obtener_config(con)

    if not mailer.activo(ajustes, "email_bienvenida"):
        print("El correo de bienvenida está APAGADO en Settings.")
        print("Enciéndelo antes de correr esto, o no sale nada.")
        return 1

    gente = destinatarios(con, args.incluir_admins, args.solo)
    if not gente:
        print("No hay nadie a quien escribirle con ese filtro.")
        return 1

    cola, saltados = [], []
    for persona in gente:
        if not args.otra_vez and ya_le_escribimos(con, persona["id"]):
            saltados.append((persona, "ya recibió el correo de lanzamiento"))
            continue
        # La decisión que importa: a quien ya entró no se le toca la clave.
        reinicia = args.reiniciar_a_todos or not persona["ultimo_ingreso"]
        cola.append((persona, reinicia))

    nuevos = sum(1 for _, r in cola if r)
    print(f"\n{'PRUEBA EN SECO' if args.probar else 'ENVÍO REAL'}")
    print(f"  {len(cola)} persona(s) recibirán el correo")
    print(f"    · {nuevos} con contraseña nueva (nunca han entrado)")
    print(f"    · {len(cola) - nuevos} sin tocarles la contraseña (ya han entrado)")
    if saltados:
        print(f"  {len(saltados)} saltada(s) porque ya recibieron el de lanzamiento")
    if args.reiniciar_a_todos:
        print("\n  ⚠  --reiniciar-a-todos: se le cambia la contraseña TAMBIÉN a quien")
        print("     ya entró, incluidos los administradores. Quedarán fuera de su")
        print("     cuenta hasta que lean el correo.")
    tiempo = len(cola) * args.pausa
    print(f"  Tardará unos {int(tiempo // 60)} min {int(tiempo % 60)} s"
          f" (pausa de {args.pausa}s entre correos, para no parecer spam)\n")

    for persona, reinicia in cola[:60]:
        marca = "clave nueva" if reinicia else "sin tocar la clave"
        print(f"    {persona['email']:<40} {persona['rol']:<11} {marca}")
    if len(cola) > 60:
        print(f"    … y {len(cola) - 60} más")

    if args.probar:
        print("\nEsto fue una prueba: no se envió nada ni se cambió ninguna contraseña.")
        return 0

    # Una confirmación escrita a mano. Este script le cambia la contraseña a
    # gente real y le escribe a toda la empresa: un Enter de más no puede ser
    # suficiente para dispararlo.
    print("Escribe ENVIAR (en mayúsculas) para continuar, o cualquier otra cosa para salir.")
    try:
        if input("> ").strip() != "ENVIAR":
            print("Cancelado. No se envió nada.")
            return 1
    except EOFError:
        print("\nSin terminal para confirmar. Cancelado por seguridad.")
        return 1

    enviados = fallidos = 0
    for numero, (persona, reinicia) in enumerate(cola, start=1):
        clave = None
        if reinicia:
            clave = clave_nueva()
            # Se marca para que la plataforma le exija cambiarla al entrar:
            # una clave que viajó por correo no puede quedarse puesta.
            con.execute("UPDATE usuarios SET password_hash = ?, debe_cambiar_clave = 1"
                        " WHERE id = ?", (hash_password(clave), persona["id"]))
            con.commit()
        try:
            # En primer plano: si se manda en hilos, el script termina antes
            # que los envíos y nadie sabe cuáles salieron.
            mailer.enviar(ajustes, persona["email"],
                          "Welcome to Alerion Academy",
                          mailer.cuerpo_bienvenida(persona, clave, ajustes),
                          en_segundo_plano=False)
            _anotar(con, persona, "with a new password" if reinicia
                    else "welcome only, password untouched")
            enviados += 1
            print(f"  [{numero}/{len(cola)}] enviado a {persona['email']}")
        except Exception as fallo:                       # noqa: BLE001
            # Un buzón que rebota no puede parar el lanzamiento entero. Se
            # anota y se sigue; al final se listan los que fallaron.
            fallidos += 1
            print(f"  [{numero}/{len(cola)}] FALLÓ {persona['email']}: {fallo}")
        if numero < len(cola):
            time.sleep(args.pausa)

    print(f"\nListo: {enviados} enviado(s), {fallidos} fallido(s).")
    if fallidos:
        print("Los fallidos NO quedaron marcados: vuelve a correr el script y los reintenta.")
    print("Settings → Recent emails tiene el registro de todo lo que salió.")
    con.close()
    return 0 if not fallidos else 1


if __name__ == "__main__":
    sys.exit(main())
