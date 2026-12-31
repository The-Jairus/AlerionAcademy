"""Vista de administrador: usuarios, cursos, asignaciones, quices y reportes."""
from datetime import date, datetime, timedelta, timezone

from flask import (Blueprint, Response, abort, flash, redirect, render_template,
                   request, send_file, url_for)

import csv
import io
import json
import re
import unicodedata
import zipfile

import config
import cumplimiento
import mailer
import media
import certificados as cert
from auth import (admin_requerido, es_admin, hash_password, instructor_requerido,
                  puede_editar_curso, registrar, usuario_actual)
from database import (ahora, consultar, db, ejecutar, en_zona, fecha_texto,
                      guardar_config, hoy_local, obtener_config, sumar_meses,
                      zona_horaria)

bp = Blueprint("admin", __name__, url_prefix="/admin")

# Zonas donde opera o puede operar la organización. Lista corta a propósito:
# un desplegable con las 600 de la base de datos no ayuda a nadie.
ZONAS_HORARIAS = [
    "America/Bogota", "America/New_York", "America/Chicago", "America/Denver",
    "America/Los_Angeles", "America/Mexico_City", "America/Panama", "America/Lima",
    "America/Santiago", "America/Sao_Paulo", "America/Argentina/Buenos_Aires",
    "Europe/Madrid", "Europe/London", "UTC",
]

ESTADOS = {
    "pendiente": "Not started",
    "en_progreso": "In progress",
    "reprobado": "Not passed",
    "aprobado": "Completed",
}


def _volver(destino):
    return redirect(url_for(destino))


# --------------------------------------------------------------------------- bitácora
def _tocar_curso(curso_id):
    """Marca quién modificó el curso y cuándo."""
    yo = usuario_actual()
    ejecutar("UPDATE cursos SET actualizado_en = ?, actualizado_por = ? WHERE id = ?",
             (ahora(), yo["id"] if yo else None, curso_id))


# --------------------------------------------------------------------------- permisos
def _mis_cursos_sql(alias="c"):
    """Filtro SQL: el admin ve todos los cursos; el instructor solo los suyos.

    Devuelve (fragmento, parámetros) para pegar después de un WHERE.
    """
    yo = usuario_actual()
    if es_admin(yo):
        return "", ()
    return (f" AND ({alias}.creado_por = ? OR EXISTS (SELECT 1 FROM curso_instructores ci"
            f"   WHERE ci.curso_id = {alias}.id AND ci.usuario_id = ?))"), (yo["id"], yo["id"])


def _curso_editable(curso_id):
    """Carga el curso y corta el paso si el usuario no puede editarlo."""
    curso = consultar("SELECT c.*, c.id AS curso_id FROM cursos c WHERE c.id = ?",
                      (curso_id,), uno=True)
    if curso is None:
        abort(404)
    if not puede_editar_curso(curso):
        abort(403)
    return curso


def _modulo_editable(modulo_id):
    """Igual que _curso_editable, pero partiendo de un módulo."""
    modulo = consultar(
        "SELECT m.*, c.titulo AS curso, c.creado_por FROM modulos m"
        " JOIN cursos c ON c.id = m.curso_id WHERE m.id = ?", (modulo_id,), uno=True)
    if modulo is None:
        abort(404)
    if not puede_editar_curso(modulo):
        abort(403)
    return modulo


def _datos_certificado(curso=None):
    """Lee del formulario el tipo de certificado y la firma (punto 3)."""
    firmado = request.form.get("cert_tipo") == "signed"
    datos = {
        "cert_tipo": "signed" if firmado else "unsigned",
        "firma_nombre": (request.form.get("firma_nombre") or "").strip() if firmado else "",
        "firma_cargo": (request.form.get("firma_cargo") or "").strip() if firmado else "",
        "firma_archivo": (curso["firma_archivo"] if curso else None) or "",
    }
    imagen = request.files.get("firma_imagen")
    if firmado and imagen is not None and imagen.filename:
        nuevo = media.guardar_firma(imagen)          # puede lanzar ErrorMaterial
        media.eliminar_firma(datos["firma_archivo"])
        datos["firma_archivo"] = nuevo
    elif not firmado:
        media.eliminar_firma(datos["firma_archivo"])
        datos["firma_archivo"] = ""
    return datos


def _datos_vigencia(curso=None):
    """Lee validez y la casilla one time (punto 6)."""
    one_time = 1 if request.form.get("one_time") else 0
    if one_time:
        return 0, 1                       # sin vencimiento
    por_defecto = curso["vigencia_meses"] if curso else 12
    try:
        meses = int(request.form.get("vigencia_meses") or por_defecto or 12)
    except ValueError:
        meses = por_defecto or 12
    return max(1, min(600, meses)), 0


# --------------------------------------------------------------------------- panel
@bp.route("/")
@instructor_requerido
def panel():
    yo = usuario_actual()
    mis_cursos = consultar(
        "SELECT a.*, c.titulo, c.tipo_material FROM asignaciones a"
        " JOIN cursos c ON c.id = a.curso_id"
        " WHERE a.usuario_id = ? AND a.estado <> 'aprobado' AND c.activo = 1"
        " ORDER BY a.fecha_limite IS NULL, a.fecha_limite", (yo["id"],))
    # El instructor ve las cifras de los cursos que diseñó; el admin, las de todos.
    filtro, parametros = _mis_cursos_sql()
    # Cumplimiento, no conteo. Un curso aprobado hace catorce meses con vigencia
    # de doce no cumple, y contándolo como «aprobado» el panel decía que todo
    # estaba bien mientras la gente andaba fuera de norma.
    cuadro = cumplimiento.panorama(consultar, filtro, parametros, hoy=hoy_local(),
                                   grupos=es_admin(yo))
    usuarios_activos = consultar(
        "SELECT COUNT(*) AS n FROM usuarios WHERE activo = 1", uno=True)["n"]
    cursos_activos = consultar(
        "SELECT COUNT(*) AS n FROM cursos c WHERE c.activo = 1" + filtro,
        parametros, uno=True)["n"]
    ultimos = consultar(
        # LEFT JOIN y COALESCE en todas las consultas de certificados: si el
        # curso se borró, la fila sigue ahí con curso_id en NULL y el título
        # guardado. Con un JOIN normal esos certificados desaparecerían de las
        # pantallas aunque la fila exista, que es casi tan malo como borrarlos.
        "SELECT ce.*, u.nombre AS usuario, COALESCE(c.titulo, ce.curso_titulo) AS titulo"
        " FROM certificados ce"
        " JOIN usuarios u ON u.id = ce.usuario_id LEFT JOIN cursos c ON c.id = ce.curso_id"
        " WHERE ce.anulado_en IS NULL" + filtro
        + " ORDER BY ce.emitido_en DESC LIMIT 6", parametros)
    return render_template("admin/panel.html", mis_cursos=mis_cursos, cuadro=cuadro,
                           usuarios_activos=usuarios_activos, cursos_activos=cursos_activos,
                           ultimos=ultimos)


# --------------------------------------------------------------------------- usuarios
@bp.route("/users")
@admin_requerido
def usuarios():
    busqueda = (request.args.get("q") or "").strip()
    grupo = (request.args.get("grupo") or "").strip()
    origen = (request.args.get("origen") or "").strip()   # interno | externo
    sql = ("SELECT u.*, (SELECT COUNT(*) FROM asignaciones a WHERE a.usuario_id = u.id)"
           " AS cursos,"
           " (SELECT GROUP_CONCAT(g.nombre, ', ') FROM usuario_grupos ug"
           "    JOIN grupos g ON g.id = ug.grupo_id"
           "   WHERE ug.usuario_id = u.id ORDER BY g.nombre) AS grupos"
           " FROM usuarios u WHERE 1 = 1")
    parametros = []
    if busqueda:
        # El proveedor entra en la búsqueda: "¿a quién tengo de Aerolimpieza?"
        sql += (" AND (u.nombre LIKE ? OR u.email LIKE ? OR IFNULL(u.proveedor,'') LIKE ?)")
        parametros += [f"%{busqueda}%"] * 3
    if grupo.isdigit():
        sql += (" AND EXISTS (SELECT 1 FROM usuario_grupos ug WHERE ug.usuario_id = u.id"
                "             AND ug.grupo_id = ?)")
        parametros.append(int(grupo))
    elif grupo == "sin":
        sql += " AND NOT EXISTS (SELECT 1 FROM usuario_grupos ug WHERE ug.usuario_id = u.id)"
    if origen in ("interno", "externo"):
        sql += " AND u.externo = ?"
        parametros.append(1 if origen == "externo" else 0)
    sql += " ORDER BY u.activo DESC, u.nombre"
    return render_template("admin/usuarios.html",
                           usuarios=consultar(sql, tuple(parametros)),
                           q=busqueda, grupo=grupo, origen=origen, roles=config.ROLES,
                           grupos=_grupos_con_cuenta(), proveedores=_proveedores(),
                           # Para marcar las casillas del formulario de edición.
                           pertenencia=_pertenencia())


