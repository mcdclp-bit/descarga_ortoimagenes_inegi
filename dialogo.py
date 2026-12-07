# -*- coding: utf-8 -*-
"""Ventana del complemento: área, búsqueda de disponibilidad y descarga."""

import logging
import math
import os
import re
import sys
import time

from qgis.core import (Qgis, QgsApplication, QgsCategorizedSymbolRenderer, QgsCoordinateReferenceSystem,
                       QgsCoordinateTransform, QgsFeature, QgsFeatureRequest, QgsFillSymbol,
                       QgsGeometry, QgsMapLayerProxyModel, QgsPalLayerSettings, QgsProject, QgsRasterLayer,
                       QgsRectangle, QgsRendererCategory, QgsSettings, QgsTextBufferSettings, QgsTextFormat,
                       QgsVectorLayer, QgsVectorLayerSimpleLabeling)
from qgis.gui import QgsFileWidget, QgsMapLayerComboBox
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDoubleSpinBox,
                                 QFileDialog, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
                                 QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSizePolicy,
                                 QSplitter, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget)

from . import catalogo, claves, procesamiento, red, tareas
from .tareas import TareaBusqueda, TareaDescarga

_LOG = logging.getLogger(__name__)

TITULO = "Descarga Ortoimágenes INEGI"
CLAVE_AJUSTES = "descarga_ortoimagenes_inegi/"
LIMITE_MEXICO = (-119.0, 14.0, -86.0, 33.5)      # lon/lat aproximados del territorio
MB_PARA_CONFIRMAR = 2048.0
MAX_OBJETOS_FORMA = 20000                        # más objetos que esto: se usa sólo el rectángulo de la capa
EPSG_METRICO = "EPSG:6372"                       # México ITRF2008 / LCC: para el margen en metros
COLOR_ESCALA = {"5k": (123, 50, 148), "10k": (230, 97, 1), "20k": (26, 152, 80)}
COLUMNAS = ("Ortoimagen", "Clave", "Edición", "Vuelo", "Datum", "Tamaño")


def _filtro_capas_vectoriales():
    for obtener in (lambda: Qgis.LayerFilter.VectorLayer,                 # QGIS >= 3.34
                    lambda: QgsMapLayerProxyModel.Filter.VectorLayer):    # QGIS 3.22 - 3.32
        try:
            return obtener()
        except AttributeError:
            continue
    return None


def version_complemento():
    """Versión del complemento, leída de su metadata.txt ('' si no se puede leer)."""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "metadata.txt"), encoding="utf-8") as f:
            for linea in f:
                nombre, _igual, valor = linea.partition("=")
                if nombre.strip().lower() == "version":
                    return valor.strip()
    except (OSError, UnicodeDecodeError):
        pass
    return ""


def entorno():
    """Una línea con las versiones con que corre el complemento, para la bitácora."""
    partes = ["{} {}".format(TITULO, version_complemento()).strip()]
    for etiqueta, obtener in (("QGIS", lambda: Qgis.QGIS_VERSION), ("Qt", _version_qt),
                              ("Python", lambda: sys.version.split()[0]), ("GDAL", _version_gdal),
                              ("", _sistema)):
        try:
            valor = str(obtener() or "").strip()
        except Exception:                          # noqa: BLE001
            valor = ""
        if valor:
            partes.append("{} {}".format(etiqueta, valor).strip())
    return " · ".join(partes)


def _version_qt():
    from qgis.PyQt.QtCore import qVersion
    return qVersion()


def _version_gdal():
    from osgeo import gdal
    return gdal.VersionInfo("RELEASE_NAME")


def _sistema():
    from qgis.PyQt.QtCore import QSysInfo
    return QSysInfo.prettyProductName()


def texto_restante(segundos):
    """«faltan ≈ 25 min» (redondeado: es una estimación por el avance hasta ahora)."""
    minutos = segundos / 60.0
    if minutos < 1.0:
        return "falta menos de 1 min"
    if minutos < 10.0:
        return "faltan ≈ {:.0f} min".format(math.ceil(minutos))
    if minutos < 90.0:
        return "faltan ≈ {:.0f} min".format(max(10, 5 * round(minutos / 5.0)))
    return "faltan ≈ {:.1f} h".format(minutos / 60.0).replace(".0 h", " h")


def _nombre_seguro(texto):
    """Nombre apto para archivo a partir del nombre de la capa."""
    texto = re.sub(r"[^0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ_-]+", "_", str(texto)).strip("_")
    return (texto[:40].strip("_")) or "area"


class _EtiquetaFija(QLabel):
    """Etiqueta con ajuste de línea y alto fijo (dentro de un área desplazable no fuerza la barra)."""

    def __init__(self, texto="", lineas=2, parent=None):
        super().__init__(texto, parent)
        self.setWordWrap(True)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(lineas * self.fontMetrics().lineSpacing() + 2)

    def hasHeightForWidth(self):
        return False

    def heightForWidth(self, ancho):
        return -1


