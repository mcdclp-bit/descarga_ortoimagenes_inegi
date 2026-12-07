# -*- coding: utf-8 -*-
"""
Proceso local de los archivos descargados: descompresión segura, localización
de la imagen dentro del ZIP, georreferencia y sistema de referencia correctos,
conversión a GeoTIFF optimizado (COG, con vistas generales para que QGIS lo
dibuje rápido), mosaico y recorte.  Usa GDAL (el que trae QGIS).
"""

import contextlib
import logging
import math
import os
import re
import shutil
import zipfile

from osgeo import gdal, ogr, osr

from . import claves, metadatos

_LOG = logging.getLogger(__name__)


class ErrorProceso(Exception):
    """Falla al procesar un archivo descargado."""


_INVALIDOS_WIN = re.compile(r'[<>:"|?*\x00-\x1f]')
MIN_PIXELES = 10000                       # una ortoimagen real tiene millones de píxeles
CALIDAD_JPEG = 90
TAM_BLOQUE = 512
# extensión -> prioridad (menor = preferida) al buscar la imagen dentro del ZIP
_EXT_IMAGEN = {".tif": 0, ".tiff": 0, ".bil": 0, ".img": 1, ".jp2": 1, ".ecw": 2, ".sid": 2,
               ".bip": 2, ".bsq": 2}
_SOSPECHOSOS = ("preview", "vista", "thumb", "browse", "miniatura", "quicklook", "indice", "index")


# --------------------------------------------------------------------------
# Utilerías GDAL
# --------------------------------------------------------------------------
@contextlib.contextmanager
def modo_gdal_clasico():
    """
    Mientras dure el bloque, y sólo en este hilo, GDAL/OGR/OSR quedan en su modo clásico
    de errores: las funciones devuelven None o un código en vez de lanzar excepciones.
    QGIS 3.44 y QGIS 4 arrancan con las excepciones de GDAL activadas y QGIS 3.34 no;
    con esto el complemento trabaja igual en todos, sin cambiarle nada al resto de
    QGIS.  Con versiones de GDAL que no permiten fijarlo por hilo (anteriores a 3.7)
    no hace nada: el código de este módulo funciona en cualquiera de los dos modos.
    """
    activos = []
    try:
        for modulo in (gdal, ogr, osr):
            clase = getattr(modulo, "ExceptionMgr", None)
            if clase is None or not hasattr(modulo, "_SetExceptionsLocal"):
                continue
            gestor = clase(useExceptions=False)
            try:
                gestor.__enter__()
            except Exception:                  # noqa: BLE001 - se sigue en el modo que haya
                _LOG.debug("GDAL no dejó fijar su modo de errores en este hilo", exc_info=True)
                _restablecer(gestor)
                continue
            activos.append(gestor)
        yield
    finally:
        for gestor in reversed(activos):
            _restablecer(gestor)


def _restablecer(gestor):
    try:
        gestor.__exit__(None, None, None)
    except Exception:                          # noqa: BLE001 - no debe interrumpir el trabajo
        _LOG.debug("GDAL no dejó restablecer su modo de errores en este hilo", exc_info=True)


@contextlib.contextmanager
def opciones_gdal(**opciones):
    """Opciones de configuración de GDAL sólo para este hilo (las de QGIS no se tocan)."""
    fijar = getattr(gdal, "SetThreadLocalConfigOption", None) or gdal.SetConfigOption
    leer = getattr(gdal, "GetThreadLocalConfigOption", None) or gdal.GetConfigOption
    previas = {}
    for nombre, valor in opciones.items():
        try:
            previas[nombre] = leer(nombre, None)
        except TypeError:
            previas[nombre] = leer(nombre)
        fijar(nombre, valor)
    try:
        yield
    finally:
        for nombre, valor in previas.items():
            fijar(nombre, valor)


def _borrar_virtual(ruta):
    try:
        gdal.Unlink(ruta)
    except RuntimeError:
        pass


def _abrir(ruta, actualizar=False):
    """gdal.Open() silencioso; None si no se puede abrir."""
    gdal.PushErrorHandler("CPLQuietErrorHandler")
    try:
        try:
            return gdal.Open(ruta, gdal.GA_Update if actualizar else gdal.GA_ReadOnly)
        except RuntimeError:
            return None
    finally:
        gdal.PopErrorHandler()