@bp.post("/users/create")
@admin_requerido
def crear_usuario():
    nombre = (request.form.get("nombre") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    clave = request.form.get("password") or ""
    if not nombre or not email or len(clave) < 8:
        flash("Name, email and a password of at least 8 characters are required.", "error")
        return _volver("admin.usuarios")
    if consultar("SELECT id FROM usuarios WHERE email = ?", (email,), uno=True):
        flash(f"A user with the email {email} already exists.", "error")
        return _volver("admin.usuarios")
    externo, proveedor = _origen_del_formulario()
    # debe_cambiar_clave = 1: la primera contraseña la escribió un
    # administrador y viajó por correo, así que no puede quedarse puesta.
    nuevo = ejecutar("INSERT INTO usuarios (nombre, email, cargo, password_hash, rol,"
                     " activo, externo, proveedor, debe_cambiar_clave, creado_en)"
                     " VALUES (?, ?, ?, ?, ?, 1, ?, ?, 1, ?)",
                     (nombre, email, (request.form.get("cargo") or "").strip(),
                      hash_password(clave), _rol_del_formulario(), externo, proveedor, ahora()))
    _guardar_grupos(nuevo, request.form.getlist("grupo_id"))

    # La contraseña va en el correo porque es temporal: el mensaje le pide a la
    # persona cambiarla en cuanto entre.
    ajustes = obtener_config()
    if request.form.get("bienvenida") and mailer.activo(ajustes, "email_bienvenida"):
        mailer.enviar(ajustes, email, mailer.asunto_bienvenida(ajustes),
                      mailer.cuerpo_bienvenida({"nombre": nombre, "email": email},
                                               clave, ajustes))
        flash(f"User {nombre} created. A welcome email with the temporary password was "
              f"sent to {email}.", "ok")
    else:
        flash(f"User {nombre} created. No welcome email was sent: give them the password "
              "yourself.", "ok")
    registrar("usuario.crear", nombre, None,
              f"{email} · {_rol_del_formulario()}"
              + (f" · external, {proveedor}" if externo else ""))
    return _volver("admin.usuarios")


@bp.post("/users/<int:usuario_id>/edit")
@admin_requerido
def editar_usuario(usuario_id):
    usuario = consultar("SELECT * FROM usuarios WHERE id = ?", (usuario_id,), uno=True)
    if usuario is None:
        abort(404)
    nombre = (request.form.get("nombre") or usuario["nombre"]).strip()
    rol = _rol_del_formulario(usuario["rol"])
    if usuario["rol"] == "admin" and rol != "admin" and _solo_queda_un_admin(usuario_id):
        flash("At least one active administrator must remain.", "error")
        return _volver("admin.usuarios")

    email, error = _correo_del_formulario(usuario)
    if error:
        flash(error, "error")
        return _volver("admin.usuarios")
    cambio_correo = email != usuario["email"]

    externo, proveedor = _origen_del_formulario()
    ejecutar("UPDATE usuarios SET nombre = ?, email = ?, cargo = ?, rol = ?, externo = ?,"
             " proveedor = ? WHERE id = ?",
             (nombre, email, (request.form.get("cargo") or "").strip(), rol,
              externo, proveedor, usuario_id))
    if cambio_correo:
        # El correo es la identidad con la que entra, así que el cambio no es
        # un dato más: queda en la bitácora con el valor anterior, que es lo
        # que permite reconstruir qué pasó si alguien pregunta meses después.
        registrar("usuario.correo", nombre, usuario_id,
                  f"{usuario['email']} → {email}")
    _guardar_grupos(usuario_id, request.form.getlist("grupo_id"))
    nueva = request.form.get("password") or ""
    if nueva:
        if len(nueva) < 8:
            flash("The password must be at least 8 characters long.", "error")
            return _volver("admin.usuarios")
        ejecutar("UPDATE usuarios SET password_hash = ?, debe_cambiar_clave = 1"
                 " WHERE id = ?", (hash_password(nueva), usuario_id))
        # La contraseña nueva también es temporal: se avisa con el mismo texto.
        # Va a la dirección NUEVA: si se cambió el correo porque el anterior
        # estaba mal, mandar la clave al viejo es mandarla a nadie.
        ajustes = obtener_config()
        if request.form.get("avisar") and mailer.activo(ajustes, "email_bienvenida"):
            mailer.enviar(ajustes, email, "Your training platform password was reset",
                          mailer.cuerpo_bienvenida(
                              {"nombre": nombre, "email": email}, nueva, ajustes,
                              reinicio=True))
            flash(f"{nombre} updated. The new password was emailed to {email}."
                  + (" They now sign in with that address." if cambio_correo else ""), "ok")
            return _volver("admin.usuarios")
    registrar("usuario.editar", nombre, usuario_id)
    flash(f"{nombre} updated."
          + (f" They now sign in with {email}, not {usuario['email']}."
             if cambio_correo else ""), "ok")
    return _volver("admin.usuarios")


def _correo_del_formulario(usuario):
    """El correo del formulario, validado. Devuelve (email, error).

    Se puede corregir porque en la práctica llegan mal: a alguien le pasan la
    dirección equivocada al dar de alta y el aviso de curso cae en un buzón
    que no existe. El dato tiene que poder arreglarse sin borrar a la persona
    y volver a crearla, que destruiría su historial y sus certificados.
    """
    email = (request.form.get("email") or usuario["email"]).strip().lower()
    if email == usuario["email"]:
        return email, None
    if "@" not in email or email.startswith("@") or email.endswith("@") or " " in email:
        return email, f"{email or 'That'} is not a valid email address."
    otro = consultar("SELECT nombre FROM usuarios WHERE email = ? AND id <> ?",
                     (email, usuario["id"]), uno=True)
    if otro:
        return email, (f"{email} already belongs to {otro['nombre']}. "
                       "Two accounts cannot share an address.")
    return email, None


def _origen_del_formulario():
    """(externo, proveedor) del formulario de usuario.

    Si se desmarca "externo" se borra el proveedor: dejarlo guardado haría que
    reapareciera al volver a marcar la casilla, y en un filtro por proveedor
    saldría gente que ya no es de ese proveedor.
    """
    externo = 1 if request.form.get("externo") else 0
    proveedor = (request.form.get("proveedor") or "").strip() if externo else ""
    return externo, (proveedor or None)


def _grupos_con_cuenta():
    return consultar(
        "SELECT g.*, (SELECT COUNT(*) FROM usuario_grupos ug JOIN usuarios u"
        "               ON u.id = ug.usuario_id"
        "              WHERE ug.grupo_id = g.id AND u.activo = 1) AS personas"
        " FROM grupos g ORDER BY g.nombre")


def _proveedores():
    """Los proveedores que ya existen, para ofrecerlos y no escribirlos distinto."""
    return [f["proveedor"] for f in consultar(
        "SELECT DISTINCT proveedor FROM usuarios WHERE externo = 1"
        " AND IFNULL(proveedor,'') <> '' ORDER BY proveedor")]


def _guardar_grupos(usuario_id, ids):
    """Deja a la persona exactamente en los grupos marcados."""
    elegidos = {int(i) for i in ids if str(i).isdigit()}
    conexion = db()
    conexion.execute("DELETE FROM usuario_grupos WHERE usuario_id = ?", (usuario_id,))
    for grupo_id in elegidos:
        # OR IGNORE por si llega dos veces el mismo id en el formulario.
        conexion.execute("INSERT OR IGNORE INTO usuario_grupos (usuario_id, grupo_id)"
                         " VALUES (?, ?)", (usuario_id, grupo_id))
    conexion.commit()


def _miembros_por_grupo():
    """{grupo_id: [usuario_id, ...]} de los activos, en una sola consulta.

    Va a la pantalla de asignaciones para poder decir a cuánta gente se le va
    a asignar de verdad: si dos grupos comparten personas, sumar sus tamaños
    daría un número más alto que el real.
    """
    mapa = {}
    for fila in consultar("SELECT ug.grupo_id, ug.usuario_id FROM usuario_grupos ug"
                          " JOIN usuarios u ON u.id = ug.usuario_id WHERE u.activo = 1"):
        mapa.setdefault(fila["grupo_id"], []).append(fila["usuario_id"])
    return mapa


def _pertenencia():
    """{usuario_id: {grupo_id, ...}} de una sola consulta, no una por fila."""
    mapa = {}
    for fila in consultar("SELECT usuario_id, grupo_id FROM usuario_grupos"):
        mapa.setdefault(fila["usuario_id"], set()).add(fila["grupo_id"])
    return mapa


# --------------------------------------------------------------------------- grupos
@bp.route("/groups")
@admin_requerido
def grupos():
    return render_template("admin/grupos.html", grupos=_grupos_con_cuenta(),
                           personas=consultar("SELECT id, nombre, email, externo, proveedor"
                                              " FROM usuarios WHERE activo = 1"
                                              " ORDER BY nombre"),
                           miembros={g["id"]: consultar(
                               "SELECT u.id, u.nombre, u.email, u.externo, u.proveedor"
                               " FROM usuario_grupos ug JOIN usuarios u ON u.id = ug.usuario_id"
                               " WHERE ug.grupo_id = ? ORDER BY u.nombre", (g["id"],))
                               for g in _grupos_con_cuenta()})


@bp.post("/groups/create")
@admin_requerido
def crear_grupo():
    nombre = (request.form.get("nombre") or "").strip()
    if not nombre:
        flash("The group needs a name.", "error")
        return _volver("admin.grupos")
    if consultar("SELECT id FROM grupos WHERE nombre = ? COLLATE NOCASE", (nombre,), uno=True):
        flash(f"A group called “{nombre}” already exists.", "error")
        return _volver("admin.grupos")
    grupo_id = ejecutar("INSERT INTO grupos (nombre, descripcion, creado_en)"
                        " VALUES (?, ?, ?)",
                        (nombre, (request.form.get("descripcion") or "").strip(), ahora()))
    for usuario_id in request.form.getlist("usuario_id"):
        if str(usuario_id).isdigit():
            ejecutar("INSERT OR IGNORE INTO usuario_grupos (usuario_id, grupo_id)"
                     " VALUES (?, ?)", (int(usuario_id), grupo_id))
    registrar("grupo.crear", nombre, grupo_id,
              f"{len(request.form.getlist('usuario_id'))} member(s)")
    flash(f"Group “{nombre}” created.", "ok")
    return _volver("admin.grupos")


@bp.post("/groups/<int:grupo_id>/edit")
@admin_requerido
def editar_grupo(grupo_id):
    grupo = consultar("SELECT * FROM grupos WHERE id = ?", (grupo_id,), uno=True)
    if grupo is None:
        abort(404)
    nombre = (request.form.get("nombre") or grupo["nombre"]).strip()
    repetido = consultar("SELECT id FROM grupos WHERE nombre = ? COLLATE NOCASE AND id <> ?",
                         (nombre, grupo_id), uno=True)
    if repetido:
        flash(f"Another group is already called “{nombre}”.", "error")
        return _volver("admin.grupos")
    ejecutar("UPDATE grupos SET nombre = ?, descripcion = ? WHERE id = ?",
             (nombre, (request.form.get("descripcion") or "").strip(), grupo_id))

    # La lista de miembros llega completa desde el formulario.
    conexion = db()
    conexion.execute("DELETE FROM usuario_grupos WHERE grupo_id = ?", (grupo_id,))
    for usuario_id in request.form.getlist("usuario_id"):
        if str(usuario_id).isdigit():
            conexion.execute("INSERT OR IGNORE INTO usuario_grupos (usuario_id, grupo_id)"
                             " VALUES (?, ?)", (int(usuario_id), grupo_id))
    conexion.commit()
    registrar("grupo.editar", nombre, grupo_id,
              f"{len(request.form.getlist('usuario_id'))} member(s)")
    flash(f"Group “{nombre}” updated.", "ok")
    return _volver("admin.grupos")


@bp.post("/groups/<int:grupo_id>/delete")
@admin_requerido
def eliminar_grupo(grupo_id):
    grupo = consultar("SELECT * FROM grupos WHERE id = ?", (grupo_id,), uno=True)
    if grupo is None:
        abort(404)
    # Se borra el grupo y la pertenencia, nunca a las personas ni lo que ya se
    # les asignó: el grupo es un atajo para asignar, no el dueño de nada.
    ejecutar("DELETE FROM grupos WHERE id = ?", (grupo_id,))
    registrar("grupo.eliminar", grupo["nombre"], grupo_id)
    flash(f"Group “{grupo['nombre']}” deleted. Nobody was removed and no training was "
          "unassigned.", "ok")
    return _volver("admin.grupos")


def _rol_del_formulario(por_defecto="learner"):
    rol = (request.form.get("rol") or "").strip()
    return rol if rol in config.ROLES else por_defecto


def _solo_queda_un_admin(excluyendo_id):
    fila = consultar("SELECT COUNT(*) AS n FROM usuarios WHERE rol = 'admin' AND activo = 1"
                     " AND id <> ?", (excluyendo_id,), uno=True)
    return fila["n"] == 0


@bp.post("/users/<int:usuario_id>/status")
@admin_requerido
def cambiar_estado_usuario(usuario_id):
    usuario = consultar("SELECT * FROM usuarios WHERE id = ?", (usuario_id,), uno=True)
    if usuario is None:
        abort(404)
    nuevo = 0 if usuario["activo"] else 1
    if not nuevo and usuario["rol"] == "admin" and _solo_queda_un_admin(usuario_id):
        flash("At least one active administrator must remain.", "error")
        return _volver("admin.usuarios")
    ejecutar("UPDATE usuarios SET activo = ? WHERE id = ?", (nuevo, usuario_id))
    # Sin esto la red de respaldo lo anota con el nombre interno de la ruta y
    # en el registro se lee "admin.cambiar_estado_usuario" en vez de la frase.
    registrar("usuario.estado", usuario["nombre"], "activated" if nuevo else "deactivated")
    flash(f"{usuario['nombre']} is now {'active' if nuevo else 'inactive'}.", "ok")
    return _volver("admin.usuarios")


@bp.post("/users/<int:usuario_id>/delete")
@admin_requerido
def eliminar_usuario(usuario_id):
    usuario = consultar("SELECT * FROM usuarios WHERE id = ?", (usuario_id,), uno=True)
    if usuario is None:
        abort(404)
    if usuario["id"] == usuario_actual()["id"]:
        flash("You cannot delete your own account.", "error")
        return _volver("admin.usuarios")
    if usuario["rol"] == "admin" and _solo_queda_un_admin(usuario_id):
        flash("At least one active administrator must remain.", "error")
        return _volver("admin.usuarios")
    ejecutar("DELETE FROM usuarios WHERE id = ?", (usuario_id,))
    flash(f"{usuario['nombre']} and their training history were deleted.", "ok")
    return _volver("admin.usuarios")


# --------------------------------------------------------------------------- cursos
@bp.route("/courses")
@instructor_requerido
def cursos():
    filtro, parametros = _mis_cursos_sql()
    lista = consultar(
        "SELECT c.*, (SELECT COUNT(*) FROM modulos m WHERE m.curso_id = c.id) AS modulos,"
        " (SELECT COUNT(*) FROM asignaciones a WHERE a.curso_id = c.id) AS asignados,"
        " (SELECT COUNT(*) FROM asignaciones a WHERE a.curso_id = c.id AND a.estado='aprobado')"
        " AS aprobados,"
        # El estado de la capacitación de la gente, resumido en la propia lista.
        # Sin esto había que entrar curso por curso para enterarse de que
        # alguien lo perdió o va tarde, que es justo lo que hay que atender.
        " (SELECT COUNT(*) FROM asignaciones a WHERE a.curso_id = c.id"
        "   AND a.estado = 'reprobado') AS reprobados,"
        " (SELECT COUNT(*) FROM asignaciones a WHERE a.curso_id = c.id"
        "   AND a.estado = 'en_progreso') AS en_curso,"
        " (SELECT COUNT(*) FROM asignaciones a WHERE a.curso_id = c.id"
        "   AND a.estado = 'pendiente') AS sin_empezar,"
        " (SELECT COUNT(*) FROM asignaciones a WHERE a.curso_id = c.id"
        "   AND a.estado <> 'aprobado' AND a.fecha_limite IS NOT NULL"
        "   AND a.fecha_limite < ?) AS vencidos,"
        # Para avisar al instructor qué deja atrás si borra el curso.
        " (SELECT COUNT(*) FROM certificados ce WHERE ce.curso_id = c.id"
        "   AND ce.anulado_en IS NULL) AS certificados,"
        " (SELECT COUNT(*) FROM modulos m WHERE m.curso_id = c.id"
        "   AND m.quiz_id IS NOT NULL) AS con_examen,"
        # Lo que de verdad impide tomar el curso. Un módulo sin examen NO entra
        # aquí: el examen es opcional por diseño, y pintar el curso de rojo por
        # eso convertía la lista en un semáforo que nadie puede apagar.
        " (SELECT COUNT(*) FROM modulos m WHERE m.curso_id = c.id"
        "   AND NOT EXISTS (SELECT 1 FROM contenidos co WHERE co.modulo_id = m.id))"
        "   AS sin_material,"
        " (SELECT COUNT(*) FROM modulos m WHERE m.curso_id = c.id"
        "   AND m.quiz_id IS NOT NULL"
        "   AND NOT EXISTS (SELECT 1 FROM preguntas p WHERE p.quiz_id = m.quiz_id))"
        "   AS examen_vacio,"
        " (SELECT u.nombre FROM usuarios u WHERE u.id = c.creado_por) AS autor,"
        " (SELECT u.nombre FROM usuarios u WHERE u.id = c.actualizado_por) AS editor,"
        " (SELECT COUNT(*) FROM contenidos co JOIN modulos m2 ON m2.id = co.modulo_id"
        "   WHERE m2.curso_id = c.id) AS materiales"
        " FROM cursos c WHERE 1 = 1" + filtro + " ORDER BY c.activo DESC, c.titulo",
        [hoy_local()] + list(parametros))
    return render_template("admin/cursos.html", cursos=lista)


@bp.post("/courses/create")
@instructor_requerido
def crear_curso():
    titulo = (request.form.get("titulo") or "").strip()
    if not titulo:
        flash("The course needs a title.", "error")
        return _volver("admin.cursos")
    try:
        horas = float(request.form.get("horas") or 1)
    except ValueError:
        horas = 1
    vigencia, one_time = _datos_vigencia()
    try:
        firma = _datos_certificado()
    except media.ErrorMaterial as error:
        flash(str(error), "error")
        return _volver("admin.cursos")

    curso_id = ejecutar(
        "INSERT INTO cursos (titulo, descripcion, categoria, horas, vigencia_meses,"
        " one_time, creado_por, cert_tipo, firma_nombre, firma_cargo, firma_archivo,"
        " activo, creado_en) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
        (titulo, (request.form.get("descripcion") or "").strip(),
         (request.form.get("categoria") or "").strip(), horas, vigencia, one_time,
         usuario_actual()["id"], firma["cert_tipo"], firma["firma_nombre"],
         firma["firma_cargo"], firma["firma_archivo"], ahora()))
    _tocar_curso(curso_id)
    registrar("curso.crear", titulo, curso_id)
    flash(f"Course “{titulo}” created. Now add its modules.", "ok")
    return redirect(url_for("admin.curso_ajustes", curso_id=curso_id))


def _gente_del_curso(curso_id):
    """Quién tiene este curso asignado y cómo va cada uno.

    Es la misma información que hay en Assignments filtrando por curso, pero
    puesta donde el instructor ya está: abre su curso para revisarlo y lo
    natural es querer ver quién lo está haciendo, no salir a otra pantalla a
    buscarlo. Incluye las vueltas anteriores, que es donde queda escrito quién
    presentó y perdió antes de que le reiniciaran el curso.
    """
    hoy = hoy_local()
    filas = consultar(
        "SELECT a.*, u.nombre AS usuario, u.email, u.activo, u.cargo,"
        " ce.codigo AS certificado, ce.emitido_en,"
        " (SELECT MAX(i.puntaje) FROM intentos i WHERE i.asignacion_id = a.id"
        "   AND i.ciclo = a.ciclo) AS puntaje,"
        " (SELECT COUNT(*) FROM intentos i WHERE i.asignacion_id = a.id"
        "   AND i.ciclo = a.ciclo) AS presentaciones,"
        # Todas las vueltas: tras un reinicio la actual está vacía, y los
        # intentos que hay que revisar son precisamente los de antes.
        " (SELECT COUNT(*) FROM intentos i WHERE i.asignacion_id = a.id) AS presentaciones_total"
        " FROM asignaciones a JOIN usuarios u ON u.id = a.usuario_id"
        " LEFT JOIN certificados ce ON ce.usuario_id = a.usuario_id"
        "   AND ce.curso_id = a.curso_id AND ce.anulado_en IS NULL"
        " WHERE a.curso_id = ? ORDER BY u.nombre", (curso_id,))

    # Las vueltas cerradas, agrupadas por persona para pegarlas a su fila.
    previas = {}
    for h in consultar(
            "SELECT * FROM historial_asignaciones WHERE curso_id = ?"
            " ORDER BY ciclo DESC", (curso_id,)):
        previas.setdefault(h["usuario_id"], []).append(h)

    gente, cuenta = [], {"total": 0, "aprobados": 0, "reprobados": 0,
                         "en_curso": 0, "sin_empezar": 0, "vencidos": 0}
    for fila in filas:
        vencido = bool(fila["fecha_limite"] and fila["fecha_limite"] < hoy
                       and fila["estado"] != "aprobado")
        gente.append({"a": fila, "vencido": vencido,
                      "previas": previas.get(fila["usuario_id"], [])})
        cuenta["total"] += 1
        cuenta["vencidos"] += 1 if vencido else 0
        cuenta[{"aprobado": "aprobados", "reprobado": "reprobados",
                "pendiente": "sin_empezar"}.get(fila["estado"], "en_curso")] += 1
    return gente, cuenta


FILTROS_CURSO = (
    ("", "Everyone"),
    ("aprobado", "Completed"),
    ("en_curso", "In progress"),
    ("pendiente", "Not started"),
    ("reprobado", "Not passed"),
    ("vencido", "Overdue"),
)
FILTROS_CERT = (
    ("", "Any certificate"),
    ("si", "Has a certificate"),
    ("no", "No certificate"),
    ("pronto", "Expires within 30 days"),
    ("vencido", "Certificate expired"),
)


def _filtro_del_curso():
    """Lo que el administrador pidió ver, leído de la dirección.

    Va por la URL y no por JavaScript para que el resultado se pueda recargar,
    guardar en favoritos o pasarle a alguien: «mira, estos cinco» es un enlace,
    no una lista de nombres copiada a mano en un chat.
    """
    return {"q": (request.args.get("q") or "").strip(),
            "estado": request.args.get("estado") or "",
            "cert": request.args.get("cert") or "",
            "desde": (request.args.get("desde") or "").strip(),
            "hasta": (request.args.get("hasta") or "").strip()}


def _filtrar_gente(gente, filtro, curso, hoy):
    """Aplica el filtro a la lista ya cargada.

    Se filtra sobre las filas que ya están en memoria y no con otra consulta:
    un curso son decenas o cientos de personas, no millones, y repetir el SQL
    con cinco condiciones opcionales duplicaría la lógica de estados que ya
    vive arriba —con el riesgo de que las dos dejen de coincidir.

    El panel de arriba NO se filtra: sigue contando el curso entero. Si el
    anillo cambiara con el filtro dejaría de decir cómo va el curso y pasaría
    a decir cómo va lo que uno está mirando, que es otra cosa y se presta a
    leer un 100% donde hay un 40%.
    """
    texto = filtro["q"].lower()
    salida = []
    for persona in gente:
        a = persona["a"]
        if texto and texto not in " ".join(str(x or "").lower() for x in (
                a["usuario"], a["email"], a["cargo"], a["certificado"])):
            continue

        estado = filtro["estado"]
        if estado == "vencido" and not persona["vencido"]:
            continue
        if estado and estado != "vencido" and a["estado"] != estado:
            continue

        if filtro["cert"] and not _cuadra_el_certificado(persona, filtro["cert"], curso, hoy):
            continue

        limite = (a["fecha_limite"] or "")[:10]
        if filtro["desde"] and (not limite or limite < filtro["desde"]):
            continue
        if filtro["hasta"] and (not limite or limite > filtro["hasta"]):
            continue

        salida.append(persona)
    return salida


def _cuadra_el_certificado(persona, cual, curso, hoy):
    """Si la persona encaja en lo que se pidió sobre su certificado.

    El vencimiento se calcula igual que en el panel de cumplimiento, con
    `sumar_meses` desde la emisión: doce meses desde el 31 de enero no son
    365 días, y tener dos aritméticas distintas para la misma fecha es cómo
    se acaba enseñando un vencimiento en una pantalla y otro en la de al lado.
    """
    a = persona["a"]
    if cual == "no":
        return not a["certificado"]
    if not a["certificado"]:
        return False
    if cual == "si":
        return True
    if curso["one_time"] or not curso["vigencia_meses"] or not a["emitido_en"]:
        return False          # no caduca: ni «por vencer» ni «vencido»
    vence = sumar_meses(a["emitido_en"][:10], curso["vigencia_meses"])[:10]
    if cual == "vencido":
        return vence < hoy
    return hoy <= vence <= (date.fromisoformat(hoy) + timedelta(days=30)).isoformat()


ESTADOS_PANEL = (("aprobados", "Completed", "est-vigente"),
                 ("en_curso", "In progress", "est-curso"),
                 ("sin_empezar", "Not started", "est-sin"),
                 ("reprobados", "Not passed", "est-vencido"))


def _panorama_curso(curso_id, cuenta):
    """Las cifras del curso: cómo va, cuánto dura y qué ha pasado últimamente.

    El anillo se calcula aquí y no en la plantilla porque es aritmética sobre
    la longitud de un arco, y Jinja es un mal sitio para eso: un número mal
    redondeado deja una rayita blanca entre dos tramos y nadie sabe por qué.
    """
    total = cuenta["total"]
    hechos = cuenta["aprobados"]

    # El anillo es medio círculo. Cada estado ocupa su parte del arco, y se
    # acumulan los desplazamientos para que un tramo empiece donde acabó el
    # anterior, sin huecos ni solapes.
    arco, avance, tramos = 3.14159265 * 54, 0.0, []
    for clave, etiqueta, color in ESTADOS_PANEL:
        if cuenta[clave]:
            largo = arco * cuenta[clave] / total
            tramos.append({"color": color, "largo": round(largo, 2),
                           "desde": round(avance, 2), "resto": round(arco - largo, 2),
                           "etiqueta": etiqueta, "cuantos": cuenta[clave]})
            avance += largo

    duracion = consultar(
        "SELECT IFNULL(SUM(co.duracion_segundos), 0) AS s FROM contenidos co"
        " JOIN modulos m ON m.id = co.modulo_id WHERE m.curso_id = ?",
        (curso_id,), uno=True)["s"]

    return {"tasa": round(100 * hechos / total, 1) if total else 0.0,
            "tramos": tramos, "arco": round(arco, 2),
            "estados": [(e, cuenta[c]) for c, e, _ in ESTADOS_PANEL],
            "duracion": duracion,
            "entregado": duracion * hechos,
            "actividad": _actividad_curso(curso_id)}


def _actividad_curso(curso_id, semanas=12):
    """Asignaciones y terminaciones por semana, para la barra de actividad.

    Se agrupa en Python y no en SQL porque las marcas están en UTC y las
    semanas son de la organización: dejar que SQLite recorte la fecha mete los
    movimientos de la tarde del domingo en la semana siguiente.
    """
    hoy = datetime.strptime(hoy_local(), "%Y-%m-%d")
    lunes = hoy - timedelta(days=hoy.weekday())
    cajas = {(lunes - timedelta(weeks=n)).strftime("%Y-%m-%d"): [0, 0]
             for n in range(semanas)}
    desde = min(cajas)

    con = db()
    for columna, puesto in (("asignado_en", 0), ("completado_en", 1)):
        for fila in con.execute(
                f"SELECT {columna} AS cuando FROM asignaciones"
                f" WHERE curso_id = ? AND {columna} IS NOT NULL", (curso_id,)):
            momento = en_zona(fila["cuando"], con)
            if momento is None:
                continue
            dia = momento.date()
            semana = (dia - timedelta(days=dia.weekday())).strftime("%Y-%m-%d")
            if semana in cajas and semana >= desde:
                cajas[semana][puesto] += 1

    filas = [{"semana": s, "asignados": v[0], "completados": v[1]}
             for s, v in sorted(cajas.items())]
    tope = max([max(f["asignados"], f["completados"]) for f in filas] + [1])
    for fila in filas:
        fila["alto_a"] = round(100 * fila["asignados"] / tope)
        fila["alto_c"] = round(100 * fila["completados"] / tope)
    return {"filas": filas, "tope": tope,
            "hay": any(f["asignados"] or f["completados"] for f in filas)}


@bp.route("/courses/<int:curso_id>")
@instructor_requerido
def curso_detalle(curso_id):
    """Overview: cómo va el curso. Quién lo tiene, cómo van y qué opinan.

    Esta pantalla y la de Settings eran una sola, con módulos, gente,
    permisos, vigencia, certificado y opiniones apilados. Son dos trabajos
    distintos —mirar cómo va el curso y cambiar cómo está armado— y juntos
    obligaban a bajar por media pantalla de formularios para llegar a una
    lista de personas. Separados, cada pestaña responde una pregunta.
    """
    curso = _curso_con_firma(curso_id)
    gente, cuenta = _gente_del_curso(curso_id)
    # El panel cuenta el curso entero; la lista enseña lo que se pidió ver.
    filtro = _filtro_del_curso()
    visibles = _filtrar_gente(gente, filtro, curso, hoy_local())
    return render_template(
        "admin/curso_detalle.html", curso=curso, gente=visibles, cuenta=cuenta,
        filtro=filtro, filtrando=any(filtro.values()), de_cuantos=len(gente),
        opciones_estado=FILTROS_CURSO, opciones_cert=FILTROS_CERT,
        panel=_panorama_curso(curso_id, cuenta), hoy=hoy_local(), estados=ESTADOS,
        certificados=consultar(
            "SELECT COUNT(*) AS n FROM certificados"
            " WHERE curso_id = ? AND anulado_en IS NULL", (curso_id,), uno=True)["n"],
        opiniones=consultar(
            "SELECT e.*, u.nombre AS usuario FROM encuestas e"
            " JOIN usuarios u ON u.id = e.usuario_id"
            " WHERE e.curso_id = ? ORDER BY e.creado_en DESC LIMIT 25", (curso_id,)),
        resumen_encuesta=consultar(
            "SELECT COUNT(*) AS n, AVG(estrellas) AS promedio FROM encuestas"
            " WHERE curso_id = ?", (curso_id,), uno=True))


@bp.route("/courses/<int:curso_id>/settings")
@instructor_requerido
def curso_ajustes(curso_id):
    """Settings: cómo está armado el curso. Módulos, permisos y certificado."""
    curso = _curso_con_firma(curso_id)
    modulos = consultar(
        "SELECT m.*, q.titulo AS quiz_titulo, q.puntaje_minimo,"
        " q.intentos_max, q.preguntas_por_intento,"
        " (SELECT COUNT(*) FROM preguntas p WHERE p.quiz_id = q.id) AS preguntas,"
        " (SELECT COUNT(*) FROM modulos o WHERE o.quiz_id = m.quiz_id) AS comparten"
        " FROM modulos m LEFT JOIN quices q ON q.id = m.quiz_id"
        " WHERE m.curso_id = ? ORDER BY m.orden, m.id", (curso_id,))
    contenidos = {}
    for fila in consultar(
            "SELECT co.* FROM contenidos co JOIN modulos m ON m.id = co.modulo_id"
            " WHERE m.curso_id = ? ORDER BY co.modulo_id, co.orden, co.id", (curso_id,)):
        contenidos.setdefault(fila["modulo_id"], []).append(fila)
    return render_template("admin/curso_ajustes.html", curso=curso, modulos=modulos,
                           contenidos=contenidos, total_modulos=len(modulos),
                           examenes=_examenes_disponibles(),
                           instructores=_instructores_del_curso(curso_id),
                           candidatos=_instructores_posibles(curso_id),
                           extensiones=sorted(config.EXT_PERMITIDAS))


def _curso_con_firma(curso_id):
    """El curso, con el nombre de quien lo tocó por última vez."""
    curso = dict(_curso_editable(curso_id))
    curso["actualizado_nombre"] = (consultar(
        "SELECT nombre FROM usuarios WHERE id = ?", (curso["actualizado_por"],),
        uno=True) or {"nombre": None})["nombre"] if curso.get("actualizado_por") else None
    return curso


def _instructores_del_curso(curso_id):
    """Dueño del curso primero, luego los instructores agregados."""
    return consultar(
        "SELECT u.id, u.nombre, u.email, 1 AS es_dueno FROM cursos c"
        "   JOIN usuarios u ON u.id = c.creado_por WHERE c.id = ?"
        " UNION ALL"
        " SELECT u.id, u.nombre, u.email, 0 AS es_dueno FROM curso_instructores ci"
        "   JOIN usuarios u ON u.id = ci.usuario_id WHERE ci.curso_id = ?"
        " ORDER BY es_dueno DESC, nombre", (curso_id, curso_id))


def _instructores_posibles(curso_id):
    """Instructores y admins que todavía no están en el curso."""
    return consultar(
        "SELECT id, nombre, email, rol FROM usuarios"
        " WHERE activo = 1 AND rol IN ('instructor', 'admin')"
        "   AND id <> IFNULL((SELECT creado_por FROM cursos WHERE id = ?), 0)"
        "   AND id NOT IN (SELECT usuario_id FROM curso_instructores WHERE curso_id = ?)"
        " ORDER BY nombre", (curso_id, curso_id))


@bp.post("/courses/<int:curso_id>/instructors")
@instructor_requerido
def agregar_instructor(curso_id):
    """Suma otro instructor que también podrá editar este curso."""
    _curso_editable(curso_id)
    usuario_id = (request.form.get("usuario_id") or "").strip()
    if not usuario_id.isdigit():
        flash("Choose an instructor to add.", "error")
        return redirect(url_for("admin.curso_ajustes", curso_id=curso_id))
    persona = consultar("SELECT * FROM usuarios WHERE id = ? AND activo = 1",
                        (int(usuario_id),), uno=True)
    if persona is None or persona["rol"] not in ("instructor", "admin"):
        flash("Only instructors and administrators can be added to a course.", "error")
        return redirect(url_for("admin.curso_ajustes", curso_id=curso_id))
    ejecutar("INSERT OR IGNORE INTO curso_instructores (curso_id, usuario_id, agregado_en)"
             " VALUES (?, ?, ?)", (curso_id, persona["id"], ahora()))
    registrar("curso.instructor_agregar", persona["nombre"], curso_id)
    flash(f"{persona['nombre']} can now edit this course.", "ok")
    return redirect(url_for("admin.curso_ajustes", curso_id=curso_id))


@bp.post("/courses/<int:curso_id>/instructors/<int:usuario_id>/delete")
@instructor_requerido
def quitar_instructor(curso_id, usuario_id):
    _curso_editable(curso_id)
    persona = consultar("SELECT nombre FROM usuarios WHERE id = ?", (usuario_id,), uno=True)
    ejecutar("DELETE FROM curso_instructores WHERE curso_id = ? AND usuario_id = ?",
             (curso_id, usuario_id))
    registrar("curso.instructor_quitar", persona["nombre"] if persona else "", curso_id)
    flash("Instructor removed from this course.", "ok")
    return redirect(url_for("admin.curso_ajustes", curso_id=curso_id))


@bp.post("/courses/<int:curso_id>/modules")
@instructor_requerido
def agregar_modulo(curso_id):
    """Crea el módulo con su primer material. Los demás se agregan después."""
    _curso_editable(curso_id)
    titulo = (request.form.get("titulo") or "").strip()
    archivo = request.files.get("material")
    if not titulo or archivo is None or not archivo.filename:
        flash("A module needs a title and at least one material file.", "error")
        return redirect(url_for("admin.curso_ajustes", curso_id=curso_id))

    orden = consultar("SELECT IFNULL(MAX(orden), 0) + 1 AS siguiente FROM modulos"
                      " WHERE curso_id = ?", (curso_id,), uno=True)["siguiente"]
    modulo_id = ejecutar(
        "INSERT INTO modulos (curso_id, titulo, descripcion, orden, creado_en)"
        " VALUES (?, ?, ?, ?, ?)",
        (curso_id, titulo, (request.form.get("descripcion") or "").strip(), orden, ahora()))

    try:
        detalle = _agregar_contenido(modulo_id, archivo, request.form.get("contenido_titulo"))
    except media.ErrorMaterial as error:
        ejecutar("DELETE FROM modulos WHERE id = ?", (modulo_id,))   # no dejar basura
        flash(str(error), "error")
        return redirect(url_for("admin.curso_ajustes", curso_id=curso_id))
    except Exception as error:
        ejecutar("DELETE FROM modulos WHERE id = ?", (modulo_id,))
        flash(f"The material could not be processed: {error}", "error")
        return redirect(url_for("admin.curso_ajustes", curso_id=curso_id))

    _tocar_curso(curso_id)
    registrar("modulo.crear", titulo, modulo_id, f"Course #{curso_id} · {detalle}")

    quiz_id = _aplicar_examen(modulo_id, titulo)
    if quiz_id is None:
        flash(f"Module \u201c{titulo}\u201d added with {detalle}. You can add more material to "
              "it below. It has no exam: finishing its content is enough to complete it.", "ok")
        return redirect(url_for("admin.curso_ajustes", curso_id=curso_id))
    flash(f"Module \u201c{titulo}\u201d added with {detalle}.", "ok")
    return redirect(url_for("admin.editar_quiz", quiz_id=quiz_id))


# --------------------------------------------------------------------------- contenidos
def _agregar_contenido(modulo_id, archivo, titulo=None):
    """Procesa el archivo y lo cuelga del módulo. Devuelve cómo describirlo."""
    info = media.guardar_material(archivo)
    orden = consultar("SELECT IFNULL(MAX(orden), 0) + 1 AS siguiente FROM contenidos"
                      " WHERE modulo_id = ?", (modulo_id,), uno=True)["siguiente"]
    contenido_id = ejecutar(
        "INSERT INTO contenidos (modulo_id, titulo, orden, tipo_material, carpeta, archivo,"
        " archivo_fuente, archivo_original, duracion_segundos, paginas, creado_en)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (modulo_id, (titulo or "").strip() or None, orden, info["tipo_material"],
         info["carpeta"], info["archivo"], info["archivo_fuente"], info["archivo_original"],
         info["duracion_segundos"], info["paginas"], ahora()))
    if info["tipo_material"] == "video":
        # La recompresión sigue en segundo plano: la subida ya respondió.
        media.optimizar_en_segundo_plano(contenido_id, info["carpeta"], info["archivo"])
        return f"{info['duracion_segundos'] / 60:.0f} minutes of video"
    return f"{info['paginas']} pages"