class DialogoDescarga(QDialog):
    def __init__(self, iface, parent=None):
        super().__init__(parent if parent is not None else iface.mainWindow())
        self.iface = iface
        self.tarea = None
        self.resultado = None          # resultado de la última búsqueda
        self.contexto = None           # bbox y nombre con que se buscó
        self.items = []                # productos listados en la tabla
        self._llenando = False
        self._ajustado = False
        self._entorno_anotado = False
        self.setWindowTitle("{} {}".format(TITULO, version_complemento()).strip())
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMinimizeButtonHint
                            | Qt.WindowType.WindowMaximizeButtonHint)
        self._construir()
        self._restaurar()
        self._estado(False)

    # ------------------------------------------------------------------ UI
    def _construir(self):
        exterior = QVBoxLayout(self)
        exterior.setContentsMargins(0, 0, 0, 0)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        contenido = QWidget()
        raiz = QVBoxLayout(contenido)
        self.area.setWidget(contenido)
        exterior.addWidget(self.area)

        # --- 1. área
        g_area = QGroupBox("1. Área de interés")
        l_area = QGridLayout(g_area)
        self.cmb_capa = QgsMapLayerComboBox()
        filtro = _filtro_capas_vectoriales()
        if filtro is not None:
            self.cmb_capa.setFilters(filtro)
        self.cmb_capa.setToolTip("Capa vectorial (shape del predio, cuenca, trazo…) que define el área")
        self.btn_abrir = QToolButton()
        self.btn_abrir.setText("Abrir shape…")
        self.btn_abrir.setToolTip("Cargar un archivo vectorial que todavía no está en el proyecto")
        self.btn_abrir.clicked.connect(self._abrir_archivo)
        self.chk_seleccion = QCheckBox("Sólo objetos seleccionados")
        self.chk_forma = QCheckBox("Usar la forma de los objetos")
        self.chk_forma.setChecked(True)
        self.chk_forma.setToolTip("Marcada: sólo cuentan las cartas que tocan los objetos (más el margen), no todas "
                                  "las del rectángulo de la capa.\nÚtil con trazos largos o polígonos irregulares: se "
                                  "descartan las cartas que caen dentro del rectángulo pero lejos de los objetos.")
        self.spn_margen = QDoubleSpinBox()
        self.spn_margen.setRange(0.0, 50000.0)
        self.spn_margen.setDecimals(0)
        self.spn_margen.setSingleStep(50.0)
        self.spn_margen.setValue(100.0)
        self.spn_margen.setSuffix(" m")
        self.spn_margen.setToolTip("Franja adicional alrededor del área")
        l_area.addWidget(QLabel("Capa:"), 0, 0)
        l_area.addWidget(self.cmb_capa, 0, 1)
        l_area.addWidget(self.btn_abrir, 0, 2)
        l_area.addWidget(QLabel("Margen:"), 0, 3, Qt.AlignmentFlag.AlignRight)
        l_area.addWidget(self.spn_margen, 0, 4)
        opciones_area = QHBoxLayout()
        opciones_area.addWidget(self.chk_seleccion)
        opciones_area.addSpacing(12)
        opciones_area.addWidget(self.chk_forma)
        opciones_area.addStretch(1)
        l_area.addLayout(opciones_area, 1, 1, 1, 4)
        l_area.setColumnStretch(1, 1)
        raiz.addWidget(g_area)

        # --- 2. qué buscar
        g_bus = QGroupBox("2. Qué buscar en INEGI")
        l_bus = QGridLayout(g_bus)
        self.chk_5k = QCheckBox("1:5 000 · 20 cm")
        self.chk_10k = QCheckBox("1:10 000 · 1 m y 0.5 m")
        self.chk_20k = QCheckBox("1:20 000 · 1.5 m y 2 m")
        self.chk_5k.setToolTip("Ortoimágenes a color de 20 cm (vuelos 2020-2022) del proyecto Mapa topográfico en "
                               "la península de Yucatán: Campeche, Yucatán, Quintana Roo y norte de Chiapas.\n"
                               "Unos 100-600 MB por carta.")
        self.chk_10k.setToolTip("Ortofotos digitales escala 1:10 000 (2001-2011): de 1 m a color o en blanco y "
                                "negro y de 0.5 m a color (algunas ciudades).\nUnos 35 MB (blanco y negro) a 100 MB "
                                "(color) por carta; las de 0.5 m, hasta 425 MB.")
        self.chk_20k.setToolTip("Ortofotos digitales escala 1:20 000 (1985-2005), en blanco y negro, de 1.5 m y 2 m. "
                                "Las más antiguas: sirven para ver cómo era la zona.\nUnos 30-70 MB por carta.")
        for chk in (self.chk_5k, self.chk_10k, self.chk_20k):
            chk.setChecked(True)
        self.cmb_ediciones = QComboBox()
        self.cmb_ediciones.addItem("Todas las ediciones", "todas")
        self.cmb_ediciones.addItem("Sólo la más reciente de cada carta", "recientes")
        self.cmb_ediciones.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_ediciones.setMinimumContentsLength(16)
        self.cmb_ediciones.setToolTip("Varias cartas tienen dos o más ediciones (por ejemplo, 2004 en blanco y negro "
                                      "y 2007 a color). La tabla las lista todas para que elijas.")
        self.btn_buscar = QPushButton("Buscar en INEGI")
        self.btn_buscar.setToolTip("Consulta el catálogo de ortoimágenes de INEGI para el área")
        self.btn_buscar.setMinimumWidth(self.fontMetrics().horizontalAdvance("Buscar en INEGI") + 48)
        self.btn_buscar.clicked.connect(self.buscar)
        escalas = QHBoxLayout()
        escalas.addWidget(QLabel("Escalas:"))
        for chk in (self.chk_5k, self.chk_10k, self.chk_20k):
            escalas.addWidget(chk)
        escalas.addStretch(1)
        l_bus.addLayout(escalas, 0, 0, 1, 3)
        l_bus.addWidget(QLabel("Ediciones:"), 1, 0)
        l_bus.addWidget(self.cmb_ediciones, 1, 1)
        l_bus.addWidget(self.btn_buscar, 1, 2)
        l_bus.setColumnStretch(1, 1)
        raiz.addWidget(g_bus)

        # --- tabla de resultados
        self.tabla = QTableWidget(0, len(COLUMNAS))
        self.tabla.setHorizontalHeaderLabels(list(COLUMNAS))
        self.tabla.verticalHeader().setVisible(False)
        self.tabla.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tabla.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tabla.setAlternatingRowColors(True)
        self.tabla.setMinimumHeight(120)
        self.tabla.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() + 10)
        cab = self.tabla.horizontalHeader()
        cab.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, len(COLUMNAS)):
            cab.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.tabla.itemChanged.connect(self._actualiza_resumen)
        # tabla (arriba) y salida + bitácora (abajo) en un divisor: en pantallas bajas se arrastra
        # la división para ver más renglones de la tabla o más de la bitácora
        self.divisor = QSplitter(Qt.Orientation.Vertical)
        self.divisor.setChildrenCollapsible(False)
        arriba = QWidget()
        l_arriba = QVBoxLayout(arriba)
        l_arriba.setContentsMargins(0, 0, 0, 0)
        l_arriba.addWidget(self.tabla, 1)

        fila = QHBoxLayout()
        self.lbl_resumen = _EtiquetaFija("Aún no se ha buscado.", 2)
        self.btn_todo = QToolButton()
        self.btn_todo.setText("Marcar todo")
        self.btn_todo.clicked.connect(lambda: self._marcar(True))
        self.btn_nada = QToolButton()
        self.btn_nada.setText("Desmarcar")
        self.btn_nada.clicked.connect(lambda: self._marcar(False))
        self.btn_recientes = QToolButton()
        self.btn_recientes.setText("Sólo lo más reciente")
        self.btn_recientes.setToolTip("Marca sólo la edición más reciente de cada carta (en cada escala)")
        self.btn_recientes.clicked.connect(self._marcar_recientes)
        self.btn_mapa = QToolButton()
        self.btn_mapa.setText("Ver en el mapa")
        self.btn_mapa.setToolTip("Agrega al proyecto una capa temporal con el contorno de las cartas encontradas")
        self.btn_mapa.clicked.connect(self._ver_en_mapa)
        l_arriba.addWidget(self.lbl_resumen)
        for boton in (self.btn_todo, self.btn_nada, self.btn_recientes, self.btn_mapa):
            fila.addWidget(boton)
        fila.addStretch(1)
        l_arriba.addLayout(fila)
        abajo = QWidget()
        l_abajo = QVBoxLayout(abajo)
        l_abajo.setContentsMargins(0, 0, 0, 0)

        # --- 3. salida
        g_sal = QGroupBox("3. Salida")
        l_sal = QGridLayout(g_sal)
        self.w_carpeta = QgsFileWidget()
        self.w_carpeta.setStorageMode(red.enum(QgsFileWidget, "StorageMode", "GetDirectory"))
        self.w_carpeta.setDialogTitle("Carpeta donde se guardan las descargas")
        self.chk_unir = QCheckBox("Unir cada serie en un mosaico")
        self.chk_recortar = QCheckBox("Recortar el mosaico al área")
        self.chk_jpeg = QCheckBox("Compresión JPEG (≈10 veces más ligero)")
        self.chk_cargar = QCheckBox("Agregar al proyecto")
        self.chk_conservar = QCheckBox("Conservar los ZIP descargados")
        self.chk_unir.setToolTip("Un GeoTIFF por serie (escala, edición, resolución y tipo). Las cartas sueltas "
                                 "quedan en la subcarpeta «cartas».")
        self.chk_recortar.setToolTip("El mosaico se recorta al rectángulo del área más el margen (requiere "
                                     "«Unir las cartas»). Lo que ninguna carta cubre queda transparente.")
        self.chk_jpeg.setToolTip("Marcada: GeoTIFF con compresión JPEG de calidad 90, visualmente igual al "
                                 "original.\nSin marcar: compresión sin pérdida (DEFLATE), píxeles idénticos a los "
                                 "de INEGI pero archivos mucho más pesados.\nEn los dos casos se agregan vistas "
                                 "generales para que QGIS lo dibuje rápido.")
        for chk in (self.chk_unir, self.chk_recortar, self.chk_jpeg, self.chk_cargar):
            chk.setChecked(True)
        self.chk_unir.toggled.connect(self._activa_recorte)
        l_sal.addWidget(QLabel("Carpeta:"), 0, 0)
        l_sal.addWidget(self.w_carpeta, 0, 1, 1, 2)
        l_sal.addWidget(self.chk_unir, 1, 1)
        l_sal.addWidget(self.chk_recortar, 1, 2)
        l_sal.addWidget(self.chk_jpeg, 2, 1)
        l_sal.addWidget(self.chk_cargar, 2, 2)
        l_sal.addWidget(self.chk_conservar, 3, 1)
        l_sal.setColumnStretch(1, 1)
        l_sal.setColumnStretch(2, 1)
        l_abajo.addWidget(g_sal)

        # --- botones y avance
        fila = QHBoxLayout()
        self.btn_descargar = QPushButton("Descargar lo marcado")
        self.btn_descargar.clicked.connect(self.descargar)
        self.btn_cancelar = QPushButton("Cancelar")
        self.btn_cancelar.clicked.connect(self.cancelar)
        self.btn_cerrar = QPushButton("Cerrar")
        self.btn_cerrar.clicked.connect(self.close)
        for boton in (self.btn_buscar, self.btn_descargar, self.btn_cancelar, self.btn_cerrar):
            boton.setAutoDefault(False)        # Intro en un campo no dispara botones
        fila.addWidget(self.btn_descargar, 1)
        fila.addWidget(self.btn_cancelar)
        fila.addWidget(self.btn_cerrar)
        l_abajo.addLayout(fila)

        self.barra = QProgressBar()
        self.barra.setRange(0, 100)
        self.barra.setValue(0)
        l_abajo.addWidget(self.barra)

        self.bitacora = QPlainTextEdit()
        self.bitacora.setReadOnly(True)
        self.bitacora.setMaximumBlockCount(3000)
        self.bitacora.setMinimumHeight(3 * self.fontMetrics().lineSpacing() + 12)
        self.bitacora.setPlaceholderText("Aquí aparece el detalle de la consulta y de la descarga.")
        l_abajo.addWidget(self.bitacora, 1)
        self.divisor.addWidget(arriba)
        self.divisor.addWidget(abajo)
        self.divisor.setStretchFactor(0, 5)       # el espacio que sobra es casi todo para la tabla
        self.divisor.setStretchFactor(1, 1)
        raiz.addWidget(self.divisor, 1)

        pie = QLabel('Datos: <a href="{}">INEGI, Ortoimágenes</a>. Cita la fuente al usarlos.'.format(
            catalogo.PAGINA_TEMA))
        pie.setOpenExternalLinks(True)
        pie.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        raiz.addWidget(pie)
        self.resize(640, 720)

        # si cambia lo que define la búsqueda, los resultados dejan de valer
        self.cmb_capa.layerChanged.connect(self._invalidar)
        self.chk_seleccion.toggled.connect(self._invalidar)
        self.chk_forma.toggled.connect(self._invalidar)
        self.spn_margen.valueChanged.connect(self._invalidar)
        for chk in (self.chk_5k, self.chk_10k, self.chk_20k):
            chk.toggled.connect(self._invalidar)
        self.cmb_ediciones.currentIndexChanged.connect(self._invalidar)

    def _activa_recorte(self, *_args):
        self.chk_recortar.setEnabled(self.tarea is None and self.chk_unir.isChecked())

    def showEvent(self, evento):
        if not self._ajustado:
            self._ajustado = True
            self._tamano_inicial()
        super().showEvent(evento)

    def _tamano_inicial(self):
        """Alto para verlo todo sin barra de desplazamiento, sin pasarse de la pantalla."""
        contenido = self.area.widget()
        contenido.ensurePolished()
        raiz = contenido.layout()
        raiz.activate()
        minimo = raiz.minimumSize()
        ancho = max(640, minimo.width())
        alto = minimo.height() + 130
        pantalla = None
        try:
            pantalla = self.iface.mainWindow().screen()
        except Exception:                      # noqa: BLE001
            pantalla = None
        if pantalla is None:
            pantalla = QApplication.primaryScreen()
        if pantalla is not None:
            disponible = pantalla.availableGeometry()
            ancho = min(ancho, max(320, disponible.width() - 24))
            alto = min(alto, max(320, disponible.height() - 48))
        self.resize(ancho, alto)

    # ----------------------------------------------------------- ajustes
    def _casillas(self):
        return {"esc_5k": self.chk_5k, "esc_10k": self.chk_10k, "esc_20k": self.chk_20k, "forma": self.chk_forma,
                "unir": self.chk_unir, "recortar": self.chk_recortar, "jpeg": self.chk_jpeg,
                "cargar": self.chk_cargar, "conservar": self.chk_conservar}

    def _restaurar(self):
        s = QgsSettings()
        carpeta = s.value(CLAVE_AJUSTES + "carpeta", "", type=str)
        if not carpeta:
            base = QgsProject.instance().homePath() or os.path.expanduser("~")
            carpeta = os.path.join(base, "Ortoimagenes_INEGI")
        self.w_carpeta.setFilePath(carpeta)
        self.spn_margen.setValue(s.value(CLAVE_AJUSTES + "margen", 100.0, type=float))
        for nombre, chk in self._casillas().items():
            chk.setChecked(s.value(CLAVE_AJUSTES + nombre, chk.isChecked(), type=bool))
        posicion = self.cmb_ediciones.findData(s.value(CLAVE_AJUSTES + "ediciones", "todas", type=str))
        self.cmb_ediciones.setCurrentIndex(max(0, posicion))
        self._activa_recorte()

    def _guardar(self):
        s = QgsSettings()
        s.setValue(CLAVE_AJUSTES + "carpeta", self.w_carpeta.filePath())
        s.setValue(CLAVE_AJUSTES + "margen", self.spn_margen.value())
        for nombre, chk in self._casillas().items():
            s.setValue(CLAVE_AJUSTES + nombre, chk.isChecked())
        s.setValue(CLAVE_AJUSTES + "ediciones", self.cmb_ediciones.currentData())

    # ------------------------------------------------------------ apoyo
    def _log(self, texto):
        self.bitacora.appendPlainText(texto)

    def _estado(self, ocupado):
        """Habilita o bloquea controles según haya una tarea en curso."""
        for w in (self.cmb_capa, self.btn_abrir, self.chk_seleccion, self.chk_forma, self.spn_margen, self.chk_5k,
                  self.chk_10k, self.chk_20k, self.cmb_ediciones, self.btn_buscar, self.w_carpeta, self.chk_unir,
                  self.chk_jpeg, self.chk_cargar, self.chk_conservar, self.btn_todo, self.btn_nada,
                  self.btn_recientes, self.tabla):
            w.setEnabled(not ocupado)
        self.chk_recortar.setEnabled(not ocupado and self.chk_unir.isChecked())
        self.btn_mapa.setEnabled(bool(self.items))
        self.btn_descargar.setEnabled(not ocupado and bool(self._marcados()))
        self.btn_cancelar.setEnabled(ocupado)
        if not ocupado:
            self._haciendo = ""
            self._restante = ""
            self.barra.setFormat("%p%")

    def _invalidar(self, *_args):
        """Descarta los resultados cuando cambian la capa, el margen o lo que se busca."""
        if self.tarea is not None or not (self.items or self.resultado):
            return
        self.items = []
        self.resultado = None
        self.contexto = None
        self._llenando = True
        self.tabla.setRowCount(0)
        self._llenando = False
        self.lbl_resumen.setText("Cambiaron los datos de la búsqueda: vuelve a buscar.")
        self.btn_descargar.setEnabled(False)
        self.btn_mapa.setEnabled(False)

    def _abrir_archivo(self):
        inicio = QgsSettings().value(CLAVE_AJUSTES + "ultima_capa", "", type=str)
        if not inicio or not os.path.isdir(inicio):
            inicio = QgsProject.instance().homePath() or os.path.expanduser("~")
        ruta, _filtro = QFileDialog.getOpenFileName(
            self, "Abrir capa vectorial", inicio,
            "Vectoriales (*.shp *.gpkg *.kml *.kmz *.geojson *.json *.dxf *.tab *.gml);;Todos los archivos (*)")
        if not ruta:
            return
        QgsSettings().setValue(CLAVE_AJUSTES + "ultima_capa", os.path.dirname(ruta))
        capa = self.iface.addVectorLayer(ruta, os.path.splitext(os.path.basename(ruta))[0], "ogr")
        if capa is None or not capa.isValid():
            QMessageBox.warning(self, TITULO, "No se pudo abrir el archivo:\n{}".format(ruta))
            return
        self.cmb_capa.setLayer(capa)

    def _area(self):
        """
        Rectángulo geográfico (con margen), nombre base y, si se pide, la forma de los
        objetos (con margen) en WKT geográfico.
        """
        capa = self.cmb_capa.currentLayer()
        if capa is None or not capa.isValid():
            raise ValueError("Elige una capa vectorial (o usa «Abrir shape…»).")
        if not capa.crs().isValid():
            raise ValueError("La capa no tiene sistema de referencia de coordenadas definido.")
        seleccion = self.chk_seleccion.isChecked()
        if seleccion:
            if capa.selectedFeatureCount() == 0:
                raise ValueError("La capa no tiene objetos seleccionados.")
            ext = capa.boundingBoxOfSelected()
        else:
            if capa.featureCount() == 0:
                raise ValueError("La capa está vacía.")
            capa.updateExtents()
            ext = capa.extent()
        valores = [ext.xMinimum(), ext.yMinimum(), ext.xMaximum(), ext.yMaximum()]
        if not all(math.isfinite(v) for v in valores) or ext.xMinimum() > ext.xMaximum():
            raise ValueError("La capa no tiene una extensión válida.")
        geo = QgsCoordinateReferenceSystem("EPSG:4326")
        if capa.crs() != geo:
            transformacion = QgsCoordinateTransform(capa.crs(), geo, QgsProject.instance())
            try:
                ext = transformacion.transformBoundingBox(ext)
            except Exception as e:                 # QgsCsException
                raise ValueError("No se pudo transformar la extensión de la capa a coordenadas geográficas: {}"
                                 .format(e))
        xmin, ymin, xmax, ymax = ext.xMinimum(), ext.yMinimum(), ext.xMaximum(), ext.yMaximum()
        if not all(math.isfinite(v) for v in (xmin, ymin, xmax, ymax)):
            raise ValueError("La extensión de la capa no se pudo convertir a longitud/latitud.")
        if (xmax < LIMITE_MEXICO[0] or xmin > LIMITE_MEXICO[2] or
                ymax < LIMITE_MEXICO[1] or ymin > LIMITE_MEXICO[3]):
            raise ValueError("El área queda fuera de México ({:.4f}, {:.4f}). Revisa el sistema de referencia de "
                             "la capa.".format((xmin + xmax) / 2, (ymin + ymax) / 2))
        margen = self.spn_margen.value()
        latitud = (ymin + ymax) / 2.0
        dlat = margen / 111320.0
        dlon = margen / (111320.0 * max(0.2, math.cos(math.radians(latitud))))
        bbox = (xmin - dlon, ymin - dlat, xmax + dlon, ymax + dlat)
        forma = None
        if self.chk_forma.isChecked():
            forma = self._forma(capa, seleccion, margen)
        return bbox, _nombre_seguro(capa.name()), forma

    def _forma(self, capa, seleccion, margen):
        """
        Unión de los objetos de la capa con el margen, en WKT geográfico; None si la capa
        tiene demasiados objetos o algo no se puede transformar (entonces se usa el rectángulo).
        """
        metrico = QgsCoordinateReferenceSystem(EPSG_METRICO)
        ida = QgsCoordinateTransform(capa.crs(), metrico, QgsProject.instance())
        vuelta = QgsCoordinateTransform(metrico, QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance())
        if seleccion:
            objetos = capa.getSelectedFeatures()
        else:
            solicitud = QgsFeatureRequest()
            solicitud.setNoAttributes()
            objetos = capa.getFeatures(solicitud)
        geometrias = []
        try:
            for n, objeto in enumerate(objetos):
                if n >= MAX_OBJETOS_FORMA:
                    self._log("La capa tiene más de {} objetos: se usa su rectángulo completo.".format(
                        MAX_OBJETOS_FORMA))
                    return None
                geometria = objeto.geometry()
                if geometria is None or geometria.isNull() or geometria.isEmpty():
                    continue
                geometria = QgsGeometry(geometria)
                geometria.transform(ida)
                geometrias.append(geometria)
            if not geometrias:
                return None
            union = QgsGeometry.unaryUnion(geometrias)
            if union is None or union.isNull() or union.isEmpty():
                return None
            # el margen alrededor de los objetos; 10 m más para que la simplificación no la encoja
            union = union.buffer(margen + 10.0, 8).simplify(5.0)
            if union is None or union.isNull() or union.isEmpty():
                return None
            union.transform(vuelta)
            return union.asWkt(7)
        except Exception as e:                     # noqa: BLE001 - se sigue con el rectángulo
            _LOG.debug("No se pudo usar la forma de la capa", exc_info=True)
            self._log("No se pudo usar la forma de la capa ({}); se usa su rectángulo.".format(e))
            return None

    def _avance(self, porcentaje):
        self.barra.setValue(int(porcentaje))
        self._restante = ""
        inicio = getattr(self, "_inicio_tarea", None)
        if inicio is not None and isinstance(self.tarea, TareaDescarga) and 3.0 <= porcentaje < 100.0:
            transcurrido = time.monotonic() - inicio
            if transcurrido >= 60.0:
                self._restante = texto_restante(transcurrido * (100.0 - porcentaje) / porcentaje)
        self._pinta_barra()

    def _texto_barra(self, texto):
        """Lo que se está haciendo (archivo, MB, velocidad): va en la barra de avance."""
        self._haciendo = " ".join(str(texto or "").replace("%", " ").split())
        self._pinta_barra()

    def _pinta_barra(self):
        partes = [p for p in (getattr(self, "_haciendo", ""), getattr(self, "_restante", "")) if p]
        self.barra.setFormat("  ·  ".join(["%p%"] + partes))

    def _lanzar(self, tarea, al_terminar):
        self.tarea = tarea
        self._inicio_tarea = time.monotonic()
        self._haciendo = ""
        self._restante = ""
        tarea.mensaje.connect(self._log)
        tarea.estado.connect(self._texto_barra)
        tarea.progressChanged.connect(self._avance)
        tarea.finalizada.connect(al_terminar)
        self.barra.setValue(0)
        self._pinta_barra()
        self._estado(True)
        QgsApplication.taskManager().addTask(tarea)

    # ---------------------------------------------------------- búsqueda
    def buscar(self):
        if self.tarea is not None:
            return
        try:
            bbox, nombre, forma = self._area()
        except ValueError as e:
            QMessageBox.warning(self, TITULO, str(e))
            return
        escalas = [e for e, chk in (("5k", self.chk_5k), ("10k", self.chk_10k), ("20k", self.chk_20k))
                   if chk.isChecked()]
        if not escalas:
            QMessageBox.warning(self, TITULO, "Marca al menos una escala.")
            return
        self._guardar()
        self.items = []
        self.resultado = None
        self.contexto = {"bbox": bbox, "nombre": nombre}
        self._llenando = True
        self.tabla.setRowCount(0)
        self._llenando = False
        self.lbl_resumen.setText("Consultando a INEGI…")
        if not self._entorno_anotado:
            self._entorno_anotado = True
            self._log(entorno())
        self._log("— Búsqueda para «{}»: lon {:.5f} a {:.5f}, lat {:.5f} a {:.5f} (margen {:.0f} m{})".format(
            nombre, bbox[0], bbox[2], bbox[1], bbox[3], self.spn_margen.value(),
            ", sólo lo que toca la forma de la capa" if forma else ""))
        self._lanzar(TareaBusqueda({"bbox": bbox, "area_wkt": forma, "escalas": escalas,
                                    "ediciones": self.cmb_ediciones.currentData()}), self._fin_busqueda)

    def _fin_busqueda(self, ok):
        tarea, self.tarea = self.tarea, None
        self.barra.setValue(100 if ok else 0)
        if not ok:
            self._estado(False)
            if tarea.cancelada and not tarea.error:
                self._log("Búsqueda cancelada.")
                self.lbl_resumen.setText("Búsqueda cancelada.")
            elif tarea.detalle:                    # falla no prevista: no es la conexión
                self._log("✗ {}".format(tarea.error))
                self._log(tarea.detalle.rstrip())
                self.lbl_resumen.setText("La búsqueda se interrumpió.")
                QMessageBox.warning(self, TITULO, "La búsqueda se interrumpió por una falla inesperada:\n\n{}\n\n"
                                    "El detalle quedó en la bitácora, al pie de esta ventana.".format(tarea.error))
            else:
                self._log("✗ {}".format(tarea.error))
                self.lbl_resumen.setText("No se pudo completar la búsqueda.")
                QMessageBox.warning(self, TITULO, "No se pudo completar la búsqueda:\n\n{}".format(tarea.error))
            return
        self.resultado = tarea.resultado
        for aviso in self.resultado["avisos"]:
            self._log("⚠ {}".format(aviso))
        sin_cobertura = self.resultado.get("sin_cobertura", {})
        for c in self.resultado.get("cobertura") or []:
            escala = claves.ETIQUETA_ESCALA[c["escala"]]
            if not c["con"]:
                self._log("{}: no hay ortoimágenes de esta escala en el área{}.".format(
                    escala, " (las de 20 cm sólo existen en la península de Yucatán)" if c["escala"] == "5k" else ""))
                continue
            self._log("{}: ortoimagen en {} de {} carta(s) del área{}.".format(
                escala, c["con"], c["total"],
                " (ediciones {})".format(", ".join(str(e) for e in c["ediciones"])) if c["ediciones"] else ""))
            faltantes = sin_cobertura.get(c["escala"]) or []
            if faltantes:
                self._log("  Sin ortoimagen {} en: {}".format(
                    escala, ", ".join(faltantes[:40]) + (" …" if len(faltantes) > 40 else "")))
        if self.resultado.get("todas", 0) > len(self.resultado["productos"]):
            self._log("Se listan las ediciones más recientes: {} de {} ortoimágenes.".format(
                len(self.resultado["productos"]), self.resultado["todas"]))
        self._llenar_tabla()
        self._estado(False)
        if not self.items:
            mensaje = "INEGI no tiene ortoimágenes de las escalas marcadas para esta área."
            if self.resultado["avisos"]:
                mensaje += "\n\n" + "\n".join(self.resultado["avisos"][:6])
            QMessageBox.information(self, TITULO, mensaje)

    def _llenar_tabla(self):
        self.items = list(self.resultado["productos"])
        self._llenando = True
        self.tabla.setRowCount(len(self.items))
        for fila, p in enumerate(self.items):
            ayuda = p.get("titulo") or ""
            if p.get("aproximada"):
                ayuda += "\n(La clave de esta ortofoto en el catálogo de INEGI no es válida; se ubicó por su hoja " \
                         "1:50 000 y puede no tocar el área.)"
            celdas = [catalogo.descripcion(p), p["clave_inegi"], str(p.get("edicion") or ""),
                      p.get("vuelo") or p.get("cobertura") or "", p.get("datum_codigo") or p.get("datum") or "",
                      p.get("tam_txt") or "—"]
            for col, texto in enumerate(celdas):
                celda = QTableWidgetItem(texto)
                celda.setToolTip(ayuda)
                banderas = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                if col == 0:
                    banderas |= Qt.ItemFlag.ItemIsUserCheckable
                    celda.setFlags(banderas)
                    celda.setCheckState(Qt.CheckState.Checked)
                else:
                    celda.setFlags(banderas)
                    if col == len(celdas) - 1:
                        celda.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.tabla.setItem(fila, col, celda)
        self._llenando = False
        self._actualiza_resumen()

    def _marcados(self):
        marcados = []
        for fila, p in enumerate(self.items):
            celda = self.tabla.item(fila, 0)
            if celda is not None and celda.checkState() == Qt.CheckState.Checked:
                marcados.append(p)
        return marcados

    def _marcar(self, valor, filas=None):
        self._llenando = True
        for fila in range(self.tabla.rowCount()):
            marcada = valor if filas is None else (fila in filas)
            self.tabla.item(fila, 0).setCheckState(Qt.CheckState.Checked if marcada else Qt.CheckState.Unchecked)
        self._llenando = False
        self._actualiza_resumen()

    def _marcar_recientes(self):
        mejores = {id(p) for p in catalogo.mas_recientes(self.items)}
        self._marcar(True, {fila for fila, p in enumerate(self.items) if id(p) in mejores})

    def _actualiza_resumen(self, *_args):
        if self._llenando:
            return
        if not self.items:
            self.lbl_resumen.setText("Sin ortoimágenes para el área." if self.resultado else "Aún no se ha buscado.")
            self.btn_descargar.setEnabled(False)
            self.btn_mapa.setEnabled(False)
            return
        marcados = self._marcados()
        partes = []
        for escala in ("5k", "10k", "20k"):
            n = len([p for p in marcados if p["escala"] == escala])
            if n:
                partes.append("{} ({})".format(claves.ETIQUETA_ESCALA[escala], n))
        total = sum(p.get("tam_mb") or 0.0 for p in marcados)
        if partes:
            texto = "Marcado: {} — {} archivo(s), ≈ {}".format(
                ", ".join(partes), len(marcados), "{:.1f} GB".format(total / 1024.0) if total >= 1024 else
                "{:.0f} MB".format(total))
        else:
            texto = "Nada marcado ({} ortoimagen(es) encontradas).".format(len(self.items))
        self.lbl_resumen.setText(texto)
        self.lbl_resumen.setToolTip(texto)
        self.btn_descargar.setEnabled(bool(marcados) and self.tarea is None)
        self.btn_mapa.setEnabled(True)

    # ------------------------------------------------- capa de cobertura
    def _ver_en_mapa(self):
        """Capa temporal con el contorno de las cartas encontradas (marcadas o no)."""
        if not self.items:
            return
        nombre = self.contexto["nombre"] if self.contexto else "área"
        # los campos van en la dirección de la capa: así no depende de QVariant (Qt5) ni de QMetaType (Qt6)
        uri = ("Polygon?crs=EPSG:4326&field=clave:string(24)&field=escala:string(12)&field=escala_id:string(4)"
               "&field=edicion:integer&field=vuelo:string(24)&field=resolucion:string(12)&field=tipo:string(20)"
               "&field=datum:string(32)&field=tam_mb:double&field=titulo:string(254)&field=url:string(254)")
        capa = QgsVectorLayer(uri, "Cobertura ortoimágenes INEGI ({})".format(nombre), "memory")
        objetos = []
        for p in self.items:
            x0, y0, x1, y1 = p["limites"]
            objeto = QgsFeature(capa.fields())
            objeto.setGeometry(QgsGeometry.fromRect(QgsRectangle(x0, y0, x1, y1)))
            objeto.setAttributes([p["clave_inegi"], claves.ETIQUETA_ESCALA[p["escala"]], p["escala"],
                                  p.get("edicion") or 0, p.get("vuelo") or "", catalogo.texto_res(p.get("res")),
                                  catalogo.ETIQUETA_TIPO.get(p.get("tipo") or "", ""), p.get("datum") or "",
                                  float(p.get("tam_mb") or 0.0), p.get("titulo") or "", p.get("url") or ""])
            objetos.append(objeto)
        capa.dataProvider().addFeatures(objetos)
        capa.updateExtents()
        try:
            categorias = []
            for escala in ("5k", "10k", "20k"):
                r, g, b = COLOR_ESCALA[escala]
                simbolo = QgsFillSymbol.createSimple({"color": "{},{},{},35".format(r, g, b),
                                                      "outline_color": "{},{},{}".format(r, g, b),
                                                      "outline_width": "0.5"})
                categorias.append(QgsRendererCategory(escala, simbolo, claves.ETIQUETA_ESCALA[escala]))
            capa.setRenderer(QgsCategorizedSymbolRenderer("escala_id", categorias))
            ajustes = QgsPalLayerSettings()
            ajustes.fieldName = "clave"
            formato = QgsTextFormat()
            formato.setSize(8)
            halo = QgsTextBufferSettings()
            halo.setEnabled(True)
            halo.setSize(0.8)
            halo.setColor(QColor(255, 255, 255))
            formato.setBuffer(halo)
            ajustes.setFormat(formato)
            capa.setLabeling(QgsVectorLayerSimpleLabeling(ajustes))
            capa.setLabelsEnabled(True)
        except Exception:                          # noqa: BLE001 - la simbología nunca debe tumbar la capa
            _LOG.debug("No se pudo aplicar la simbología a la cobertura", exc_info=True)
        QgsProject.instance().addMapLayer(capa)
        try:
            lienzo = self.iface.mapCanvas()
            transformacion = QgsCoordinateTransform(capa.crs(), lienzo.mapSettings().destinationCrs(),
                                                    QgsProject.instance())
            lienzo.setExtent(transformacion.transformBoundingBox(capa.extent()))
            lienzo.refresh()
        except Exception:                          # noqa: BLE001
            _LOG.debug("No se pudo acercar el mapa a la cobertura", exc_info=True)
        self._log("Se agregó la capa temporal «{}» con {} carta(s).".format(capa.name(), len(objetos)))

    # ---------------------------------------------------------- descarga
    def descargar(self):
        if self.tarea is not None or not self.contexto:
            return
        marcados = self._marcados()
        if not marcados:
            QMessageBox.information(self, TITULO, "Marca en la tabla lo que quieres descargar.")
            return
        carpeta = self.w_carpeta.filePath().strip()
        if not carpeta:
            QMessageBox.warning(self, TITULO, "Indica la carpeta de salida.")
            return
        try:
            os.makedirs(carpeta, exist_ok=True)
        except OSError as e:
            QMessageBox.warning(self, TITULO, "No se pudo crear la carpeta de salida:\n{}".format(e))
            return
        # lo que ya está descargado y convertido en esa carpeta se reutiliza: no se vuelve a bajar
        listos = {id(p) for p in marcados if tareas.ya_convertida(carpeta, p)}
        faltan = [p for p in marcados if id(p) not in listos]
        total = sum(p.get("tam_mb") or 0.0 for p in faltan)
        total_todo = sum(p.get("tam_mb") or 0.0 for p in marcados)
        # lo que queda al final (GeoTIFF, mosaicos y, si se pide, los ZIP) más el trabajo de la carta más grande
        factor = 0.35 if self.chk_jpeg.isChecked() else 1.1
        necesario = total * factor + (total_todo * factor if self.chk_unir.isChecked() else 0.0)
        if self.chk_conservar.isChecked():
            necesario += total
        necesario += 2.9 * max([p.get("tam_mb") or 0.0 for p in faltan] or [0.0])
        libre = procesamiento.espacio_libre_mb(carpeta)
        if libre is not None and libre < necesario:
            respuesta = QMessageBox.question(
                self, TITULO, "En el disco de la carpeta de salida quedan {:.1f} GB y la descarga puede necesitar "
                "unos {:.1f} GB. ¿Continuar de todos modos?".format(libre / 1024.0, necesario / 1024.0),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if respuesta != QMessageBox.StandardButton.Yes:
                return
        elif total > MB_PARA_CONFIRMAR:
            texto = "Vas a descargar {} archivo(s), unos {:.1f} GB.".format(len(faltan), total / 1024.0)
            if listos:
                texto += " Otras {} ya están en la carpeta y se reutilizan.".format(len(listos))
            respuesta = QMessageBox.question(
                self, TITULO, texto + " ¿Continuar?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if respuesta != QMessageBox.StandardButton.Yes:
                return
        self._guardar()
        self._log("— Descarga de {} ortoimagen(es) a {}{}".format(
            len(marcados), carpeta, " ({} ya estaban en la carpeta: se reutilizan)".format(len(listos))
            if listos else ""))
        self._lanzar(TareaDescarga({
            "productos": marcados, "carpeta": carpeta, "nombre": self.contexto["nombre"],
            "bbox": self.contexto["bbox"], "unir": self.chk_unir.isChecked(),
            "recortar": self.chk_unir.isChecked() and self.chk_recortar.isChecked(),
            "jpeg": self.chk_jpeg.isChecked(), "conservar": self.chk_conservar.isChecked(),
            "en_uso": self._archivos_en_uso()}), self._fin_descarga)

    @staticmethod
    def _archivos_en_uso():
        """Archivos de las capas cargadas en el proyecto: una descarga nueva no debe pisarlos."""
        rutas = set()
        for capa in QgsProject.instance().mapLayers().values():
            try:
                fuente = str(capa.source()).split("|")[0]
                if fuente and os.path.isfile(fuente):
                    rutas.add(fuente)
            except Exception:                      # noqa: BLE001 - una capa rara no impide descargar
                _LOG.debug("No se pudo leer el archivo de una capa del proyecto", exc_info=True)
                continue
        return sorted(rutas)

    def _fin_descarga(self, ok):
        tarea, self.tarea = self.tarea, None
        self._estado(False)
        self._actualiza_resumen()
        if not ok:
            self.barra.setValue(0)
            if tarea.cancelada and not tarea.error:
                self._log("Descarga cancelada. Lo ya descargado queda en la carpeta de salida y se reutiliza si "
                          "vuelves a descargar.")
            else:
                self._log("✗ {}".format(tarea.error))
                mensaje = "La descarga se interrumpió:\n\n{}".format(tarea.error)
                if tarea.detalle:                  # falla no prevista
                    self._log(tarea.detalle.rstrip())
                    mensaje += "\n\nEl detalle quedó en la bitácora, al pie de esta ventana."
                QMessageBox.critical(self, TITULO, mensaje)
            return
        self.barra.setValue(100)
        cargadas = 0
        if self.chk_cargar.isChecked() and (tarea.series or tarea.indice):
            cargadas = self._cargar(tarea)
        listos = sum(len(s["capas"]) for s in tarea.series)
        if tarea.indice:
            self._log("Índice de lo descargado: {}".format(os.path.basename(tarea.indice)))
        self._log("Listo: {} ortoimagen(es) descargada(s), {} capa(s) en {}".format(
            tarea.hechos, listos, self.w_carpeta.filePath()))
        if tarea.fallas:
            self._log("Con {} falla(s):".format(len(tarea.fallas)))
            for falla in tarea.fallas:
                self._log("  • {}".format(falla))
            nivel = red.enum(Qgis, "MessageLevel", "Warning")
            texto = "{} capa(s) listas, {} con falla (ver detalle en la ventana).".format(listos, len(tarea.fallas))
        else:
            nivel = red.enum(Qgis, "MessageLevel", "Success")
            texto = "{} capa(s) de ortoimágenes listas{}.".format(
                listos, " y agregadas al proyecto" if cargadas else "")
        self.iface.messageBar().pushMessage(TITULO, texto, nivel, 8)

    def _cargar(self, tarea):
        """
        Agrega lo descargado en un grupo: arriba la escala más fina y la edición más
        reciente; las series anteriores quedan debajo y rellenan donde la nueva no cubre.
        Directo al proyecto: con iface.addRasterLayer QGIS detiene todo para preguntar
        qué transformación de datum usar.
        """
        proyecto = QgsProject.instance()
        raiz = proyecto.layerTreeRoot()
        nombre = self.contexto["nombre"] if self.contexto else ""
        grupo = raiz.insertGroup(0, "Ortoimágenes INEGI ({})".format(nombre) if nombre else "Ortoimágenes INEGI")
        cargadas = 0
        if tarea.indice:
            capa = QgsVectorLayer("{}|layername=ortoimagenes".format(tarea.indice),
                                  "Índice de ortoimágenes ({})".format(nombre), "ogr")
            if capa.isValid():
                self._estilo_indice(capa)
                proyecto.addMapLayer(capa, False)
                grupo.addLayer(capa).setItemVisibilityChecked(False)
                cargadas += 1
        for serie in tarea.series:
            if serie["mosaico"] or len(serie["capas"]) == 1:
                destino = grupo
            else:
                destino = grupo.addGroup(serie["etiqueta"])
                destino.setExpanded(False)
            for ruta, nombre_capa in serie["capas"]:
                capa = QgsRasterLayer(ruta, nombre_capa)
                if not capa.isValid():
                    self._log("⚠ No se pudo cargar {} al proyecto.".format(ruta))
                    continue
                proyecto.addMapLayer(capa, False)
                destino.addLayer(capa)
                cargadas += 1
        if not cargadas:
            raiz.removeChildNode(grupo)
        elif any("NAD27" in str(serie.get("clave") or "") or "NAD27" in serie["etiqueta"] for serie in tarea.series):
            self._log("Nota: con las ediciones en NAD27, QGIS puede avisar «No se puede usar la transformación "
                      "preferida entre EPSG:267xx y …». La preferida usa una malla de EUA (us_noaa_conus.tif) que no "
                      "cubre México; QGIS usa entonces la de parámetros fijos y la imagen queda a unos 10 m de las "
                      "ediciones en ITRF. Puedes ignorar el aviso.")
        return cargadas

    @staticmethod
    def _estilo_indice(capa):
        try:
            simbolo = capa.renderer().symbol()
            relleno = simbolo.symbolLayer(0)
            relleno.setBrushStyle(Qt.BrushStyle.NoBrush)
            relleno.setStrokeColor(QColor(230, 97, 1))
            relleno.setStrokeWidth(0.4)
            ajustes = QgsPalLayerSettings()
            ajustes.fieldName = "clave"
            formato = QgsTextFormat()
            formato.setSize(8)
            halo = QgsTextBufferSettings()
            halo.setEnabled(True)
            halo.setSize(0.8)
            halo.setColor(QColor(255, 255, 255))
            formato.setBuffer(halo)
            ajustes.setFormat(formato)
            capa.setLabeling(QgsVectorLayerSimpleLabeling(ajustes))
            capa.setLabelsEnabled(True)
        except Exception:                          # noqa: BLE001 - la simbología nunca debe tumbar la carga
            _LOG.debug("No se pudo aplicar la simbología al índice", exc_info=True)

    # ------------------------------------------------------ cancelación
    def cancelar(self):
        if self.tarea is not None:
            self._log("Cancelando…")
            self.btn_cancelar.setEnabled(False)
            self.tarea.cancel()

    def closeEvent(self, evento):
        if self.tarea is not None:
            respuesta = QMessageBox.question(
                self, TITULO, "Hay una operación en curso. ¿Cancelarla y cerrar?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if respuesta != QMessageBox.StandardButton.Yes:
                evento.ignore()
                return
            self.tarea.cancel()
        self._guardar()
        super().closeEvent(evento)
