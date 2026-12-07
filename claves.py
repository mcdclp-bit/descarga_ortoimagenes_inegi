# -*- coding: utf-8 -*-
"""
Claves cartográficas del INEGI a escalas 1:50 000, 1:20 000, 1:10 000 y 1:5 000.

La malla se deriva de la Carta Internacional del Mundo al Millonésimo:

    1:1 000 000  hoja de 6° x 4°            letra de banda + zona UTM   ->  G14
    cuadrante    3° x 2°                    A (NO)  B (NE)  C (SO)  D (SE)
    1:50 000     20' x 15'                  fila 1-8 (N->S), columna 1-9 (O->E)
    1:20 000     6'40" x 7'30"              A B C (fila norte) / D E F (fila sur)
    1:10 000     3'20" x 3'45"              1 (NO)  2 (NE)  3 (SO)  4 (SE)
    1:5 000      1'40" x 1'52.5"            A (NO)  B (NE)  C (SO)  D (SE)

Ejemplos: G14C26 (1:50 000), G14C26D (1:20 000; INEGI la escribe G14C26d),
G14C26A1 (1:10 000; INEGI la escribe G14C26a1) y E15B18B2D (1:5 000; INEGI la
escribe e15b18b2d).  La malla de 1:50 000 a 1:10 000 se comprobó contra el
servicio de INEGI; la de 1:5 000, contra las coordenadas de las fichas de las
ortoimágenes de 20 cm (e15b18b2d: -90.4723, 19.9688 / -90.4443, 19.9374).

Este módulo no depende de QGIS: sólo usa la biblioteca estándar.
"""

import math
import re

SEG_LON_10K = 200      # 3'20" de longitud por carta 1:10 000
SEG_LAT_10K = 225      # 3'45" de latitud por carta 1:10 000
COLS_1M = 108          # cartas 1:10 000 a lo ancho de una hoja 1:1 000 000 (6°)
FILAS_1M = 64          # cartas 1:10 000 a lo alto de una hoja 1:1 000 000 (4°)
BANDAS = "ABCDEFGHIJKLMNOPQRSTUV"

_RE_CLAVE_5K = re.compile(r"^([A-V])(\d{1,2})([A-D])([1-8])([1-9])([A-F])([1-4])([A-D])$")
_RE_CLAVE = re.compile(r"^([A-V])(\d{1,2})([A-D])([1-8])([1-9])([A-F])([1-4])$")
_RE_CLAVE_50K = re.compile(r"^([A-V])(\d{1,2})([A-D])([1-8])([1-9])$")
_RE_CLAVE_20K = re.compile(r"^([A-V])(\d{1,2})([A-D])([1-8])([1-9])([A-F])$")
_RE_ZONA = re.compile(r"^[A-V](\d{1,2})[A-D]")
# cartas 1:10 000 que caben a lo ancho y a lo alto de una carta de cada escala
CELDAS_POR_ESCALA = {"50k": (6, 4), "20k": (2, 2), "10k": (1, 1)}
ETIQUETA_ESCALA = {"50k": "1:50 000", "20k": "1:20 000", "10k": "1:10 000", "5k": "1:5 000"}
DENOMINADOR_ESCALA = {"50k": 50000, "20k": 20000, "10k": 10000, "5k": 5000}
_ORDEN_ESCALA = {"5k": 1, "10k": 2, "20k": 3, "50k": 4}       # para ordenar de la más fina a la más gruesa
_TOL = 1e-6            # tolerancia (fracción de celda) para bordes exactos


def es_clave_10k(clave):
    """True si el texto tiene forma de clave 1:10 000 (p. ej. G14C26A1)."""
    return bool(_RE_CLAVE.match(str(clave).strip().upper()))


def indices_de_punto(lon, lat):
    """Índices (columna, fila) de la celda 1:10 000 que contiene al punto."""
    i = int(math.floor((lon + 180.0) * 3600.0 / SEG_LON_10K))
    j = int(math.floor(lat * 3600.0 / SEG_LAT_10K))
    return i, j