def _abrir_imagen(ruta):
    """
    Abre una imagen descargada.  Los BIL de INEGI traen junto al .hdr un .aux de PCI
    («AuxilaryTarget…») que GDAL prefiere y que declara una sola banda: leídas así, las
    ortofotos a color salen con renglones revueltos y sólo un tercio de la imagen.  Por
    eso un BIL se abre siempre con el driver EHdr, que lee su .hdr (3 bandas, BIL).
    """
    if ruta.lower().endswith((".bil", ".bip", ".bsq")):
        gdal.PushErrorHandler("CPLQuietErrorHandler")
        try:
            try:
                ds = gdal.OpenEx(ruta, gdal.OF_RASTER | gdal.OF_READONLY, allowed_drivers=["EHdr"])
            except RuntimeError:
                ds = None
        finally:
            gdal.PopErrorHandler()
        if ds is not None:
            return ds
    return _abrir(ruta)


def _retrollamada(progreso):
    """Adapta progreso(fracción) -> bool a la retrollamada de GDAL."""
    if progreso is None:
        return None

    def _cb(fraccion, _mensaje, _datos):
        try:
            return 0 if progreso(float(fraccion)) is False else 1
        except Exception:                 # nunca propagar a GDAL
            return 1
    return _cb


def _ejecutar(funcion, *args, **kwargs):
    """Llama a una utilería de GDAL y convierte cualquier falla en ErrorProceso."""
    gdal.ErrorReset()
    gdal.PushErrorHandler("CPLQuietErrorHandler")
    try:
        try:
            resultado = funcion(*args, **kwargs)
        except RuntimeError as e:
            raise ErrorProceso(str(e))
    finally:
        gdal.PopErrorHandler()
    if resultado is None:
        mensaje = gdal.GetLastErrorMsg() or "GDAL no pudo completar la operación"
        if "user terminated" in mensaje.lower() or "interrupted" in mensaje.lower():
            mensaje = "operación cancelada"
        raise ErrorProceso(mensaje)
    return resultado


def _opciones_de_driver(nombre):
    """Nombres de las opciones de creación que acepta un driver (para no pasarle las que no conoce)."""
    driver = gdal.GetDriverByName(nombre)
    if driver is None:
        return set()
    texto = driver.GetMetadataItem("DMD_CREATIONOPTIONLIST") or ""
    return {nombre.upper() for nombre in re.findall(r"<Option\b[^>]*?\bname\s*=\s*['\"]([^'\"]+)['\"]", texto)}


def hay_cog():
    """True si este GDAL trae el driver COG (GDAL 3.1 o posterior)."""
    return gdal.GetDriverByName("COG") is not None


def _creacion(driver, bandas, tipo, jpeg):
    """Opciones de creación para una imagen: JPEG (color en YCbCr) o DEFLATE, en bloques."""
    usa_jpeg = jpeg and tipo == gdal.GDT_Byte and bandas in (1, 3)
    if driver == "COG":
        opciones = ["BLOCKSIZE={}".format(TAM_BLOQUE), "BIGTIFF=IF_SAFER", "NUM_THREADS=ALL_CPUS",
                    "OVERVIEW_RESAMPLING=AVERAGE", "RESAMPLING=AVERAGE"]
        if usa_jpeg:
            opciones += ["COMPRESS=JPEG", "QUALITY={}".format(CALIDAD_JPEG)]
        else:
            opciones += ["COMPRESS=DEFLATE", "PREDICTOR=YES", "LEVEL=6"]
    else:
        opciones = ["TILED=YES", "BLOCKXSIZE={}".format(TAM_BLOQUE), "BLOCKYSIZE={}".format(TAM_BLOQUE),
                    "BIGTIFF=IF_SAFER", "NUM_THREADS=ALL_CPUS"]
        if usa_jpeg:
            opciones += ["COMPRESS=JPEG", "JPEG_QUALITY={}".format(CALIDAD_JPEG)]
            if bandas == 3:
                opciones.append("PHOTOMETRIC=YCBCR")
        else:
            opciones += ["COMPRESS=DEFLATE", "PREDICTOR=2", "ZLEVEL=6"]
            if bandas == 3:
                opciones.append("PHOTOMETRIC=RGB")
    validas = _opciones_de_driver(driver)
    if validas:
        opciones = [o for o in opciones if o.split("=", 1)[0].upper() in validas]
    return opciones, usa_jpeg


def _niveles_vistas(ancho, alto, minimo=256):
    niveles, factor = [], 2
    while max(ancho, alto) / factor >= minimo:
        niveles.append(factor)
        factor *= 2
    return niveles


