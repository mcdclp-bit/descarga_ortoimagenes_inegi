# -*- coding: utf-8 -*-
"""
Catálogo de ortoimágenes de INEGI: consultas, interpretación de las respuestas
y nombres de archivo.  No depende de QGIS (sólo biblioteca estándar).

Es el mismo catálogo que usa la pestaña «Descargas» de
https://www.inegi.org.mx/temas/imagenes/ortoimagenes/ (tema 192).  En diciembre
de 2026 tenía 31 255 productos, todos por carta:

  1:20 000   ortofotos de 1.5 y 2 m, blanco y negro, 1985-2005   BIL en ZIP (ortofoto_1_20/…_b.zip)
  1:10 000   ortofotos de 1 m (color y blanco y negro) y de 0.5 m
             (color), 2001-2011                                     BIL en ZIP (ortofoto_1_10/…_b.zip)
  1:5 000    ortoimágenes de 20 cm a color de la península de
             Yucatán (vuelos 2020-2022, edición 2024)               TIF en ZIP (ortoimagenes/…_t.zip)

El buscador del catálogo encuentra por clave: con la de una hoja 1:50 000
(G14C26) devuelve todas las ortoimágenes de las cartas 1:20 000, 1:10 000 y
1:5 000 que contiene, de todas las ediciones.  Responde de 100 en 100.
"""

import re

from . import claves, metadatos

try:                                    # Python 3
    from urllib.parse import urljoin
except ImportError:                     # pragma: no cover
    from urlparse import urljoin

# --------------------------------------------------------------------------
# Direcciones base (se pueden cambiar con configurar_bases() para pruebas)
# --------------------------------------------------------------------------
BASES = {
    "componente": "https://www.inegi.org.mx/app/api/productos/interna_v2/componente/mapas/",
    "biblioteca": "https://www.inegi.org.mx/app/api/productos/interna_v2/mapas/",
    "sitio": "https://www.inegi.org.mx",
}
PAGINA_TEMA = "https://www.inegi.org.mx/temas/imagenes/ortoimagenes/#descargas"

TEMA_ORTOIMAGENES = "192"
TAM_PAGINA = 100                 # lo que pide la página de INEGI; el servicio rechaza más de 200
MAX_PAGINAS = 10                 # por hoja 1:50 000 (la más poblada tiene unos 200 productos)
ESCALAS = ("5k", "10k", "20k")
ETIQUETA_TIPO = {"color": "color", "bn": "blanco y negro", "infrarrojo": "infrarrojo", "": ""}
_CARPETAS_ORTO = ("/ortofoto", "/ortoimagen")


def configurar_bases(componente=None, biblioteca=None, sitio=None):
    """Cambia las direcciones base (se usa en las pruebas con un servidor local)."""
    if componente:
        BASES["componente"] = componente
    if biblioteca:
        BASES["biblioteca"] = biblioteca
    if sitio:
        BASES["sitio"] = sitio


def url_componente_resultados():
    return BASES["componente"] + "lista/resultados/"


def url_biblioteca_resultados():
    return BASES["biblioteca"] + "lista/resultados"


def url_ficha(upc):
    return "{}/app/biblioteca/ficha.html?upc={}".format(BASES["sitio"], upc)


def cuerpo_componente(busc="", tema=TEMA_ORTOIMAGENES, pagina=0, tamano=TAM_PAGINA):
    """
    Cuerpo JSON de una consulta al catálogo tal como la arma la pestaña «Descargas» de
    las páginas de tema de INEGI: 'tema' es el identificador del tema (192 ortoimágenes),
    'busc' el texto del buscador (tipoB 2 = cualquier palabra).  Orden 4 descendente =
    por edición, la más reciente primero.
    """
    return {
        "enti": "", "muni": "", "loca": "", "tema": str(tema or ""), "titg": "",
        "esca": "", "form": "", "edic": "", "seri": "", "prog": "",
        "clave": "", "rango": "", "busc": busc, "tipoB": 2,
        "adv": False, "wordag": "", "mkeys": "", "mageo": "", "formIncl": "", "formExcl": "",
        "orden": 4, "desc": True, "pag": pagina, "tam": tamano,
    }


