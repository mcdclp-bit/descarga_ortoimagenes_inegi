# -*- coding: utf-8 -*-
"""
Acceso a la red con el administrador de QGIS (respeta el proxy, los certificados y
la autenticación configurados en QGIS) y consultas al catálogo de INEGI.

Las ortoimágenes pesan de 30 MB a 600 MB por archivo: se guardan en disco conforme
llegan (no se juntan en memoria) y, si la conexión se corta, la descarga sigue
desde donde se quedó (el servidor de INEGI acepta peticiones por rangos).
"""

import json
import logging
import os
import time

from qgis.core import QgsBlockingNetworkRequest, QgsNetworkAccessManager
from qgis.PyQt.QtCore import QByteArray, QEventLoop, QTimer, QUrl
from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest

from . import catalogo

_LOG = logging.getLogger(__name__)


class ErrorRed(Exception):
    """Falla de comunicación o respuesta inesperada del servidor."""

    conexion = False        # True si no hubo respuesta alguna (sin internet, tiempo agotado...)


class Cancelado(Exception):
    """El usuario canceló la operación."""


REINTENTOS_DESCARGA = 4          # cortes de conexión que se reanudan en una misma descarga
ESPERA_REINTENTO = (2, 5, 10, 20)
_EXPLICACION_HTTP = {404: "el archivo ya no está en el servidor de INEGI", 403: "el servidor de INEGI negó el acceso",
                     500: "falla del servidor de INEGI", 502: "el servidor de INEGI no está disponible",
                     503: "el servidor de INEGI no está disponible", 504: "el servidor de INEGI tardó demasiado"}


def _falla_http(codigo):
    falla = ErrorRed("El servidor respondió HTTP {}{}".format(
        codigo, " ({})".format(_EXPLICACION_HTTP[codigo]) if codigo in _EXPLICACION_HTTP else ""))
    falla.estado = codigo
    return falla


def enum(clase, grupo, miembro):
    """Valor de enumeración válido tanto en Qt5/QGIS 3 como en Qt6/QGIS 4."""
    g = getattr(clase, grupo, None)
    if g is not None and hasattr(g, miembro):
        return getattr(g, miembro)
    return getattr(clase, miembro)


def sin_http2(solicitud):
    """
    Pide que la petición viaje por HTTP/1.1.  Qt6 (QGIS 4) negocia HTTP/2 cuando
    el servidor lo ofrece y Qt5 (QGIS 3) no; con esto el complemento habla con
    INEGI de la misma manera en los dos.  Devuelve True si quedó indicado.
    """
    for nombre in ("Http2AllowedAttribute", "HTTP2AllowedAttribute"):     # Qt >= 5.15 / Qt 5.9 a 5.14
        try:
            solicitud.setAttribute(enum(QNetworkRequest, "Attribute", nombre), False)
            return True
        except (AttributeError, TypeError):
            continue
    return False


def _seguir_redirecciones(solicitud):
    """Que Qt siga las redirecciones (Qt6 ya lo hace; en Qt5 hay que pedirlo)."""
    try:
        solicitud.setAttribute(enum(QNetworkRequest, "Attribute", "RedirectPolicyAttribute"),
                               enum(QNetworkRequest, "RedirectPolicy", "NoLessSafeRedirectPolicy"))
    except (AttributeError, TypeError):
        try:
            solicitud.setAttribute(enum(QNetworkRequest, "Attribute", "FollowRedirectsAttribute"), True)
        except (AttributeError, TypeError):
            pass


def _ejecutar_lazo(lazo):
    ejecutar = getattr(lazo, "exec", None) or getattr(lazo, "exec_")
    return ejecutar()


def _estado_http(respuesta):
    estado = respuesta.attribute(enum(QNetworkRequest, "Attribute", "HttpStatusCodeAttribute"))
    try:
        return int(estado) if estado is not None else None
    except (TypeError, ValueError):
        return None


