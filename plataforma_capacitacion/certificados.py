"""Training certificate (PDF) generation, in Alerion Aviation styling."""
import re
import secrets
import shutil
import subprocess
import tempfile
import unicodedata
import zipfile
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib.colors import Color, HexColor
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

import config
import database

# Brand colors — keep in sync with the --brand-* variables in static/css/app.css
NAVY = HexColor("#0e1a28")
GOLD = HexColor("#c6a15b")
GREY = HexColor("#6a7681")
LINE = HexColor("#d8dde2")

# Brand artwork used by the built-in design.
ASSETS = Path(__file__).resolve().parent / "static" / "img"
LOGO = ASSETS / "certificate_logo.png"
WATERMARK = ASSETS / "certificate_mark.png"

MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]


def _long_date(moment: datetime) -> str:
    return f"{MONTHS[moment.month - 1]} {moment.day}, {moment.year}"


def _short_date(moment: datetime) -> str:
    """Formato Mmm/dd/yyyy, el mismo de toda la plataforma.

    Con el mes en letras no hay forma de leer mal la fecha. En números, un
    certificado fechado 03/04/2026 dice el 3 de abril para medio mundo y el 4
    de marzo para el otro medio, y es un documento que puede acabar delante de
    un inspector de cualquier país.
    """
    return database.fecha_texto(moment)


