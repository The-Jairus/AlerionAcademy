"""Cumplimiento de capacitación: en qué estado real está cada persona.

La plataforma ya sabía contar cuántas asignaciones estaban aprobadas. Eso no
es cumplimiento. En un operador aéreo una capacitación aprobada hace catorce
meses, con vigencia de doce, **no cumple**: la persona está tan fuera de norma
como quien nunca la hizo, y de las dos la segunda al menos aparecía en rojo en
alguna pantalla. La primera no aparecía en ninguna.

Por eso este módulo no se pregunta «¿pasó el examen?» sino «¿está vigente hoy?».
Son seis estados, y el orden importa porque es el de la urgencia:

    vencido_recurrente  aprobó, pero el certificado ya caducó  → vuela sin estar al día
    atrasado            no aprobó y la fecha límite ya pasó
    por_vencer          vigente, pero caduca dentro de poco    → hay que reprogramar
    en_curso            empezó y va a tiempo
    sin_iniciar         asignado, a tiempo, sin tocar
    vigente             aprobado y al día

Cumplir es estar en `vigente` o en `por_vencer`: por vencer todavía se cumple,
solo que con fecha de caducidad a la vista. Esa es la cifra que se puede llevar
a una auditoría.

El cálculo se hace en Python y no en SQL a propósito. La vigencia se suma en
meses —`sumar_meses`—, y los meses no son un intervalo fijo que SQLite pueda
sumar con `date(...)`: doce meses desde el 31 de enero no son 365 días. Esa
regla ya existe y está probada; duplicarla en SQL con otra aritmética sería
tener dos respuestas distintas a la misma pregunta.
"""
from database import hoy_local, sumar_meses

# Cuántos días antes de caducar se empieza a avisar. Treinta días dan tiempo a
# convocar, reprogramar y que la persona haga el curso sin quedar en falta.
AVISO_DIAS = 30

# El orden de la urgencia: lo primero de la lista es lo que hay que mirar hoy.
ORDEN = ("vencido_recurrente", "atrasado", "por_vencer",
         "en_curso", "sin_iniciar", "vigente")

CUMPLEN = ("vigente", "por_vencer")

ETIQUETAS = {
    "vencido_recurrente": "Expired",
    "atrasado": "Overdue",
    "por_vencer": "Expiring soon",
    "en_curso": "In progress",
    "sin_iniciar": "Not started",
    "vigente": "Current",
}

CONSULTA = """
SELECT a.id, a.estado, a.avance, a.fecha_limite, a.completado_en,
       u.id AS usuario_id, u.nombre AS usuario, u.email, u.cargo,
       c.id AS curso_id, c.titulo AS curso, c.categoria,
       c.one_time, c.vigencia_meses,
       (SELECT MAX(ce.emitido_en) FROM certificados ce
         WHERE ce.usuario_id = a.usuario_id AND ce.curso_id = a.curso_id
           AND ce.anulado_en IS NULL) AS emitido_en
  FROM asignaciones a
  JOIN usuarios u ON u.id = a.usuario_id
  JOIN cursos c ON c.id = a.curso_id
 WHERE u.activo = 1 AND c.activo = 1
"""


def _dias(desde: str, hasta: str) -> int:
    """Días del calendario entre dos fechas 'YYYY-MM-DD'."""
    from datetime import date
    a = date.fromisoformat(desde[:10])
    b = date.fromisoformat(hasta[:10])
    return (b - a).days


def estado_de(fila, hoy: str) -> dict:
    """El estado de cumplimiento de una asignación, con su vencimiento.

    Devuelve un diccionario con lo de la fila más `cumple`, `vence_en` y
    `dias` —los días que faltan para vencer, o los que lleva de atraso—, que es
    lo que la pantalla necesita para ordenar y para escribir «in 12 days».
    """
    datos = dict(fila)
    datos.update(vence_en=None, dias=None)

    if fila["estado"] != "aprobado":
        limite = (fila["fecha_limite"] or "")[:10]
        if limite and limite < hoy:
            datos.update(cumple_estado="atrasado", dias=_dias(limite, hoy))
        elif (fila["avance"] or 0) > 0:
            datos["cumple_estado"] = "en_curso"
        else:
            datos["cumple_estado"] = "sin_iniciar"
        if limite and limite >= hoy:
            datos["dias"] = _dias(hoy, limite)
        return datos

    # Aprobado. Un curso one time no caduca nunca, y uno sin vigencia tampoco:
    # queda vigente y se acabó.
    if fila["one_time"] or not fila["vigencia_meses"]:
        datos["cumple_estado"] = "vigente"
        return datos

    # Se cuenta desde la emisión del certificado. Si no hay certificado —un
    # registro importado, o uno que se borró— se cae a la fecha en que terminó:
    # es la misma fecha que lleva impresa el certificado.
    partida = (fila["emitido_en"] or fila["completado_en"] or "")[:10]
    if not partida:
        datos["cumple_estado"] = "vigente"
        return datos

    vence = sumar_meses(partida, fila["vigencia_meses"])[:10]
    datos["vence_en"] = vence
    if vence < hoy:
        datos.update(cumple_estado="vencido_recurrente", dias=_dias(vence, hoy))
    else:
        faltan = _dias(hoy, vence)
        datos.update(cumple_estado="por_vencer" if faltan <= AVISO_DIAS else "vigente",
                     dias=faltan)
    return datos