def pedir(url, feedback=None, progreso=None, post=None, tipo_contenido=None, acepta=None):
    """
    GET (o POST si se pasa 'post') bloqueante para respuestas chicas (consultas al
    catálogo).  Devuelve el QByteArray de la respuesta.  Se puede llamar desde un
    hilo secundario (QgsTask).
    """
    solicitud = QNetworkRequest(QUrl(url))
    sin_http2(solicitud)
    if acepta:
        solicitud.setRawHeader(b"Accept", acepta)
    peticion = QgsBlockingNetworkRequest()
    if progreso is not None:
        peticion.downloadProgress.connect(progreso)
    if post is None:
        error = peticion.get(solicitud, True, feedback)
    else:
        solicitud.setHeader(enum(QNetworkRequest, "KnownHeaders", "ContentTypeHeader"),
                            tipo_contenido or "application/x-www-form-urlencoded")
        if not isinstance(post, (bytes, bytearray)):
            post = str(post).encode("utf-8")
        error = peticion.post(solicitud, QByteArray(bytes(post)), True, feedback)
    if feedback is not None and feedback.isCanceled():
        raise Cancelado()
    respuesta = peticion.reply()
    estado = _estado_http(respuesta)
    if error != enum(QgsBlockingNetworkRequest, "ErrorCode", "NoError"):
        falla = ErrorRed(peticion.errorMessage() or "Error de red al consultar {}".format(url))
        falla.conexion = estado is None         # el servidor ni siquiera contestó
        raise falla
    if estado is not None and estado >= 400:
        falla = _falla_http(estado)
        falla.args = ("{} — {}".format(falla, url),)
        raise falla
    return respuesta.content()


def pedir_json(url, feedback=None, post=None, tipo_contenido=None):
    contenido = bytes(pedir(url, feedback, None, post, tipo_contenido, b"application/json, text/plain, */*"))
    for codificacion in ("utf-8", "latin-1"):
        try:
            return json.loads(contenido.decode(codificacion))
        except (UnicodeDecodeError, ValueError):
            continue
    raise ErrorRed("El servidor no devolvió JSON ({}): {!r}".format(url, contenido[:120]))


# --------------------------------------------------------------------------
# Descarga de archivos grandes
# --------------------------------------------------------------------------
def _baja_tramo(url, parcial, inicio, feedback, progreso):
    """
    Una petición GET que escribe en 'parcial' conforme llegan los datos.  Con 'inicio'
    > 0 pide sólo lo que falta (Range) y, si el servidor lo concede (206), lo agrega al
    final; si responde el archivo completo (200) empieza de nuevo.  Devuelve
    (bytes escritos en el archivo, tamaño total esperado o None).
    """
    solicitud = QNetworkRequest(QUrl(url))
    sin_http2(solicitud)
    _seguir_redirecciones(solicitud)
    if inicio > 0:
        solicitud.setRawHeader(b"Range", "bytes={}-".format(inicio).encode("ascii"))
    gestor = QgsNetworkAccessManager.instance()
    respuesta = gestor.get(solicitud)
    lazo = QEventLoop()
    estado = {"archivo": None, "escritos": 0, "base": 0, "total": None, "falla": None, "cancelado": False}

    def abrir():
        if estado["archivo"] is not None or estado["falla"]:
            return
        codigo = _estado_http(respuesta)
        if codigo is not None and codigo >= 400:
            estado["falla"] = codigo
            respuesta.abort()
            return
        reanuda = inicio > 0 and codigo == 206
        estado["base"] = inicio if reanuda else 0
        estado["archivo"] = open(parcial, "ab" if reanuda else "wb")
        if not reanuda and inicio > 0:
            estado["archivo"].truncate(0)
        largo = respuesta.header(enum(QNetworkRequest, "KnownHeaders", "ContentLengthHeader"))
        try:
            estado["total"] = estado["base"] + int(largo) if largo is not None and int(largo) > 0 else None
        except (TypeError, ValueError):
            estado["total"] = None

    def leer():
        abrir()
        if estado["archivo"] is None:
            return
        datos = respuesta.readAll()
        if datos.size():
            estado["archivo"].write(bytes(datos))
            estado["escritos"] += datos.size()

    def avance(recibidos, totales):
        if progreso is not None:
            base = estado["base"]
            try:
                progreso(base + int(recibidos), (base + int(totales)) if totales and totales > 0 else -1)
            except Exception:                  # noqa: BLE001 - el avance nunca debe tumbar la descarga
                _LOG.debug("No se pudo informar el avance de la descarga", exc_info=True)

    def vigilar():
        if feedback is not None and feedback.isCanceled() and not estado["cancelado"]:
            estado["cancelado"] = True
            respuesta.abort()

    respuesta.readyRead.connect(leer)
    respuesta.downloadProgress.connect(avance)
    respuesta.finished.connect(lazo.quit)
    reloj = QTimer()
    reloj.setInterval(250)
    reloj.timeout.connect(vigilar)
    reloj.start()
    try:
        if not respuesta.isFinished():
            _ejecutar_lazo(lazo)
        leer()                                  # lo que haya quedado en el búfer
    finally:
        reloj.stop()
        if estado["archivo"] is not None:
            estado["archivo"].close()
    error = respuesta.error()
    mensaje = respuesta.errorString()
    codigo = _estado_http(respuesta)
    respuesta.deleteLater()
    if estado["cancelado"] or (feedback is not None and feedback.isCanceled()):
        raise Cancelado()
    if estado["falla"]:
        raise _falla_http(estado["falla"])
    if codigo is not None and codigo >= 400:
        raise _falla_http(codigo)
    if error != enum(QNetworkReply, "NetworkError", "NoError"):
        if error == enum(QNetworkReply, "NetworkError", "OperationCanceledError"):
            # no la canceló el usuario (eso ya se revisó arriba): QGIS cierra la conexión cuando el
            # servidor deja de mandar datos más tiempo que su «tiempo de espera de la red»
            mensaje = "INEGI dejó de enviar datos y QGIS cerró la conexión por tiempo de espera"
            codigo = None                       # se trata como conexión perdida: se reintenta
        falla = ErrorRed(mensaje or "Error de red al descargar")
        falla.conexion = codigo is None
        falla.recibido = estado["escritos"] > 0
        raise falla
    tamano = os.path.getsize(parcial) if os.path.exists(parcial) else 0
    return tamano, estado["total"]