def _renumerar_contenidos(modulo_id):
    for posicion, fila in enumerate(
            consultar("SELECT id FROM contenidos WHERE modulo_id = ? ORDER BY orden, id",
                      (modulo_id,)), start=1):
        ejecutar("UPDATE contenidos SET orden = ? WHERE id = ?", (posicion, fila["id"]))


def _contenido_editable(contenido_id):
    fila = consultar(
        "SELECT co.*, m.curso_id, c.creado_por FROM contenidos co"
        " JOIN modulos m ON m.id = co.modulo_id JOIN cursos c ON c.id = m.curso_id"
        " WHERE co.id = ?", (contenido_id,), uno=True)
    if fila is None:
        abort(404)
    if not puede_editar_curso(fila):
        abort(403)
    return fila


@bp.post("/modules/<int:modulo_id>/content")
@instructor_requerido
def agregar_contenido(modulo_id):
    """Suma otro material al módulo: una presentación y un video, por ejemplo."""
    modulo = _modulo_editable(modulo_id)
    archivo = request.files.get("material")
    if archivo is None or not archivo.filename:
        flash("Choose a file to add to this module.", "error")
        return redirect(url_for("admin.curso_ajustes", curso_id=modulo["curso_id"]))
    try:
        detalle = _agregar_contenido(modulo_id, archivo, request.form.get("contenido_titulo"))
    except media.ErrorMaterial as error:
        flash(str(error), "error")
        return redirect(url_for("admin.curso_ajustes", curso_id=modulo["curso_id"]))
    except Exception as error:
        flash(f"The material could not be processed: {error}", "error")
        return redirect(url_for("admin.curso_ajustes", curso_id=modulo["curso_id"]))

    # Hay material nuevo que nadie ha visto: el módulo vuelve a estar incompleto
    # para quien ya lo había recorrido.
    ejecutar("UPDATE avance_modulos SET material_completo = 0 WHERE modulo_id = ?", (modulo_id,))
    _tocar_curso(modulo["curso_id"])
    registrar("contenido.agregar", modulo["titulo"], modulo_id, detalle)
    flash(f"Material added to \u201c{modulo['titulo']}\u201d ({detalle}). Anyone who had already "
          "finished this module will have to review the new material.", "ok")
    return redirect(url_for("admin.curso_ajustes", curso_id=modulo["curso_id"]))


@bp.route("/content/<int:contenido_id>/download")
@instructor_requerido
def descargar_contenido(contenido_id):
    """Entrega el material de un curso tal como está guardado.

    Sirve para recuperar lo que se subió: para revisarlo fuera de la
    plataforma, para rehacerlo, o para llevárselo si algún día el curso cambia
    de manos. Solo quien puede editar el curso: el material es de la empresa,
    pero no es público.
    """
    contenido = _contenido_editable(contenido_id)
    entrega = media.para_descargar(contenido)
    if entrega is None:
        flash("There is no file stored for this material.", "error")
        return redirect(url_for("admin.curso_ajustes", curso_id=contenido["curso_id"]))

    ruta, nombre, aviso = entrega
    registrar("contenido.descargar", contenido["archivo_original"], contenido_id,
              "rebuilt from its pages" if aviso else None)
    if aviso:
        flash(aviso, "ok")
    return send_file(ruta, as_attachment=True, download_name=nombre)


@bp.post("/content/<int:contenido_id>/delete")
@instructor_requerido
def eliminar_contenido(contenido_id):
    contenido = _contenido_editable(contenido_id)
    cuantos = consultar("SELECT COUNT(*) AS n FROM contenidos WHERE modulo_id = ?",
                        (contenido["modulo_id"],), uno=True)["n"]
    if cuantos <= 1:
        flash("A module needs at least one material. Add another one before removing this.",
              "error")
        return redirect(url_for("admin.curso_ajustes", curso_id=contenido["curso_id"]))
    media.eliminar_material(contenido["carpeta"])
    ejecutar("DELETE FROM contenidos WHERE id = ?", (contenido_id,))
    _renumerar_contenidos(contenido["modulo_id"])
    _tocar_curso(contenido["curso_id"])
    registrar("contenido.eliminar", contenido["archivo_original"], contenido_id)
    flash("Material removed from the module.", "ok")
    return redirect(url_for("admin.curso_ajustes", curso_id=contenido["curso_id"]))


@bp.post("/content/<int:contenido_id>/move")
@instructor_requerido
def mover_contenido(contenido_id):
    contenido = _contenido_editable(contenido_id)
    arriba = request.form.get("direccion") == "up"
    vecino = consultar(
        "SELECT id, orden FROM contenidos WHERE modulo_id = ? AND orden "
        + ("< ? ORDER BY orden DESC" if arriba else "> ? ORDER BY orden ASC") + " LIMIT 1",
        (contenido["modulo_id"], contenido["orden"]), uno=True)
    if vecino:
        ejecutar("UPDATE contenidos SET orden = ? WHERE id = ?", (vecino["orden"], contenido_id))
        ejecutar("UPDATE contenidos SET orden = ? WHERE id = ?",
                 (contenido["orden"], vecino["id"]))
        _renumerar_contenidos(contenido["modulo_id"])
        _tocar_curso(contenido["curso_id"])
    return redirect(url_for("admin.curso_ajustes", curso_id=contenido["curso_id"]))


@bp.post("/content/<int:contenido_id>/replace")
@instructor_requerido
def reemplazar_contenido(contenido_id):
    """Cambia el archivo de un material conservando su lugar y su nombre.

    Se procesa el archivo nuevo ANTES de borrar el viejo: si la conversión
    falla, el módulo se queda como estaba en vez de perder el material.
    """
    contenido = _contenido_editable(contenido_id)
    volver = redirect(url_for("admin.curso_ajustes", curso_id=contenido["curso_id"]))
    archivo = request.files.get("material")
    if archivo is None or not archivo.filename:
        flash("Choose the file that replaces this material.", "error")
        return volver
    try:
        info = media.guardar_material(archivo)
    except media.ErrorMaterial as error:
        flash(str(error), "error")
        return volver
    except Exception as error:
        flash(f"The material could not be processed: {error}", "error")
        return volver

    anterior = contenido["carpeta"]
    ejecutar("UPDATE contenidos SET tipo_material = ?, carpeta = ?, archivo = ?,"
             " archivo_fuente = ?, archivo_original = ?, duracion_segundos = ?,"
             " paginas = ? WHERE id = ?",
             (info["tipo_material"], info["carpeta"], info["archivo"],
              info["archivo_fuente"], info["archivo_original"], info["duracion_segundos"],
              info["paginas"], contenido_id))
    media.eliminar_material(anterior)
    if info["tipo_material"] == "video":
        media.optimizar_en_segundo_plano(contenido_id, info["carpeta"], info["archivo"])

    # El contenido es otro: quien ya lo había visto tiene que volver a recorrerlo,
    # y su módulo deja de estar completo.
    ejecutar("UPDATE avance_contenidos SET max_posicion = 0, avance = 0, completo = 0,"
             " completado_en = NULL WHERE contenido_id = ?", (contenido_id,))
    ejecutar("UPDATE avance_modulos SET material_completo = 0 WHERE modulo_id = ?",
             (contenido["modulo_id"],))

    _tocar_curso(contenido["curso_id"])
    registrar("contenido.reemplazar", contenido["titulo"] or info["archivo_original"],
              contenido_id, f"was {contenido['archivo_original']}")
    detalle = (f"{info['duracion_segundos'] / 60:.0f} minutes of video"
               if info["tipo_material"] == "video" else f"{info['paginas']} pages")
    flash(f"Material replaced ({detalle}). Anyone who had already gone through it will have to "
          "review the new version.", "ok")
    return volver


@bp.post("/content/<int:contenido_id>/rename")
@instructor_requerido
def renombrar_contenido(contenido_id):
    contenido = _contenido_editable(contenido_id)
    ejecutar("UPDATE contenidos SET titulo = ? WHERE id = ?",
             ((request.form.get("titulo") or "").strip() or None, contenido_id))
    _tocar_curso(contenido["curso_id"])
    flash("Material renamed.", "ok")
    return redirect(url_for("admin.curso_ajustes", curso_id=contenido["curso_id"]))


@bp.post("/modules/<int:modulo_id>/delete")
@instructor_requerido
def eliminar_modulo(modulo_id):
    modulo = _modulo_editable(modulo_id)
    # Cada contenido tiene su propia carpeta de material: se borran todas.
    for contenido in consultar("SELECT carpeta FROM contenidos WHERE modulo_id = ?",
                               (modulo_id,)):
        media.eliminar_material(contenido["carpeta"])
    media.eliminar_material(modulo["carpeta"])      # material viejo, de antes de contenidos
    ejecutar("DELETE FROM modulos WHERE id = ?", (modulo_id,))
    _renumerar_modulos(modulo["curso_id"])
    _tocar_curso(modulo["curso_id"])
    registrar("modulo.eliminar", modulo["titulo"], modulo_id)
    flash("Module deleted.", "ok")
    return redirect(url_for("admin.curso_ajustes", curso_id=modulo["curso_id"]))


@bp.post("/modules/<int:modulo_id>/edit")
@instructor_requerido
def editar_modulo(modulo_id):
    """Cambia el título, la descripción y el examen del módulo.

    El material ya no se toca aquí: cada contenido se agrega, reordena o quita
    por su cuenta, porque un módulo puede llevar varios.
    """
    modulo = _modulo_editable(modulo_id)
    titulo = (request.form.get("titulo") or "").strip()
    if not titulo:
        flash("The module needs a title.", "error")
        return redirect(url_for("admin.curso_ajustes", curso_id=modulo["curso_id"]))

    ejecutar("UPDATE modulos SET titulo = ?, descripcion = ? WHERE id = ?",
             (titulo, (request.form.get("descripcion") or "").strip(), modulo_id))
    if "examen" in request.form:
        _aplicar_examen(modulo_id, titulo)
    _tocar_curso(modulo["curso_id"])
    registrar("modulo.editar", titulo, modulo_id)
    flash(f"Module \u201c{titulo}\u201d updated.", "ok")
    return redirect(url_for("admin.curso_ajustes", curso_id=modulo["curso_id"]))


def _renumerar_modulos(curso_id):
    """Deja el orden en 1, 2, 3... sin huecos después de borrar o mover."""
    for posicion, fila in enumerate(
            consultar("SELECT id FROM modulos WHERE curso_id = ? ORDER BY orden, id",
                      (curso_id,)), start=1):
        ejecutar("UPDATE modulos SET orden = ? WHERE id = ?", (posicion, fila["id"]))


@bp.post("/modules/<int:modulo_id>/move")
@instructor_requerido
def mover_modulo(modulo_id):
    modulo = _modulo_editable(modulo_id)
    direccion = -1 if request.form.get("direccion") == "up" else 1
    vecino = consultar(
        "SELECT * FROM modulos WHERE curso_id = ? AND orden " +
        ("< ? ORDER BY orden DESC" if direccion < 0 else "> ? ORDER BY orden ASC") + " LIMIT 1",
        (modulo["curso_id"], modulo["orden"]), uno=True)
    if vecino:
        ejecutar("UPDATE modulos SET orden = ? WHERE id = ?", (vecino["orden"], modulo_id))
        ejecutar("UPDATE modulos SET orden = ? WHERE id = ?", (modulo["orden"], vecino["id"]))
        _renumerar_modulos(modulo["curso_id"])
    return redirect(url_for("admin.curso_ajustes", curso_id=modulo["curso_id"]))


@bp.post("/courses/<int:curso_id>/edit")
@instructor_requerido
def editar_curso(curso_id):
    curso = _curso_editable(curso_id)
    vigencia, one_time = _datos_vigencia(curso)
    try:
        firma = _datos_certificado(curso)
    except media.ErrorMaterial as error:
        flash(str(error), "error")
        return redirect(request.referrer or url_for("admin.cursos"))
    ejecutar("UPDATE cursos SET titulo = ?, descripcion = ?, categoria = ?, horas = ?,"
             " vigencia_meses = ?, one_time = ?, cert_tipo = ?, firma_nombre = ?,"
             " firma_cargo = ?, firma_archivo = ? WHERE id = ?",
             ((request.form.get("titulo") or curso["titulo"]).strip(),
              (request.form.get("descripcion") or "").strip(),
              (request.form.get("categoria") or "").strip(),
              float(request.form.get("horas") or curso["horas"]),
              vigencia, one_time, firma["cert_tipo"], firma["firma_nombre"],
              firma["firma_cargo"], firma["firma_archivo"], curso_id))
    flash("Course updated.", "ok")
    return redirect(request.referrer or url_for("admin.cursos"))


@bp.post("/courses/<int:curso_id>/status")
@instructor_requerido
def cambiar_estado_curso(curso_id):
    curso = _curso_editable(curso_id)
    ejecutar("UPDATE cursos SET activo = ? WHERE id = ?", (0 if curso["activo"] else 1, curso_id))
    _tocar_curso(curso_id)
    registrar("curso.estado", curso["titulo"], curso_id,
              "hidden" if curso["activo"] else "published")
    flash("Course visibility updated.", "ok")
    return _volver("admin.cursos")


@bp.post("/courses/<int:curso_id>/delete")
@instructor_requerido
def eliminar_curso(curso_id):
    curso = _curso_editable(curso_id)
    for modulo in consultar("SELECT carpeta FROM modulos WHERE curso_id = ?", (curso_id,)):
        media.eliminar_material(modulo["carpeta"])
    media.eliminar_material(curso["carpeta"])
    media.eliminar_firma(curso["firma_archivo"])

    # Se cuenta antes de borrar, y se deja escrito en la bitácora: borrar un
    # curso entero no se registraba en ningún lado, y es justo de las cosas que
    # alguien va a querer reconstruir después.
    emitidos = consultar("SELECT COUNT(*) AS n FROM certificados WHERE curso_id = ?",
                         (curso_id,), uno=True)["n"]
    registrar("curso.eliminar", curso["titulo"], curso_id,
              f"{emitidos} certificate(s) kept" if emitidos else "no certificates issued")

    ejecutar("DELETE FROM cursos WHERE id = ?", (curso_id,))
    mensaje = f"Course “{curso['titulo']}” deleted."
    if emitidos:
        mensaje += (f" The {emitidos} certificate(s) already issued were kept:"
                    " they are the record that those people completed the training.")
    flash(mensaje, "ok")
    return _volver("admin.cursos")


# --------------------------------------------------------------------------- preview
@bp.route("/courses/<int:curso_id>/preview")
@instructor_requerido
def previsualizar_curso(curso_id):
    """El curso tal como lo verá el aprendiz, sin registrar ningún avance.

    No se crea asignación ni avance: todo se arma en memoria, así que mirar el
    curso no ensucia los reportes ni emite certificados.
    """
    curso = _curso_editable(curso_id)
    modulos = consultar(
        "SELECT m.*, q.titulo AS quiz_titulo, q.puntaje_minimo, q.intentos_max,"
        " q.preguntas_por_intento,"
        " (SELECT COUNT(*) FROM preguntas p WHERE p.quiz_id = q.id) AS banco"
        " FROM modulos m LEFT JOIN quices q ON q.id = m.quiz_id"
        " WHERE m.curso_id = ? ORDER BY m.orden, m.id", (curso_id,))
    bloques = []
    for modulo in modulos:
        bloques.append({
            "m": modulo,
            "contenidos": consultar(
                "SELECT * FROM contenidos WHERE modulo_id = ? ORDER BY orden, id",
                (modulo["id"],)),
            "preguntas": consultar(
                "SELECT p.id, p.enunciado FROM preguntas p WHERE p.quiz_id = ?"
                " ORDER BY p.orden, p.id", (modulo["quiz_id"],)) if modulo["quiz_id"] else [],
        })
    # Se vuelve por donde se entró: desde la lista de cursos, a la lista; desde
    # el curso, al curso. Solo se admiten rutas propias, no URLs externas.
    volver = request.args.get("volver") or ""
    if not volver.startswith("/admin/") or volver.startswith("//"):
        volver = url_for("admin.cursos")
    return render_template("admin/curso_preview.html", curso=curso, bloques=bloques,
                           volver=volver,
                           total_contenidos=sum(len(b["contenidos"]) for b in bloques))