def _vacio():
    return {clave: 0 for clave in ORDEN}


def _tasa(conteo: dict) -> float:
    """Porcentaje de cumplimiento: vigentes y por vencer sobre el total."""
    total = sum(conteo.values())
    if not total:
        return 0.0
    return round(100 * sum(conteo[c] for c in CUMPLEN) / total, 1)


def _agrupar(filas, clave_id, clave_nombre):
    """Cuenta estados por curso o por grupo, y ordena por lo que peor está."""
    cajas = {}
    for fila in filas:
        caja = cajas.setdefault(fila[clave_id],
                                {"id": fila[clave_id], "nombre": fila[clave_nombre],
                                 "conteo": _vacio()})
        caja["conteo"][fila["cumple_estado"]] += 1
    salida = []
    for caja in cajas.values():
        caja["total"] = sum(caja["conteo"].values())
        caja["tasa"] = _tasa(caja["conteo"])
        caja["en_falta"] = (caja["conteo"]["vencido_recurrente"]
                            + caja["conteo"]["atrasado"])
        salida.append(caja)
    # Primero lo que está peor: más gente en falta, y a igualdad, peor tasa.
    return sorted(salida, key=lambda c: (-c["en_falta"], c["tasa"], c["nombre"]))


def panorama(consultar, filtro="", parametros=(), hoy=None, grupos=True):
    """El cuadro completo de cumplimiento.

    `consultar` es la función de acceso a datos de la aplicación, y `filtro`
    el fragmento SQL que limita los cursos a los del instructor. Se reciben en
    vez de importarse para que esto se pueda probar sin levantar Flask.
    """
    hoy = hoy or hoy_local()
    filas = [estado_de(f, hoy) for f in consultar(CONSULTA + filtro, tuple(parametros))]

    conteo = _vacio()
    for fila in filas:
        conteo[fila["cumple_estado"]] += 1

    # Lo que hay que hacer esta semana, en orden de urgencia. Se corta en 10:
    # una lista más larga que eso ya no se lee, se exporta — y para eso está
    # Training summary.
    atencion = sorted(
        [f for f in filas if f["cumple_estado"] in ("vencido_recurrente", "atrasado")],
        key=lambda f: (ORDEN.index(f["cumple_estado"]), -(f["dias"] or 0)))

    pronto = sorted([f for f in filas if f["cumple_estado"] == "por_vencer"],
                    key=lambda f: f["dias"])

    cuadro = {
        "total": len(filas),
        "conteo": conteo,
        "tasa": _tasa(conteo),
        "en_falta": conteo["vencido_recurrente"] + conteo["atrasado"],
        "personas": len({f["usuario_id"] for f in filas}),
        "personas_en_falta": len({f["usuario_id"] for f in atencion}),
        "atencion": atencion,
        "atencion_total": len(atencion),
        "pronto": pronto,
        "por_curso": _agrupar(filas, "curso_id", "curso"),
        "aviso_dias": AVISO_DIAS,
        "etiquetas": ETIQUETAS,
        "orden": ORDEN,
    }

    if grupos:
        cuadro["por_grupo"] = _por_grupo(consultar, filas)
    return cuadro


def _por_grupo(consultar, filas):
    """Cumplimiento por grupo (área, base, flota: como estén organizados).

    Una persona puede estar en varios grupos y entonces cuenta en todos, que es
    lo correcto: si alguien de Mantenimiento y de Rampa está en falta, las dos
    áreas tienen a alguien en falta.
    """
    pertenencia = {}
    for fila in consultar("SELECT ug.usuario_id, g.id, g.nombre FROM usuario_grupos ug"
                          " JOIN grupos g ON g.id = ug.grupo_id"):
        pertenencia.setdefault(fila["usuario_id"], []).append(
            (fila["id"], fila["nombre"]))

    extendidas = []
    for fila in filas:
        for grupo_id, nombre in pertenencia.get(fila["usuario_id"], ()):
            copia = dict(fila)
            copia.update(grupo_id=grupo_id, grupo=nombre)
            extendidas.append(copia)
    return _agrupar(extendidas, "grupo_id", "grupo")