def cuerpo_biblioteca(busc="", pagina=0, tamano=TAM_PAGINA, tema=TEMA_ORTOIMAGENES):
    """Cuerpo JSON de la búsqueda en la Biblioteca digital de mapas (catálogo alterno)."""
    return {
        "enti": "", "muni": "", "loca": "", "tema": str(tema or ""), "titg": "", "esca": "",
        "edic": "", "form": "", "prog": "", "busc": busc, "tipoB": 2, "adv": False,
        "rango": "", "sens": "", "uedo": "", "reso": "", "point": "", "malla": "",
        "poligono": "", "buscAG": None, "orden": 4, "desc": True,
        "pag": pagina, "tam": tamano,
    }


def url_de_formato(formato):
    """
    Liga de descarga de un elemento de «formatos» del catálogo: el sitio la arma
    como absoluto + url.valor.  Cadena vacía si el elemento no trae liga.
    """
    if not isinstance(formato, dict):
        return ""
    url = formato.get("url")
    valor = url.get("valor") if isinstance(url, dict) else url
    valor = str(valor or "").strip()
    if not valor:
        return ""
    absoluto = formato.get("absoluto")
    absoluto = absoluto.strip() if isinstance(absoluto, str) else ""
    if absoluto and not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", valor):
        valor = absoluto + valor
    return urljoin(BASES["sitio"] + "/", valor)


# --------------------------------------------------------------------------
# Utilerías
# --------------------------------------------------------------------------
def tam_a_mb(texto):
    """'25.63 MB' -> 25.63 ; '512 KB' -> 0.5 ; texto ilegible -> None."""
    if not texto:
        return None
    m = re.search(r"([\d.,]+)\s*([KMGT]?)I?B", str(texto).upper())
    if not m:
        return None
    try:
        valor = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    factor = {"": 1.0 / (1024 * 1024), "K": 1.0 / 1024, "M": 1.0, "G": 1024.0,
              "T": 1024.0 * 1024}[m.group(2)]
    return valor * factor


def _entero(valor):
    try:
        return int(str(valor).strip())
    except (TypeError, ValueError):
        return None


def _sin_acentos(texto):
    return (str(texto or "").lower().replace("á", "a").replace("é", "e").replace("í", "i")
            .replace("ó", "o").replace("ú", "u").replace("ü", "u"))


def _texto_plano(texto):
    """Título sin etiquetas HTML (el catálogo a veces resalta la palabra buscada) ni espacios dobles."""
    limpio = re.sub(r"<[^>]{0,200}>", "", str(texto or ""))
    return re.sub(r"\s+", " ", limpio).strip()


def mapas_de_respuesta(datos):
    """
    Lista de mapas de una respuesta del catálogo.  La forma conocida es
    {"success": true, "list": {"mapas": [...]}}; se aceptan variantes cercanas
    (la lista directa, o bajo "mapas" o "list").  ValueError con un extracto de
    la respuesta si no se reconoce, para poder diagnosticarlo.
    """
    candidatos = []
    if isinstance(datos, dict):
        if datos.get("success") is False:
            motivo = str(datos.get("message") or "").strip()
            raise ValueError("el catálogo de INEGI respondió que la consulta no fue válida{}".format(
                ": " + motivo if motivo else ""))
        lista = datos.get("list")
        if isinstance(lista, dict):
            candidatos.append(lista.get("mapas"))
        candidatos += [datos.get("mapas"), lista]
    else:
        candidatos.append(datos)
    for candidato in candidatos:
        if isinstance(candidato, list):
            return [m for m in candidato if isinstance(m, dict)]
    raise ValueError("respuesta inesperada del catálogo de INEGI: {}".format(
        str(datos)[:160].replace("\n", " ")))


