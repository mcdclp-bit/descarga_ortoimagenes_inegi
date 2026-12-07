# -*- coding: utf-8 -*-
"""
Lectura de los archivos de texto que acompañan a las ortoimágenes de INEGI y
elección del sistema de referencia.  No depende de QGIS ni de GDAL.

Cada ZIP de ortofoto (BIL) trae, junto a la imagen:

  * <clave>.txt   ficha de INEGI: proyección, datum, zona UTM, esquinas NO y SE
                  de la imagen y tamaño del píxel
  * <clave>.aux   encabezado de PCI con las mismas esquinas (UpLeftX, LoRightY...)
  * <clave>.prj   proyección en el formato antiguo de ESRI («Projection  Universal
                  Transverse Mercator / Datum ITRF92 / Zone 14»), que GDAL no
                  interpreta como un sistema de coordenadas real
  * <clave>.hdr   encabezado ESRI del BIL (ULXMAP, XDIM...)
  * <clave>.blw   archivo de mundo

Las esquinas de la ficha y del .aux son las del borde exterior de la imagen
(esquina NO + columnas x píxel = esquina SE, exacto), pero INEGI escribe ese
mismo valor en ULXMAP del .hdr, que según el formato es el centro del primer
píxel: leída tal cual, la imagen queda corrida medio píxel al noroeste.  El
complemento toma las esquinas de la ficha o del .aux cuando cuadran con el
tamaño de la imagen.

Las ortoimágenes de 20 cm (TIF) traen un archivo de mundo (.tfw) en grados y
una ficha con «PROYECCION: Geográficas» y «DATUM: ITRF2008».
"""

import os
import re

# datum -> código EPSG del sistema geográfico, y base de la proyección UTM
_GEOGRAFICO = {"ITRF2008": 6365, "ITRF92": 4483, "NAD27": 4267, "NAD83": 4269, "WGS84": 4326}
_ETIQUETA_DATUM = {"ITRF2008": "ITRF2008", "ITRF92": "ITRF92", "NAD27": "NAD27", "NAD83": "NAD83",
                   "WGS84": "WGS84"}


def _sin_acentos(texto):
    tabla = str.maketrans("áéíóúüñÁÉÍÓÚÜÑ", "aeiouunAEIOUUN")
    return str(texto or "").translate(tabla)


def decodificar(datos):
    """Bytes de un archivo de texto de INEGI (UTF-8, Windows-1252 o Latin-1) -> str."""
    if isinstance(datos, str):
        return datos
    for codificacion in ("utf-8", "cp1252", "latin-1"):
        try:
            return datos.decode(codificacion)
        except UnicodeDecodeError:
            continue
    return datos.decode("latin-1", "replace")


def leer_texto(ruta, limite=200000):
    """Contenido de un archivo de texto pequeño; '' si no se puede leer."""
    try:
        with open(ruta, "rb") as f:
            return decodificar(f.read(limite))
    except OSError:
        return ""


