# -*- coding: utf-8 -*-
"""Tareas en segundo plano (QgsTask): consulta de disponibilidad y descarga."""

import os
import re
import shutil
import time
import traceback
from collections import OrderedDict, deque

from qgis.core import QgsFeedback, QgsGeometry, QgsRectangle, QgsTask
from qgis.PyQt.QtCore import pyqtSignal

from . import catalogo, claves, indice, procesamiento, red

MAX_HOJAS = 60                 # hojas 1:50 000 por búsqueda (≈ 60 000 km²)
MAX_SIN_RESPUESTA = 3          # consultas seguidas sin respuesta para dar por caído el servicio
MAX_CELDAS_RESUMEN = 6000      # cartas por escala para el resumen de cobertura de la bitácora
MARGEN_DISCO_MB = 300.0


def _bandera_cancelable():
    return red.enum(QgsTask, "Flag", "CanCancel")


class Velocimetro:
    """Texto «45 de 102 MB · 1.1 MB/s» de una descarga, con la velocidad de los últimos segundos."""

    def __init__(self, ventana=6.0, reloj=time.monotonic):
        self.ventana = ventana
        self.reloj = reloj
        self.muestras = deque()

    def texto(self, recibidos, totales):
        ahora = self.reloj()
        self.muestras.append((ahora, recibidos))
        while len(self.muestras) > 2 and ahora - self.muestras[0][0] > self.ventana:
            self.muestras.popleft()
        mb = recibidos / 1048576.0
        if totales and totales > 0:
            partes = ["{:.0f} de {:.0f} MB".format(mb, totales / 1048576.0)]
        else:
            partes = ["{:.0f} MB".format(mb)]
        inicio, base = self.muestras[0]
        if ahora - inicio >= 1.0 and recibidos > base:
            partes.append("{:.1f} MB/s".format((recibidos - base) / 1048576.0 / (ahora - inicio)))
        return " · ".join(partes)


def geometria_de_wkt(wkt):
    """QgsGeometry válida del área (lon/lat) o None."""
    if not wkt:
        return None
    geometria = QgsGeometry.fromWkt(wkt)
    if geometria is None or geometria.isNull() or geometria.isEmpty():
        return None
    return geometria


def toca_area(limites, bbox, area=None):
    """True si el rectángulo de la carta toca el rectángulo del área y, si se da, la geometría del área."""
    if not claves.rectangulos_se_tocan(limites, bbox):
        return False
    if area is None:
        return True
    return area.intersects(QgsRectangle(limites[0], limites[1], limites[2], limites[3]))


def ruta_convertida(carpeta, p):
    """Dónde queda el GeoTIFF de un producto dentro de la carpeta de salida."""
    return os.path.join(carpeta, "cartas", catalogo.slug_serie(p), catalogo.nombre_archivo(p))


def ya_convertida(carpeta, p):
    """True si la carta ya se descargó y convirtió en esa carpeta (se reutiliza sin descargar)."""
    try:
        return procesamiento.raster_valido(ruta_convertida(carpeta, p))
    except Exception:                          # noqa: BLE001 - ante la duda, se descarga
        return False


def cartas_del_area(bbox, escala, area=None):
    """Claves de las cartas de la escala ('20k', '10k' o '5k') que tocan el área."""
    if escala == "5k":
        salida = []
        for clave, (x0, y0, x1, y1) in claves.cartas_en_extension(bbox[0], bbox[1], bbox[2], bbox[3], "10k"):
            for letra in "ABCD":
                limites = claves.limites_de_carta(clave + letra)
                if toca_area(limites, bbox, area):
                    salida.append(clave + letra)
        return salida
    return [c for c, lim in claves.cartas_en_extension(bbox[0], bbox[1], bbox[2], bbox[3], escala)
            if toca_area(lim, bbox, area)]