def _anio(texto):
    hallados = re.findall(r"(?<!\d)(19[4-9]\d|20[0-4]\d)(?!\d)", str(texto if texto is not None else ""))
    return max(int(a) for a in hallados) if hallados else None


# --------------------------------------------------------------------------
# Productos
# --------------------------------------------------------------------------
_RE_CLAVE_EN_TITULO = re.compile(
    r"(?<![0-9A-Za-z])([A-Va-v]\d{2}[A-Da-d][1-8][1-9](?:[A-Fa-f](?:[1-4][A-Da-d]?)?)?(?:_[0-9A-Za-z]{1,3})?)"
    r"(?![0-9A-Za-z])")
_RE_RES_TITULO = re.compile(r"resoluci[oó]n\s+de\s*([\d.,]+)\s*(cm|cent[ií]metros?|m\b|metros?)", re.IGNORECASE)
_RE_RES_CM = re.compile(r"(\d+(?:[.,]\d+)?)\s*cm\b", re.IGNORECASE)


def es_ortoimagen(mapa, url=""):
    """True si el producto del catálogo es una ortofoto u ortoimagen (por su título o su carpeta)."""
    titulo = _sin_acentos(_texto_plano(mapa.get("titulo")))
    if "ortofoto" in titulo or "ortoimagen" in titulo:
        return True
    return any(c in str(url).lower() for c in _CARPETAS_ORTO)


def _escala_de_texto(texto):
    m = re.search(r"1\s*:\s*([\d][\d\s.,]*)", str(texto or ""))
    if not m:
        return None
    digitos = re.sub(r"\D", "", m.group(1))
    denominador = int(digitos) if digitos else None
    return {50000: "50k", 20000: "20k", 10000: "10k", 5000: "5k"}.get(denominador)


def _resolucion(mapa, titulo, escala):
    """Tamaño del píxel en metros (1.0, 1.5, 0.5, 0.2...) o None."""
    valor = str(mapa.get("resolucion") or "").strip().replace(",", ".")
    try:
        numero = float(valor)
        if numero > 0:
            return numero
    except ValueError:
        pass
    m = _RE_RES_TITULO.search(titulo)
    if m:
        try:
            numero = float(m.group(1).replace(",", "."))
            return numero / 100.0 if m.group(2).lower().startswith("c") else numero
        except ValueError:
            pass
    m = _RE_RES_CM.search(titulo)
    if m:
        return float(m.group(1).replace(",", ".")) / 100.0
    return 0.2 if escala == "5k" else None


def _tipo(mapa, titulo, escala):
    """'color', 'bn', 'infrarrojo' o '' (no se sabe)."""
    for texto in (mapa.get("tipofoto"), titulo):
        bajo = _sin_acentos(texto)
        if "infrarroj" in bajo or "falso color" in bajo:
            return "infrarrojo"
        if "blanco y negro" in bajo or "pancrom" in bajo or "b/n" in bajo:
            return "bn"
        if "color" in bajo:
            return "color"
    return "color" if escala == "5k" else ""       # las de 20 cm son a color (su ficha lo dice)