def descargar(url, destino, feedback=None, progreso=None, bitacora=None):
    """
    Descarga 'url' al archivo 'destino' sin cargarlo en memoria.  Si la conexión se
    corta, reintenta hasta REINTENTOS_DESCARGA veces continuando desde donde se quedó
    (también si quedó a medias de una sesión anterior: el archivo «.part»).
    progreso(recibidos, total) recibe bytes; total -1 si no se sabe.  Devuelve el
    tamaño en bytes.
    """
    carpeta = os.path.dirname(destino)
    if carpeta:
        os.makedirs(carpeta, exist_ok=True)
    parcial = destino + ".part"
    intentos = 0
    while True:
        inicio = os.path.getsize(parcial) if os.path.exists(parcial) else 0
        try:
            tamano, total = _baja_tramo(url, parcial, inicio, feedback, progreso)
            if total is not None and tamano < total:
                falla = ErrorRed("la descarga quedó incompleta ({:.1f} de {:.1f} MB)".format(
                    tamano / 1048576.0, total / 1048576.0))
                falla.recibido = True
                raise falla
            break
        except Cancelado:
            raise
        except ErrorRed as e:
            intentos += 1
            if getattr(e, "estado", None) == 416 and inicio > 0 and intentos <= REINTENTOS_DESCARGA:
                # lo descargado a medias no corresponde al archivo del servidor: se empieza de nuevo
                try:
                    os.remove(parcial)
                except OSError:
                    pass
                continue
            if intentos > REINTENTOS_DESCARGA or not (getattr(e, "recibido", False) or getattr(e, "conexion", False)):
                raise
            espera = ESPERA_REINTENTO[min(intentos - 1, len(ESPERA_REINTENTO) - 1)]
            if bitacora is not None:
                ya = os.path.getsize(parcial) if os.path.exists(parcial) else 0
                bitacora("      se cortó la conexión ({}); se reanuda en {} s desde {:.1f} MB (intento {} de {})"
                         .format(str(e)[:120], espera, ya / 1048576.0, intentos, REINTENTOS_DESCARGA))
            fin = time.time() + espera
            while time.time() < fin:
                if feedback is not None and feedback.isCanceled():
                    raise Cancelado()
                time.sleep(0.2)
    if os.path.exists(destino):
        os.remove(destino)
    os.replace(parcial, destino)
    return os.path.getsize(destino)