def _a_fecha(valor, por_defecto=None):
    """Acepta datetime, texto ISO o None."""
    if isinstance(valor, datetime):
        return valor
    if valor:
        try:
            return datetime.fromisoformat(str(valor).replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            pass
    return por_defecto or datetime.now()


# Texto fijo al pie de todo certificado, con firma o sin ella.
PIE_CERTIFICADO = ("Official Electronic Certificate | Issued by Alerion Academy. "
                   "Authenticity and completion records are maintained digitally "
                   "within the Alerion LMS.")


def _campo(fila, nombre, por_defecto=""):
    """Lee un campo que puede no existir (filas viejas, dicts de prueba)."""
    try:
        valor = fila[nombre]
    except (KeyError, IndexError, TypeError):
        return por_defecto
    return por_defecto if valor is None else valor


CURSO_BORRADO = "Course no longer available"


def nombre_archivo(nombre_persona: str, codigo: str) -> str:
    """El nombre con el que se baja un certificado.

    En disco el archivo se llama por su código, que es el identificador y no
    puede cambiar. Pero ese nombre a solas no sirve de nada en la carpeta de
    descargas de alguien que archiva treinta: hay que abrirlos uno por uno para
    saber de quién es cada cual. El nombre de la persona va delante, y el
    código detrás, que es lo que se usa para buscarlo en la plataforma.

    Se pasa a ASCII a propósito. Las tildes y las eñes sobreviven mal a algunos
    clientes de correo y a algunos sistemas de archivos, y un certificado que
    llega con el nombre roto parece un documento adulterado.
    """
    crudo = unicodedata.normalize("NFKD", nombre_persona or "")
    sin_tildes = crudo.encode("ascii", "ignore").decode("ascii")
    partes = [p for p in re.split(r"[^A-Za-z0-9]+", sin_tildes) if p]
    persona = "-".join(partes)
    return f"Certificate-{persona}-{codigo}.pdf" if persona else f"Certificate-{codigo}.pdf"


def curso_de(certificado, curso=None) -> dict:
    """Los datos del curso que necesita un certificado, exista el curso o no.

    Si el curso todavía está, manda su fila. Si lo borraron, se arma con la
    copia que el propio certificado guardó al emitirse, para que el PDF se
    pueda volver a generar años después aunque el material ya no exista.

    Sin firma a propósito: la firma pertenece al curso, y un curso que ya no
    está no puede seguir firmando nada. El certificado original, el que la
    persona descargó el día que aprobó, conserva la suya en el PDF.
    """
    if curso is not None:
        return curso
    return {
        "titulo": _campo(certificado, "curso_titulo") or CURSO_BORRADO,
        "horas": _campo(certificado, "horas", None),
        "vigencia_meses": _campo(certificado, "vigencia_meses_emision", None),
        "one_time": 0,
        "cert_tipo": "unsigned",
    }


def firma_del_curso(curso, ajustes) -> dict | None:
    """Datos de la firma, o None si el curso emite certificado sin firma.

    Lo que define al curso manda; si quedó incompleto, se usa la firma de la
    organización configurada en Settings.
    """
    if _campo(curso, "cert_tipo", "unsigned") != "signed":
        return None
    return {
        "nombre": str(_campo(curso, "firma_nombre")).strip()
                  or ajustes.get("org_signer", ""),
        "cargo": str(_campo(curso, "firma_cargo")).strip()
                 or ajustes.get("org_signer_title", ""),
        "archivo": str(_campo(curso, "firma_archivo")).strip(),
    }


def nuevo_codigo() -> str:
    return f"ALR-{datetime.now().year}-{secrets.token_hex(3).upper()}"


def _centered(c, y, text, font, size, color, width, tracking=0):
    c.saveState()
    c.setFillColor(color)
    if tracking:
        obj = c.beginText()
        obj.setFont(font, size)
        obj.setFillColor(color)
        obj.setCharSpace(tracking)
        span = c.stringWidth(text, font, size) + tracking * (len(text) - 1)
        obj.setTextOrigin((width - span) / 2, y)
        obj.textOut(text)
        c.drawText(obj)
    else:
        c.setFont(font, size)
        c.drawCentredString(width / 2, y, text)
    c.restoreState()


def _seal(c, x, y, radius, code):
    c.saveState()
    c.setStrokeColor(GOLD)
    c.setFillColor(Color(0.776, 0.631, 0.357, alpha=0.08))
    c.setLineWidth(1.6)
    c.circle(x, y, radius, stroke=1, fill=1)
    c.setLineWidth(0.7)
    c.circle(x, y, radius - 4, stroke=1, fill=0)

    c.setFillColor(GOLD)
    c.setFont("Helvetica-Bold", 6.2)
    c.drawCentredString(x, y + 15, "TRAINING")
    c.drawCentredString(x, y + 8, "COMPLETE")
    c.setFont("Helvetica", 5.5)
    c.drawCentredString(x, y - 21, code)

    c.setStrokeColor(GOLD)
    c.setLineWidth(2)
    path = c.beginPath()
    path.moveTo(x - 10, y - 6)
    path.lineTo(x - 3, y - 13)
    path.lineTo(x + 11, y + 1)
    c.drawPath(path, stroke=1, fill=0)
    c.restoreState()


def _bloque_firma(c, x, y, firma):
    """Imagen de la firma (si la hay) sobre la línea, con nombre y cargo."""
    ancho = 70 * mm
    archivo = firma.get("archivo") or ""
    ruta = config.FIRMA_DIR / archivo if archivo else None
    if ruta is not None and ruta.exists():
        try:
            imagen = ImageReader(str(ruta))
            iw, ih = imagen.getSize()
            alto = 16 * mm
            escala = min(alto / ih, (ancho - 10 * mm) / iw)
            c.drawImage(imagen, x, y + 2 * mm, width=iw * escala, height=ih * escala,
                        mask="auto")
        except Exception:
            pass

    c.setStrokeColor(NAVY)
    c.setLineWidth(0.8)
    c.line(x, y, x + ancho, y)
    c.setFillColor(NAVY)
    c.setFont("Helvetica-Bold", 10.5)
    c.drawString(x, y - 6 * mm, firma.get("nombre", ""))
    c.setFont("Helvetica", 9)
    c.setFillColor(GREY)
    c.drawString(x, y - 11 * mm, firma.get("cargo", ""))


def _letterhead(c, width, height, settings, code):
    drawn = False
    if LOGO.exists():
        try:
            image = ImageReader(str(LOGO))
            iw, ih = image.getSize()
            h = 13 * mm
            c.drawImage(image, 26 * mm, height - 38 * mm, width=h * iw / ih, height=h,
                        mask="auto")
            drawn = True
        except Exception:
            drawn = False

    if not drawn:
        c.setFillColor(GOLD)
        c.rect(26 * mm, height - 37 * mm, 2.4 * mm, 11 * mm, stroke=0, fill=1)
        c.setFillColor(NAVY)
        c.setFont("Helvetica-Bold", 13)
        c.drawString(32 * mm, height - 32 * mm, settings.get("org_name", "").upper())
        c.setFillColor(GREY)
        c.setFont("Helvetica", 8)
        c.drawString(32 * mm, height - 36.5 * mm, settings.get("org_area", ""))

    c.setFillColor(GREY)
    c.setFont("Helvetica", 9)
    c.drawRightString(width - 26 * mm, height - 32 * mm, f"Certificate {code}")


def generar_certificado(usuario, curso, puntaje, codigo, ajustes, emitido_en=None,
                        completado_en=None):
    """Builds the PDF and returns its path."""
    emitido_en = _a_fecha(emitido_en)
    completado_en = _a_fecha(completado_en, emitido_en)
    width, height = landscape(A4)
    path = config.CERT_DIR / f"{codigo}.pdf"

    c = canvas.Canvas(str(path), pagesize=landscape(A4))
    c.setTitle(f"Certificate of Training - {usuario['nombre']} - {curso['titulo']}")
    c.setAuthor(ajustes.get("org_name", ""))

    # Frame
    c.setStrokeColor(NAVY)
    c.setLineWidth(1.2)
    c.rect(14 * mm, 14 * mm, width - 28 * mm, height - 28 * mm, stroke=1, fill=0)
    c.setStrokeColor(LINE)
    c.setLineWidth(0.6)
    c.rect(17 * mm, 17 * mm, width - 34 * mm, height - 34 * mm, stroke=1, fill=0)

    if WATERMARK.exists():
        try:
            wm = ImageReader(str(WATERMARK))
            iw, ih = wm.getSize()
            w = 150 * mm
            c.drawImage(wm, (width - w) / 2, height / 2 - (w * ih / iw) / 2 - 6 * mm,
                        width=w, height=w * ih / iw, mask="auto")
        except Exception:
            pass

    _letterhead(c, width, height, ajustes, codigo)

    _centered(c, height - 62 * mm, "CERTIFICATE OF TRAINING",
              "Helvetica-Bold", 22, NAVY, width, tracking=2.4)
    c.setStrokeColor(GOLD)
    c.setLineWidth(2)
    c.line(width / 2 - 22 * mm, height - 68 * mm, width / 2 + 22 * mm, height - 68 * mm)

    _centered(c, height - 82 * mm, "This is to certify that", "Helvetica", 11, GREY, width)
    _centered(c, height - 97 * mm, usuario["nombre"], "Helvetica-Bold", 24, NAVY, width)

    _centered(c, height - 105 * mm, usuario["email"], "Helvetica", 10.5, GREY, width)

    _centered(c, height - 119 * mm, "has successfully completed and passed the course",
              "Helvetica", 11, GREY, width)
    _centered(c, height - 132 * mm, curso["titulo"], "Helvetica-Bold", 16, NAVY, width)

    detail = (f"Score: {puntaje:.0f} / 100   ·   "
              f"Completed: {_short_date(completado_en)}")
    _centered(c, height - 143 * mm, detail, "Helvetica", 10, GREY, width)

    # Dos plantillas base: con firma y sin firma.
    y_sign = 42 * mm
    firma = firma_del_curso(curso, ajustes)
    if firma:
        _bloque_firma(c, 48 * mm, y_sign, firma)
        _seal(c, width - 68 * mm, y_sign + 2 * mm, 15 * mm, codigo)
    else:
        # Sin firma: el sello va centrado y no lleva bloque de firma.
        _seal(c, width / 2, y_sign + 4 * mm, 15 * mm, codigo)

    # Pie del certificado: una sola línea, igual en los dos diseños. El código de
    # verificación ya va dentro del sello, así que no se repite aquí.
    _centered(c, 22 * mm, PIE_CERTIFICADO, "Helvetica", 7.5, GREY, width)

    c.showPage()
    c.save()
    return Path(path)


# ---------------------------------------------------------------------------
# Certificados a partir de una plantilla subida por el administrador
# ---------------------------------------------------------------------------
MESES_EN = MONTHS


def valores_marcadores(usuario, curso, puntaje, codigo, ajustes, emitido_en=None,
                       completado_en=None) -> dict:
    """Texto que reemplaza a cada marcador dentro de la plantilla."""
    emitido_en = _a_fecha(emitido_en)
    completado_en = _a_fecha(completado_en, emitido_en)
    horas = curso["horas"] or 1
    firma = firma_del_curso(curso, ajustes) or {}
    return {
        "{{NAME}}": usuario["nombre"],
        "{{EMAIL}}": usuario["email"],
        # {{ID}} y {{HOURS}} ya no se documentan, pero siguen resolviendo para
        # que las plantillas subidas antes no muestren el marcador en crudo.
        "{{ID}}": usuario["email"],
        "{{COURSE}}": curso["titulo"],
        "{{SCORE}}": f"{puntaje:.0f}",
        "{{DATE}}": _short_date(completado_en),          # cuándo se ejecutó el curso
        "{{DATE_LONG}}": _long_date(completado_en),
        "{{ISSUE_DATE}}": _short_date(emitido_en),       # cuándo se emitió el PDF
        "{{CODE}}": codigo,
        "{{HOURS}}": f"{horas:g}",
        # Un curso one time no vence: el marcador queda en blanco.
        "{{VALIDITY}}": ("" if _campo(curso, "one_time", 0)
                         else str(curso["vigencia_meses"] or "")),
        "{{COMPANY}}": ajustes.get("org_name", ""),
        "{{AREA}}": ajustes.get("org_area", ""),
        "{{SIGNER}}": firma.get("nombre", ""),
        "{{SIGNER_TITLE}}": firma.get("cargo", ""),
    }


def _reemplazar_en_xml(xml: str, valores: dict) -> str:
    """Reemplaza los marcadores aunque Word los haya partido en varios trozos."""
    for marcador, valor in valores.items():
        limpio = escape(str(valor))
        if marcador in xml:
            xml = xml.replace(marcador, limpio)
            continue
        # {{NAME}} puede quedar como {{NA</w:t>...<w:t>ME}} dentro del XML
        tolerante = "".join(re.escape(ch) + r"(?:<[^>]*>)*" for ch in marcador)
        xml = re.sub(tolerante, limpio, xml)
    return xml


def rellenar_plantilla(plantilla: Path, valores: dict, destino_pdf: Path) -> Path:
    """Sustituye los marcadores en el .docx/.pptx y lo convierte a PDF."""
    if not plantilla.exists():
        raise FileNotFoundError("The certificate template is missing.")

    trabajo = Path(tempfile.mkdtemp(prefix="cert_"))
    try:
        copia = trabajo / f"relleno{plantilla.suffix}"
        with zipfile.ZipFile(plantilla) as origen, zipfile.ZipFile(copia, "w", zipfile.ZIP_DEFLATED) as salida:
            for elemento in origen.infolist():
                datos = origen.read(elemento.filename)
                if elemento.filename.endswith(".xml") and (
                        "document" in elemento.filename or "slide" in elemento.filename
                        or "content" in elemento.filename or "header" in elemento.filename
                        or "footer" in elemento.filename):
                    texto = _reemplazar_en_xml(datos.decode("utf-8", "ignore"), valores)
                    datos = texto.encode("utf-8")
                salida.writestr(elemento, datos)

        perfil = trabajo / "profile"
        subprocess.run(
            ["soffice", "--headless", "--norestore",
             f"-env:UserInstallation=file://{perfil}",
             "--convert-to", "pdf", "--outdir", str(trabajo), str(copia)],
            capture_output=True, text=True, timeout=300)
        generado = trabajo / "relleno.pdf"
        if not generado.exists():
            raise RuntimeError("LibreOffice could not convert the template to PDF.")
        destino_pdf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(generado, destino_pdf)
        return destino_pdf
    finally:
        shutil.rmtree(trabajo, ignore_errors=True)


def generar(usuario, curso, puntaje, codigo, ajustes, emitido_en=None,
            completado_en=None) -> Path:
    """Punto de entrada único: usa la plantilla si hay una, si no el diseño incluido."""
    if ajustes.get("cert_mode") == "template" and ajustes.get("cert_template"):
        plantilla = config.TEMPLATE_DIR / ajustes["cert_template"]
        if plantilla.exists():
            try:
                return rellenar_plantilla(
                    plantilla,
                    valores_marcadores(usuario, curso, puntaje, codigo, ajustes,
                                       emitido_en, completado_en),
                    config.CERT_DIR / f"{codigo}.pdf")
            except Exception as error:      # nunca dejamos a nadie sin certificado
                print(f"[certificado] plantilla falló, uso el diseño incluido: {error}")
    return generar_certificado(usuario, curso, puntaje, codigo, ajustes, emitido_en, completado_en)
