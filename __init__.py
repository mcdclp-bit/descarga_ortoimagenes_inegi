# -*- coding: utf-8 -*-
"""
Descarga Ortoimágenes INEGI — complemento de QGIS.

Descarga las ortofotos y ortoimágenes del INEGI (escalas 1:5 000, 1:10 000 y
1:20 000, todas las ediciones) que cubren una capa vectorial (por ejemplo, el
shape de un predio, de una cuenca o de un trazo).
"""


def classFactory(iface):
    """Punto de entrada que llama QGIS al cargar el complemento."""
    from .plugin import DescargaOrtoimagenesInegi
    return DescargaOrtoimagenesInegi(iface)