# --------------------------------------------------------------------------
# Catálogo de ortoimágenes
# --------------------------------------------------------------------------
def consulta_componente(cuerpo, feedback=None):
    """Consulta al catálogo como la hace la pestaña «Descargas» de las páginas de tema de INEGI."""
    return pedir_json(catalogo.url_componente_resultados(), feedback,
                      post=json.dumps(cuerpo), tipo_contenido="application/json")


def consulta_biblioteca(cuerpo, feedback=None):
    """Consulta al catálogo alterno (Biblioteca digital de mapas)."""
    return pedir_json(catalogo.url_biblioteca_resultados(), feedback,
                      post=json.dumps(cuerpo), tipo_contenido="application/json")


def _paginas(consulta, armar, hoja, feedback):
    """Productos de una hoja leyendo página por página; devuelve (productos, mapas recibidos)."""
    productos, recibidos = [], 0
    for pagina in range(catalogo.MAX_PAGINAS):
        datos = consulta(armar(pagina), feedback)
        mapas = catalogo.mapas_de_respuesta(datos)
        nuevos = catalogo.parsear_ortos(datos, hoja)
        for p in nuevos:
            p["orden"] += pagina * catalogo.TAM_PAGINA
        productos += nuevos
        recibidos += len(mapas)
        if len(mapas) < catalogo.TAM_PAGINA:
            break
    return productos, recibidos


_CACHE = {}                      # hoja 1:50 000 -> (momento, productos)
_VIGENCIA = 1800.0               # segundos


def ortos_de_hoja(hoja, feedback=None, bitacora=None):
    """
    Ortoimágenes de todas las cartas (1:20 000, 1:10 000 y 1:5 000) de una hoja
    1:50 000, de todas las ediciones, tal como las lista el catálogo de INEGI.

    Se pregunta como lo hace la página de Ortoimágenes de INEGI (tema 192).  Si falla
    se prueba el catálogo alterno y, al final, el buscador sin el filtro de tema (por si
    INEGI cambia el identificador del tema).  Lo hallado se guarda media hora.
    """
    hoja = str(hoja).upper()
    previo = _CACHE.get(hoja)
    if previo and time.time() - previo[0] < _VIGENCIA:
        return [dict(p) for p in previo[1]]
    intentos = (
        ("buscador de Ortoimágenes", consulta_componente,
         lambda pagina: catalogo.cuerpo_componente(hoja, catalogo.TEMA_ORTOIMAGENES, pagina)),
        ("catálogo alterno", consulta_biblioteca,
         lambda pagina: catalogo.cuerpo_biblioteca(hoja, pagina)),
        ("buscador sin filtro de tema", consulta_componente,
         lambda pagina: catalogo.cuerpo_componente(hoja, "", pagina)),
    )
    errores, vistos = [], []
    productos = None
    for k, (origen, consulta, armar) in enumerate(intentos):
        try:
            hallados, recibidos = _paginas(consulta, armar, hoja, feedback)
        except Cancelado:
            raise
        except (ErrorRed, ValueError) as e:
            if getattr(e, "conexion", False):
                falla = ErrorRed("No se pudo consultar la hoja {} — {}".format(hoja, e))
                falla.conexion = True
                raise falla
            errores.append("{}: {}".format(origen, e))
            continue
        vistos.append("{}: {} registro(s), {} ortoimagen(es) de la hoja".format(origen, recibidos, len(hallados)))
        if productos is None:
            productos = hallados
        if hallados:
            productos = hallados
            if k and bitacora:
                bitacora("  {}: se usó el {}{}.".format(hoja, origen, " (" + errores[0] + ")" if errores else ""))
            break
    if productos is None:
        raise ErrorRed("No se pudo consultar la hoja {} — {}".format(hoja, " | ".join(errores)))
    productos = catalogo.sin_duplicados(productos)
    if productos:                               # un «no hay» no se guarda: puede ser pasajero
        _CACHE[hoja] = (time.time(), [dict(p) for p in productos])
    elif bitacora:
        bitacora("  {}: el catálogo no tiene ortoimágenes de esta hoja ({}).".format(hoja, "; ".join(vistos + errores)))
    return productos