def _escribir(fuente, destino, bandas, tipo, jpeg, progreso, banda_mascara=None, proj_win=None):
    """
    Copia 'fuente' (dataset o ruta) a 'destino' como GeoTIFF optimizado: COG si este GDAL
    lo tiene; si no, GeoTIFF en bloques al que luego se le agregan vistas generales.
    Con 'banda_mascara' esa banda (el alfa del mosaico) se guarda como máscara.
    """
    driver = "COG" if hay_cog() else "GTiff"
    opciones, usa_jpeg = _creacion(driver, bandas, tipo, jpeg)
    traduccion = {"format": driver, "creationOptions": opciones, "bandList": list(range(1, bandas + 1))}
    if banda_mascara:
        traduccion["maskBand"] = banda_mascara
    if proj_win:
        traduccion["projWin"] = proj_win
    con_vistas = driver != "COG"
    traduccion["callback"] = _retrollamada(
        (lambda f: progreso(0.85 * f)) if (progreso and con_vistas) else progreso)
    with opciones_gdal(GDAL_TIFF_INTERNAL_MASK="YES", GDAL_NUM_THREADS="ALL_CPUS"):
        salida = _ejecutar(gdal.Translate, destino, fuente, **traduccion)
        salida.FlushCache()
        ancho, alto = salida.RasterXSize, salida.RasterYSize
        salida = None
        if con_vistas:
            niveles = _niveles_vistas(ancho, alto)
            if niveles:
                compresion = "JPEG" if usa_jpeg else "DEFLATE"
                extra = {"COMPRESS_OVERVIEW": compresion, "JPEG_QUALITY_OVERVIEW": str(CALIDAD_JPEG)}
                if usa_jpeg and bandas == 3:
                    extra["PHOTOMETRIC_OVERVIEW"] = "YCBCR"
                    extra["INTERLEAVE_OVERVIEW"] = "PIXEL"
                with opciones_gdal(**extra):
                    ds = _abrir(destino, actualizar=True)
                    if ds is None:
                        raise ErrorProceso("No se pudo abrir {} para agregarle vistas generales".format(destino))
                    gdal.PushErrorHandler("CPLQuietErrorHandler")
                    try:
                        ds.BuildOverviews("AVERAGE", niveles, callback=_retrollamada(
                            (lambda f: progreso(0.85 + 0.15 * f)) if progreso else None))
                    except RuntimeError as e:
                        _LOG.debug("No se pudieron crear las vistas generales: %s", e)
                    finally:
                        gdal.PopErrorHandler()
                    ds = None
    return usa_jpeg


def raster_valido(ruta):
    if not ruta or not os.path.exists(ruta):
        return False
    ds = _abrir(ruta)
    return bool(ds is not None and ds.RasterCount >= 1 and ds.RasterXSize > 0 and ds.RasterYSize > 0)


def _srs_de_ds(ds):
    wkt = ds.GetProjection() if ds is not None else ""
    if not wkt:
        return None
    srs = osr.SpatialReference()
    if srs.ImportFromWkt(wkt) != 0:
        return None
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return srs


def _epsg_de_srs(srs):
    if srs is None:
        return None
    try:
        srs.AutoIdentifyEPSG()
    except RuntimeError:
        pass
    codigo = srs.GetAuthorityCode(None)
    return int(codigo) if codigo and str(codigo).isdigit() else None


def info_raster(ruta):
    """Resumen de una imagen para la bitácora."""
    ds = _abrir(ruta)
    if ds is None:
        raise ErrorProceso("No se pudo abrir {}".format(ruta))
    gt = ds.GetGeoTransform()
    srs = _srs_de_ds(ds)
    return {"ancho": ds.RasterXSize, "alto": ds.RasterYSize, "bandas": ds.RasterCount,
            "res_x": abs(gt[1]), "res_y": abs(gt[5]),
            "srs": (srs.GetName() or "SRC desconocido") if srs is not None else "sin SRC",
            "epsg": _epsg_de_srs(srs), "geografico": bool(srs is not None and srs.IsGeographic()),
            "mascara": bool(ds.GetRasterBand(1).GetMaskFlags() == gdal.GMF_PER_DATASET)}


def texto_tamano_pixel(info):
    """'1 m', '20 cm', '0.0000019°' para la bitácora."""
    if info.get("geografico"):
        return "{:.2g}°".format(info["res_x"])
    return metros_a_texto(info["res_x"])


def metros_a_texto(valor):
    if valor < 0.5:
        return "{:g} cm".format(round(valor * 100, 1))
    return "{:g} m".format(round(valor, 2))


def ruta_normal(ruta):
    """La ruta de un archivo escrita siempre igual, para compararla con otras."""
    return os.path.normcase(os.path.abspath(str(ruta)))