@bp.route("/preview/<int:contenido_id>/page/<int:numero>.png")
@instructor_requerido
def preview_pagina(contenido_id, numero):
    """Una página del material, para el preview. Sin bloqueo de avance."""
    contenido = _contenido_editable(contenido_id)
    if contenido["tipo_material"] != "documento":
        abort(404)
    if numero < 1 or numero > (contenido["paginas"] or 0):
        abort(404)
    ruta = media.ruta_pagina(contenido, numero)
    if not ruta.exists():
        abort(404)
    return send_file(ruta, mimetype="image/webp" if ruta.suffix == ".webp" else "image/png",
                     max_age=3600)


@bp.route("/preview/<int:contenido_id>/video")
@instructor_requerido
def preview_video(contenido_id):
    contenido = _contenido_editable(contenido_id)
    if contenido["tipo_material"] != "video":
        abort(404)
    ruta = media.ruta_video(contenido)
    if not ruta.exists():
        abort(404)
    respuesta = send_file(ruta, conditional=True, max_age=0)
    respuesta.headers["Content-Disposition"] = "inline"
    return respuesta


# --------------------------------------------------------------------------- asignaciones
@bp.route("/assignments")
@instructor_requerido
def asignaciones():
    """Asignaciones agrupadas por curso: una fila por curso, desplegable."""
    filtro, parametros = _mis_cursos_sql()
    busqueda = (request.args.get("q") or "").strip()
    hoy = hoy_local()

    sql = ("SELECT a.*, u.nombre AS usuario, u.email, u.cargo, c.id AS curso_id,"
           " c.titulo AS curso, c.activo AS curso_activo,"
           " ce.codigo AS certificado,"
           " (SELECT MAX(i.puntaje) FROM intentos i WHERE i.asignacion_id = a.id"
           "   AND i.ciclo = a.ciclo) AS puntaje"
           " FROM asignaciones a"
           " JOIN usuarios u ON u.id = a.usuario_id"
           " JOIN cursos c ON c.id = a.curso_id"
           " LEFT JOIN certificados ce ON ce.usuario_id = a.usuario_id"
           "   AND ce.curso_id = a.curso_id AND ce.anulado_en IS NULL"
           " WHERE 1 = 1" + filtro)
    valores = list(parametros)
    if busqueda:
        sql += " AND (u.nombre LIKE ? OR u.email LIKE ? OR c.titulo LIKE ?)"
        valores += [f"%{busqueda}%"] * 3
    sql += " ORDER BY c.titulo, u.nombre"

    grupos, orden = {}, []
    for fila in consultar(sql, tuple(valores)):
        clave = fila["curso_id"]
        if clave not in grupos:
            grupos[clave] = {"curso_id": clave, "titulo": fila["curso"],
                             "activo": fila["curso_activo"], "personas": [],
                             "aprobados": 0, "vencidos": 0, "reprobados": 0}
            orden.append(clave)
        vencido = bool(fila["fecha_limite"] and fila["fecha_limite"] < hoy
                       and fila["estado"] != "aprobado")
        grupos[clave]["personas"].append({"a": fila, "vencido": vencido})
        if fila["estado"] == "aprobado":
            grupos[clave]["aprobados"] += 1
        # Se cuenta aparte para poder avisarlo en la cabecera del curso: los
        # grupos vienen cerrados, así que el rojo de la fila no se ve hasta que
        # alguien lo abre, y quien terminó y perdió es justo a quien hay que
        # atender primero.
        if fila["estado"] == "reprobado":
            grupos[clave]["reprobados"] += 1
        if vencido:
            grupos[clave]["vencidos"] += 1

    return render_template(
        "admin/asignaciones.html", grupos=[grupos[k] for k in orden],
        equipos=_grupos_con_cuenta(), miembros_por_grupo=_miembros_por_grupo(),
        usuarios=consultar("SELECT id, nombre, email, cargo, rol, externo, proveedor"
                           " FROM usuarios WHERE activo = 1 ORDER BY nombre"),
        cursos=consultar("SELECT * FROM cursos c WHERE c.activo = 1" + filtro
                         + " ORDER BY c.titulo", parametros),
        estados=ESTADOS, q=busqueda, hoy=hoy,
        total=sum(len(g["personas"]) for g in grupos.values()))


@bp.post("/assignments/create")
@instructor_requerido
def crear_asignacion():
    curso_ids = request.form.getlist("curso_id")
    usuario_ids = request.form.getlist("usuario_id")
    grupo_ids = [g for g in request.form.getlist("grupo_id") if str(g).isdigit()]
    fecha_limite = (request.form.get("fecha_limite") or "").strip() or None

    # Un grupo se resuelve a su gente aquí y ahora: lo que queda guardado son
    # asignaciones a personas. Si se guardara "este curso es del grupo X",
    # entrar al grupo mañana daría el curso por asignado desde ayer, y salirse
    # borraría un avance que la persona ya hizo.
    if grupo_ids:
        marcadores = ",".join("?" * len(grupo_ids))
        del_grupo = consultar(
            "SELECT DISTINCT u.id FROM usuario_grupos ug JOIN usuarios u ON u.id = ug.usuario_id"
            f" WHERE ug.grupo_id IN ({marcadores}) AND u.activo = 1", tuple(grupo_ids))
        usuario_ids = list(dict.fromkeys(list(usuario_ids) + [str(f["id"]) for f in del_grupo]))

    if not curso_ids or not usuario_ids:
        flash("Select at least one course, and at least one person or group.", "error")
        return _volver("admin.asignaciones")
    for curso_id in curso_ids:
        _curso_editable(curso_id)       # nadie asigna un curso ajeno

    nuevas, repetidas = 0, 0
    conexion = db()
    for curso_id in curso_ids:
        for usuario_id in usuario_ids:
            existe = conexion.execute(
                "SELECT id FROM asignaciones WHERE usuario_id = ? AND curso_id = ?",
                (usuario_id, curso_id)).fetchone()
            if existe:
                repetidas += 1
                continue
            conexion.execute(
                "INSERT INTO asignaciones (usuario_id, curso_id, asignado_en, fecha_limite)"
                " VALUES (?, ?, ?, ?)", (usuario_id, curso_id, ahora(), fecha_limite))
            nuevas += 1
    conexion.commit()

    if request.form.get("notificar") and nuevas:
        _notificar_asignacion(curso_ids, usuario_ids, fecha_limite)
    registrar("asignacion.crear", f"{len(curso_ids)} course(s)", None,
              f"{nuevas} new assignment(s) for {len(usuario_ids)} person(s)"
              + (f" · from {len(grupo_ids)} group(s)" if grupo_ids else ""))
    mensaje = (f"{nuevas} assignment(s) created for {len(usuario_ids)} people, including "
               f"everyone in {len(grupo_ids)} group(s)." if grupo_ids
               else f"{nuevas} assignment(s) created.")
    if repetidas:
        mensaje += f" {repetidas} already existed and were left untouched."
    flash(mensaje, "ok")
    return _volver("admin.asignaciones")


def _notificar_asignacion(curso_ids, usuario_ids, fecha_limite):
    ajustes = obtener_config()
    if not mailer.activo(ajustes, "email_asignacion"):
        return
    titulos = [consultar("SELECT titulo FROM cursos WHERE id = ?", (c,), uno=True)["titulo"]
               for c in curso_ids]
    for usuario_id in usuario_ids:
        usuario = consultar("SELECT * FROM usuarios WHERE id = ?", (usuario_id,), uno=True)
        if not usuario:
            continue
        mailer.enviar(ajustes, usuario["email"], "New training assigned",
                      mailer.cuerpo_asignacion(usuario, titulos, fecha_limite, ajustes))


@bp.post("/assignments/<int:asignacion_id>/delete")
@instructor_requerido
def eliminar_asignacion(asignacion_id):
    """Desmatricula: la persona deja de tener este curso asignado."""
    fila = _asignacion_editable(asignacion_id)
    ejecutar("DELETE FROM asignaciones WHERE id = ?", (asignacion_id,))
    registrar("asignacion.eliminar", fila["usuario"], asignacion_id, fila["curso"])
    flash(f"{fila['usuario']} was unenrolled from \u201c{fila['curso']}\u201d. "
          "Any certificate already issued is kept.", "ok")
    return redirect(request.referrer or url_for("admin.asignaciones"))


def _asignacion_editable(asignacion_id):
    fila = consultar(
        "SELECT a.id, a.usuario_id, a.curso_id, a.ciclo, a.estado, a.avance,"
        " a.asignado_en, a.fecha_limite, c.creado_por, c.titulo AS curso,"
        " u.nombre AS usuario, u.email"
        " FROM asignaciones a JOIN cursos c ON c.id = a.curso_id"
        " JOIN usuarios u ON u.id = a.usuario_id WHERE a.id = ?", (asignacion_id,), uno=True)
    if fila is None:
        abort(404)
    if not puede_editar_curso(fila):
        abort(403)
    return fila


def _revisar_intento(intento):
    """Reconstruye un examen presentado: qué se preguntó y qué contestó.

    Lo que se guardó el día del examen es `{pregunta_id: opcion_id}`, nada más.
    El enunciado, las opciones y cuál es la correcta se leen ahora, así que
    esta reconstrucción dice la verdad sobre lo que la persona ELIGIÓ, pero
    juzga esos aciertos contra el examen de HOY.

    Si alguien editó el examen después —cambió la respuesta correcta, reescribió
    un enunciado, borró una pregunta—, lo de abajo puede no cuadrar con la nota
    que quedó registrada. Por eso se recalcula y se compara: la nota que vale es
    la del día del examen, y cuando no coinciden hay que decirlo en vez de
    mostrar un veredicto que la contradice en silencio.
    """
    try:
        marcadas = json.loads(intento["respuestas"] or "{}")
    except (ValueError, TypeError):
        marcadas = {}

    preguntas, aciertos, perdidas = [], 0, 0
    for clave, elegida_id in marcadas.items():
        if not str(clave).isdigit():
            continue
        pregunta_id = int(clave)
        pregunta = consultar("SELECT * FROM preguntas WHERE id = ?", (pregunta_id,), uno=True)
        if pregunta is None:
            # La pregunta ya no existe: se sabe que se preguntó, no qué decía.
            perdidas += 1
            preguntas.append({"id": pregunta_id, "borrada": True, "elegida_id": elegida_id})
            continue

        opciones = consultar("SELECT * FROM opciones WHERE pregunta_id = ?"
                             " ORDER BY orden, id", (pregunta_id,))
        correcta = next((o for o in opciones if o["correcta"]), None)
        elegida = next((o for o in opciones if o["id"] == elegida_id), None)
        acerto = bool(elegida and correcta and elegida["id"] == correcta["id"])
        aciertos += 1 if acerto else 0
        preguntas.append({
            "id": pregunta_id, "borrada": False, "enunciado": pregunta["enunciado"],
            "opciones": opciones, "elegida_id": elegida_id, "elegida": elegida,
            "correcta": correcta, "acerto": acerto,
            # Eligió algo que ya no está entre las opciones: la editaron después.
            "opcion_borrada": bool(elegida_id and elegida is None),
            "sin_responder": elegida_id is None,
        })

    total = len(marcadas)
    recalculada = round(100 * aciertos / total, 2) if total else 0.0
    # Un margen mínimo: la nota guardada se redondeó a dos decimales el día del
    # examen y aquí se repite la misma cuenta, así que solo difieren de verdad
    # si el examen cambió.
    cuadra = abs(recalculada - (intento["puntaje"] or 0)) < 0.01 and not perdidas
    return {"preguntas": preguntas, "aciertos": aciertos, "total": total,
            "recalculada": recalculada, "cuadra": cuadra, "perdidas": perdidas}


@bp.route("/assignments/<int:asignacion_id>/attempts")
@instructor_requerido
def intentos_asignacion(asignacion_id):
    """Las respuestas que dio una persona en los exámenes de un curso.

    Se pide cuando alguien pierde y hay que entender por qué: si falló un tema
    concreto, si no leyó el material, o si la pregunta estaba mal planteada.
    """
    asignacion = _asignacion_editable(asignacion_id)
    filas = consultar(
        "SELECT i.*, m.titulo AS modulo, q.titulo AS examen, q.puntaje_minimo"
        " FROM intentos i LEFT JOIN modulos m ON m.id = i.modulo_id"
        " LEFT JOIN quices q ON q.id = i.quiz_id"
        " WHERE i.asignacion_id = ? ORDER BY i.ciclo DESC, i.finalizado_en DESC",
        (asignacion_id,))

    vueltas, numero = [], {}
    for fila in filas:
        # Se numeran por módulo y vuelta, del más antiguo al más nuevo, para
        # poder decir «intento 2 de Module 1» igual que lo ve el aprendiz.
        clave = (fila["ciclo"], fila["modulo_id"])
        numero[clave] = numero.get(clave, 0) + 1
    orden = dict(numero)
    vistos = {}
    for fila in reversed(filas):
        clave = (fila["ciclo"], fila["modulo_id"])
        vistos[clave] = vistos.get(clave, 0) + 1
        fila = dict(fila)
        fila["numero"] = vistos[clave]
        fila["de"] = orden[clave]
        fila["revision"] = _revisar_intento(fila)
        vueltas.append(fila)
    vueltas.reverse()

    # Leer las respuestas de alguien es mirar un dato personal suyo: queda
    # registrado quién lo hizo, igual que cualquier otra consulta sensible.
    if vueltas:
        registrar("examen.revisar", asignacion["usuario"], asignacion["usuario_id"],
                  f"{asignacion['curso']} · {len(vueltas)} attempt(s)")

    return render_template("admin/intentos.html", a=asignacion, intentos=vueltas)


@bp.post("/assignments/<int:asignacion_id>/reopen")
@instructor_requerido
def reabrir_asignacion(asignacion_id):
    """Reset: la persona vuelve a empezar el curso desde cero.

    Volver a empezar no puede significar que lo anterior no ocurrió. Antes esto
    borraba los intentos del examen, así que de alguien que presentó y perdió
    no quedaba ni rastro: la asignación volvía a «Not started» y el historial
    de la persona decía que nunca lo había intentado.

    Ahora la vuelta que se cierra se guarda —con cómo terminó, qué avance
    llevaba, cuál fue su mejor nota y cuántas veces presentó— y los intentos se
    quedan marcados con el número de vuelta viejo en lugar de desaparecer. La
    persona empieza limpia; el registro no.
    """
    fila = _asignacion_editable(asignacion_id)
    yo = usuario_actual()

    resumen = consultar(
        "SELECT COUNT(*) AS intentos, MAX(puntaje) AS mejor FROM intentos"
        " WHERE asignacion_id = ? AND ciclo = ?",
        (asignacion_id, fila["ciclo"]), uno=True)
    ejecutar(
        "INSERT INTO historial_asignaciones (usuario_id, curso_id, curso_titulo, ciclo,"
        " estado, avance, mejor_puntaje, intentos, asignado_en, fecha_limite, cerrado_en,"
        " cerrado_por, motivo) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'reset')",
        (fila["usuario_id"], fila["curso_id"], fila["curso"], fila["ciclo"],
         fila["estado"], fila["avance"], resumen["mejor"], resumen["intentos"],
         fila["asignado_en"], fila["fecha_limite"], ahora(),
         yo["nombre"] if yo else None))

    # Sube la vuelta. Los intentos de la anterior se quedan donde están, con su
    # número: no los borra nadie, y las consultas del curso en marcha solo
    # miran los de la vuelta en curso.
    ejecutar("UPDATE asignaciones SET estado = 'pendiente', avance = 0, max_posicion = 0,"
             " material_completo = 0, completado_en = NULL, ciclo = ciclo + 1"
             " WHERE id = ?", (asignacion_id,))
    # El avance vive ahora por contenido: hay que limpiar los tres niveles.
    ejecutar("DELETE FROM avance_contenidos WHERE asignacion_id = ?", (asignacion_id,))
    ejecutar("UPDATE avance_modulos SET max_posicion = 0, avance = 0, material_completo = 0,"
             " estado = 'pendiente', completado_en = NULL WHERE asignacion_id = ?",
             (asignacion_id,))
    ejecutar("DELETE FROM encuestas WHERE asignacion_id = ?", (asignacion_id,))

    # El certificado se anula, no se borra: deja de valer y de aparecer, pero
    # la fila queda como rastro de que se emiti\u00f3. Dejarlo vigente mientras la
    # persona repite el curso le dice que ya cumpli\u00f3, y es justo lo contrario.
    anulados = consultar(
        "SELECT codigo FROM certificados WHERE usuario_id = ? AND curso_id = ?"
        " AND anulado_en IS NULL", (fila["usuario_id"], fila["curso_id"]))
    if anulados:
        ejecutar("UPDATE certificados SET anulado_en = ?, anulado_por = ?"
                 " WHERE usuario_id = ? AND curso_id = ? AND anulado_en IS NULL",
                 (ahora(), yo["nombre"] if yo else None,
                  fila["usuario_id"], fila["curso_id"]))
        for c in anulados:
            registrar("certificado.anular", fila["usuario"], asignacion_id,
                      f"{fila['curso']} \u00b7 {c['codigo']} \u00b7 voided by a progress reset")

    registrar("asignacion.reiniciar", fila["usuario"], asignacion_id, fila["curso"])
    cuantos = len(anulados)
    flash(f"\u201c{fila['curso']}\u201d was reset for {fila['usuario']}: they start again from "
          "the first module."
          + (f" {cuantos} certificate{'s' if cuantos != 1 else ''} for this course "
             f"{'were' if cuantos != 1 else 'was'} voided; a new one is issued when they "
             "finish again." if cuantos else ""), "ok")
    return redirect(request.referrer or url_for("admin.asignaciones"))


# --------------------------------------------------------------------------- quices
def _quiz_editable(quiz_id):
    """Carga el examen y corta el paso si el usuario no puede editarlo."""
    quiz = consultar("SELECT * FROM quices WHERE id = ?", (quiz_id,), uno=True)
    if quiz is None:
        abort(404)
    if not puede_editar_curso(quiz):      # los exámenes también llevan creado_por
        abort(403)
    return quiz


def _examenes_disponibles():
    """Exámenes que el usuario puede usar o editar, con su uso actual."""
    yo = usuario_actual()
    filtro, parametros = ("", ()) if es_admin(yo) else (" AND q.creado_por = ?", (yo["id"],))
    return consultar(
        "SELECT q.*, (SELECT COUNT(*) FROM preguntas p WHERE p.quiz_id = q.id) AS preguntas,"
        " (SELECT COUNT(*) FROM modulos m WHERE m.quiz_id = q.id) AS usos,"
        " (SELECT u.nombre FROM usuarios u WHERE u.id = q.creado_por) AS autor"
        " FROM quices q WHERE 1 = 1" + filtro + " ORDER BY q.titulo", parametros)


def _donde_se_usa(quiz_id):
    return consultar(
        "SELECT m.id, m.titulo AS modulo, m.orden, c.id AS curso_id, c.titulo AS curso"
        " FROM modulos m JOIN cursos c ON c.id = m.curso_id"
        " WHERE m.quiz_id = ? ORDER BY c.titulo, m.orden", (quiz_id,))


def _crear_quiz(titulo, por_defecto="Module exam"):
    """Crea un examen vacío a nombre de quien lo pide y devuelve su id."""
    return ejecutar(
        "INSERT INTO quices (titulo, creado_por, puntaje_minimo, intentos_max,"
        " preguntas_por_intento, mezclar, creado_en) VALUES (?, ?, 70, 3, 0, 1, ?)",
        ((titulo or "").strip() or por_defecto, usuario_actual()["id"], ahora()))


def _aplicar_examen(modulo_id, titulo_modulo):
    """Lee del formulario qué examen lleva el módulo y lo engancha.

    El campo `examen` vale '' (sin examen), 'nuevo' (crear uno) o el id de uno
    que ya exista. Devuelve el id del examen, o None si el módulo no lleva.
    """
    eleccion = (request.form.get("examen") or "").strip()
    if not eleccion:
        ejecutar("UPDATE modulos SET quiz_id = NULL WHERE id = ?", (modulo_id,))
        return None
    if eleccion == "nuevo":
        quiz_id = _crear_quiz(f"{titulo_modulo} exam")
    elif eleccion.isdigit():
        quiz_id = _quiz_editable(int(eleccion))["id"]      # 403 si no es suyo
    else:
        return None
    ejecutar("UPDATE modulos SET quiz_id = ? WHERE id = ?", (quiz_id, modulo_id))
    return quiz_id


@bp.route("/exams")
@instructor_requerido
def quices():
    """Biblioteca de exámenes: existen por su cuenta y se reutilizan."""
    filtro, parametros = _mis_cursos_sql()
    sin_examen = consultar(
        "SELECT c.id AS curso_id, c.titulo AS curso, m.id AS modulo_id, m.titulo AS modulo,"
        " m.orden FROM cursos c JOIN modulos m ON m.curso_id = c.id"
        " WHERE m.quiz_id IS NULL" + filtro + " ORDER BY c.titulo, m.orden", parametros)
    return render_template("admin/quices.html", examenes=_examenes_disponibles(),
                           sin_examen=sin_examen)