def _numero(texto):
    try:
        return float(str(texto).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None


def codigo_datum(texto):
    """'ITRF08 época 2010.0', 'ITRF2008', 'ITRF92', 'NAD27', 'WGS84' -> código normalizado ('' si no se reconoce)."""
    t = re.sub(r"[^A-Z0-9]", "", _sin_acentos(texto).upper())
    if not t:
        return ""
    if "ITRF08" in t or "ITRF2008" in t:
        return "ITRF2008"
    if "ITRF92" in t:
        return "ITRF92"
    if "NAD27" in t or "NORTEAMERICANO1927" in t or "NORTHAMERICAN1927" in t:
        return "NAD27"
    if "NAD83" in t or "NORTEAMERICANO1983" in t:
        return "NAD83"
    if "WGS84" in t:
        return "WGS84"
    return ""


def etiqueta_datum(codigo):
    return _ETIQUETA_DATUM.get(codigo, codigo or "")


def epsg_utm(zona, datum):
    """EPSG de la proyección UTM norte de esa zona para el datum normalizado; None si no se sabe."""
    try:
        zona = int(zona)
    except (TypeError, ValueError):
        return None
    if not 1 <= zona <= 60:
        return None
    if datum == "WGS84":
        return 32600 + zona
    if datum == "NAD27":
        return 26700 + zona if 3 <= zona <= 22 else None
    if datum == "NAD83":
        return 26900 + zona if 3 <= zona <= 23 else None
    if not 11 <= zona <= 16:
        return None
    if datum == "ITRF92":
        return 4484 + (zona - 11)
    if datum == "ITRF2008":
        return 6366 + (zona - 11)
    return None


def epsg_geografico(datum):
    return _GEOGRAFICO.get(datum)


# --------------------------------------------------------------------------
# Archivos de INEGI
# --------------------------------------------------------------------------
_RE_ESTE = re.compile(r"Este\s*:\s*([-+]?\d[\d.,]*)", re.IGNORECASE)
_RE_NORTE = re.compile(r"Norte\s*:\s*([-+]?\d[\d.,]*)", re.IGNORECASE)


def leer_ficha(texto):
    """
    Ficha <clave>.txt de una ortofoto u ortoimagen de INEGI -> dict con lo que traiga:
    'proyeccion' ('utm' | 'geografica' | ''), 'datum' (código normalizado), 'zona',
    'columnas', 'renglones', 'no' (x, y), 'se' (x, y), 'pixel' (en metros, como lo dice la ficha).
    """
    texto = decodificar(texto)
    plano = _sin_acentos(texto)
    meta = {}
    m = re.search(r"PROYECCION\s*:\s*([^\r\n]+)", plano, re.IGNORECASE)
    if m:
        valor = m.group(1).upper()
        if "UTM" in valor or "TRANSVERS" in valor:
            meta["proyeccion"] = "utm"
        elif "GEOGRAF" in valor or "GEOGRAPH" in valor or "LAT" in valor:
            meta["proyeccion"] = "geografica"
    m = re.search(r"^\s*DATUM\s*:\s*([^\r\n]+)", plano, re.IGNORECASE | re.MULTILINE)
    if m:
        meta["datum"] = codigo_datum(m.group(1))
    m = re.search(r"ZONA\s+UTM\s*:\s*(\d{1,2})", plano, re.IGNORECASE)
    if m:
        meta["zona"] = int(m.group(1))
    m = re.search(r"Columnas\s*:\s*(\d+)", plano, re.IGNORECASE)
    if m:
        meta["columnas"] = int(m.group(1))
    m = re.search(r"Renglones\s*:\s*(\d+)", plano, re.IGNORECASE)
    if m:
        meta["renglones"] = int(m.group(1))
    for nombre, patron in (("no", r"ESQUINA\s+NOROESTE"), ("se", r"ESQUINA\s+SURESTE")):
        m = re.search(patron, plano, re.IGNORECASE)
        if not m:
            continue
        tramo = plano[m.end():m.end() + 200]
        este, norte = _RE_ESTE.search(tramo), _RE_NORTE.search(tramo)
        if este and norte:
            x, y = _numero(este.group(1)), _numero(norte.group(1))
            if x is not None and y is not None:
                meta[nombre] = (x, y)
    m = re.search(r"DIMENSIONES\s+DEL\s+PIXEL[^:]*:\s*([\d.,]+)", plano, re.IGNORECASE)
    if m:
        meta["pixel"] = _numero(m.group(1))
    return meta


def leer_aux(texto):
    """
    Encabezado de PCI (<clave>.aux) -> {'no': (x, y), 'se': (x, y), 'zona', 'columnas', 'renglones'}.
    """
    texto = decodificar(texto)
    meta = {}
    valores = {}
    for linea in texto.splitlines():
        nombre, dos_puntos, valor = linea.partition(":")
        if dos_puntos:
            valores[nombre.strip().lower()] = valor.strip()
    if not valores.get("auxilarytarget") and not valores.get("auxiliarytarget") and "upleftx" not in valores:
        return meta
    ulx, uly = _numero(valores.get("upleftx")), _numero(valores.get("uplefty"))
    lrx, lry = _numero(valores.get("lorightx")), _numero(valores.get("lorighty"))
    if None not in (ulx, uly):
        meta["no"] = (ulx, uly)
    if None not in (lrx, lry):
        meta["se"] = (lrx, lry)
    m = re.match(r"UTM\s+(\d{1,2})\b", valores.get("mapunits", ""), re.IGNORECASE)
    if m:
        meta["zona"] = int(m.group(1))
        meta["proyeccion"] = "utm"
    partes = valores.get("rawdefinition", "").split()
    if len(partes) >= 2 and partes[0].isdigit() and partes[1].isdigit():
        meta["columnas"], meta["renglones"] = int(partes[0]), int(partes[1])
    return meta


def leer_prj_antiguo(texto):
    """
    .prj en el formato antiguo de ESRI («Projection  UTM / Datum  NAD27 / Zone  14») ->
    {'proyeccion', 'datum', 'zona'}.  Un .prj en WKT devuelve {}: ése lo entiende GDAL.
    """
    texto = decodificar(texto).strip()
    if not texto or texto.upper().startswith(("PROJCS", "GEOGCS", "PROJCRS", "GEOGCRS", "COMPD")):
        return {}
    valores = {}
    for linea in texto.splitlines():
        partes = linea.strip().split(None, 1)
        if len(partes) == 2:
            valores[partes[0].lower()] = partes[1].strip()
    meta = {}
    proyeccion = valores.get("projection", "").upper()
    if "UTM" in proyeccion or "TRANSVERSE" in proyeccion:
        meta["proyeccion"] = "utm"
    elif "GEOGRAPHIC" in proyeccion:
        meta["proyeccion"] = "geografica"
    datum = codigo_datum(valores.get("datum", ""))
    if datum:
        meta["datum"] = datum
    zona = valores.get("zone", "")
    if re.match(r"^\d{1,2}$", zona):
        meta["zona"] = int(zona)
    return meta


def leer_hdr(texto):
    """Encabezado ESRI de un BIL -> {'columnas', 'renglones', 'bandas', 'bits', 'pixel'}."""
    valores = {}
    for linea in decodificar(texto).splitlines():
        partes = linea.strip().split(None, 1)
        if len(partes) == 2:
            valores[partes[0].upper()] = partes[1].strip()
    meta = {}
    for nombre, campo in (("columnas", "NCOLS"), ("renglones", "NROWS"), ("bandas", "NBANDS"), ("bits", "NBITS")):
        if valores.get(campo, "").isdigit():
            meta[nombre] = int(valores[campo])
    pixel = _numero(valores.get("XDIM"))
    if pixel:
        meta["pixel"] = pixel
    return meta


def leer_mundo(texto):
    """Archivo de mundo (.tfw, .blw) -> (tam_x, rot1, rot2, tam_y, x_centro, y_centro) o None."""
    numeros = [_numero(linea) for linea in decodificar(texto).split() if linea.strip()]
    if len(numeros) < 6 or any(n is None for n in numeros[:6]):
        return None
    return tuple(numeros[:6])


def _hermanos(ruta):
    """Archivos de la misma carpeta con el mismo nombre que 'ruta' (sin importar mayúsculas) -> {ext: ruta}."""
    carpeta, nombre = os.path.split(ruta)
    base = os.path.splitext(nombre)[0].lower()
    salida = {}
    try:
        for archivo in os.listdir(carpeta or "."):
            raiz, ext = os.path.splitext(archivo)
            if raiz.lower() == base:
                salida[ext.lower()] = os.path.join(carpeta, archivo)
    except OSError:
        pass
    return salida


def _ficha_de_carpeta(ruta_imagen, raiz):
    """La ficha .txt de la imagen: la de su mismo nombre o, si no, otra de la entrega que no sea de metadatos ISO."""
    hermanos = _hermanos(ruta_imagen)
    if ".txt" in hermanos:
        return hermanos[".txt"]
    base = os.path.splitext(os.path.basename(ruta_imagen))[0].lower()
    candidatas = []
    for carpeta, _dirs, archivos in os.walk(raiz):
        for archivo in archivos:
            bajo = archivo.lower()
            if not bajo.endswith(".txt") or bajo.endswith("_met.txt") or bajo.startswith("metadatos"):
                continue
            ruta = os.path.join(carpeta, archivo)
            candidatas.append((0 if base in bajo else 1, len(archivo), ruta))
    candidatas.sort()
    return candidatas[0][2] if candidatas else None


def metadatos_de(ruta_imagen, raiz=None):
    """
    Reúne lo que dicen la ficha, el .aux, el .prj, el .hdr y el archivo de mundo de una
    imagen descomprimida.  Las claves de la ficha tienen prioridad; 'fuente_esquinas'
    dice de dónde salieron 'no' y 'se'.
    """
    hermanos = _hermanos(ruta_imagen)
    meta = {}
    if ".hdr" in hermanos:
        meta.update({"hdr_" + k: v for k, v in leer_hdr(leer_texto(hermanos[".hdr"])).items()})
    if ".prj" in hermanos:
        prj = leer_prj_antiguo(leer_texto(hermanos[".prj"]))
        meta.update(prj)
        meta["prj_antiguo"] = bool(prj)
    if ".aux" in hermanos:
        aux = leer_aux(leer_texto(hermanos[".aux"]))
        if "no" in aux and "se" in aux:
            meta["no"], meta["se"] = aux["no"], aux["se"]
            meta["fuente_esquinas"] = "aux"
        for clave in ("zona", "proyeccion", "columnas", "renglones"):
            if clave in aux and clave not in meta:
                meta[clave] = aux[clave]
    for ext in (".blw", ".tfw", ".tifw", ".wld"):
        if ext in hermanos:
            mundo = leer_mundo(leer_texto(hermanos[ext]))
            if mundo:
                meta["mundo"] = mundo
                break
    ficha_ruta = _ficha_de_carpeta(ruta_imagen, raiz or os.path.dirname(ruta_imagen))
    if ficha_ruta:
        ficha = leer_ficha(leer_texto(ficha_ruta))
        if "no" in ficha and "se" in ficha and "no" not in meta:
            meta["fuente_esquinas"] = "ficha"
        for clave, valor in ficha.items():
            if clave in ("no", "se") and meta.get("fuente_esquinas") == "aux":
                continue                       # el .aux trae las esquinas sin redondear
            meta[clave] = valor
        meta["ficha"] = os.path.basename(ficha_ruta)
    return meta


def esquinas_confiables(meta, ancho, alto, tolerancia=0.01):
    """
    (x_no, y_no, x_se, y_se) si las esquinas de la ficha o del .aux cuadran con el tamaño
    de la imagen (y con el píxel que declara, si lo declara); None si no.
    """
    if "no" not in meta or "se" not in meta or not ancho or not alto:
        return None
    (x0, y0), (x1, y1) = meta["no"], meta["se"]
    if not (x1 > x0 and y0 > y1):
        return None
    px, py = (x1 - x0) / float(ancho), (y0 - y1) / float(alto)
    geografica = meta.get("proyeccion") == "geografica" or (abs(x0) <= 180 and abs(y0) <= 90)
    if not geografica and abs(px - py) > tolerancia * max(px, py):
        return None                          # en grados el píxel no es cuadrado (cuadrado es en metros)
    for campo in ("pixel", "hdr_pixel"):
        declarado = meta.get(campo)          # en metros: sólo se compara si la imagen está en metros
        if declarado and not geografica and abs(px - declarado) > tolerancia * declarado:
            return None
    columnas, renglones = meta.get("columnas"), meta.get("renglones")
    if columnas and renglones and (columnas != ancho or renglones != alto):
        return None
    return x0, y0, x1, y1


def epsg_para(meta, datum_catalogo="", zona_carta=None, coordenadas_en_grados=False):
    """
    EPSG del sistema de referencia de una imagen de INEGI: el datum de su propia ficha o
    .prj (si no, el que declara el catálogo) y la zona UTM de la ficha, del .aux o del
    .prj (si no, la de la carta).  Devuelve (epsg, explicación) o (None, motivo).
    """
    datum = meta.get("datum") or codigo_datum(datum_catalogo)
    origen_datum = "su ficha" if meta.get("datum") else "el catálogo de INEGI"
    geografica = meta.get("proyeccion") == "geografica" or (
        coordenadas_en_grados and meta.get("proyeccion") != "utm")
    if not datum:
        return None, "no se reconoce el datum ({})".format(datum_catalogo or "sin dato")
    if geografica:
        epsg = epsg_geografico(datum)
        if epsg:
            return epsg, "coordenadas geográficas, datum {} según {}".format(etiqueta_datum(datum), origen_datum)
        return None, "datum geográfico no previsto ({})".format(datum)
    zona = meta.get("zona") or zona_carta
    epsg = epsg_utm(zona, datum)
    if epsg:
        return epsg, "UTM zona {}, datum {} según {}".format(zona, etiqueta_datum(datum), origen_datum)
    return None, "no hay código EPSG para UTM zona {} con datum {}".format(zona, datum)