def ruta_libre(ruta, en_uso=()):
    """
    Devuelve una ruta en la que sí se puede escribir.  Si el archivo existe y no se
    puede borrar (Windows no deja borrar lo que QGIS tiene abierto), o es uno de los
    'en_uso' (archivos de las capas cargadas en el proyecto, pasados por
    ruta_normal), se le agrega un consecutivo: lo que está cargado no se pisa.
    """
    base, ext = os.path.splitext(ruta)
    candidato, n = ruta, 1
    while os.path.exists(candidato):
        if ruta_normal(candidato) not in en_uso:
            try:
                os.remove(candidato)
                for extra in (".aux.xml", ".ovr", ".msk"):
                    if os.path.exists(candidato + extra):
                        os.remove(candidato + extra)
                break
            except OSError:
                pass
        n += 1
        candidato = "{}_{}{}".format(base, n, ext)
    return candidato


def limpiar_carpeta(carpeta):
    shutil.rmtree(carpeta, ignore_errors=True)


def espacio_libre_mb(carpeta):
    """MB libres en el disco de la carpeta (o de la carpeta existente más cercana); None si no se sabe."""
    ruta = os.path.abspath(carpeta)
    while ruta and not os.path.exists(ruta):
        padre = os.path.dirname(ruta)
        if padre == ruta:
            break
        ruta = padre
    try:
        return shutil.disk_usage(ruta).free / (1024.0 * 1024.0)
    except OSError:
        return None


# --------------------------------------------------------------------------
# Archivos descargados
# --------------------------------------------------------------------------
def es_zip(ruta):
    try:
        return zipfile.is_zipfile(ruta)
    except OSError:
        return False


def extracto_de_texto(ruta, largo=300):
    """Primeros caracteres legibles de un archivo (para mostrar errores del servidor)."""
    try:
        with open(ruta, "rb") as f:
            datos = f.read(4096)
    except OSError:
        return ""
    texto = datos.decode("utf-8", "replace")
    texto = re.sub(r"<[^>]+>", " ", texto)
    texto = re.sub(r"\s+", " ", texto).strip()
    return texto[:largo]


def listado_zip(ruta_zip, maximo=12):
    """Nombres de los archivos de un ZIP, para explicar por qué no sirvió."""
    try:
        with zipfile.ZipFile(ruta_zip) as z:
            nombres = [m.filename.replace("\\", "/") for m in z.infolist() if not m.filename.endswith("/")]
    except (zipfile.BadZipFile, OSError, RuntimeError):
        return ""
    texto = ", ".join(nombres[:maximo])
    if len(nombres) > maximo:
        texto += " … ({} archivos en total)".format(len(nombres))
    return texto


def tamano_descomprimido_mb(ruta_zip):
    try:
        with zipfile.ZipFile(ruta_zip) as z:
            return sum(m.file_size for m in z.infolist()) / (1024.0 * 1024.0)
    except (zipfile.BadZipFile, OSError, RuntimeError):
        return None


def _nombre_en_zip(miembro):
    """
    Nombre de un archivo del ZIP.  Si no está marcado como UTF-8, Python lo lee como
    CP437 y los acentos salen cambiados: varios ZIP de INEGI los guardan en UTF-8 sin
    marca o en Latin-1, así que se recupera el texto original.
    """
    nombre = miembro.filename
    if miembro.flag_bits & 0x800 or all(ord(c) < 128 for c in nombre):
        return nombre
    try:
        crudo = nombre.encode("cp437")
    except UnicodeEncodeError:
        return nombre
    for codificacion in ("utf-8", "cp1252", "latin-1"):
        try:
            return crudo.decode(codificacion)
        except UnicodeDecodeError:
            continue
    return nombre