class _TareaBase(QgsTask):
    """Base con bitácora, cancelación y captura de errores."""

    mensaje = pyqtSignal(str)
    estado = pyqtSignal(str)       # texto breve para la barra de avance
    finalizada = pyqtSignal(bool)

    def __init__(self, descripcion, parametros):
        super().__init__(descripcion, _bandera_cancelable())
        self.p = parametros
        self.feedback = QgsFeedback()
        self.error = None
        self.detalle = None            # traza de Python, sólo si la falla no estaba prevista
        self.cancelada = False
        self._ultimo_estado = 0.0

    def msg(self, texto):
        self.mensaje.emit(texto)

    def estado_breve(self, texto, forzar=False):
        """Qué se está haciendo, para la barra de avance (a lo más unas cuatro veces por segundo)."""
        ahora = time.monotonic()
        if forzar or ahora - self._ultimo_estado >= 0.25:
            self._ultimo_estado = ahora
            self.estado.emit(texto)

    def cancel(self):
        self.cancelada = True
        self.feedback.cancel()
        super().cancel()

    def cancelado(self):
        return self.isCanceled() or self.feedback.isCanceled()

    def revisar_cancelacion(self):
        if self.cancelado():
            raise red.Cancelado()

    def trabajar(self):
        raise NotImplementedError

    def run(self):
        try:
            # mismo modo de errores de GDAL en cualquier QGIS (sólo en este hilo)
            with procesamiento.modo_gdal_clasico():
                self.trabajar()
            return True
        except red.Cancelado:
            self.cancelada = True
            return False
        except (red.ErrorRed, procesamiento.ErrorProceso) as e:
            self.error = str(e) or e.__class__.__name__       # falla prevista: el mensaje ya lo explica
            return False
        except Exception as e:                       # noqa: BLE001
            # falla no prevista (p. ej. INEGI cambió el formato de una respuesta): se guarda la traza
            if isinstance(e, ValueError) and str(e):
                self.error = str(e)
            else:
                self.error = "{}: {}".format(e.__class__.__name__, e) if str(e) else e.__class__.__name__
            self.detalle = traceback.format_exc()
            return False

    def finished(self, ok):
        self.finalizada.emit(bool(ok))


class TareaBusqueda(_TareaBase):
    """
    Consulta qué ortoimágenes publica INEGI para el área.

    parametros = {'bbox': (xmin, ymin, xmax, ymax) en grados, 'area_wkt': WKT en grados o None,
                  'escalas': ['5k', '10k', '20k'], 'ediciones': 'todas' | 'recientes'}
    """

    def __init__(self, parametros):
        super().__init__("Descarga Ortoimágenes INEGI: consultando disponibilidad", parametros)
        self.resultado = {"productos": [], "hojas": [], "cobertura": [], "sin_cobertura": OrderedDict(),
                          "avisos": [], "todas": 0}

    def trabajar(self):
        bbox = self.p["bbox"]
        area = geometria_de_wkt(self.p.get("area_wkt"))
        escalas = [e for e in catalogo.ESCALAS if e in (self.p.get("escalas") or catalogo.ESCALAS)]
        n = claves.numero_de_cartas_escala(bbox[0], bbox[1], bbox[2], bbox[3], "50k")
        if n > MAX_HOJAS * 4:
            raise procesamiento.ErrorProceso(
                "El área toca {} hojas 1:50 000; el máximo por búsqueda es {}. Usa un área menor.".format(
                    n, MAX_HOJAS))
        hojas = [c for c, lim in claves.cartas_en_extension(bbox[0], bbox[1], bbox[2], bbox[3], "50k")
                 if toca_area(lim, bbox, area)]
        if len(hojas) > MAX_HOJAS:
            raise procesamiento.ErrorProceso(
                "El área toca {} hojas 1:50 000; el máximo por búsqueda es {}. Usa un área menor.".format(
                    len(hojas), MAX_HOJAS))
        self.resultado["hojas"] = hojas
        self.msg("El área toca {} hoja(s) 1:50 000: {}. Consultando el catálogo de ortoimágenes de INEGI…".format(
            len(hojas), ", ".join(hojas[:12]) + (" …" if len(hojas) > 12 else "")))
        hallados = []
        sin_respuesta = 0
        for k, hoja in enumerate(hojas):
            self.revisar_cancelacion()
            self.estado_breve("hoja {} ({} de {})".format(hoja, k + 1, len(hojas)), forzar=True)
            try:
                productos = red.ortos_de_hoja(hoja, self.feedback, self.msg)
                sin_respuesta = 0
            except red.Cancelado:
                raise
            except red.ErrorRed as e:
                sin_respuesta += 1
                if getattr(e, "conexion", False) or sin_respuesta >= MAX_SIN_RESPUESTA:
                    raise red.ErrorRed("el catálogo de INEGI no responde. {}".format(e))
                self.resultado["avisos"].append(str(e))
                productos = []
            de_la_hoja = 0
            for p in productos:
                if p["escala"] not in escalas or not toca_area(p["limites"], bbox, area):
                    continue
                hallados.append(p)
                de_la_hoja += 1
            self.msg("  {}: {} ortoimagen(es) en el catálogo, {} tocan el área.".format(
                hoja, len(productos), de_la_hoja))
            self.setProgress(95.0 * (k + 1) / max(1, len(hojas)))
        hallados = catalogo.sin_duplicados(hallados)
        self.resultado["todas"] = len(hallados)
        if self.p.get("ediciones") == "recientes":
            hallados = catalogo.mas_recientes(hallados)
        else:
            hallados = catalogo.ordenar(hallados)
        self.resultado["productos"] = hallados
        for p in hallados:
            if p.get("aproximada"):
                self.resultado["avisos"].append(
                    "La clave «{}» del catálogo de INEGI no es una clave de carta válida; esa ortofoto se "
                    "ubicó por su hoja 1:50 000 ({}), así que puede no tocar el área.".format(
                        p.get("clave_catalogo") or p["clave"], p["hoja"]))
        self._resumen_cobertura(bbox, area, escalas, hallados)
        self.setProgress(100.0)

    def _resumen_cobertura(self, bbox, area, escalas, productos):
        """Cuántas cartas de cada escala del área tienen alguna ortoimagen (para la bitácora)."""
        for escala in escalas:
            total = claves.numero_de_cartas_escala(bbox[0], bbox[1], bbox[2], bbox[3],
                                                   "10k" if escala == "5k" else escala) * (4 if escala == "5k" else 1)
            if total > MAX_CELDAS_RESUMEN:
                continue
            todas = cartas_del_area(bbox, escala, area)
            con = {p["clave"] for p in productos if p["escala"] == escala and not p.get("aproximada")}
            faltan = [c for c in todas if c not in con]
            ediciones = sorted({p["edicion"] for p in productos if p["escala"] == escala and p.get("edicion")},
                               reverse=True)
            self.resultado["cobertura"].append({"escala": escala, "con": len(todas) - len(faltan),
                                                "total": len(todas), "ediciones": ediciones})
            if faltan:
                self.resultado["sin_cobertura"][escala] = [claves.clave_como_inegi(c) for c in faltan]