def parsear_ortos(datos, hoja=None):
    """
    Respuesta del catálogo -> ortoimágenes con su ubicación:
    [{'clave' (G14C26A1, E15B67B2B), 'parte' ('', 'C', '2'), 'clave_inegi' (como la escribe
      el catálogo: G14C26a1, e15b67b2b_c), 'escala' ('5k' | '10k' | '20k'), 'hoja' (G14C26),
      'limites' (lon_min, lat_min, lon_max, lat_max), 'aproximada' (la clave venía mal
      escrita y se ubica por la hoja 1:50 000), 'titulo', 'edicion', 'vuelo', 'cobertura',
      'res' (m), 'tipo', 'datum', 'datum_codigo', 'url', 'formato' (BIL | TIF), 'tam_txt',
      'tam_mb', 'upc', 'entidad', 'orden'}, ...]
    Con 'hoja' sólo se dejan los productos de esa hoja 1:50 000.
    """
    productos = []
    for orden, m in enumerate(mapas_de_respuesta(datos)):
        titulo = _texto_plano(m.get("titulo"))
        elegido = None
        for f in m.get("formatos") or []:
            url = url_de_formato(f)
            if url.lower().split("?", 1)[0].endswith(".zip"):
                elegido = (f, url)
                break
        if elegido is None or not es_ortoimagen(m, elegido[1]):
            continue
        formato, url = elegido
        clave = claves.analizar_clave(m.get("clave_carta"))
        if clave is None or clave["aproximada"]:
            en_titulo = _RE_CLAVE_EN_TITULO.search(titulo)
            otra = claves.analizar_clave(en_titulo.group(1)) if en_titulo else None
            if otra is not None and not otra["aproximada"] and (
                    clave is None or claves.clave_50k_de(otra["clave"]) == claves.clave_50k_de(clave["clave"])):
                clave = otra
        if clave is None:
            continue
        escala_catalogo = _escala_de_texto(m.get("escala"))
        escala = escala_catalogo or clave["escala"]
        if escala not in ESCALAS:
            continue
        aproximada = clave["aproximada"] or clave["escala"] != escala
        hoja_producto = claves.clave_50k_de(clave["clave"])
        if hoja and hoja_producto != str(hoja).upper():
            continue
        limites = claves.limites_de_carta(hoja_producto if aproximada else clave["clave"])
        peso = formato.get("peso")
        tam_txt = "{} {}".format(peso, formato.get("siglas") or "MB").strip() if peso not in (None, "", 0, 0.0) else ""
        upc = re.sub(r"\D", "", str(formato.get("upc") or "").split("_")[0]) or re.sub(
            r"\D", "", str(m.get("key") or ""))
        edicion = _entero(m.get("edicion")) or _anio(m.get("vuelo")) or _anio(titulo)
        clave_inegi = str(m.get("clave_carta") or "").strip() or claves.clave_como_inegi(clave["clave"])
        productos.append({
            "clave": clave["clave"], "parte": clave["parte"], "clave_inegi": clave_inegi,
            "escala": escala, "hoja": hoja_producto, "limites": limites, "aproximada": aproximada,
            "clave_catalogo": str(m.get("clave_carta") or "").strip(),
            "titulo": titulo, "edicion": edicion, "vuelo": str(m.get("vuelo") or "").strip(),
            "cobertura": str(m.get("cobertura_temp") or "").strip(),
            "res": _resolucion(m, titulo, escala), "tipo": _tipo(m, titulo, escala),
            "datum": str(m.get("datum") or "").strip(),
            "datum_codigo": metadatos.codigo_datum(m.get("datum")),
            "url": url, "formato": str(formato.get("extension") or "").strip().upper() or "ZIP",
            "tam_txt": tam_txt, "tam_mb": tam_a_mb(tam_txt), "upc": upc,
            "entidad": str(m.get("entidad") or "").strip(), "orden": orden,
        })
    return productos


# --------------------------------------------------------------------------
# Series (lo que se une en un mismo mosaico) y nombres
# --------------------------------------------------------------------------
def texto_res(res):
    """0.2 -> '20 cm' ; 1.0 -> '1 m' ; 1.5 -> '1.5 m' ; None -> ''."""
    if not res:
        return ""
    if res < 0.5 and abs(res * 100 - round(res * 100)) < 1e-6:
        return "{:g} cm".format(round(res * 100))
    return "{:g} m".format(res)


def _slug_res(res):
    texto = texto_res(res).replace(" ", "").replace(".", "_")
    return texto or "res"