def extraer_zip(ruta_zip, destino, progreso=None, cancelado=None, _nivel=0):
    """
    Descomprime de forma segura: normaliza separadores ('\\' en algunos ZIP de INEGI),
    ignora rutas absolutas o con '..' y descomprime ZIP anidados.  Devuelve la lista de
    archivos extraídos.  'progreso(fracción)' y 'cancelado()' son opcionales.
    """
    os.makedirs(destino, exist_ok=True)
    base = os.path.realpath(destino)
    extraidos = []
    try:
        with zipfile.ZipFile(ruta_zip) as z:
            miembros = [m for m in z.infolist() if not m.filename.endswith("/")]
            total = float(sum(m.file_size for m in miembros) or 1)
            hecho = 0
            for miembro in miembros:
                nombre = _nombre_en_zip(miembro).replace("\\", "/")
                partes = []
                for p in nombre.split("/"):
                    p = _INVALIDOS_WIN.sub("_", p).strip()
                    if p in ("", ".", ".."):
                        continue
                    partes.append(p)
                if not partes:
                    continue
                ruta = os.path.realpath(os.path.join(base, *partes))
                if not ruta.startswith(base + os.sep):
                    continue
                os.makedirs(os.path.dirname(ruta), exist_ok=True)
                with z.open(miembro) as origen, open(ruta, "wb") as salida:
                    while True:
                        bloque = origen.read(4 * 1024 * 1024)
                        if not bloque:
                            break
                        salida.write(bloque)
                        hecho += len(bloque)
                        if progreso is not None:
                            progreso(min(1.0, hecho / total))
                        if cancelado is not None and cancelado():
                            raise ErrorProceso("operación cancelada")
                extraidos.append(ruta)
    except (zipfile.BadZipFile, OSError, RuntimeError, EOFError) as e:
        raise ErrorProceso("No se pudo descomprimir {}: {}".format(os.path.basename(ruta_zip), e))
    if _nivel < 2:
        for ruta in list(extraidos):
            if ruta.lower().endswith(".zip") and es_zip(ruta):
                extraidos += extraer_zip(ruta, ruta[:-4] + "_zip", None, cancelado, _nivel + 1)
                try:
                    os.remove(ruta)
                    extraidos.remove(ruta)
                except (OSError, ValueError):
                    pass
    return extraidos


def _georreferenciado(ds):
    gt = ds.GetGeoTransform(can_return_null=True)
    return gt is not None and tuple(gt) != (0.0, 1.0, 0.0, 0.0, 0.0, 1.0)


def elegir_imagen(directorio):
    """
    La ortoimagen dentro de una carpeta descomprimida: entre los archivos que GDAL abre
    (BIL, TIF, IMG, JP2…) se prefiere uno georreferenciado, que no parezca vista previa y
    el de más píxeles.  Devuelve la ruta o None.
    """
    evaluados = []
    for raiz, _dirs, archivos in os.walk(directorio):
        for a in archivos:
            ext = os.path.splitext(a)[1].lower()
            if ext not in _EXT_IMAGEN:
                continue
            ruta = os.path.join(raiz, a)
            ds = _abrir_imagen(ruta)
            if ds is None or ds.RasterCount < 1:
                continue
            pixeles = ds.RasterXSize * ds.RasterYSize
            if pixeles < MIN_PIXELES:
                continue
            sospechoso = any(t in a.lower() for t in _SOSPECHOSOS)
            evaluados.append((sospechoso, 0 if _georreferenciado(ds) else 1, -pixeles, _EXT_IMAGEN[ext], ruta))
            ds = None
    if not evaluados:
        return None
    evaluados.sort()
    return evaluados[0][4]