class TareaDescarga(_TareaBase):
    """
    Descarga, convierte, une y recorta.

    parametros = {'productos': [...], 'carpeta': str, 'nombre': str, 'bbox': (xmin, ymin, xmax, ymax),
                  'unir': bool, 'recortar': bool, 'jpeg': bool, 'conservar': bool,
                  'en_uso': [archivos de las capas cargadas en el proyecto: no se pisan]}
    """

    def __init__(self, parametros):
        super().__init__("Descarga Ortoimágenes INEGI: descargando y procesando", parametros)
        self.series = []           # [{'etiqueta', 'capas': [(ruta, nombre)], 'mosaico': bool, 'clave'}]
        self.indice = None         # GeoPackage con el índice de lo descargado
        self.fallas = []
        self.hechos = 0
        self.dir_descargas = os.path.join(parametros["carpeta"], "descargas")
        self.dir_cartas = os.path.join(parametros["carpeta"], "cartas")
        self.en_uso = frozenset(procesamiento.ruta_normal(r) for r in parametros.get("en_uso") or ())
        self._nombres = {}         # nombre de archivo -> url (dos productos distintos no comparten archivo)
        self._total = 1.0
        self._base = 0.0

    def _libre(self, ruta):
        """Nombre de salida que no pisa un archivo abierto ni uno cargado en el proyecto."""
        return procesamiento.ruta_libre(ruta, self.en_uso)

    # ---- avance ---------------------------------------------------------
    def _avance(self, peso, fraccion):
        fraccion = min(1.0, max(0.0, fraccion))
        self.setProgress(min(100.0, 100.0 * (self._base + peso * fraccion) / self._total))
        return not self.cancelado()

    def _cierra_paso(self, peso):
        self._base += peso
        self._avance(0.0, 0.0)

    @staticmethod
    def _peso(p):
        return max(1.0, p.get("tam_mb") or 50.0) * 1.6

    # ---- trabajo --------------------------------------------------------
    def trabajar(self):
        productos = list(self.p.get("productos") or [])
        os.makedirs(self.p["carpeta"], exist_ok=True)
        series = OrderedDict()
        for p in catalogo.ordenar(productos):
            clave = catalogo.clave_serie(p)
            if clave not in series:
                series[clave] = {"etiqueta": catalogo.etiqueta_serie(p), "slug": catalogo.slug_serie(p),
                                 "rutas": [], "productos": [], "clave": clave}
        pesos_mosaico = {clave: max(2.0, 0.2 * sum((q.get("tam_mb") or 50.0) for q in productos
                                                   if catalogo.clave_serie(q) == clave))
                         for clave in series} if self.p.get("unir") else {}
        # lo ya convertido (se reutiliza) casi no pesa en el avance: el tiempo se va en los mosaicos
        listos = {id(p) for p in productos if ya_convertida(self.p["carpeta"], p)}
        pesos = {id(p): self._peso(p) * (0.02 if id(p) in listos else 1.0) for p in productos}
        self._total = (sum(pesos.values()) + sum(pesos_mosaico.values())) or 1.0
        os.makedirs(self.dir_descargas, exist_ok=True)
        sin_conexion = 0
        descargados = []                      # (producto, ruta)
        for n, p in enumerate(catalogo.ordenar(productos), 1):
            self.revisar_cancelacion()
            peso = pesos[id(p)]
            etiqueta = "{} {} ({})".format(p["clave_inegi"], p.get("edicion") or "", catalogo.descripcion(p))
            try:
                ruta = self._producto(p, peso, n, len(productos))
                series[catalogo.clave_serie(p)]["rutas"].append(ruta)
                series[catalogo.clave_serie(p)]["productos"].append(p)
                descargados.append((p, ruta))
                sin_conexion = 0
                self.hechos += 1
            except red.Cancelado:
                raise
            except procesamiento.ErrorProceso as e:
                self.revisar_cancelacion()        # cancelar a medias no es falla del archivo
                if getattr(e, "detener", False):
                    raise
                self.fallas.append("{}: {}".format(etiqueta, e))
                self.msg("  ✗ {}: {}".format(etiqueta, e))
            except red.ErrorRed as e:
                self.revisar_cancelacion()
                self.fallas.append("{}: {}".format(etiqueta, e))
                self.msg("  ✗ {}: {}".format(etiqueta, e))
                if getattr(e, "conexion", False):
                    sin_conexion += 1
                    if sin_conexion >= 2:
                        raise red.ErrorRed("se perdió la conexión con INEGI ({}). Lo descargado hasta aquí quedó "
                                           "en la carpeta de salida; vuelve a descargar más tarde y se reutiliza."
                                           .format(e))
            except (OSError, RuntimeError) as e:
                self.revisar_cancelacion()
                self.fallas.append("{}: {}".format(etiqueta, e))
                self.msg("  ✗ {}: {}".format(etiqueta, e))
            self._cierra_paso(peso)

        for clave, serie in series.items():
            self.revisar_cancelacion()
            if not serie["rutas"]:
                continue
            capas = [(ruta, "{} {}".format(q["clave_inegi"], q.get("edicion") or ""))
                     for q, ruta in zip(serie["productos"], serie["rutas"])]
            if self.p.get("unir") and (len(serie["rutas"]) > 1 or self.p.get("recortar")):
                peso = pesos_mosaico.get(clave, 2.0)
                try:
                    salida = self._mosaico(serie, peso)
                    self.series.append({"etiqueta": serie["etiqueta"], "capas": [(salida, serie["etiqueta"])],
                                        "mosaico": True, "clave": clave})
                except red.Cancelado:
                    raise
                except (procesamiento.ErrorProceso, OSError, RuntimeError) as e:
                    self.revisar_cancelacion()
                    self.fallas.append("Mosaico {}: {}".format(serie["etiqueta"], e))
                    self.msg("  ✗ Mosaico {}: {}. Se cargan las cartas sueltas.".format(serie["etiqueta"], e))
                    self.series.append({"etiqueta": serie["etiqueta"], "capas": capas, "mosaico": False,
                                        "clave": clave})
                self._cierra_paso(peso)
            else:
                self.series.append({"etiqueta": serie["etiqueta"], "capas": capas, "mosaico": False, "clave": clave})
                if clave in pesos_mosaico:
                    self._cierra_paso(pesos_mosaico[clave])

        if descargados:
            self.estado_breve("índice de lo descargado", forzar=True)
            try:
                nombre = "Indice_ortoimagenes_{}.gpkg".format(self.p["nombre"])
                self.indice = indice.escribir(self._libre(os.path.join(self.p["carpeta"], nombre)),
                                              descargados, self.p["carpeta"])
            except (procesamiento.ErrorProceso, OSError, RuntimeError) as e:
                self.msg("  ⚠ No se pudo escribir el índice de las ortoimágenes: {}".format(e))
        if not self.p.get("conservar"):
            try:
                if os.path.isdir(self.dir_descargas) and not os.listdir(self.dir_descargas):
                    os.rmdir(self.dir_descargas)
            except OSError:
                pass
        self.setProgress(100.0)

    def _nombre_unico(self, p):
        nombre = catalogo.nombre_archivo(p)
        dueno = self._nombres.get(nombre)
        if dueno is not None and dueno != p.get("url"):
            nombre = nombre[:-4] + "_{}.tif".format(p.get("upc") or len(self._nombres))
        self._nombres[nombre] = p.get("url")
        return nombre

    def _revisar_espacio(self, mb):
        libre = procesamiento.espacio_libre_mb(self.p["carpeta"])
        if libre is not None and libre < mb + MARGEN_DISCO_MB:
            falla = procesamiento.ErrorProceso(
                "no hay espacio suficiente en el disco de la carpeta de salida (quedan {:.0f} MB y esta "
                "ortoimagen necesita unos {:.0f} MB para descargarse y convertirse)".format(libre, mb))
            falla.detener = True
            raise falla

    def _producto(self, p, peso, n, total):
        """Descarga, descomprime y convierte un producto; devuelve la ruta del GeoTIFF."""
        carpeta_serie = os.path.join(self.dir_cartas, catalogo.slug_serie(p))
        destino = os.path.join(carpeta_serie, self._nombre_unico(p))
        marca = "[{}/{}] {} {}".format(n, total, p["clave_inegi"], p.get("edicion") or "")
        corto = "{}/{} · {}".format(n, total, p["clave_inegi"])
        self.estado_breve(corto, forzar=True)
        if procesamiento.raster_valido(destino):
            self.msg("{}: ya estaba descargada y convertida, se reutiliza.".format(marca))
            return destino
        mb = p.get("tam_mb") or 100.0
        nombre_zip = "{}_{}.zip".format(p.get("upc") or "orto", re.sub(r"[^0-9A-Za-z_-]+", "_", p["clave_inegi"]))
        ruta_zip = os.path.join(self.dir_descargas, nombre_zip)
        if not procesamiento.es_zip(ruta_zip):
            self._revisar_espacio(mb * 2.9)
            self.msg("{}: descargando {} ({}){}…".format(
                marca, catalogo.descripcion(p), p.get("formato") or "ZIP",
                " — " + p["tam_txt"] if p.get("tam_txt") else ""))

            velocimetro = Velocimetro()

            def progreso_red(recibidos, totales):
                if totales and totales > 0:
                    self._avance(peso, 0.62 * recibidos / float(totales))
                self.estado_breve("{} · {}".format(corto, velocimetro.texto(recibidos, totales)))

            red.descargar(p["url"], ruta_zip, self.feedback, progreso_red, self.msg)
            self.revisar_cancelacion()
        else:
            self.msg("{}: se usa el ZIP ya descargado.".format(marca))
        if not procesamiento.es_zip(ruta_zip):
            extracto = procesamiento.extracto_de_texto(ruta_zip)
            try:
                os.remove(ruta_zip)
            except OSError:
                pass
            raise procesamiento.ErrorProceso("la descarga no es un ZIP válido. {}".format(extracto).strip())
        descomprimido = procesamiento.tamano_descomprimido_mb(ruta_zip) or mb * 1.4
        self._revisar_espacio(descomprimido * 1.5)
        temporal = os.path.join(self.dir_descargas, "_tmp_" + os.path.splitext(nombre_zip)[0])
        procesamiento.limpiar_carpeta(temporal)
        parcial = destino[:-4] + "_parcial.tif"
        convertido = False
        try:
            self.estado_breve(corto + " · descomprimiendo", forzar=True)
            procesamiento.extraer_zip(ruta_zip, temporal, lambda f: self._avance(peso, 0.62 + 0.08 * f),
                                      self.cancelado)
            imagen = procesamiento.elegir_imagen(temporal)
            if not imagen:
                raise procesamiento.ErrorProceso("no se encontró la imagen dentro del ZIP (contiene: {})".format(
                    procesamiento.listado_zip(ruta_zip) or "nada legible"))
            os.makedirs(carpeta_serie, exist_ok=True)
            self.msg("      convirtiendo {} a GeoTIFF optimizado…".format(os.path.basename(imagen)))
            self.estado_breve(corto + " · convirtiendo", forzar=True)
            hecho = procesamiento.preparar_ortoimagen(
                imagen, parcial, p, temporal, bool(self.p.get("jpeg", True)),
                lambda f: self._avance(peso, 0.7 + 0.3 * f))
            self.revisar_cancelacion()
            if os.path.exists(destino):
                os.remove(destino)
            os.replace(parcial, destino)
            convertido = True
            self._guardar_fichas(temporal, imagen, destino)
        except procesamiento.ErrorProceso as e:
            self.revisar_cancelacion()
            # el ZIP se conserva para poder revisarlo a mano
            raise procesamiento.ErrorProceso("{}. El ZIP quedó en {}.".format(
                str(e).rstrip("."), os.path.join("descargas", nombre_zip)))
        finally:
            procesamiento.limpiar_carpeta(temporal)
            for resto in (parcial, parcial + ".aux.xml"):
                if os.path.exists(resto):
                    try:
                        os.remove(resto)
                    except OSError:
                        pass
            if convertido and not self.p.get("conservar"):
                try:
                    os.remove(ruta_zip)
                except OSError:
                    pass
        info = procesamiento.info_raster(destino)
        notas = []
        if hecho.get("srs_asignado"):
            notas.append("EPSG:{} — {}".format(hecho["epsg"], hecho["motivo_epsg"]))
        if hecho.get("esquinas"):
            notas.append("esquinas de la {}".format("ficha de INEGI" if hecho["esquinas"] == "ficha" else
                                                    "cabecera .aux de INEGI"))
        if p.get("datum_codigo") == "NAD27":
            notas.append("datum NAD27: QGIS la transforma al vuelo a ITRF; queda a unos 10 m de las ediciones "
                         "en ITRF, lo que permite la transformación NAD27-ITRF con parámetros fijos")
        self.msg("      ✓ {} — {} x {} px de {}, {} banda(s), {}{}".format(
            os.path.relpath(destino, self.p["carpeta"]), info["ancho"], info["alto"],
            procesamiento.texto_tamano_pixel(info), info["bandas"], info["srs"],
            " (" + "; ".join(notas) + ")" if notas else ""))
        return destino

    @staticmethod
    def _guardar_fichas(temporal, imagen, destino):
        """Copia junto al GeoTIFF la ficha y los metadatos de INEGI (para citar la fuente)."""
        carpeta = os.path.join(os.path.dirname(destino), "metadatos", os.path.splitext(os.path.basename(destino))[0])
        copiados = 0
        for raiz, _dirs, archivos in os.walk(temporal):
            for archivo in archivos:
                if not archivo.lower().endswith((".txt", ".xml")):
                    continue
                ruta = os.path.join(raiz, archivo)
                try:
                    if os.path.getsize(ruta) > 2 * 1024 * 1024:
                        continue
                    os.makedirs(carpeta, exist_ok=True)
                    shutil.copy2(ruta, os.path.join(carpeta, archivo))
                    copiados += 1
                except OSError:
                    continue
        return copiados

    def _mosaico(self, serie, peso):
        rutas = serie["rutas"]
        recortar = bool(self.p.get("recortar"))
        salida = self._libre(os.path.join(self.p["carpeta"], "{}_{}.tif".format(serie["slug"], self.p["nombre"])))
        self.msg("Uniendo {} carta(s) de {}{}…".format(
            len(rutas), serie["etiqueta"], " y recortando al área" if recortar else ""))
        self.estado_breve("mosaico " + serie["etiqueta"], forzar=True)
        recortado, info = procesamiento.mosaico(rutas, salida, self.p["bbox"] if recortar else None,
                                                bool(self.p.get("jpeg", True)), lambda f: self._avance(peso, f))
        self.revisar_cancelacion()
        self.msg("  ✓ {} — {} x {} px de {}, {}{}".format(
            os.path.basename(salida), info["ancho"], info["alto"], procesamiento.texto_tamano_pixel(info),
            info["srs"], "" if recortado or not recortar else " (sin recorte: el área abarca todas las cartas)"))
        return salida