def clave_de_indices(i, j):
    """Clave 1:10 000 de la celda (i, j) de la malla mundial."""
    zona = i // COLS_1M + 1
    banda = j // FILAS_1M
    if not 1 <= zona <= 60 or not 0 <= banda < len(BANDAS):
        raise ValueError("Coordenadas fuera de la malla cartográfica")
    ci = i % COLS_1M                          # columna dentro de la hoja 1:1M (desde el oeste)
    rn = FILAS_1M - 1 - (j % FILAS_1M)        # fila dentro de la hoja 1:1M (desde el norte)
    este = ci >= COLS_1M // 2
    sur = rn >= FILAS_1M // 2
    cuadrante = "ABCD"[(2 if sur else 0) + (1 if este else 0)]
    cq = ci % (COLS_1M // 2)                  # 0..53 dentro del cuadrante
    rq = rn % (FILAS_1M // 2)                 # 0..31 dentro del cuadrante
    fila50 = rq // 4 + 1
    col50 = cq // 6 + 1
    c6 = cq % 6
    r4 = rq % 4
    letra = "ABCDEF"[(r4 // 2) * 3 + c6 // 2]
    numero = 1 + (r4 % 2) * 2 + (c6 % 2)
    return "{}{}{}{}{}{}{}".format(BANDAS[banda], zona, cuadrante, fila50, col50, letra, numero)


def clave_10k(lon, lat):
    """Clave de la carta 1:10 000 que contiene al punto (lon, lat) en grados."""
    return clave_de_indices(*indices_de_punto(lon, lat))


def clave_5k(lon, lat):
    """Clave de la carta 1:5 000 que contiene al punto (lon, lat) en grados."""
    i, j = indices_de_punto(lon, lat)
    lon_min, lat_min, lon_max, lat_max = limites_de_indices(i, j)
    este = lon >= (lon_min + lon_max) / 2.0
    sur = lat < (lat_min + lat_max) / 2.0
    return clave_de_indices(i, j) + "ABCD"[(2 if sur else 0) + (1 if este else 0)]


def indices_de_clave(clave):
    """Operación inversa de clave_de_indices()."""
    m = _RE_CLAVE.match(str(clave).strip().upper())
    if not m:
        raise ValueError("Clave 1:10 000 no válida: {!r}".format(clave))
    banda = BANDAS.index(m.group(1))
    zona = int(m.group(2))
    cuad = "ABCD".index(m.group(3))
    fila50 = int(m.group(4))
    col50 = int(m.group(5))
    letra = "ABCDEF".index(m.group(6))
    numero = int(m.group(7)) - 1
    cq = (col50 - 1) * 6 + (letra % 3) * 2 + (numero % 2)
    rq = (fila50 - 1) * 4 + (letra // 3) * 2 + (numero // 2)
    ci = (cuad % 2) * (COLS_1M // 2) + cq
    rn = (cuad // 2) * (FILAS_1M // 2) + rq
    i = (zona - 1) * COLS_1M + ci
    j = banda * FILAS_1M + (FILAS_1M - 1 - rn)
    return i, j


def limites_de_indices(i, j):
    """(lon_min, lat_min, lon_max, lat_max) en grados de la celda (i, j)."""
    lon_min = i * SEG_LON_10K / 3600.0 - 180.0
    lat_min = j * SEG_LAT_10K / 3600.0
    return (lon_min, lat_min,
            lon_min + SEG_LON_10K / 3600.0,
            lat_min + SEG_LAT_10K / 3600.0)


def limites_de_clave(clave):
    """(lon_min, lat_min, lon_max, lat_max) en grados de una carta 1:10 000."""
    return limites_de_indices(*indices_de_clave(clave))


def zona_utm_de_clave(clave):
    """Zona UTM (11 a 16 en México) a la que pertenece la carta, de cualquier escala."""
    m = _RE_ZONA.match(str(clave).strip().upper())
    if not m:
        raise ValueError("Clave de carta no válida: {!r}".format(clave))
    return int(m.group(1))


def zona_utm_de_lon(lon):
    """Zona UTM que corresponde a una longitud en grados."""
    return int(math.floor((lon + 180.0) / 6.0)) + 1


KM_POR_GRADO = 111.32          # un grado de latitud


def ampliar_rectangulo(rectangulo, km):
    """
    Rectángulo geográfico (lon_min, lat_min, lon_max, lat_max) ampliado 'km'
    kilómetros hacia cada lado.
    """
    xmin, ymin, xmax, ymax = rectangulo
    dlat = km / KM_POR_GRADO
    latitud = max(abs(ymin), abs(ymax))
    dlon = km / (KM_POR_GRADO * max(0.2, math.cos(math.radians(min(latitud, 80.0)))))
    return xmin - dlon, ymin - dlat, xmax + dlon, ymax + dlat


# --------------------------------------------------------------------------
# Claves de cualquier escala
# --------------------------------------------------------------------------
def escala_de_clave(clave):
    """'50k', '20k', '10k' o '5k' según la forma de la clave; None si no es una clave de carta."""
    texto = str(clave or "").strip().upper()
    if _RE_CLAVE_50K.match(texto):
        return "50k"
    if _RE_CLAVE_20K.match(texto):
        return "20k"
    if _RE_CLAVE.match(texto):
        return "10k"
    if _RE_CLAVE_5K.match(texto):
        return "5k"
    return None


def normalizar_clave_carta(texto):
    """'g14c26d', 'G14-C26 d' -> 'G14C26D'; None si no tiene forma de clave de 1:50 000 a 1:5 000."""
    limpio = re.sub(r"[^0-9A-Za-z]", "", str(texto or "")).upper()
    return limpio if escala_de_clave(limpio) else None


def analizar_clave(texto):
    """
    Interpreta la clave de carta tal como la escribe el catálogo de INEGI.

    Devuelve {'clave': 'E15B67B2B', 'parte': 'C', 'escala': '5k', 'aproximada': False}
    para 'e15b67b2b_c' (algunas ortoimágenes de 20 cm vienen partidas y llevan una
    letra o un número tras un guion bajo).  Si la clave trae un error (el catálogo
    tiene, por ejemplo, 'E12B51m') se queda con la parte válida más larga ('E12B51',
    hoja 1:50 000) y marca 'aproximada'.  None si ni siquiera la hoja 1:50 000 es válida.
    """
    texto = str(texto or "").strip()
    if not texto:
        return None
    base, _sep, parte = texto.partition("_")
    base = re.sub(r"[^0-9A-Za-z]", "", base).upper()
    parte = re.sub(r"[^0-9A-Za-z]", "", parte).upper()
    escala = escala_de_clave(base)
    if escala:
        return {"clave": base, "parte": parte, "escala": escala, "aproximada": False}
    for largo in range(len(base) - 1, 4, -1):
        recortada = base[:largo]
        escala = escala_de_clave(recortada)
        if escala:
            return {"clave": recortada, "parte": parte, "escala": escala, "aproximada": True}
    return None


def clave_como_inegi(clave):
    """
    Como la escribe el catálogo de INEGI: la letra de la carta 1:20 000 va en minúscula
    (G14C26d, G14C26a1) y las claves 1:5 000 van todas en minúsculas (e15b18b2d).
    """
    texto = str(clave or "").strip().upper()
    escala = escala_de_clave(texto)
    if escala == "5k":
        return texto.lower()
    if escala in ("20k", "10k"):
        m = re.match(r"^([A-V]\d{1,2}[A-D][1-8][1-9])([A-F])(.*)$", texto)
        return m.group(1) + m.group(2).lower() + m.group(3)
    return texto


def clave_50k_de(clave):
    """Clave de la hoja 1:50 000 que contiene a la carta dada (de cualquier escala)."""
    texto = str(clave or "").strip().upper()
    m = re.match(r"^([A-V]\d{1,2}[A-D][1-8][1-9])([A-F](?:[1-4][A-D]?)?)?$", texto)
    if not m:
        raise ValueError("Clave de carta no válida: {!r}".format(clave))
    return m.group(1)


def _clave_10k_de_esquina(clave, esquina):
    """Clave 1:10 000 de la esquina 'SO' o 'NE' de una carta 1:50 000 o 1:20 000."""
    texto = str(clave).strip().upper()
    escala = escala_de_clave(texto)
    if escala == "50k":
        return texto + ("D3" if esquina == "SO" else "C2")
    if escala == "20k":
        return texto + ("3" if esquina == "SO" else "2")
    if escala == "10k":
        return texto
    raise ValueError("Clave de carta no válida: {!r}".format(clave))


def limites_de_carta(clave):
    """(lon_min, lat_min, lon_max, lat_max) en grados de una carta de 1:50 000 a 1:5 000."""
    texto = str(clave or "").strip().upper()
    if escala_de_clave(texto) == "5k":
        lon_min, lat_min, lon_max, lat_max = limites_de_clave(texto[:-1])
        lon_mid, lat_mid = (lon_min + lon_max) / 2.0, (lat_min + lat_max) / 2.0
        cuarto = "ABCD".index(texto[-1])
        x0, x1 = (lon_mid, lon_max) if cuarto % 2 else (lon_min, lon_mid)
        y0, y1 = (lat_min, lat_mid) if cuarto // 2 else (lat_mid, lat_max)
        return x0, y0, x1, y1
    so = limites_de_clave(_clave_10k_de_esquina(texto, "SO"))
    ne = limites_de_clave(_clave_10k_de_esquina(texto, "NE"))
    return so[0], so[1], ne[2], ne[3]


def _rango_de_celdas(xmin, ymin, xmax, ymax, escala):
    if escala not in CELDAS_POR_ESCALA:
        raise ValueError("Escala no prevista: {!r}".format(escala))
    if xmin > xmax:
        xmin, xmax = xmax, xmin
    if ymin > ymax:
        ymin, ymax = ymax, ymin
    n_lon, n_lat = CELDAS_POR_ESCALA[escala]
    seg_lon, seg_lat = SEG_LON_10K * n_lon, SEG_LAT_10K * n_lat
    i0 = int(math.floor((xmin + 180.0) * 3600.0 / seg_lon + _TOL))
    j0 = int(math.floor(ymin * 3600.0 / seg_lat + _TOL))
    i1 = max(i0, int(math.floor((xmax + 180.0) * 3600.0 / seg_lon - _TOL)))
    j1 = max(j0, int(math.floor((ymax * 3600.0) / seg_lat - _TOL)))
    return i0, j0, i1, j1, n_lon, n_lat


def cartas_en_extension(xmin, ymin, xmax, ymax, escala):
    """
    Cartas de la escala dada ('50k', '20k' o '10k') que tocan el rectángulo
    geográfico (grados).  Devuelve [(clave, (lon_min, lat_min, lon_max, lat_max))]
    de norte a sur y de oeste a este; un borde que cae justo sobre el límite de
    una carta no arrastra a la vecina.
    """
    i0, j0, i1, j1, n_lon, n_lat = _rango_de_celdas(xmin, ymin, xmax, ymax, escala)
    recorte = {"50k": 2, "20k": 1, "10k": 0}[escala]
    salida = []
    for j in range(j1, j0 - 1, -1):
        for i in range(i0, i1 + 1):
            clave = clave_de_indices(i * n_lon, j * n_lat)       # carta 1:10 000 de la esquina SO
            if recorte:
                clave = clave[:-recorte]
            so = limites_de_indices(i * n_lon, j * n_lat)
            salida.append((clave, (so[0], so[1],
                                   so[0] + SEG_LON_10K * n_lon / 3600.0,
                                   so[1] + SEG_LAT_10K * n_lat / 3600.0)))
    return salida


def numero_de_cartas_escala(xmin, ymin, xmax, ymax, escala):
    """Cantidad de cartas de esa escala que tocan el rectángulo (sin generarlas)."""
    i0, j0, i1, j1, _n_lon, _n_lat = _rango_de_celdas(xmin, ymin, xmax, ymax, escala)
    return (i1 - i0 + 1) * (j1 - j0 + 1)


def rectangulos_se_tocan(a, b):
    """True si dos rectángulos (xmin, ymin, xmax, ymax) se traslapan (compartir sólo un borde no cuenta)."""
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def orden_escala(escala):
    """Para ordenar de la escala más fina (1:5 000) a la más gruesa (1:50 000)."""
    return _ORDEN_ESCALA.get(escala, 9)