# --------------------------------------------------------------------------
# Conversión de una ortoimagen
# --------------------------------------------------------------------------
def preparar_ortoimagen(origen, destino, producto, raiz=None, jpeg=True, progreso=None):
    """
    Convierte la imagen de un producto de INEGI en un GeoTIFF optimizado con:

      * el sistema de referencia correcto: el datum de su ficha o .prj (si no, el del
        catálogo) y la zona UTM de la ficha (si no, la de la carta); el .prj antiguo
        de las ortofotos BIL GDAL no lo entiende y las deja sin sistema;
      * la georreferencia de las esquinas de la ficha o del .aux, que son las del borde
        exterior de la imagen (el .hdr del BIL trae el mismo número como si fuera el
        centro del primer píxel: medio píxel de corrimiento);
      * las bandas como rojo, verde y azul (o gris) y vistas generales;
      * en las de color, una máscara: los píxeles negros puros (0, 0, 0), que son los
        huecos sin imagen que INEGI deja en algunas cartas («presenta píxeles negros»),
        quedan transparentes y en el mosaico no tapan a la carta vecina.

    Devuelve un dict con lo que se hizo: 'epsg', 'motivo_epsg', 'srs_asignado',
    'esquinas' ('ficha' | 'aux' | ''), 'jpeg', 'mascara'.
    """
    ds = _abrir_imagen(origen)
    if ds is None:
        raise ErrorProceso("GDAL no pudo abrir {}".format(os.path.basename(origen)))
    ancho, alto, bandas = ds.RasterXSize, ds.RasterYSize, ds.RasterCount
    tipo = ds.GetRasterBand(1).DataType
    meta = metadatos.metadatos_de(origen, raiz)
    es_bil = origen.lower().endswith((".bil", ".bip", ".bsq"))
    hecho = {"epsg": None, "motivo_epsg": "", "srs_asignado": False, "esquinas": "", "jpeg": False,
             "mascara": False}

    esquinas = metadatos.esquinas_confiables(meta, ancho, alto) if es_bil else None
    if es_bil and esquinas is None and not _georreferenciado(ds):
        raise ErrorProceso("la imagen no trae coordenadas ni una ficha de INEGI con sus esquinas")
    if not es_bil and not _georreferenciado(ds):
        esquinas = metadatos.esquinas_confiables(meta, ancho, alto)
        if esquinas is None:
            raise ErrorProceso("la imagen no trae coordenadas (ni archivo de mundo ni ficha con sus esquinas)")
    if esquinas:
        hecho["esquinas"] = meta.get("fuente_esquinas") or "ficha"

    srs = _srs_de_ds(ds)
    epsg_archivo = _epsg_de_srs(srs)
    srs_util = srs is not None and (srs.IsProjected() or srs.IsGeographic()) and not srs.IsLocal()
    gt = ds.GetGeoTransform()
    en_grados = abs(esquinas[0] if esquinas else gt[0]) <= 180
    zona = None
    try:
        zona = claves.zona_utm_de_clave(producto.get("clave", ""))
    except ValueError:
        pass
    epsg, motivo = metadatos.epsg_para(meta, producto.get("datum", ""), zona, en_grados)
    if srs_util and epsg_archivo and (not es_bil or epsg_archivo == epsg):
        hecho["epsg"], hecho["motivo_epsg"] = epsg_archivo, "el que trae el archivo"
    elif epsg:
        hecho["epsg"], hecho["motivo_epsg"], hecho["srs_asignado"] = epsg, motivo, True
    elif srs_util:
        hecho["motivo_epsg"] = "el que trae el archivo (sin código EPSG)"
    else:
        raise ErrorProceso("no se pudo determinar el sistema de referencia: {}".format(motivo))

    # Paso intermedio en VRT (memoria): georreferencia, sistema y colores sin copiar píxeles
    ruta_vrt = "/vsimem/orto_inegi_{}_{}.vrt".format(os.getpid(), abs(hash(destino)))
    ruta_alfa = ruta_vrt[:-4] + "_alfa.vrt"
    try:
        opciones = {"format": "VRT"}
        if hecho["srs_asignado"]:
            opciones["outputSRS"] = "EPSG:{}".format(hecho["epsg"])
        if esquinas:
            opciones["outputBounds"] = [esquinas[0], esquinas[1], esquinas[2], esquinas[3]]
        vrt = _ejecutar(gdal.Translate, ruta_vrt, ds, **opciones)
        # 3 bandas: rojo, verde y azul (en las de infrarrojo queda la composición en falso color
        # de siempre); 1 banda: gris.  El BIL de INEGI no lo dice y GDAL las deja sin definir.
        if bandas >= 3:
            for i, color in enumerate((gdal.GCI_RedBand, gdal.GCI_GreenBand, gdal.GCI_BlueBand)):
                vrt.GetRasterBand(i + 1).SetColorInterpretation(color)
        elif bandas == 1:
            vrt.GetRasterBand(1).SetColorInterpretation(gdal.GCI_GrayIndex)
        fuente, mascara = vrt, None
        if bandas == 3 and tipo == gdal.GDT_Byte:
            fuente = _con_alfa_de_negro(vrt, ruta_alfa)
            mascara = 4
            hecho["mascara"] = True
        hecho["jpeg"] = _escribir(fuente, destino, bandas, tipo, jpeg, progreso, banda_mascara=mascara)
        fuente = vrt = None
    finally:
        _borrar_virtual(ruta_vrt)
        _borrar_virtual(ruta_alfa)
    ds = None
    return hecho


def _con_alfa_de_negro(fuente, ruta_vrt):
    """
    VRT (en la misma malla, sin remuestrear) con una banda alfa que vale 0 donde las tres
    bandas valen 0 y 255 en lo demás.  Un píxel con sólo una o dos bandas en 0 sigue siendo
    válido (UNIFIED_SRC_NODATA).  Las bandas no quedan con valor nulo declarado.
    """
    alfa = _ejecutar(gdal.Warp, ruta_vrt, fuente, format="VRT", srcNodata="0 0 0", dstNodata="None",
                     dstAlpha=True, resampleAlg="near", multithread=True,
                     warpOptions=["UNIFIED_SRC_NODATA=YES", "INIT_DEST=0"])
    for i, color in enumerate((gdal.GCI_RedBand, gdal.GCI_GreenBand, gdal.GCI_BlueBand)):
        alfa.GetRasterBand(i + 1).SetColorInterpretation(color)
        alfa.GetRasterBand(i + 1).DeleteNoDataValue()
    return alfa


