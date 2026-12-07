# -*- coding: utf-8 -*-
"""
Índice de lo descargado: un GeoPackage con el polígono de cada carta, sus datos
(clave, escala, edición, fecha de vuelo, resolución, datum) y el archivo local
que le corresponde.  Usa OGR (el que trae QGIS).
"""

import os

from osgeo import ogr, osr

from . import catalogo, claves, procesamiento

CAPA = "ortoimagenes"
CAMPOS = (("clave", ogr.OFTString, 24), ("escala", ogr.OFTString, 12), ("edicion", ogr.OFTInteger, 0),
          ("vuelo", ogr.OFTString, 24), ("resolucion_m", ogr.OFTReal, 0), ("tipo", ogr.OFTString, 20),
          ("datum", ogr.OFTString, 32), ("archivo", ogr.OFTString, 254), ("tam_mb", ogr.OFTReal, 0),
          ("upc", ogr.OFTString, 20), ("titulo", ogr.OFTString, 254), ("url", ogr.OFTString, 254),
          ("ubicacion", ogr.OFTString, 20))


def escribir(destino, descargados, carpeta_base):
    """
    descargados = [(producto, ruta del GeoTIFF), ...].  Devuelve la ruta del GeoPackage.
    Las rutas se guardan relativas a 'carpeta_base' (la carpeta de salida).
    """
    if os.path.exists(destino):
        os.remove(destino)
    gdal_error = None
    driver = ogr.GetDriverByName("GPKG")
    ds = driver.CreateDataSource(destino)
    if ds is None:
        raise procesamiento.ErrorProceso("No se pudo crear {}".format(destino))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    capa = ds.CreateLayer(CAPA, srs, ogr.wkbPolygon, ["SPATIAL_INDEX=YES"])
    if capa is None:
        raise procesamiento.ErrorProceso("No se pudo crear la capa del índice en {}".format(destino))
    for nombre, tipo, ancho in CAMPOS:
        campo = ogr.FieldDefn(nombre, tipo)
        if ancho:
            campo.SetWidth(ancho)
        capa.CreateField(campo)
    definicion = capa.GetLayerDefn()
    capa.StartTransaction()
    try:
        for p, ruta in descargados:
            x0, y0, x1, y1 = p["limites"]
            anillo = ogr.Geometry(ogr.wkbLinearRing)
            for x, y in ((x0, y0), (x0, y1), (x1, y1), (x1, y0), (x0, y0)):
                anillo.AddPoint_2D(x, y)
            poligono = ogr.Geometry(ogr.wkbPolygon)
            poligono.AddGeometry(anillo)
            objeto = ogr.Feature(definicion)
            objeto.SetField("clave", p.get("clave_inegi") or p["clave"])
            objeto.SetField("escala", claves.ETIQUETA_ESCALA.get(p["escala"], p["escala"]))
            if p.get("edicion"):
                objeto.SetField("edicion", int(p["edicion"]))
            objeto.SetField("vuelo", p.get("vuelo") or "")
            if p.get("res"):
                objeto.SetField("resolucion_m", float(p["res"]))
            objeto.SetField("tipo", catalogo.ETIQUETA_TIPO.get(p.get("tipo") or "", p.get("tipo") or ""))
            objeto.SetField("datum", p.get("datum") or "")
            try:
                relativa = os.path.relpath(ruta, carpeta_base)
            except ValueError:                      # otra unidad en Windows
                relativa = ruta
            objeto.SetField("archivo", relativa.replace("\\", "/")[:254])
            if p.get("tam_mb"):
                objeto.SetField("tam_mb", round(float(p["tam_mb"]), 2))
            objeto.SetField("upc", p.get("upc") or "")
            objeto.SetField("titulo", (p.get("titulo") or "")[:254])
            objeto.SetField("url", (p.get("url") or "")[:254])
            objeto.SetField("ubicacion", "hoja 1:50 000" if p.get("aproximada") else "carta")
            objeto.SetGeometry(poligono)
            if capa.CreateFeature(objeto) not in (0, None):
                gdal_error = "no se pudo escribir la carta {}".format(p["clave"])
    finally:
        capa.CommitTransaction()
        capa = None
        ds = None
    if gdal_error:
        raise procesamiento.ErrorProceso(gdal_error)
    return destino