@bp.post("/exams/create")
@instructor_requerido
def crear_quiz():
    titulo = (request.form.get("titulo") or "").strip()
    if not titulo:
        flash("The exam needs a title.", "error")
        return _volver("admin.quices")
    quiz_id = _crear_quiz(titulo)
    registrar("examen.crear", titulo, quiz_id)
    flash(f"Exam \u201c{titulo}\u201d created. Now load its question bank.", "ok")
    return redirect(url_for("admin.editar_quiz", quiz_id=quiz_id))


@bp.route("/exams/<int:quiz_id>")
@instructor_requerido
def editar_quiz(quiz_id):
    quiz = _quiz_editable(quiz_id)
    preguntas = []
    for pregunta in consultar("SELECT * FROM preguntas WHERE quiz_id = ? ORDER BY orden, id",
                              (quiz_id,)):
        preguntas.append({
            "fila": pregunta,
            "opciones": consultar(
                "SELECT * FROM opciones WHERE pregunta_id = ? ORDER BY orden, id",
                (pregunta["id"],)),
        })
    return render_template("admin/quiz_editor.html", quiz=quiz, preguntas=preguntas,
                           usos=_donde_se_usa(quiz_id))


@bp.post("/exams/<int:quiz_id>/save")
@instructor_requerido
def guardar_quiz(quiz_id):
    _quiz_editable(quiz_id)
    titulo = (request.form.get("titulo") or "").strip() or "Module exam"
    try:
        minimo = max(1, min(100, int(request.form.get("puntaje_minimo") or 70)))
        intentos = max(1, min(10, int(request.form.get("intentos_max") or 3)))
        limite = max(0, int(request.form.get("preguntas_por_intento") or 0))
    except ValueError:
        minimo, intentos, limite = 70, 3, 0
    mezclar = 1 if request.form.get("mezclar") else 0
    ejecutar("UPDATE quices SET titulo = ?, descripcion = ?, puntaje_minimo = ?,"
             " intentos_max = ?, preguntas_por_intento = ?, mezclar = ? WHERE id = ?",
             (titulo, (request.form.get("descripcion") or "").strip(), minimo, intentos,
              limite, mezclar, quiz_id))
    flash("Exam saved.", "ok")
    return redirect(url_for("admin.editar_quiz", quiz_id=quiz_id))


@bp.post("/exams/<int:quiz_id>/delete")
@instructor_requerido
def eliminar_quiz(quiz_id):
    _quiz_editable(quiz_id)
    usos = _donde_se_usa(quiz_id)
    if usos:
        donde = ", ".join(f"{u['curso']} · {u['modulo']}" for u in usos[:3])
        flash(f"This exam is still used by {len(usos)} module(s): {donde}. "
              "Detach it there first.", "error")
        return _volver("admin.quices")
    ejecutar("DELETE FROM quices WHERE id = ?", (quiz_id,))
    flash("Exam deleted.", "ok")
    return _volver("admin.quices")


@bp.post("/modules/<int:modulo_id>/exam")
@instructor_requerido
def examen_del_modulo(modulo_id):
    """Cambia el examen de un módulo: ninguno, uno nuevo o uno que ya existe."""
    modulo = _modulo_editable(modulo_id)
    quiz_id = _aplicar_examen(modulo_id, modulo["titulo"])
    if quiz_id is None:
        flash(f"\u201c{modulo['titulo']}\u201d no longer has an exam. "
              "Finishing its content is enough to complete it.", "ok")
        return redirect(url_for("admin.curso_ajustes", curso_id=modulo["curso_id"]))
    return redirect(url_for("admin.editar_quiz", quiz_id=quiz_id))


@bp.post("/exams/<int:quiz_id>/questions")
@instructor_requerido
def agregar_pregunta(quiz_id):
    _quiz_editable(quiz_id)
    enunciado = (request.form.get("enunciado") or "").strip()
    opciones = [(request.form.get(f"opcion{i}") or "").strip() for i in range(1, 5)]
    opciones_validas = [(i, texto) for i, texto in enumerate(opciones, start=1) if texto]
    correcta = request.form.get("correcta")

    if not enunciado or len(opciones_validas) < 2:
        flash("Write the question and at least two answer options.", "error")
        return redirect(url_for("admin.editar_quiz", quiz_id=quiz_id))
    if correcta not in {str(i) for i, _ in opciones_validas}:
        flash("Mark which of the written options is the correct one.", "error")
        return redirect(url_for("admin.editar_quiz", quiz_id=quiz_id))

    orden = consultar("SELECT IFNULL(MAX(orden), 0) + 1 AS siguiente FROM preguntas"
                      " WHERE quiz_id = ?", (quiz_id,), uno=True)["siguiente"]
    pregunta_id = ejecutar("INSERT INTO preguntas (quiz_id, enunciado, orden) VALUES (?, ?, ?)",
                           (quiz_id, enunciado, orden))
    for indice, (numero, texto) in enumerate(opciones_validas, start=1):
        ejecutar("INSERT INTO opciones (pregunta_id, texto, correcta, orden) VALUES (?, ?, ?, ?)",
                 (pregunta_id, texto, int(str(numero) == correcta), indice))
    flash("Question added to the bank.", "ok")
    return redirect(url_for("admin.editar_quiz", quiz_id=quiz_id))


def _pregunta_editable(pregunta_id):
    pregunta = consultar(
        "SELECT p.*, q.creado_por FROM preguntas p JOIN quices q ON q.id = p.quiz_id"
        " WHERE p.id = ?", (pregunta_id,), uno=True)
    if pregunta is None:
        abort(404)
    if not puede_editar_curso(pregunta):
        abort(403)
    return pregunta


def _renumerar_preguntas(quiz_id):
    for posicion, fila in enumerate(
            consultar("SELECT id FROM preguntas WHERE quiz_id = ? ORDER BY orden, id",
                      (quiz_id,)), start=1):
        ejecutar("UPDATE preguntas SET orden = ? WHERE id = ?", (posicion, fila["id"]))


@bp.post("/questions/<int:pregunta_id>/delete")
@instructor_requerido
def eliminar_pregunta(pregunta_id):
    pregunta = _pregunta_editable(pregunta_id)
    ejecutar("DELETE FROM preguntas WHERE id = ?", (pregunta_id,))
    _renumerar_preguntas(pregunta["quiz_id"])
    flash("Question deleted.", "ok")
    return redirect(url_for("admin.editar_quiz", quiz_id=pregunta["quiz_id"]))


@bp.post("/questions/<int:pregunta_id>/move")
@instructor_requerido
def mover_pregunta(pregunta_id):
    """Sube o baja una pregunta dentro del banco del examen."""
    pregunta = _pregunta_editable(pregunta_id)
    arriba = request.form.get("direccion") == "up"
    vecino = consultar(
        "SELECT id, orden FROM preguntas WHERE quiz_id = ? AND orden "
        + ("< ? ORDER BY orden DESC" if arriba else "> ? ORDER BY orden ASC") + " LIMIT 1",
        (pregunta["quiz_id"], pregunta["orden"]), uno=True)
    if vecino:
        ejecutar("UPDATE preguntas SET orden = ? WHERE id = ?", (vecino["orden"], pregunta_id))
        ejecutar("UPDATE preguntas SET orden = ? WHERE id = ?",
                 (pregunta["orden"], vecino["id"]))
        _renumerar_preguntas(pregunta["quiz_id"])
    return redirect(url_for("admin.editar_quiz", quiz_id=pregunta["quiz_id"]))


@bp.post("/questions/<int:pregunta_id>/edit")
@instructor_requerido
def editar_pregunta(pregunta_id):
    """Reescribe una pregunta del banco: enunciado, opciones y cuál es correcta.

    Las opciones que se quedan se modifican **en su sitio**, conservando su id.
    Borrarlas todas y volver a crearlas sería más corto, pero cada intento ya
    presentado guarda en `intentos.respuestas` el id de la opción que marcó la
    persona: con ids nuevos, ese registro dejaría de poder leerse y se perdería
    la prueba de qué contestó cada quien.
    """
    pregunta = _pregunta_editable(pregunta_id)
    enunciado = (request.form.get("enunciado") or "").strip()

    # Cuatro casillas fijas. Cada una puede traer una opción que ya existe (con
    # su id oculto) o venir vacía para estrenar una.
    casillas = []
    for i in range(1, 5):
        texto = (request.form.get(f"texto{i}") or "").strip()
        bruto = (request.form.get(f"opcion_id{i}") or "").strip()
        casillas.append({"n": i, "texto": texto,
                         "id": int(bruto) if bruto.isdigit() else None})
    llenas = [c for c in casillas if c["texto"]]
    correcta = (request.form.get("correcta") or "").strip()

    if not enunciado:
        flash("The question cannot be empty.", "error")
        return redirect(url_for("admin.editar_quiz", quiz_id=pregunta["quiz_id"]))
    if len(llenas) < 2:
        flash("A question needs at least two answer options.", "error")
        return redirect(url_for("admin.editar_quiz", quiz_id=pregunta["quiz_id"]))
    if correcta not in {str(c["n"]) for c in llenas}:
        flash("Mark which of the written options is the correct one. If you emptied the option "
              "that was correct, pick the new one.", "error")
        return redirect(url_for("admin.editar_quiz", quiz_id=pregunta["quiz_id"]))

    antes = consultar("SELECT id, texto, correcta FROM opciones WHERE pregunta_id = ?"
                      " ORDER BY orden, id", (pregunta_id,))
    ejecutar("UPDATE preguntas SET enunciado = ? WHERE id = ?", (enunciado, pregunta_id))

    conservados = set()
    for orden, casilla in enumerate(llenas, start=1):
        es_correcta = int(str(casilla["n"]) == correcta)
        if casilla["id"]:
            ejecutar("UPDATE opciones SET texto = ?, correcta = ?, orden = ?"
                     " WHERE id = ? AND pregunta_id = ?",
                     (casilla["texto"], es_correcta, orden, casilla["id"], pregunta_id))
            conservados.add(casilla["id"])
        else:
            ejecutar("INSERT INTO opciones (pregunta_id, texto, correcta, orden)"
                     " VALUES (?, ?, ?, ?)",
                     (pregunta_id, casilla["texto"], es_correcta, orden))

    # Solo se borran las que el formulario dejó en blanco.
    for vieja in antes:
        if vieja["id"] not in conservados:
            ejecutar("DELETE FROM opciones WHERE id = ? AND pregunta_id = ?",
                     (vieja["id"], pregunta_id))

    cambio_respuesta = next((o["texto"] for o in antes if o["correcta"]), None)
    nueva_respuesta = next(c["texto"] for c in llenas if str(c["n"]) == correcta)
    detalle = f"{len(llenas)} option(s)"
    if cambio_respuesta != nueva_respuesta:
        # Que cambie la respuesta correcta de un examen ya presentado no es un
        # detalle: tiene que poder rastrearse quién lo hizo y cuándo.
        detalle += f" · correct answer changed to “{nueva_respuesta[:60]}”"
    registrar("pregunta.editar", enunciado[:70], pregunta_id, detalle)

    flash("Question updated." + (" The correct answer changed; scores already recorded are not "
                                 "recalculated." if cambio_respuesta != nueva_respuesta else ""),
          "ok")
    return redirect(url_for("admin.editar_quiz", quiz_id=pregunta["quiz_id"]))


# --------------------------------------------------------------------------- ficha de usuario
@bp.route("/users/<int:usuario_id>")
@instructor_requerido
def ficha_usuario(usuario_id):
    """Todo lo de una persona: estadísticas, cursos y certificados."""
    persona = consultar("SELECT * FROM usuarios WHERE id = ?", (usuario_id,), uno=True)
    if persona is None:
        abort(404)
    hoy = hoy_local()

    # El instructor solo ve lo que pasa en sus cursos; el admin lo ve todo.
    filtro, parametros = _mis_cursos_sql()
    asignaciones = consultar(
        "SELECT a.*, c.titulo AS curso, c.id AS curso_id, c.categoria, c.horas,"
        " c.one_time, c.vigencia_meses, ce.codigo AS certificado, ce.emitido_en,"
        " (SELECT MAX(i.puntaje) FROM intentos i WHERE i.asignacion_id = a.id"
           "   AND i.ciclo = a.ciclo) AS puntaje,"
        # Sin filtrar por vuelta a propósito: después de un reinicio la vuelta
        # en curso no tiene intentos, pero los de antes siguen guardados y son
        # justo los que alguien quiere revisar —la persona perdió y por eso se
        # le reinició—. Esto decide si se ofrece el enlace a las respuestas.
        " (SELECT COUNT(*) FROM intentos i WHERE i.asignacion_id = a.id) AS presentaciones,"
        " (SELECT COUNT(*) FROM modulos m WHERE m.curso_id = c.id) AS modulos"
        " FROM asignaciones a JOIN cursos c ON c.id = a.curso_id"
        " LEFT JOIN certificados ce ON ce.usuario_id = a.usuario_id"
        "   AND ce.curso_id = a.curso_id AND ce.anulado_en IS NULL"
        " WHERE a.usuario_id = ?" + filtro + " ORDER BY a.asignado_en DESC",
        (usuario_id,) + parametros)

    # Las vueltas cerradas de esta persona, pegadas al curso al que pertenecen.
    # Sin esto, reiniciarle un curso a alguien borraba de su ficha que ya lo
    # había tenido y lo había perdido.
    previas = {}
    for h in consultar(
            "SELECT * FROM historial_asignaciones WHERE usuario_id = ?"
            " ORDER BY ciclo DESC", (usuario_id,)):
        previas.setdefault(h["curso_id"], []).append(h)

    filas = []
    for fila in asignaciones:
        filas.append({
            "a": fila,
            "vencido": bool(fila["fecha_limite"] and fila["fecha_limite"] < hoy
                            and fila["estado"] != "aprobado"),
            "previas": previas.get(fila["curso_id"], []),
        })

    certificados = consultar(
        "SELECT ce.*, COALESCE(c.titulo, ce.curso_titulo) AS curso, c.one_time,"
        " COALESCE(c.vigencia_meses, ce.vigencia_meses_emision) AS vigencia_meses,"
        " (c.id IS NULL) AS curso_borrado FROM certificados ce"
        " LEFT JOIN cursos c ON c.id = ce.curso_id WHERE ce.usuario_id = ?" + filtro
        # Aquí sí salen los anulados, rotulados: la ficha es el historial de la
        # persona y esconder que tuvo un certificado sería falsear el registro.
        + " ORDER BY (ce.anulado_en IS NOT NULL), ce.emitido_en DESC",
        (usuario_id,) + parametros)
    certificados = [_con_vencimiento(c) for c in certificados]

    total = len(filas)
    aprobados = sum(1 for f in filas if f["a"]["estado"] == "aprobado")
    notas = [f["a"]["puntaje"] for f in filas if f["a"]["puntaje"] is not None]
    estadisticas = {
        "total": total,
        "aprobados": aprobados,
        "pendientes": total - aprobados,
        "vencidos": sum(1 for f in filas if f["vencido"]),
        "cumplimiento": round(100 * aprobados / total) if total else 0,
        "promedio": round(sum(notas) / len(notas)) if notas else None,
        "horas": round(sum(f["a"]["horas"] or 0 for f in filas
                           if f["a"]["estado"] == "aprobado"), 1),
        "certificados": len(certificados),
    }
    return render_template("admin/usuario_ficha.html", persona=persona, filas=filas,
                           certificados=certificados, est=estadisticas, estados=ESTADOS,
                           hoy=hoy,
                           sus_grupos=consultar(
                               "SELECT g.id, g.nombre FROM usuario_grupos ug"
                               " JOIN grupos g ON g.id = ug.grupo_id"
                               " WHERE ug.usuario_id = ? ORDER BY g.nombre", (usuario_id,)))


@bp.route("/certificate/<codigo>/image.png")
@instructor_requerido
def imagen_certificado(codigo):
    """El certificado como imagen, para la previsualización.

    Un PDF embebido depende de que el navegador traiga visor y de que no esté
    configurado para descargar; una imagen se ve siempre. Se guarda al lado del
    PDF para no volver a generarla en cada visita.
    """
    certificado = consultar(
        "SELECT ce.*, c.creado_por FROM certificados ce"
        " LEFT JOIN cursos c ON c.id = ce.curso_id WHERE ce.codigo = ?", (codigo,), uno=True)
    if certificado is None:
        abort(404)
    if not es_admin() and not puede_editar_curso(certificado):
        abort(403)
    pdf = config.CERT_DIR / certificado["archivo"]
    if not pdf.exists():
        abort(404)

    imagen = pdf.with_suffix(".vista.webp")
    if not imagen.exists() or imagen.stat().st_mtime < pdf.stat().st_mtime:
        try:
            import pypdfium2 as pdfium
            documento = pdfium.PdfDocument(str(pdf))
            documento[0].render(scale=2.0).to_pil().convert("RGB").save(
                imagen, format="WEBP", quality=88, method=4)
            documento.close()
        except Exception as error:
            print(f"[certificado] no se pudo dibujar {codigo}: {error}", flush=True)
            abort(404)
    return send_file(imagen, mimetype="image/webp", max_age=3600)


@bp.route("/certificate/<codigo>/preview")
@instructor_requerido
def previsualizar_certificado(codigo):
    """Pantalla con el certificado embebido, con descargar y cancelar."""
    certificado = consultar(
        "SELECT ce.*, u.nombre AS usuario, u.email,"
        " COALESCE(c.titulo, ce.curso_titulo) AS curso, (c.id IS NULL) AS curso_borrado,"
        " c.creado_por FROM certificados ce JOIN usuarios u ON u.id = ce.usuario_id"
        " LEFT JOIN cursos c ON c.id = ce.curso_id WHERE ce.codigo = ?", (codigo,), uno=True)
    if certificado is None:
        abort(404)
    if not es_admin() and not puede_editar_curso(certificado):
        abort(403)
    return render_template("admin/certificado_preview.html", c=certificado,
                           volver=request.args.get("volver") or
                           url_for("admin.ficha_usuario", usuario_id=certificado["usuario_id"]))


# --------------------------------------------------------------------------- bitácora
# Cuántas entradas se pintan en pantalla. El registro entero sale por el CSV.
TOPE_BITACORA = 400

# Qué dice cada acción en palabras. Vive aquí y no en la plantilla porque la
# descarga para auditoría tiene que decir exactamente lo mismo que la pantalla.
FRASES_BITACORA = {
    "curso.crear": "created the course",
    "curso.editar": "edited the course",
    "curso.eliminar": "deleted the course",
    "curso.estado": "changed the visibility of",
    "curso.instructor_agregar": "gave course access to",
    "curso.instructor_quitar": "removed course access from",
    "modulo.crear": "added the module",
    "modulo.editar": "edited the module",
    "modulo.eliminar": "deleted the module",
    "contenido.agregar": "added material to",
    "contenido.eliminar": "removed material:",
    "examen.crear": "created the exam",
    "examen.editar": "edited the exam",
    "examen.eliminar": "deleted the exam",
    "pregunta.agregar": "added a question to",
    "pregunta.editar": "edited the question",
    "pregunta.eliminar": "deleted a question from",
    "usuario.crear": "created the user",
    "usuario.editar": "edited the user",
    "usuario.correo": "changed the sign-in email of",
    "usuario.eliminar": "deleted the user",
    "usuario.estado": "changed the status of",
    "usuario.importar": "imported users from a file:",
    "grupo.crear": "created the group",
    "grupo.editar": "changed the group",
    "grupo.eliminar": "deleted the group",
    "asignacion.crear": "assigned training:",
    "asignacion.eliminar": "unenrolled",
    "asignacion.reiniciar": "reset the training of",
    "certificado.importar": "imported a record for",
    "certificado.reenviar": "resent the certificate of",
    "correo.reenviar": "forwarded a notification sent to",
    "datos.exportar": "exported the training data of",
    "certificado.exportar": "downloaded all certificates of",
    "certificado.anular": "voided the certificate of",
    "certificado.eliminar": "deleted the certificate of",
    "certificado.regenerar": "rebuilt the certificate of",
    "contenido.descargar": "downloaded the material",
    "config.guardar": "changed the settings",
    "plantilla.subir": "uploaded a certificate template",
    "material.terminar": "finished the material",
    "curso.iniciar": "started the course",
    "curso.terminar": "completed the course",
    "examen.presentar": "took the exam",
    "examen.revisar": "reviewed the exam answers of",
    "encuesta.enviar": "rated the course",
    "clave.cambiar": "changed their password",
    "sesion.entrar": "signed in",
    "sesion.salir": "signed out",
    "sesion.fallida": "failed to sign in as",
    "bitacora.exportar": "downloaded the activity log",
}