# --------------------------------------------------------------------------
# Mosaico y recorte
# --------------------------------------------------------------------------
def bbox_geo_a_srs(bbox, srs):
    """Transforma un rectángulo geográfico (grados) al SRC dado; devuelve su envolvente."""
    xmin, ymin, xmax, ymax = bbox
    geo = osr.SpatialReference()
    geo.ImportFromEPSG(4326)
    geo.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    transformacion = osr.CoordinateTransformation(geo, srs)
    n = 12
    xs, ys = [], []
    for k in range(n + 1):
        t = k / float(n)
        for lon, lat in ((xmin + t * (xmax - xmin), ymin), (xmin + t * (xmax - xmin), ymax),
                         (xmin, ymin + t * (ymax - ymin)), (xmax, ymin + t * (ymax - ymin))):
            x, y, _z = transformacion.TransformPoint(lon, lat)
            xs.append(x)
            ys.append(y)
    return min(xs), min(ys), max(xs), max(ys)


def _extension_union(elementos, srs_destino):
    """Rectángulo (xmin, ymin, xmax, ymax) que abarca todas las imágenes, en el SRC de destino."""
    xs, ys = [], []
    for e in elementos:
        gt, ancho, alto = e["gt"], e["ancho"], e["alto"]
        esquinas = [(gt[0] + gt[1] * c + gt[2] * r, gt[3] + gt[4] * c + gt[5] * r)
                    for c in (0, ancho / 2.0, ancho) for r in (0, alto / 2.0, alto)]
        if e["srs"] is not None and srs_destino is not None and not e["srs"].IsSame(srs_destino):
            transformacion = osr.CoordinateTransformation(e["srs"], srs_destino)
            esquinas = [transformacion.TransformPoint(x, y)[:2] for x, y in esquinas]
        xs += [p[0] for p in esquinas]
        ys += [p[1] for p in esquinas]
    return (min(xs), min(ys), max(xs), max(ys)) if xs else None


