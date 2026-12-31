"""Plataforma de capacitación: aplicación Flask."""
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path

from markupsafe import Markup, escape

from flask import (Flask, g, jsonify, redirect, render_template, request,
                   session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix

import administrador
import auth
import config
import database
import estudiante

METODOS_SEGUROS = {"GET", "HEAD", "OPTIONS"}


def crear_app():
    app = Flask(__name__)
    # Detrás de Nginx/Caddy: respeta el dominio y el https reales del visitante.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    app.config.update(
        SECRET_KEY=config.SECRET_KEY,
        MAX_CONTENT_LENGTH=config.MAX_CONTENT_LENGTH,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        # Con HTTPS activo (producción), la cookie solo viaja cifrada.
        SESSION_COOKIE_SECURE=os.environ.get("HTTPS", "0") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=10),
        TEMPLATES_AUTO_RELOAD=True,
    )

    database.inicializar()
    app.teardown_appcontext(database.cerrar_db)

    app.register_blueprint(auth.bp)
    app.register_blueprint(estudiante.bp)
    app.register_blueprint(administrador.bp)

    @app.before_request
    def proteger_csrf():
        if request.method in METODOS_SEGUROS:
            return None
        if not auth.csrf_valido():
            if request.is_json:
                return jsonify(error="Session expired. Please sign in again."), 400
            return render_template("error.html", code=400,
                                   title="We could not verify this form",
                                   detail="Your session expired or the form was sent from another "
                                          "tab. Sign in again and retry."), 400
        return None

    # Después del CSRF: quien entró con una contraseña que le pusieron no
    # puede hacer nada más que cambiarla. Una clave temporal que nadie cambia
    # deja de ser temporal, y mientras viva, cualquiera con ese correo delante
    # puede entrar como su dueño y hacerle el curso.
    app.before_request(auth.exigir_clave_propia)

    # ---------------------------------------------------------------- bitácora
    # Red de seguridad: cualquier petición que cambie datos queda registrada,
    # aunque la ruta no llame a registrar() por su cuenta. Las que sí lo hacen
    # dejan una entrada redactada; esta solo cubre lo que se me pase por alto.
    SIN_REGISTRO = {
        "estudiante.avance",        # llega cada pocos segundos mientras se ve el material
        "auth.login",               # se registra aparte, con su resultado
    }
    FRASES = {
        "admin.guardar_quiz": "saved the settings of an exam",
        "admin.agregar_pregunta": "added a question to an exam",
        "admin.mover_pregunta": "reordered the questions of an exam",
        "admin.editar_pregunta": "edited a question",
        "admin.eliminar_pregunta": "deleted a question",
        "admin.eliminar_quiz": "deleted an exam",
        "admin.mover_modulo": "reordered the modules of a course",
        "admin.mover_contenido": "reordered the material of a module",
        "admin.renombrar_contenido": "renamed a material",
        "admin.examen_del_modulo": "changed the exam of a module",
        "admin.cambiar_estado_usuario": "activated or deactivated a user",
        "admin.eliminar_usuario": "deleted a user",
        "admin.importar_registro": "imported a training record",
        "admin.importar_csv": "imported training records from a file",
    "admin.importar_usuarios": "imported users from a file",
    "admin.crear_grupo": "created a group",
    "admin.editar_grupo": "changed a group",
    "admin.eliminar_grupo": "deleted a group",
        "admin.subir_plantilla": "uploaded a certificate template",
        "admin.cambiar_modo_certificado": "changed the certificate design",
        "admin.previsualizar_plantilla": "downloaded a sample certificate",
        "admin.reenviar_certificado": "resent a certificate",
        "admin.probar_correo": "sent a test email",
        "auth.logout": "signed out",
    }

    @app.after_request
    def bitacora_de_respaldo(respuesta):
        if (request.method in METODOS_SEGUROS
                or respuesta.status_code >= 400
                or g.get("bitacora_escrita")
                or request.endpoint in SIN_REGISTRO):
            return respuesta
        accion = request.endpoint or request.path
        auth.registrar(accion, None, None, FRASES.get(accion))
        return respuesta

    # Marca de tiempo del CSS: fuerza al navegador a bajar la versión nueva
    # después de cada actualización, sin tener que limpiar la caché a mano.
    try:
        css_version = int((Path(app.static_folder) / "css" / "app.css").stat().st_mtime)
    except OSError:
        css_version = 1

    @app.context_processor
    def variables_globales():
        return {
            "version_css": css_version,
            "user": auth.usuario_actual(),
            "csrf_token": auth.token_csrf,
            "settings": database.obtener_config() if session.get("usuario_id") else {},
            "year": datetime.now().year,
        }

    @app.route("/")
    def inicio():
        usuario = auth.usuario_actual()
        if usuario is None:
            return redirect(url_for("auth.login"))
        if usuario["rol"] in ("admin", "instructor"):
            return redirect(url_for("admin.panel"))
        return redirect(url_for("estudiante.panel"))

    # ---------------------------------------------------------------- filtros
    def _local(valor):
        """La marca de tiempo en la hora de la organización, no en UTC."""
        try:
            return database.en_zona(valor)
        except Exception:
            return None

    @app.template_filter("fecha")
    def _fecha(valor):
        if not valor:
            return "—"
        momento = _local(valor)
        if momento is not None:
            return database.fecha_texto(momento)
        return database.fecha_texto(str(valor)[:10])

    @app.template_filter("fecha_corta")
    def _fecha_corta(valor):
        """Mes/día, sin año: para los pies de una gráfica, donde no cabe más."""
        if not valor:
            return ""
        momento = _local(valor)
        texto = database.fecha_texto(momento if momento is not None else str(valor)[:10])
        return texto[:6] if len(texto) > 6 else texto

    def _con_hora(valor, patron):
        """Hora de la organización, rotulada: si no dice la zona, se malinterpreta."""
        if not valor:
            return "—"
        momento = _local(valor)
        if momento is None:
            return str(valor)
        etiqueta = momento.strftime("%Z") or ""
        # El patrón lleva {f} donde va la fecha, para que el mes salga del
        # mismo sitio que en el resto de la aplicación y no del idioma del
        # sistema operativo.
        texto = patron.format(f=database.fecha_texto(momento))
        return f"{momento.strftime(texto)}{' ' + etiqueta if etiqueta else ''}"

    @app.template_filter("fecha_hora")
    def _fecha_hora(valor):
        return _con_hora(valor, "{f} %H:%M")

    @app.template_filter("hora")
    def _hora(valor):
        return _con_hora(valor, "%H:%M")

    @app.template_filter("duracion")
    def _duracion(segundos):
        segundos = int(float(segundos or 0))
        if segundos <= 0:
            return "—"
        horas, resto = divmod(segundos, 3600)
        minutos, seg = divmod(resto, 60)
        if horas:
            return f"{horas} h {minutos:02d} min"
        if minutos:
            return f"{minutos} min {seg:02d} s"
        return f"{seg} s"

    # ---------------------------------------------------------------- errores
    @app.errorhandler(403)
    def _403(_e):
        return render_template("error.html", code=403, title="Not allowed",
                               detail="Your account does not have access to this content."), 403

    @app.errorhandler(404)
    def _404(_e):
        return render_template("error.html", code=404, title="Page not found",
                               detail="Check the link or go back to the home page."), 404

    @app.errorhandler(413)
    def _413(_e):
        limite = config.MAX_CONTENT_LENGTH // (1024 * 1024)
        return render_template("error.html", code=413, title="File too large",
                               detail=f"Course material cannot exceed {limite} MB. "
                                      "Compress the video or split it into two courses."), 413

    @app.errorhandler(500)
    def _500(_e):
        return render_template("error.html", code=500, title="Server error",
                               detail="Something went wrong handling this request. "
                                      "Check the server logs."), 500

    return app


app = crear_app()

if __name__ == "__main__":
    app.run(host=os.environ.get("HOST", "127.0.0.1"),
            port=int(os.environ.get("PORT", 5000)),
            debug=os.environ.get("DEBUG") == "1", threaded=True)