# Familias para el filtro por tipo: el timeline completo mezcla cosas muy
# distintas y casi nunca se quieren todas a la vez.
FAMILIAS_BITACORA = {
    "learners": ("curso.iniciar", "curso.terminar", "examen.presentar",
                 "material.terminar", "encuesta.enviar"),
    "disen": ("curso.", "modulo.", "contenido.", "examen.crear", "examen.editar",
              "examen.eliminar", "pregunta.", "admin.guardar_quiz",
              "admin.agregar_pregunta", "admin.mover_pregunta",
              "admin.editar_pregunta", "admin.eliminar_pregunta",
              "admin.mover_modulo", "admin.mover_contenido",
              "admin.renombrar_contenido", "admin.examen_del_modulo"),
    "gestion": ("usuario.", "grupo.", "asignacion.", "certificado.", "config.", "plantilla.",
                "admin.cambiar_estado_usuario", "admin.eliminar_usuario",
                "admin.importar", "admin.subir_plantilla", "admin.reenviar_certificado"),
    "sesion": ("sesion.", "clave."),
}


def _dia(valor):
    """Una fecha YYYY-MM-DD del formulario, o None si viene vacía o rara."""
    valor = (valor or "").strip()
    try:
        return datetime.strptime(valor, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        return None


def _filtros_bitacora():
    """El WHERE del registro, uno solo para la pantalla y para la descarga.

    Que la descarga tenga sus propios filtros sería la forma segura de que un
    día dejen de coincidir y el archivo de auditoría no diga lo mismo que la
    pantalla desde la que se pidió.
    """
    busqueda = (request.args.get("q") or "").strip()
    quien = (request.args.get("usuario") or "").strip()
    tipo = (request.args.get("tipo") or "").strip()
    desde, hasta = _dia(request.args.get("desde")), _dia(request.args.get("hasta"))
    # Al revés no devuelve nada y parece que no hubiera actividad; se enderezan.
    if desde and hasta and desde > hasta:
        desde, hasta = hasta, desde

    sql = "SELECT * FROM bitacora WHERE 1 = 1"
    parametros = []
    if busqueda:
        sql += " AND (accion LIKE ? OR IFNULL(objeto,'') LIKE ? OR IFNULL(detalle,'') LIKE ?)"
        parametros += [f"%{busqueda}%"] * 3
    if quien.isdigit():
        sql += " AND usuario_id = ?"
        parametros.append(int(quien))
    if tipo in FAMILIAS_BITACORA:
        prefijos = FAMILIAS_BITACORA[tipo]
        sql += " AND (" + " OR ".join("accion LIKE ?" for _ in prefijos) + ")"
        parametros += [f"{pre}%" for pre in prefijos]
    # Las marcas se guardan como "2026-11-10T00:41:00+00:00": los primeros diez
    # caracteres son la fecha UTC y se comparan como texto sin ambigüedad.
    if desde:
        sql += " AND substr(creado_en, 1, 10) >= ?"
        parametros.append(desde)
    if hasta:
        sql += " AND substr(creado_en, 1, 10) <= ?"
        parametros.append(hasta)

    return sql, parametros, {"q": busqueda, "usuario": quien, "tipo": tipo,
                             "desde": desde or "", "hasta": hasta or ""}


@bp.route("/activity")
@admin_requerido
def actividad():
    """Timeline de lo que se ha hecho en la plataforma."""
    sql, parametros, filtros = _filtros_bitacora()
    filas = consultar(sql + " ORDER BY creado_en DESC, id DESC LIMIT ?",
                      tuple(parametros) + (TOPE_BITACORA,))
    # Cuántas hay en total con esos mismos filtros: así la nota puede decir si
    # lo que se ve en pantalla es todo o es un recorte.
    total = consultar(sql.replace("SELECT * FROM bitacora", "SELECT COUNT(*) AS n FROM bitacora", 1),
                      tuple(parametros), uno=True)["n"]

    # Agrupadas por día, que es como se lee un timeline. El día es el UTC, el
    # mismo con el que se muestra la hora: agrupar por un huso y rotular con
    # otro pondría una entrada bajo un encabezado que no le corresponde.
    dias, orden = {}, []
    for fila in filas:
        clave = (fila["creado_en"] or "")[:10]
        if clave not in dias:
            dias[clave] = []
            orden.append(clave)
        dias[clave].append(fila)

    return render_template("admin/actividad.html", dias=[(d, dias[d]) for d in orden],
                           mostradas=len(filas), total=total, tope=TOPE_BITACORA,
                           frases=FRASES_BITACORA, **filtros,
                           personas=consultar("SELECT DISTINCT b.usuario_id AS id,"
                                              " b.usuario_nombre AS nombre FROM bitacora b"
                                              " WHERE b.usuario_id IS NOT NULL"
                                              " ORDER BY b.usuario_nombre"),
                           hoy=datetime.now(timezone.utc).strftime("%Y-%m-%d"))


@bp.route("/activity.csv")
@admin_requerido
def exportar_actividad():
    """El registro completo, con los mismos filtros, para una auditoría.

    Sin el tope de la pantalla: aquí sale todo lo que cumpla el filtro. Se
    entrega en trozos para no armar el archivo entero en memoria, que en un
    servidor de 1 GB con un registro largo sería un problema.
    """
    sql, parametros, filtros = _filtros_bitacora()
    filas = consultar(sql + " ORDER BY creado_en DESC, id DESC", tuple(parametros))
    registrar("bitacora.exportar", None, None,
              f"{len(filas)} entries" + (f" · {filtros['desde']} to {filtros['hasta']}"
                                         if filtros["desde"] or filtros["hasta"] else ""))

    def lineas():
        import csv as csv_lib
        import io as io_lib
        bufer = io_lib.StringIO()
        escritor = csv_lib.writer(bufer, lineterminator="\n")

        def volcar():
            dato = bufer.getvalue()
            bufer.seek(0)
            bufer.truncate(0)
            return dato

        # El BOM hace que Excel abra el archivo en UTF-8 y no parta los acentos.
        yield "\ufeff"
        escritor.writerow(["Timestamp (UTC)", "Date (UTC)", "Time (UTC)", "Who",
                           "Action", "What happened", "Object", "Detail"])
        yield volcar()
        for f in filas:
            marca = f["creado_en"] or ""
            escritor.writerow([marca, marca[:10], marca[11:16],
                               f["usuario_nombre"] or "System", f["accion"],
                               FRASES_BITACORA.get(f["accion"], f["accion"]),
                               f["objeto"] or "", f["detalle"] or ""])
            yield volcar()

    marca = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
    nombre = f"alerion-activity-{marca}-UTC.csv"
    respuesta = Response(lineas(), mimetype="text/csv; charset=utf-8")
    respuesta.headers["Content-Disposition"] = f'attachment; filename="{nombre}"'
    return respuesta


# --------------------------------------------------------------------------- reportes
@bp.route("/summary")
@instructor_requerido
def resumen():
    curso_id = request.args.get("curso_id") or ""
    estado = request.args.get("estado") or ""
    busqueda = (request.args.get("q") or "").strip()

    sql = ("SELECT a.*, u.nombre AS usuario, u.email, u.cargo, c.titulo AS curso,"
           " c.categoria, ce.codigo AS certificado,"
           " (SELECT MAX(i.puntaje) FROM intentos i WHERE i.asignacion_id = a.id"
           "   AND i.ciclo = a.ciclo) AS puntaje"
           " FROM asignaciones a JOIN usuarios u ON u.id = a.usuario_id"
           " JOIN cursos c ON c.id = a.curso_id"
           " LEFT JOIN certificados ce ON ce.usuario_id = a.usuario_id"
           "   AND ce.curso_id = a.curso_id AND ce.anulado_en IS NULL"
           " WHERE 1 = 1")
    filtro, propios = _mis_cursos_sql()
    sql += filtro
    parametros = list(propios)
    if curso_id.isdigit():
        sql += " AND c.id = ?"
        parametros.append(int(curso_id))
    if estado in ESTADOS:
        sql += " AND a.estado = ?"
        parametros.append(estado)
    elif estado == "pendientes":
        sql += " AND a.estado <> 'aprobado'"
    if busqueda:
        sql += " AND (u.nombre LIKE ? OR u.email LIKE ? OR c.titulo LIKE ?)"
        parametros += [f"%{busqueda}%"] * 3
    sql += (" ORDER BY CASE a.estado WHEN 'aprobado' THEN 1 ELSE 0 END,"
            " a.fecha_limite IS NULL, a.fecha_limite, u.nombre")

    filas = consultar(sql, tuple(parametros))
    aprobados = sum(1 for f in filas if f["estado"] == "aprobado")
    return render_template("admin/resumen.html", filas=filas, aprobados=aprobados,
                           pendientes=len(filas) - aprobados, estados=ESTADOS,
                           cursos=consultar("SELECT c.id, c.titulo FROM cursos c"
                                            " WHERE 1 = 1" + filtro + " ORDER BY c.titulo",
                                            propios),
                           curso_id=curso_id, estado=estado, q=busqueda, hoy=hoy_local())


def _con_vencimiento(fila):
    """Añade la fecha de vencimiento del certificado.

    Un curso marcado one time no vence nunca, así que no entra en el control.
    """
    datos = dict(fila)
    if fila["one_time"] or not fila["vigencia_meses"]:
        datos["vence_en"] = None
        datos["vencido"] = False
        datos["una_vez"] = bool(fila["one_time"])
    else:
        datos["vence_en"] = sumar_meses(fila["emitido_en"], fila["vigencia_meses"])
        datos["vencido"] = datos["vence_en"][:10] < hoy_local()
        datos["una_vez"] = False
    return datos


def _certificados_filtrados(origen):
    """Los certificados que coinciden con los filtros de la pantalla.

    Lo usan la lista y el regenerado en lote, a propósito: así lo que se
    regenera es exactamente lo que se está viendo, sin que una consulta se
    quede atrás de la otra. `origen` es request.args al listar y request.form
    al regenerar, porque el lote viaja en el formulario.
    """
    usuario = (origen.get("usuario") or "").strip()
    curso = (origen.get("curso") or "").strip()
    estado = origen.get("estado") or ""
    sql = ("SELECT ce.*, u.nombre AS usuario, u.email,"
           " COALESCE(c.titulo, ce.curso_titulo) AS curso,"
           " (c.id IS NULL) AS curso_borrado,"
           " COALESCE(c.vigencia_meses, ce.vigencia_meses_emision) AS vigencia_meses,"
           " c.one_time"
           " FROM certificados ce JOIN usuarios u ON u.id = ce.usuario_id"
           " LEFT JOIN cursos c ON c.id = ce.curso_id WHERE 1 = 1")
    # Por defecto se listan los que valen. Los anulados siguen ahí, detrás del
    # filtro: son el rastro de que algo se emitió y después se dejó sin efecto.
    anulados = estado == "anulados"
    sql += " AND ce.anulado_en IS NOT NULL" if anulados else " AND ce.anulado_en IS NULL"
    parametros = []
    if usuario:
        sql += " AND (u.nombre LIKE ? OR u.email LIKE ?)"
        parametros += [f"%{usuario}%"] * 2
    if curso:
        # Busca también por el título guardado, o los certificados de un curso
        # borrado no aparecerían al buscarlos por su nombre.
        sql += " AND COALESCE(c.titulo, ce.curso_titulo) LIKE ?"
        parametros.append(f"%{curso}%")
    sql += " ORDER BY ce.emitido_en DESC"
    filas = [_con_vencimiento(fila) for fila in consultar(sql, tuple(parametros))]
    if estado == "vencidos":
        filas = [f for f in filas if f["vencido"]]
    return filas, {"usuario": usuario, "curso": curso, "estado": estado, "anulados": anulados}


@bp.route("/certificates")
@admin_requerido
def certificados():
    filas, filtros = _certificados_filtrados(request.args)
    usuario, curso, anulados = filtros["usuario"], filtros["curso"], filtros["anulados"]
    return render_template("admin/certificados.html", certificados=filas,
                           usuario=usuario, curso=curso, anulados=anulados,
                           estado=request.args.get("estado") or "",
                           vencidos=sum(1 for f in filas if f["vencido"]))


def _regenerar_pdf(certificado, ajustes):
    """Rehace el PDF de un certificado con la plantilla y la firma de hoy.

    Lo que dice el certificado NO se toca: la persona, el curso, la nota, el
    código y las fechas salen de la fila, no de lo que haya ahora. Lo único que
    se renueva es la presentación —plantilla, firma, nombre y logo de la
    organización—, que es justo lo que se arregla cuando quedó mal configurada.

    Devuelve (ok, motivo). No regenera un anulado ni uno de un curso borrado,
    y el motivo explica por qué.
    """
    if certificado["anulado_en"]:
        return False, "it is voided"
    if certificado["origen"] == "importado" and not (certificado["archivo"] or "").strip():
        return False, "it is an imported record with no PDF"

    curso = consultar("SELECT * FROM cursos WHERE id = ?",
                      (certificado["curso_id"],), uno=True)
    if curso is None:
        # Sin curso no hay firma: regenerarlo lo devolvería sin firmar, que es
        # peor que dejar el PDF que la persona ya tiene.
        return False, "its course was deleted, so there is no signature to apply"

    usuario = consultar("SELECT * FROM usuarios WHERE id = ?",
                        (certificado["usuario_id"],), uno=True)
    if usuario is None:
        return False, "the person no longer exists"

    # La fecha de ejecución es la de la asignación, igual que al emitirlo. Si la
    # asignación ya no está, se cae a la fecha de emisión guardada.
    asignacion = consultar("SELECT completado_en FROM asignaciones WHERE usuario_id = ?"
                           " AND curso_id = ?",
                           (certificado["usuario_id"], certificado["curso_id"]), uno=True)
    completado = (asignacion["completado_en"] if asignacion and asignacion["completado_en"]
                  else certificado["emitido_en"])

    ruta = cert.generar(usuario, curso, certificado["puntaje"], certificado["codigo"],
                        ajustes, emitido_en=certificado["emitido_en"],
                        completado_en=completado)
    if ruta.name != (certificado["archivo"] or ""):
        ejecutar("UPDATE certificados SET archivo = ? WHERE id = ?",
                 (ruta.name, certificado["id"]))
    return True, ""


@bp.post("/certificates/<codigo>/regenerate")
@admin_requerido
def regenerar_certificado(codigo):
    """Rehace un certificado con la plantilla actual."""
    certificado = consultar(
        "SELECT ce.*, u.nombre AS usuario, COALESCE(c.titulo, ce.curso_titulo) AS curso"
        " FROM certificados ce JOIN usuarios u ON u.id = ce.usuario_id"
        " LEFT JOIN cursos c ON c.id = ce.curso_id WHERE ce.codigo = ?", (codigo,), uno=True)
    if certificado is None:
        abort(404)

    ok, motivo = _regenerar_pdf(certificado, obtener_config())
    if not ok:
        flash(f"Certificate {codigo} was not regenerated because {motivo}.", "error")
        return _volver("admin.certificados")

    registrar("certificado.regenerar", certificado["usuario"], certificado["usuario_id"],
              f"{codigo} · {certificado['curso']} · rebuilt with the current template")
    flash(f"Certificate {codigo} was rebuilt with the current template and signature. "
          "What it says did not change.", "ok")
    return _volver("admin.certificados")


@bp.post("/certificates/regenerate-all")
@admin_requerido
def regenerar_certificados():
    """Rehace de una vez todos los que coinciden con el filtro en pantalla.

    Cuando una plantilla queda mal configurada no sale mal un certificado: salen
    mal todos los que se emitieron bajo ella. Uno por uno no es una opción.
    """
    filas, filtros = _certificados_filtrados(request.form)
    ajustes = obtener_config()
    hechos, saltados = [], {}
    for fila in filas:
        ok, motivo = _regenerar_pdf(fila, ajustes)
        if ok:
            hechos.append(fila["codigo"])
        else:
            saltados[motivo] = saltados.get(motivo, 0) + 1

    if hechos:
        alcance = " · ".join(f"{k}={v}" for k, v in filtros.items() if v) or "all certificates"
        registrar("certificado.regenerar", f"{len(hechos)} certificate(s)", None,
                  f"rebuilt with the current template · filter: {alcance}")

    mensaje = (f"{len(hechos)} certificate(s) rebuilt with the current template and signature. "
               "What they say did not change.") if hechos else "No certificate was rebuilt."
    for motivo, cuantos in saltados.items():
        mensaje += f" {cuantos} skipped because {motivo}."
    flash(mensaje, "ok" if hechos else "error")
    return _volver("admin.certificados")


@bp.post("/certificates/<codigo>/delete")
@admin_requerido
def eliminar_certificado(codigo):
    """Borra un certificado que nunca debió existir.

    Es distinto de anular. Anular dice «esto ya no vale» y conserva la fila,
    porque el certificado sí se emitió. Esto es para lo otro: la fila sobrante
    de una prueba, de una asignación equivocada, o el montón de anulados que
    deja reiniciarle el curso a alguien varias veces.

    Lo que se va es la fila y el PDF. Lo que queda es el renglón en la
    bitácora, con todo lo que la fila decía: quién, qué curso, qué nota, qué
    día se emitió y si estaba anulado. Si alguien pregunta después por qué el
    historial de una persona tiene un hueco, la respuesta está escrita.
    """
    certificado = consultar(
        "SELECT ce.*, u.nombre AS usuario, u.email,"
        " COALESCE(c.titulo, ce.curso_titulo) AS curso FROM certificados ce"
        " JOIN usuarios u ON u.id = ce.usuario_id LEFT JOIN cursos c ON c.id = ce.curso_id"
        " WHERE ce.codigo = ?", (codigo,), uno=True)
    if certificado is None:
        abort(404)

    estado = "voided" if certificado["anulado_en"] else "valid"
    registrar("certificado.eliminar", certificado["usuario"], certificado["usuario_id"],
              f"{codigo} · {certificado['curso']} · {certificado['puntaje']:.0f}/100 ·"
              f" issued {str(certificado['emitido_en'])[:10]} · was {estado}")

    # El PDF se va con la fila. Si se quedara en disco, el script de
    # recuperación lo vería como huérfano y lo devolvería al historial.
    archivo = (certificado["archivo"] or "").strip()
    if archivo:
        try:
            (config.CERT_DIR / archivo).unlink(missing_ok=True)
        except OSError as error:                # no se puede borrar: no es motivo para abortar
            print(f"[certificados] no se pudo borrar {archivo}: {error}", flush=True)

    ejecutar("DELETE FROM certificados WHERE id = ?", (certificado["id"],))
    flash(f"Certificate {codigo} of {certificado['usuario']} was deleted. "
          "It stays in the Activity log.", "ok")
    return _volver("admin.certificados")


@bp.post("/certificates/<codigo>/resend")
@admin_requerido
def reenviar_certificado(codigo):
    certificado = consultar(
        "SELECT ce.*, u.nombre, u.email, COALESCE(c.titulo, ce.curso_titulo) AS titulo"
        " FROM certificados ce"
        " JOIN usuarios u ON u.id = ce.usuario_id LEFT JOIN cursos c ON c.id = ce.curso_id"
        " WHERE ce.codigo = ?", (codigo,), uno=True)
    if certificado is None:
        abort(404)
    if certificado["anulado_en"]:
        flash("That certificate was voided and cannot be sent.", "error")
        return _volver("admin.certificados")
    ajustes = obtener_config()
    usuario = consultar("SELECT * FROM usuarios WHERE id = ?", (certificado["usuario_id"],), uno=True)
    # El curso puede haberse borrado después de emitir: entonces los datos
    # salen de la copia guardada en el propio certificado.
    curso = cert.curso_de(certificado, consultar(
        "SELECT * FROM cursos WHERE id = ?", (certificado["curso_id"],), uno=True))
    ruta = config.CERT_DIR / certificado["archivo"]
    if not ruta.exists():
        ruta = cert.generar(usuario, curso, certificado["puntaje"], codigo, ajustes,
                            completado_en=certificado["emitido_en"])
    asunto = f"Certificate of Training · {curso['titulo']}"
    destinos = [usuario["email"]]
    if ajustes.get("admin_email"):
        destinos.append(ajustes["admin_email"])
    mailer.enviar(ajustes, destinos, asunto,
                  mailer.cuerpo_certificado(usuario, curso, certificado["puntaje"], codigo, ajustes),
                  mailer.Adjunto(ruta, cert.nombre_archivo(usuario["nombre"], codigo)))
    flash(f"Certificate {codigo} resent to {', '.join(destinos)}.", "ok")
    return redirect(request.referrer or url_for("admin.certificados"))


# --------------------------------------------------------------------------- configuración
# --------------------------------------------------------------------------- importación
@bp.route("/import")
@admin_requerido
def importar():
    recientes = consultar(
        "SELECT ce.*, u.nombre AS usuario, COALESCE(c.titulo, ce.curso_titulo) AS curso"
        " FROM certificados ce"
        " JOIN usuarios u ON u.id = ce.usuario_id LEFT JOIN cursos c ON c.id = ce.curso_id"
        " WHERE ce.origen = 'importado' ORDER BY ce.id DESC LIMIT 25")
    return render_template(
        "admin/importar.html", recientes=recientes,
        usuarios=consultar("SELECT * FROM usuarios WHERE activo = 1 ORDER BY nombre"),
        cursos=consultar("SELECT * FROM cursos ORDER BY titulo"))


@bp.post("/import")
@admin_requerido
def importar_registro():
    usuario_id = request.form.get("usuario_id")
    curso_id = request.form.get("curso_id")
    fecha = (request.form.get("fecha") or "").strip()
    if not usuario_id or not curso_id or not fecha:
        flash("Person, course and completion date are required.", "error")
        return _volver("admin.importar")

    usuario = consultar("SELECT * FROM usuarios WHERE id = ?", (usuario_id,), uno=True)
    curso = consultar("SELECT * FROM cursos WHERE id = ?", (curso_id,), uno=True)
    if usuario is None or curso is None:
        abort(404)
    try:
        puntaje = float(request.form.get("puntaje") or 100)
    except ValueError:
        puntaje = 100

    # La asignación se marca aprobada para que cuente en el training summary.
    asignacion = consultar("SELECT * FROM asignaciones WHERE usuario_id = ? AND curso_id = ?",
                           (usuario_id, curso_id), uno=True)
    if asignacion is None:
        asignacion_id = ejecutar(
            "INSERT INTO asignaciones (usuario_id, curso_id, asignado_en, fecha_limite, avance,"
            " estado, completado_en) VALUES (?, ?, ?, NULL, 100, 'aprobado', ?)",
            (usuario_id, curso_id, fecha, fecha))
    else:
        asignacion_id = asignacion["id"]
        ejecutar("UPDATE asignaciones SET avance = 100, estado = 'aprobado', completado_en = ?"
                 " WHERE id = ?", (fecha, asignacion_id))
    for modulo in consultar("SELECT id FROM modulos WHERE curso_id = ?", (curso_id,)):
        ejecutar("INSERT OR IGNORE INTO avance_modulos (asignacion_id, modulo_id) VALUES (?, ?)",
                 (asignacion_id, modulo["id"]))
        ejecutar("UPDATE avance_modulos SET avance = 100, material_completo = 1,"
                 " estado = 'aprobado', completado_en = ? WHERE asignacion_id = ? AND modulo_id = ?",
                 (fecha, asignacion_id, modulo["id"]))

    # El PDF es opcional: si no lo suben, queda el registro sin archivo adjunto.
    archivo = request.files.get("certificado")
    codigo = (request.form.get("codigo") or "").strip() or cert.nuevo_codigo()
    nombre_archivo = ""
    if archivo and archivo.filename:
        if not archivo.filename.lower().endswith(".pdf"):
            flash("The certificate file must be a PDF.", "error")
            return _volver("admin.importar")
        nombre_archivo = f"{codigo}.pdf"
        archivo.save(config.CERT_DIR / nombre_archivo)

    existente = consultar("SELECT * FROM certificados WHERE usuario_id = ? AND curso_id = ?"
                          " AND anulado_en IS NULL ORDER BY id DESC",
                          (usuario_id, curso_id), uno=True)
    if existente:
        ejecutar("UPDATE certificados SET codigo = ?, puntaje = ?, archivo = ?,"
                 " origen = 'importado', emitido_en = ? WHERE id = ?",
                 (codigo, puntaje, nombre_archivo or existente["archivo"], fecha, existente["id"]))
    else:
        ejecutar("INSERT INTO certificados (codigo, usuario_id, curso_id, curso_titulo,"
                 " vigencia_meses_emision, intento_id, puntaje, archivo, origen, emitido_en)"
                 " VALUES (?, ?, ?, ?, ?, NULL, ?, ?, 'importado', ?)",
                 (codigo, usuario_id, curso_id, curso["titulo"], curso["vigencia_meses"],
                  puntaje, nombre_archivo, fecha))

    flash(f"Record imported for {usuario['nombre']} · {curso['titulo']}.", "ok")
    return _volver("admin.importar")


@bp.post("/import/bulk")
@admin_requerido
def importar_csv():
    """CSV con columnas: email,course,date,score,code — una fila por registro."""
    archivo = request.files.get("csv")
    if archivo is None or not archivo.filename:
        flash("Select a CSV file.", "error")
        return _volver("admin.importar")

    import csv as csv_lib
    import io
    texto = archivo.read().decode("utf-8-sig", "ignore")
    lector = csv_lib.DictReader(io.StringIO(texto))
    creados, errores = 0, []
    for numero, fila in enumerate(lector, start=2):
        email = (fila.get("email") or "").strip().lower()
        titulo = (fila.get("course") or "").strip()
        fecha = (fila.get("date") or "").strip()
        usuario = consultar("SELECT * FROM usuarios WHERE email = ?", (email,), uno=True)
        curso = consultar("SELECT * FROM cursos WHERE titulo = ?", (titulo,), uno=True)
        if not usuario or not curso or not fecha:
            errores.append(f"row {numero}")
            continue
        try:
            puntaje = float(fila.get("score") or 100)
        except ValueError:
            puntaje = 100
        codigo = (fila.get("code") or "").strip() or cert.nuevo_codigo()

        asignacion = consultar("SELECT * FROM asignaciones WHERE usuario_id = ? AND curso_id = ?",
                               (usuario["id"], curso["id"]), uno=True)
        if asignacion is None:
            asignacion_id = ejecutar(
                "INSERT INTO asignaciones (usuario_id, curso_id, asignado_en, avance, estado,"
                " completado_en) VALUES (?, ?, ?, 100, 'aprobado', ?)",
                (usuario["id"], curso["id"], fecha, fecha))
        else:
            asignacion_id = asignacion["id"]
            ejecutar("UPDATE asignaciones SET avance = 100, estado = 'aprobado',"
                     " completado_en = ? WHERE id = ?", (fecha, asignacion_id))
        for modulo in consultar("SELECT id FROM modulos WHERE curso_id = ?", (curso["id"],)):
            ejecutar("INSERT OR IGNORE INTO avance_modulos (asignacion_id, modulo_id)"
                     " VALUES (?, ?)", (asignacion_id, modulo["id"]))
            ejecutar("UPDATE avance_modulos SET avance = 100, material_completo = 1,"
                     " estado = 'aprobado', completado_en = ? WHERE asignacion_id = ?"
                     " AND modulo_id = ?", (fecha, asignacion_id, modulo["id"]))
        if not consultar("SELECT id FROM certificados WHERE usuario_id = ? AND curso_id = ?"
                         " AND anulado_en IS NULL", (usuario["id"], curso["id"]), uno=True):
            ejecutar("INSERT INTO certificados (codigo, usuario_id, curso_id, curso_titulo,"
                     " vigencia_meses_emision, intento_id, puntaje, archivo, origen, emitido_en)"
                     " VALUES (?, ?, ?, ?, ?, NULL, ?, '', 'importado', ?)",
                     (codigo, usuario["id"], curso["id"], curso["titulo"],
                      curso["vigencia_meses"], puntaje, fecha))
        creados += 1

    mensaje = f"{creados} record(s) imported."
    if errores:
        mensaje += f" Skipped: {', '.join(errores[:8])}."
    flash(mensaje, "ok" if creados else "error")
    return _volver("admin.importar")


# --------------------------------------------------------------- importar usuarios
# Cómo se puede venir titulada cada columna en el archivo. Se compara en
# minúsculas y sin espacios: la gente exporta de Excel con mayúsculas, acentos
# y nombres en español, y rechazar el archivo por eso sería gratuito.
COLUMNAS_USUARIO = {
    "nombre": ("name", "nombre", "fullname", "full name", "nombre completo"),
    "email": ("email", "correo", "e-mail", "mail", "correo electronico",
              "correo electrónico"),
    "cargo": ("job title", "jobtitle", "title", "cargo", "puesto"),
    "rol": ("role", "rol", "perfil"),
    "proveedor": ("provider", "proveedor", "vendor", "empresa", "contratista"),
    "password": ("password", "contrasena", "contraseña", "clave", "pass"),
}

# Cómo puede venir escrito el rol.
ROLES_ACEPTADOS = {
    "learner": "learner", "aprendiz": "learner", "estudiante": "learner",
    "student": "learner", "alumno": "learner", "": "learner",
    "instructor": "instructor", "instructora": "instructor", "trainer": "instructor",
    "admin": "admin", "administrator": "admin", "administrador": "admin",
}


def _clave(texto):
    return (texto or "").strip().lower().replace("_", " ").replace("-", " ")


def _mapa_de_columnas(encabezados):
    """Qué posición ocupa cada campo en el archivo, o None si no viene."""
    mapa = {}
    for indice, bruto in enumerate(encabezados):
        nombre = _clave(bruto)
        for campo, alias in COLUMNAS_USUARIO.items():
            if nombre in alias and campo not in mapa:
                mapa[campo] = indice
    return mapa


def _filas_del_archivo(archivo):
    """(encabezados, filas) de un CSV o un Excel. Lanza ValueError si no puede."""
    nombre = (archivo.filename or "").lower()
    datos = archivo.read()
    if nombre.endswith((".xlsx", ".xlsm")):
        try:
            import openpyxl
        except ImportError:                       # pragma: no cover
            raise ValueError("This server cannot read Excel files. Save the sheet as CSV "
                             "and upload that instead.")
        import io as io_lib
        libro = openpyxl.load_workbook(io_lib.BytesIO(datos), read_only=True, data_only=True)
        hoja = libro.active
        filas = [["" if c is None else str(c).strip() for c in fila]
                 for fila in hoja.iter_rows(values_only=True)]
        libro.close()
        if not filas:
            raise ValueError("The sheet is empty.")
        return filas[0], filas[1:]
    if nombre.endswith(".xls"):
        raise ValueError("The old .xls format is not supported. Save it as .xlsx or CSV.")

    import csv as csv_lib
    import io as io_lib
    texto = datos.decode("utf-8-sig", "ignore")
    # Punto y coma es lo que produce Excel en configuraciones en español.
    try:
        dialecto = csv_lib.Sniffer().sniff(texto[:2048], delimiters=",;\t")
    except csv_lib.Error:
        dialecto = csv_lib.excel
    filas = [[(c or "").strip() for c in fila]
             for fila in csv_lib.reader(io_lib.StringIO(texto), dialecto) if any(fila)]
    if not filas:
        raise ValueError("The file is empty.")
    return filas[0], filas[1:]


def _revisar_fila(fila, mapa, numero, externo, proveedor_defecto, vistos):
    """Revisa una fila y devuelve qué se haría con ella.

    Siempre devuelve un diccionario, también cuando la fila está mal: la
    pantalla de revisión muestra el archivo entero, fila por fila, y una fila
    rechazada que simplemente desapareciera dejaría al administrador contando
    líneas a mano para saber cuál falló.

    `estado` es "ok", "error" o "vacia"; en el caso de error, `motivo` dice qué
    hay que arreglar en el archivo.
    """
    def campo(nombre):
        indice = mapa.get(nombre)
        return (fila[indice].strip() if indice is not None and indice < len(fila) else "")

    nombre, email = campo("nombre"), campo("email").lower()
    base = {"n": numero, "nombre": nombre, "email": email, "cargo": campo("cargo"),
            "rol_bruto": campo("rol"), "proveedor_bruto": campo("proveedor")}

    def mal(motivo):
        return dict(base, estado="error", motivo=motivo)

    if not nombre and not email:
        return dict(base, estado="vacia", motivo="")       # fila en blanco: se ignora
    if not nombre:
        return mal("No name.")
    if "@" not in email or " " in email:
        return mal(f"“{email or '(empty)'}” is not an email address.")
    if email in vistos:
        return mal("This email appears twice in the file.")
    if consultar("SELECT id FROM usuarios WHERE email = ?", (email,), uno=True):
        return mal("Someone already has an account with this email.")

    rol_bruto = _clave(campo("rol"))
    if rol_bruto not in ROLES_ACEPTADOS:
        return mal(f"“{campo('rol')}” is not a role. Use learner, instructor or admin.")

    proveedor = (campo("proveedor") or proveedor_defecto) if externo else ""
    if externo and not proveedor:
        return mal("No provider. Fill the Provider column, or type a default in the form.")

    clave = campo("password")
    if clave and len(clave) < 8:
        return mal("The password is shorter than 8 characters.")

    return dict(base, estado="ok", motivo="", rol=ROLES_ACEPTADOS[rol_bruto],
                proveedor=proveedor or None, password=clave, generada=not clave)


@bp.post("/users/import")
@admin_requerido
def importar_usuarios():
    """Alta masiva desde CSV o Excel.

    Con "Dry run" marcado no se crea nada: se devuelve una pantalla con el
    archivo entero, fila por fila, diciendo qué pasaría con cada una. Antes
    esto se informaba con avisos flotantes encima de la lista de usuarios, y
    era fácil no verlos: el panel de importación se cierra al recargar y desde
    ahí parecía que no había pasado nada. Una revisión de cincuenta filas
    necesita una pantalla, no un aviso.
    """
    archivo = request.files.get("archivo")
    if archivo is None or not archivo.filename:
        flash("Choose a CSV or Excel file.", "error")
        return _volver("admin.usuarios")

    externo = request.form.get("origen") == "externo"
    proveedor_defecto = (request.form.get("proveedor") or "").strip() if externo else ""
    solo_ver = bool(request.form.get("previsualizar"))
    grupos_destino = [g for g in request.form.getlist("grupo_id") if str(g).isdigit()]

    try:
        encabezados, filas = _filas_del_archivo(archivo)
    except ValueError as error:
        flash(str(error), "error")
        return _volver("admin.usuarios")

    mapa = _mapa_de_columnas(encabezados)
    faltan = [c for c in ("nombre", "email") if c not in mapa]
    if faltan:
        flash("The file needs at least a name column and an email column. Found: "
              + (", ".join(h for h in encabezados if h) or "nothing") + ".", "error")
        return _volver("admin.usuarios")

    revisadas, vistos = [], set()
    for numero, fila in enumerate(filas, start=2):
        revision = _revisar_fila(fila, mapa, numero, externo, proveedor_defecto, vistos)
        if revision["estado"] == "vacia":
            continue                                   # no se muestra ni se cuenta
        revisadas.append(revision)
        if revision["estado"] == "ok":
            vistos.add(revision["email"])

    listos = [r for r in revisadas if r["estado"] == "ok"]
    problemas = [r for r in revisadas if r["estado"] == "error"]
    equipos = [g for g in _grupos_con_cuenta() if str(g["id"]) in grupos_destino]

    if solo_ver:
        return render_template(
            "admin/usuarios_import.html", revisadas=revisadas, listos=listos,
            problemas=problemas, externo=externo, proveedor=proveedor_defecto,
            equipos=equipos, columnas=[h for h in encabezados if h],
            archivo=archivo.filename, creados=None)

    if not listos:
        return render_template(
            "admin/usuarios_import.html", revisadas=revisadas, listos=listos,
            problemas=problemas, externo=externo, proveedor=proveedor_defecto,
            equipos=equipos, columnas=[h for h in encabezados if h],
            archivo=archivo.filename, creados=0)

    ajustes = obtener_config()
    avisar = bool(request.form.get("bienvenida")) and mailer.activo(ajustes, "email_bienvenida")
    creados = correos = 0
    for datos in listos:
        clave = datos["password"] or _clave_temporal()
        usuario_id = ejecutar(
            "INSERT INTO usuarios (nombre, email, cargo, password_hash, rol, activo,"
            " externo, proveedor, debe_cambiar_clave, creado_en)"
            " VALUES (?, ?, ?, ?, ?, 1, ?, ?, 1, ?)",
            (datos["nombre"], datos["email"], datos["cargo"], hash_password(clave),
             datos["rol"], 1 if externo else 0, datos["proveedor"], ahora()))
        for grupo_id in grupos_destino:
            ejecutar("INSERT OR IGNORE INTO usuario_grupos (usuario_id, grupo_id)"
                     " VALUES (?, ?)", (usuario_id, int(grupo_id)))
        creados += 1
        if avisar:
            mailer.enviar(ajustes, datos["email"], mailer.asunto_bienvenida(ajustes),
                          mailer.cuerpo_bienvenida(datos, clave, ajustes))
            correos += 1

    registrar("usuario.importar", f"{creados} user(s)", None,
              ("external · " + (proveedor_defecto or "provider per row") if externo
               else "internal")
              + (f" · {len(grupos_destino)} group(s)" if grupos_destino else "")
              + (f" · {len(problemas)} skipped" if problemas else ""))

    return render_template(
        "admin/usuarios_import.html", revisadas=revisadas, listos=listos,
        problemas=problemas, externo=externo, proveedor=proveedor_defecto,
        equipos=equipos, columnas=[h for h in encabezados if h],
        archivo=archivo.filename, creados=creados, correos=correos, avisar=avisar,
        sin_clave=sum(1 for d in listos if d["generada"]))


@bp.route("/users/import-template.csv")
@admin_requerido
def plantilla_usuarios():
    """Un CSV de ejemplo con las columnas exactas, para no adivinarlas."""
    lineas = ("Name,Email,Job title,Role,Provider,Password\n"
              "Ana Ruiz,ana.ruiz@example.com,Ramp Agent,learner,,\n"
              "Luis Pardo,luis.pardo@example.com,Line Maintenance,learner,SkyTech GSE,\n"
              "Elena Vargas,elena.vargas@example.com,Ground Instructor,instructor,,Temporal2026!\n")
    respuesta = Response("\ufeff" + lineas, mimetype="text/csv; charset=utf-8")
    respuesta.headers["Content-Disposition"] = 'attachment; filename="alerion-users-template.csv"'
    return respuesta


def _clave_temporal():
    """Una contraseña que nadie va a adivinar, para filas que no la traen."""
    import secrets
    import string
    alfabeto = string.ascii_letters + string.digits
    return "Alr-" + "".join(secrets.choice(alfabeto) for _ in range(12)) + "!"


# --------------------------------------------------------------------------- plantilla
@bp.post("/settings/certificate-template")
@admin_requerido
def subir_plantilla():
    archivo = request.files.get("plantilla")
    if archivo is None or not archivo.filename:
        flash("Select a template file.", "error")
        return _volver("admin.configuracion")
    from pathlib import Path as _Path
    from werkzeug.utils import secure_filename
    nombre = secure_filename(archivo.filename)
    extension = _Path(nombre).suffix.lower()
    if extension not in config.EXT_PLANTILLA:
        flash(f"Template format not supported. Use one of: "
              f"{', '.join(sorted(config.EXT_PLANTILLA))}.", "error")
        return _volver("admin.configuracion")

    destino = f"certificate{extension}"
    archivo.save(config.TEMPLATE_DIR / destino)
    guardar_config({"cert_template": destino, "cert_template_name": nombre,
                    "cert_mode": "template"})
    flash("Certificate template uploaded. New certificates will use it.", "ok")
    return _volver("admin.configuracion")


@bp.post("/settings/certificate-mode")
@admin_requerido
def cambiar_modo_certificado():
    modo = "template" if request.form.get("modo") == "template" else "builtin"
    guardar_config({"cert_mode": modo})
    flash("Built-in certificate design in use." if modo == "builtin"
          else "Uploaded template in use.", "ok")
    return _volver("admin.configuracion")


@bp.post("/settings/certificate-preview")
@admin_requerido
def previsualizar_plantilla():
    """Genera un certificado de muestra con datos de ejemplo."""
    ajustes = obtener_config()
    usuario = {"nombre": "Sample Employee", "email": ajustes.get("admin_email", "")}
    # Muestra con firma, que es la plantilla base más completa.
    curso = {"titulo": "Sample Course", "horas": 2, "vigencia_meses": 12, "one_time": 0,
             "cert_tipo": "signed", "firma_nombre": ajustes.get("org_signer", ""),
             "firma_cargo": ajustes.get("org_signer_title", ""), "firma_archivo": ""}
    codigo = "ALR-0000-SAMPLE"
    try:
        ruta = cert.generar(usuario, curso, 100, codigo, ajustes)   # fechas = hoy
    except Exception as error:
        flash(f"The template could not be rendered: {error}", "error")
        return _volver("admin.configuracion")
    return send_file(ruta, mimetype="application/pdf", as_attachment=True,
                     download_name="certificate-preview.pdf")


def _estado_recordatorios(ajustes):
    """¿Está vivo el reloj de los recordatorios, o nadie lo está moviendo?

    El reloj corre en su propio contenedor (`recordatorios` en docker-compose),
    así que esta aplicación no puede arrancarlo; lo único que puede hacer —y no
    hacía— es notar que no da señales y decirlo. Sin esto, un reloj caído se ve
    igual que uno que corre todos los días y no encuentra nada vencido, y el
    silencio se confunde con normalidad durante semanas.
    """
    marca = (ajustes.get("recordatorios_corrida") or "").strip()
    if not marca:
        return {"estado": "nunca", "resultado": "", "cuando": ""}
    try:
        corrida = datetime.fromisoformat(marca)
    except ValueError:
        return {"estado": "nunca", "resultado": "", "cuando": ""}

    horas = (datetime.now(timezone.utc) - corrida).total_seconds() / 3600
    # Corre de lunes a viernes, así que el lunes por la mañana lo normal es que
    # la última señal sea del viernes: el margen aguanta un fin de semana largo.
    return {"estado": "ok" if horas <= 80 else "frio",
            "resultado": (ajustes.get("recordatorios_resultado") or "").strip(),
            "cuando": fecha_texto(en_zona(corrida)) + en_zona(corrida).strftime(" %H:%M"),
            "horas": int(horas)}


@bp.route("/settings")
@admin_requerido
def configuracion():
    ajustes = obtener_config()
    registro = _tramo_del_registro()
    return render_template("admin/configuracion.html", cfg=ajustes,
                           recordatorios=_estado_recordatorios(ajustes),
                           zonas=ZONAS_HORARIAS,
                           registro=registro,
                           correos=[_con_reenvios(f) for f in consultar(
                               "SELECT c.*, u.nombre AS persona FROM correos c"
                               " LEFT JOIN usuarios u ON u.email = c.destinatario"
                               " ORDER BY c.id DESC LIMIT ? OFFSET ?",
                               (registro["por"], (registro["pagina"] - 1) * registro["por"]))],
                           bandeja=str(config.OUTBOX_DIR),
                           marcadores=config.MARCADORES,
                           extensiones_plantilla=sorted(config.EXT_PLANTILLA))


def _con_reenvios(fila):
    """La fila del registro con sus reenvíos ya desempaquetados.

    Un JSON roto —una edición a mano, una versión vieja— no puede tumbar la
    pantalla de Settings: se trata como si no hubiera reenvíos y se sigue.
    """
    datos = dict(fila)
    try:
        datos["reenviado_a"] = json.loads(fila["reenvios"]) if fila["reenvios"] else []
    except (ValueError, TypeError):
        datos["reenviado_a"] = []
    return datos


TAMANOS_REGISTRO = (25, 50, 100, 250)
TAMANO_REGISTRO = 100


def _tramo_del_registro():
    """Qué trozo del registro de correos se está mirando.

    El registro enseñaba los últimos 25 y punto. Con doscientas personas
    asignadas, un solo lunes de recordatorios se come esa ventana entera y el
    correo de la semana pasada deja de existir para la pantalla, justo cuando
    alguien pregunta por él.

    El tamaño sale de una lista cerrada en vez de leerse del parámetro: así
    nadie pide cien mil filas de un tirón, ni por curiosidad ni a propósito.
    """
    por = _entero(request.args.get("por"), TAMANO_REGISTRO)
    if por not in TAMANOS_REGISTRO:
        por = TAMANO_REGISTRO
    total = consultar("SELECT COUNT(*) AS n FROM correos", uno=True)["n"]
    paginas = max(1, -(-total // por))
    # Si alguien pide la página 40 de un registro que tiene tres, se le da la
    # última: una pantalla vacía sin explicación parece un error del sistema.
    pagina = min(max(1, _entero(request.args.get("pagina"), 1)), paginas)
    return {"pagina": pagina, "por": por, "total": total, "paginas": paginas,
            "desde": (pagina - 1) * por + 1 if total else 0,
            "hasta": min(pagina * por, total),
            "tamanos": TAMANOS_REGISTRO,
            # Al volver de reenviar o de cambiar de página, la sección tiene
            # que seguir abierta: cerrarla obligaría a buscarla otra vez.
            "abierto": bool(request.args.get("pagina") or request.args.get("por"))}


def _entero(valor, defecto):
    try:
        return int(valor)
    except (TypeError, ValueError):
        return defecto


def _volver_al_registro():
    """De vuelta al mismo trozo del registro, con la sección abierta."""
    return redirect(url_for("admin.configuracion",
                            pagina=request.form.get("pagina") or None,
                            por=request.form.get("por") or None) + "#correos")


@bp.post("/settings/emails/<int:correo_id>/forward")
@admin_requerido
def reenviar_notificacion(correo_id):
    """Avisa a un tercero de que a alguien ya se le escribió.

    El caso real es el jefe: quiere saber que el recordatorio salió, para que
    quede claro que la pelota está en la cancha de su gente y no en la de la
    plataforma. No es reenviar el original —eso haría creer al jefe que el
    atrasado es él— sino mandarle un sobre con quién recibió qué y cuándo, y
    el texto original citado debajo.
    """
    correo = consultar("SELECT * FROM correos WHERE id = ?", (correo_id,), uno=True)
    if correo is None:
        abort(404)

    destinos = _direcciones(request.form.get("para"))
    if not destinos:
        flash("Enter at least one email address to forward it to.", "error")
        return _volver_al_registro()
    invalidas = [d for d in destinos if "@" not in d or d.startswith("@") or d.endswith("@")]
    if invalidas:
        flash(f"Not a valid email address: {', '.join(invalidas)}.", "error")
        return _volver_al_registro()

    ajustes = obtener_config()
    persona = consultar("SELECT id, nombre FROM usuarios WHERE email = ?",
                        (correo["destinatario"],), uno=True)
    mailer.reenviar(ajustes, correo, destinos,
                    mailer.cuerpo_reenvio(correo, persona,
                                          (request.form.get("nota") or "").strip(), ajustes,
                                          situacion=_situacion_de(persona)))
    registrar("correo.reenviar", correo["destinatario"], None,
              f"{correo['asunto']} → {', '.join(destinos)}")
    flash(f"Forwarded to {', '.join(destinos)}.", "ok")
    return _volver_al_registro()


def _situacion_de(persona):
    """Qué capacitación tiene esa persona HOY, para meterla en el reenvío.

    El jefe no necesita las palabras exactas del aviso: necesita saber qué le
    debe su gente. Y eso la plataforma lo sabe en vivo, así que se calcula al
    reenviar en vez de copiarse del correo viejo. Así un aviso de hace un mes
    —o uno anterior a que se guardara el texto— sigue siendo útil, porque lo
    que va dentro está al día aunque el mensaje no lo esté.
    """
    if persona is None:
        return []
    hoy = hoy_local()
    filas = [cumplimiento.estado_de(f, hoy) for f in
             consultar(cumplimiento.CONSULTA + " AND u.id = ?", (persona["id"],))]
    # Lo urgente primero, y se corta: un correo con cuarenta renglones de
    # cursos no lo lee nadie, y Gmail recorta lo que pase de 102 KB.
    filas.sort(key=lambda f: cumplimiento.ORDEN.index(f["cumple_estado"]))
    salida = []
    for fila in filas[:12]:
        estado = fila["cumple_estado"]
        if estado in ("vencido_recurrente", "por_vencer"):
            cuando = f"expires {fecha_texto(fila['vence_en'])}" if fila["vence_en"] else ""
        elif fila["fecha_limite"]:
            cuando = f"due {fecha_texto(fila['fecha_limite'])}"
        else:
            cuando = ""
        if estado not in ("vigente", "por_vencer"):
            cuando = (f"{int(fila['avance'] or 0)}% done"
                      + (f" · {cuando}" if cuando else "")) if estado != "sin_iniciar" else cuando
        salida.append({"curso": fila["curso"],
                       "estado": cumplimiento.ETIQUETAS[estado],
                       "cuando": cuando})
    if len(filas) > 12:
        salida.append({"curso": f"…and {len(filas) - 12} more", "estado": "", "cuando": ""})
    return salida


def _direcciones(texto):
    """Las direcciones de un campo escrito a mano, separadas como venga.

    La gente escribe las listas con comas, con punto y coma o con espacios,
    según de dónde las copie. Rechazar una por el separador sería pedirle al
    administrador que adivine el formato.
    """
    crudo = (texto or "").replace(";", ",").replace("\n", ",").replace(" ", ",")
    vistas, salida = set(), []
    for parte in crudo.split(","):
        direccion = parte.strip().lower()
        if direccion and direccion not in vistas:
            vistas.add(direccion)
            salida.append(direccion)
    return salida


@bp.post("/settings")
@admin_requerido
def guardar_configuracion():
    campos = ["org_name", "org_short", "org_area", "org_signer", "org_signer_title",
              "admin_email", "smtp_host", "smtp_port", "smtp_user", "smtp_sender",
              "site_url", "org_timezone", "mail_mode", "graph_tenant_id",
              "graph_client_id", "graph_sender",
              "api_proveedor", "api_sender", "api_sender_nombre"]
    # Solo se guarda lo que venga en el formulario: los campos del modo que no
    # está activo llegan deshabilitados, y si los tomáramos como vacíos
    # borraríamos la configuración del otro modo al cambiar de uno a otro.
    datos = {campo: (request.form.get(campo) or "").strip()
             for campo in campos if campo in request.form}
    if "smtp_tls" in request.form or "smtp_host" in request.form:
        datos["smtp_tls"] = "1" if request.form.get("smtp_tls") else "0"
    for interruptor in ("email_bienvenida", "email_asignacion", "email_vencidos"):
        datos[interruptor] = "1" if request.form.get(interruptor) else "0"
    # Las claves solo se tocan si se escribió una nueva: el formulario las
    # muestra en blanco para no exponerlas.
    if request.form.get("smtp_password"):
        datos["smtp_password"] = request.form["smtp_password"]
    if request.form.get("graph_client_secret"):
        datos["graph_client_secret"] = request.form["graph_client_secret"]
    if request.form.get("api_clave"):
        datos["api_clave"] = request.form["api_clave"]
    guardar_config(datos)
    registrar("config.guardar", None, None, ", ".join(sorted(datos)))
    flash("Settings saved.", "ok")
    return _volver("admin.configuracion")


@bp.post("/settings/test-email")
@admin_requerido
def probar_correo():
    ajustes = obtener_config()
    destino = (request.form.get("destino") or ajustes.get("admin_email") or "").strip()
    if not destino:
        flash("Enter a destination address for the test.", "error")
        return _volver("admin.configuracion")
    mailer.enviar(ajustes, destino, "Test message · training platform",
                  mailer.cuerpo_prueba(ajustes), en_segundo_plano=False)
    flash(f"Test sent to {destino}. Check the log below for the result.", "ok")
    return _volver("admin.configuracion")


@bp.route("/certificate/<codigo>.pdf")
@admin_requerido
def ver_certificado(codigo):
    certificado = consultar(
        "SELECT ce.*, u.nombre AS usuario FROM certificados ce"
        " JOIN usuarios u ON u.id = ce.usuario_id WHERE ce.codigo = ?", (codigo,), uno=True)
    if certificado is None:
        abort(404)
    ruta = config.CERT_DIR / certificado["archivo"]
    if not ruta.exists():
        abort(404)
    nombre = cert.nombre_archivo(certificado["usuario"], codigo)
    # Por defecto se entrega para verlo dentro de la página. Solo con ?download=1
    # se manda como adjunto: si no, el visor de la previsualización no puede
    # mostrarlo y el navegador lo baja directo.
    descargar = request.args.get("download") == "1"
    respuesta = send_file(ruta, mimetype="application/pdf", as_attachment=descargar,
                          download_name=nombre)
    if not descargar:
        respuesta.headers["Content-Disposition"] = f'inline; filename="{nombre}"'
    return respuesta


# --------------------------------------------------------- descargas en bloque
EXPORTA_COLUMNAS = ("Person", "Email", "Job title", "External", "Supplier", "Groups",
                    "Course", "Category", "Status", "Compliance", "Progress %",
                    "Best score", "Assigned", "Due", "Completed",
                    "Certificate", "Issued", "Expires", "Days to expiry")


def _filas_para_exportar(curso_id=None):
    """Una fila por persona y curso, con su vencimiento calculado.

    Es el insumo del análisis que no se puede hacer dentro de la plataforma:
    cruzar quién tiene qué contra la plantilla de personal para ver a quién
    falta asignarle algo. La plataforma sabe quién SÍ tiene el curso; la
    pregunta «¿a quién le falta?» se contesta restando, y restar listas es lo
    que una hoja de cálculo hace bien.
    """
    hoy = hoy_local()
    filtro = " AND c.id = ?" if curso_id else ""
    parametros = (curso_id,) if curso_id else ()

    grupos = {}
    for fila in consultar("SELECT ug.usuario_id, g.nombre FROM usuario_grupos ug"
                          " JOIN grupos g ON g.id = ug.grupo_id ORDER BY g.nombre"):
        grupos.setdefault(fila["usuario_id"], []).append(fila["nombre"])

    filas = []
    # Se reutiliza la consulta de cumplimiento —así la exportación y el panel
    # no pueden contradecirse— y se le suman las columnas que solo hacen falta
    # para la hoja, enganchadas al principio del SELECT.
    extras = ("SELECT a.estado AS estado_bruto, a.asignado_en, u.externo, u.proveedor,"
              " (SELECT MAX(i.puntaje) FROM intentos i"
              "   WHERE i.asignacion_id = a.id AND i.ciclo = a.ciclo) AS mejor,"
              " (SELECT ce.codigo FROM certificados ce"
              "   WHERE ce.usuario_id = a.usuario_id AND ce.curso_id = a.curso_id"
              "     AND ce.anulado_en IS NULL ORDER BY ce.emitido_en DESC LIMIT 1) AS codigo,"
              " a.id,")
    consulta = cumplimiento.CONSULTA.replace("SELECT a.id,", extras, 1)
    for cruda in consultar(consulta + filtro + " ORDER BY u.nombre, c.titulo", parametros):
        f = cumplimiento.estado_de(cruda, hoy)
        dias = None
        if f["vence_en"]:
            dias = (date.fromisoformat(f["vence_en"]) - date.fromisoformat(hoy)).days
        filas.append([
            f["usuario"], f["email"], f["cargo"] or "",
            "Yes" if cruda["externo"] else "No", cruda["proveedor"] or "",
            "; ".join(grupos.get(f["usuario_id"], [])),
            f["curso"], f["categoria"] or "",
            ESTADOS.get(f["estado_bruto"], f["estado_bruto"]),
            cumplimiento.ETIQUETAS[f["cumple_estado"]],
            round(f["avance"] or 0),
            round(cruda["mejor"]) if cruda["mejor"] is not None else "",
            (cruda["asignado_en"] or "")[:10],
            f["fecha_limite"] or "", (f["completado_en"] or "")[:10],
            cruda["codigo"] or "", (f["emitido_en"] or "")[:10],
            f["vence_en"] or "", "" if dias is None else dias,
        ])
    return filas


def _como_csv(filas, nombre):
    """CSV con BOM: sin él, Excel en Windows parte los acentos de los nombres."""
    buffer = io.StringIO()
    escritor = csv.writer(buffer)
    escritor.writerow(EXPORTA_COLUMNAS)
    escritor.writerows(filas)
    datos = io.BytesIO(("\ufeff" + buffer.getvalue()).encode("utf-8"))
    return send_file(datos, mimetype="text/csv; charset=utf-8",
                     as_attachment=True, download_name=f"{nombre}.csv")


def _como_excel(filas, nombre, titulo):
    """Excel de verdad, con cabecera fija y columnas a lo ancho del contenido.

    Un CSV también lo abre Excel, pero pierde el ancho de columna y el panel
    congelado, y con mil filas eso es la diferencia entre una hoja que se
    puede leer y una en la que hay que empezar por arreglarla.
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    libro = Workbook()
    hoja = libro.active
    hoja.title = titulo[:31] or "Training"
    hoja.append(list(EXPORTA_COLUMNAS))
    for celda in hoja[1]:
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill("solid", fgColor="0E1A28")
        celda.alignment = Alignment(vertical="center")
    for fila in filas:
        hoja.append(fila)

    hoja.freeze_panes = "A2"
    hoja.auto_filter.ref = hoja.dimensions
    for numero, columna in enumerate(EXPORTA_COLUMNAS, start=1):
        ancho = max([len(str(columna))] +
                    [len(str(f[numero - 1])) for f in filas[:500]] or [10])
        hoja.column_dimensions[get_column_letter(numero)].width = min(max(ancho + 2, 10), 42)

    datos = io.BytesIO()
    libro.save(datos)
    datos.seek(0)
    return send_file(
        datos,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True, download_name=f"{nombre}.xlsx")


def _entregar_export(filas, nombre, titulo, formato):
    registrar("datos.exportar", titulo, None, f"{len(filas)} rows, {formato}")
    if formato == "csv":
        return _como_csv(filas, nombre)
    return _como_excel(filas, nombre, titulo)


@bp.route("/courses/<int:curso_id>/export.<formato>")
@instructor_requerido
def exportar_curso(curso_id, formato):
    if formato not in ("csv", "xlsx"):
        abort(404)
    curso = _curso_editable(curso_id)
    return _entregar_export(_filas_para_exportar(curso_id),
                            f"{_sin_rarezas(curso['titulo'])}-training-{hoy_local()}",
                            curso["titulo"], formato)


@bp.route("/export/training.<formato>")
@admin_requerido
def exportar_todo(formato):
    if formato not in ("csv", "xlsx"):
        abort(404)
    return _entregar_export(_filas_para_exportar(),
                            f"alerion-training-{hoy_local()}", "All training", formato)


def _sin_rarezas(texto):
    """Un nombre de archivo que sobreviva a Windows, a macOS y al correo."""
    limpio = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    limpio = re.sub(r"[^A-Za-z0-9]+", "-", limpio).strip("-")
    return (limpio or "course")[:60]


@bp.route("/courses/<int:curso_id>/certificates.zip")
@instructor_requerido
def certificados_del_curso(curso_id):
    """Todos los certificados vigentes del curso, en un ZIP."""
    curso = _curso_editable(curso_id)
    filas = consultar(
        "SELECT ce.codigo, ce.archivo, ce.emitido_en, ce.curso_titulo,"
        " u.nombre AS usuario, c.titulo AS curso"
        " FROM certificados ce JOIN usuarios u ON u.id = ce.usuario_id"
        " LEFT JOIN cursos c ON c.id = ce.curso_id"
        " WHERE ce.curso_id = ? AND ce.anulado_en IS NULL"
        " ORDER BY u.nombre", (curso_id,))
    return _paquete_de_certificados(
        filas, _sin_rarezas(curso["titulo"]) + "-certificates",
        curso["titulo"], curso_id,
        url_for("admin.curso_detalle", curso_id=curso_id),
        "This course has no certificates to download yet.")


@bp.route("/users/<int:usuario_id>/certificates.zip")
@admin_requerido
def certificados_de_persona(usuario_id):
    """El expediente de una persona: todos sus certificados, de todos los cursos.

    Es la otra mitad de la misma pregunta. Por curso sirve para una migración
    —«dame todo lo de Ramp Safety»—; por persona sirve para lo que pasa de
    verdad en una auditoría, que es que pregunten por alguien en concreto y
    haya que entregar su expediente completo ese mismo día.
    """
    persona = consultar("SELECT id, nombre FROM usuarios WHERE id = ?",
                        (usuario_id,), uno=True)
    if persona is None:
        abort(404)
    filas = consultar(
        "SELECT ce.codigo, ce.archivo, ce.emitido_en, ce.curso_titulo,"
        " u.nombre AS usuario, c.titulo AS curso"
        " FROM certificados ce JOIN usuarios u ON u.id = ce.usuario_id"
        " LEFT JOIN cursos c ON c.id = ce.curso_id"
        " WHERE ce.usuario_id = ? AND ce.anulado_en IS NULL"
        " ORDER BY ce.emitido_en DESC", (usuario_id,))
    return _paquete_de_certificados(
        filas, _sin_rarezas(persona["nombre"]) + "-certificates",
        persona["nombre"], usuario_id,
        url_for("admin.ficha_usuario", usuario_id=usuario_id),
        f"{persona['nombre']} has no certificates to download yet.")


def _paquete_de_certificados(filas, base, objeto, objeto_id, volver, vacio):
    """Arma el ZIP y su índice. Lo comparten la descarga por curso y por persona.

    Van por la misma función a propósito: son la misma entrega mirada desde
    dos lados, y si se escribieran dos veces acabarían divergiendo —una
    dejando fuera los anulados y la otra no, pongamos—, que es exactamente la
    clase de diferencia que nadie nota hasta que la nota un auditor.

    Los anulados ya vienen filtrados por quien consulta: un certificado
    anulado no es evidencia de nada, y colarlo en el paquete de una auditoría
    es peor que no entregarlo.
    """
    if not filas:
        flash(vacio, "error")
        return redirect(volver)

    paquete = io.BytesIO()
    faltantes = []
    with zipfile.ZipFile(paquete, "w", zipfile.ZIP_DEFLATED) as zip_:
        for fila in filas:
            ruta = config.CERT_DIR / (fila["archivo"] or "")
            if not ruta.exists():
                faltantes.append(fila["codigo"])
                continue
            zip_.write(ruta, cert.nombre_archivo(fila["usuario"], fila["codigo"]))
        # Un índice dentro del paquete: sin él, quien lo reciba tiene cien PDF
        # y ninguna forma de cruzarlos con nada sin abrirlos uno a uno. Lleva
        # el curso además de la persona, que es lo que hace falta cuando el
        # paquete es de alguien y no de un curso.
        indice = io.StringIO()
        escritor = csv.writer(indice)
        escritor.writerow(("Person", "Course", "Code", "Issued", "File"))
        for fila in filas:
            escritor.writerow((
                fila["usuario"],
                # El curso borrado deja su título copiado en el certificado:
                # el expediente no puede quedarse en blanco porque alguien
                # haya retirado el material años después.
                fila["curso"] or fila["curso_titulo"] or "(course deleted)",
                fila["codigo"], (fila["emitido_en"] or "")[:10],
                cert.nombre_archivo(fila["usuario"], fila["codigo"])))
        zip_.writestr("index.csv", "\ufeff" + indice.getvalue())

    paquete.seek(0)
    registrar("certificado.exportar", objeto, objeto_id,
              f"{len(filas) - len(faltantes)} of {len(filas)}"
              + (f", missing file: {', '.join(faltantes)}" if faltantes else ""))
    if faltantes:
        flash(f"{len(faltantes)} certificate(s) have no PDF on disk and were left out: "
              f"{', '.join(faltantes)}.", "error")
    return send_file(paquete, mimetype="application/zip", as_attachment=True,
                     download_name=f"{base}-{hoy_local()}.zip")