def mosaico(rutas, salida, bbox_geo=None, jpeg=True, progreso=None):
    """
    Une las ortoimágenes de una serie en un solo GeoTIFF optimizado y, si se da
    'bbox_geo' (lon/lat), lo recorta a ese rectángulo.  Lo que ninguna carta cubre
    queda transparente (máscara), no negro.  Si las cartas están en zonas UTM
    distintas se reproyectan a la de la mayoría.  Devuelve (recortado, info).
    """
    elementos = []
    for ruta in rutas:
        ds = _abrir(ruta)
        if ds is None:
            continue
        elementos.append({"ruta": ruta, "srs": _srs_de_ds(ds), "gt": ds.GetGeoTransform(),
                          "ancho": ds.RasterXSize, "alto": ds.RasterYSize,
                          "bandas": ds.RasterCount, "tipo": ds.GetRasterBand(1).DataType})
        ds = None
    if not elementos:
        raise ErrorProceso("No hay imágenes válidas para formar el mosaico")
    bandas = min(e["bandas"] for e in elementos)
    tipo = elementos[0]["tipo"]
    grupos = []
    for e in elementos:
        for g in grupos:
            mismo = (g["srs"] is None and e["srs"] is None) or (
                g["srs"] is not None and e["srs"] is not None and g["srs"].IsSame(e["srs"]))
            if mismo:
                g["elementos"].append(e)
                break
        else:
            grupos.append({"srs": e["srs"], "elementos": [e]})
    grupos.sort(key=lambda g: -len(g["elementos"]))
    referencia = grupos[0]["srs"]
    limites = bbox_geo_a_srs(bbox_geo, referencia) if (bbox_geo and referencia) else None
    ruta_vrt = "/vsimem/mosaico_orto_{}_{}.vrt".format(os.getpid(), abs(hash(salida)))
    recortado = False
    try:
        if len(grupos) == 1 and bandas < 3:
            vrt = _ejecutar(gdal.BuildVRT, ruta_vrt, [e["ruta"] for e in elementos],
                            resolution="highest", addAlpha=True, bandList=list(range(1, bandas + 1)))
            proj_win = None
            if limites:
                gt = vrt.GetGeoTransform()
                ext = (gt[0], gt[3] + gt[5] * vrt.RasterYSize, gt[0] + gt[1] * vrt.RasterXSize, gt[3])
                x0, y0 = max(limites[0], ext[0]), max(limites[1], ext[1])
                x1, y1 = min(limites[2], ext[2]), min(limites[3], ext[3])
                if x1 - x0 >= abs(gt[1]) and y1 - y0 >= abs(gt[5]) and (x0, y0, x1, y1) != ext:
                    proj_win = [x0, y1, x1, y0]
                    recortado = True
        else:
            # gdal.Warp respeta la máscara de cada carta (lo negro de una no tapa a la vecina) y
            # reproyecta las que están en otra zona UTM; en la misma malla no remuestrea.  Con
            # varias cartas no puede escribir a VRT (sólo tomaría la primera): va a un GeoTIFF
            # temporal que luego se convierte al definitivo.
            res_x = min(abs(e["gt"][1]) for e in grupos[0]["elementos"])
            res_y = min(abs(e["gt"][5]) for e in grupos[0]["elementos"])
            union = _extension_union(elementos, referencia)
            opciones = {"format": "GTiff", "xRes": res_x, "yRes": res_y, "dstAlpha": True, "multithread": True,
                        "resampleAlg": "near" if len(grupos) == 1 else "cubic",
                        "creationOptions": ["TILED=YES", "COMPRESS=DEFLATE", "ZLEVEL=1", "PREDICTOR=2",
                                            "BIGTIFF=IF_SAFER"],
                        "callback": _retrollamada((lambda f: progreso(0.5 * f)) if progreso else None)}
            if referencia is not None:
                opciones["dstSRS"] = referencia.ExportToWkt()
            if union:
                x0, y0, x1, y1 = union
                if limites:
                    x0, y0 = max(limites[0], x0), max(limites[1], y0)
                    x1, y1 = min(limites[2], x1), min(limites[3], y1)
                    if x1 - x0 < res_x or y1 - y0 < res_y:
                        raise ErrorProceso("el área no toca ninguna de las cartas")
                    recortado = (x0, y0, x1, y1) != tuple(union)
                # en la malla de la primera carta, para no correr los píxeles al copiarlos
                ancla = grupos[0]["elementos"][0]["gt"]
                x0 = ancla[0] + math.floor((x0 - ancla[0]) / res_x + 1e-9) * res_x
                x1 = ancla[0] + math.ceil((x1 - ancla[0]) / res_x - 1e-9) * res_x
                y1 = ancla[3] - math.floor((ancla[3] - y1) / res_y + 1e-9) * res_y
                y0 = ancla[3] - math.ceil((ancla[3] - y0) / res_y - 1e-9) * res_y
                opciones["outputBounds"] = (x0, y0, x1, y1)
            # espacio para el GeoTIFF temporal (comprimido sin pérdida) y el definitivo
            pixeles = sum(e["ancho"] * e["alto"] for e in elementos)
            if union and opciones.get("outputBounds"):
                x0, y0, x1, y1 = opciones["outputBounds"]
                pixeles = min(pixeles, (x1 - x0) / res_x * (y1 - y0) / res_y)
            necesario = pixeles * (bandas + 1) * (0.6 + (0.15 if jpeg else 0.7)) / 1048576.0
            libre = espacio_libre_mb(os.path.dirname(os.path.abspath(salida)))
            if libre is not None and libre < necesario + 200:
                raise ErrorProceso("no hay espacio en el disco para el mosaico (necesita unos {:.1f} GB y quedan "
                                   "{:.1f} GB)".format(necesario / 1024.0, libre / 1024.0))
            temporal = ruta_libre(os.path.splitext(salida)[0] + "_temporal_mosaico.tif")
            try:
                with opciones_gdal(GDAL_NUM_THREADS="ALL_CPUS"):
                    unido = _ejecutar(gdal.Warp, temporal, [e["ruta"] for e in elementos], **opciones)
                    unido.FlushCache()
                    unido = None
                _escribir(temporal, salida, bandas, tipo, jpeg,
                          (lambda f: progreso(0.5 + 0.5 * f)) if progreso else None, banda_mascara=bandas + 1)
            finally:
                for resto in (temporal, temporal + ".aux.xml", temporal + ".msk"):
                    if os.path.exists(resto):
                        try:
                            os.remove(resto)
                        except OSError:
                            pass
            return recortado, info_raster(salida)
        _escribir(vrt, salida, bandas, tipo, jpeg, progreso, banda_mascara=bandas + 1, proj_win=proj_win)
        vrt = None
    finally:
        _borrar_virtual(ruta_vrt)
    return recortado, info_raster(salida)