def clave_serie(p):
    """Productos con la misma clave de serie van en el mismo mosaico."""
    return (p["escala"], p.get("edicion") or 0, p.get("res") or 0.0, p.get("tipo") or "", p.get("datum_codigo") or "")


def etiqueta_serie(p):
    """'1:10 000 · 2007 · 1 m · color' (con el datum sólo si es NAD27, el de las ediciones antiguas)."""
    partes = [claves.ETIQUETA_ESCALA[p["escala"]]]
    if p.get("edicion"):
        partes.append(str(p["edicion"]))
    if p.get("res"):
        partes.append(texto_res(p["res"]))
    if p.get("tipo"):
        partes.append(ETIQUETA_TIPO.get(p["tipo"], p["tipo"]))
    if p.get("datum_codigo") == "NAD27":
        partes.append("NAD27")
    return " · ".join(partes)


def slug_serie(p):
    """'Orto10k_2007_1m_color' (para nombres de archivos y carpetas)."""
    texto = "Orto{}_{}_{}".format(p["escala"], p.get("edicion") or "sf", _slug_res(p.get("res")))
    if p.get("tipo"):
        texto += "_" + {"bn": "byn"}.get(p["tipo"], p["tipo"])
    if p.get("datum_codigo") == "NAD27":
        texto += "_NAD27"
    return texto


def nombre_archivo(p):
    """'G14C26a1_2007_1m_color.tif' — un GeoTIFF por producto."""
    base = re.sub(r"[^0-9A-Za-z_-]+", "_", p.get("clave_inegi") or p["clave"]).strip("_")
    texto = "{}_{}_{}".format(base, p.get("edicion") or "sf", _slug_res(p.get("res")))
    if p.get("tipo"):
        texto += "_" + {"bn": "byn"}.get(p["tipo"], p["tipo"])
    if p.get("datum_codigo") == "NAD27":
        texto += "_NAD27"
    return texto + ".tif"


def descripcion(p):
    """Texto de la columna «Ortoimagen» de la tabla."""
    nombre = "Ortoimagen" if p["escala"] == "5k" else "Ortofoto"
    partes = [nombre, claves.ETIQUETA_ESCALA[p["escala"]]]
    if p.get("res"):
        partes.append(texto_res(p["res"]))
    if p.get("tipo"):
        partes.append(ETIQUETA_TIPO.get(p["tipo"], p["tipo"]))
    return " · ".join(partes)


def ordenar(productos):
    """De la escala más fina a la más gruesa, la edición más reciente primero y por clave."""
    return sorted(productos, key=lambda p: (claves.orden_escala(p["escala"]), -(p.get("edicion") or 0),
                                            p.get("res") or 99, p.get("tipo") != "color",
                                            p.get("datum_codigo") == "NAD27", p["clave"], p.get("parte") or "",
                                            p.get("upc") or ""))


def _preferencia(p):
    """Para elegir la mejor edición de una carta: la más reciente, a color, de píxel más fino."""
    return (p.get("edicion") or 0, 1 if p.get("tipo") == "color" else 0, -(p.get("res") or 99),
            0 if p.get("datum_codigo") == "NAD27" else 1, -(p.get("orden") or 0))


def mas_recientes(productos):
    """Sólo la edición más reciente de cada carta (por escala; las partes de una carta cuentan aparte)."""
    mejores = {}
    for p in productos:
        clave = (p["escala"], p["clave"], p.get("parte") or "")
        if clave not in mejores or _preferencia(p) > _preferencia(mejores[clave]):
            mejores[clave] = p
    return ordenar(mejores.values())


def sin_duplicados(productos):
    """Quita los repetidos (el mismo archivo listado dos veces), conservando el primero."""
    vistos, salida = set(), []
    for p in productos:
        llave = p.get("url") or (p["clave"], p.get("edicion"), p.get("upc"))
        if llave in vistos:
            continue
        vistos.add(llave)
        salida.append(p)
    return salida
