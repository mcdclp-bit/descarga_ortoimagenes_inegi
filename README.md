# Descarga Ortoimágenes INEGI (complemento de QGIS)

## In English

**Descarga Ortoimágenes INEGI** is a QGIS plugin (QGIS 3.22 or later and QGIS 4) that downloads every
orthophoto and orthoimage published by INEGI, Mexico's national institute of statistics and geography,
for the area covered by a vector layer:

- **1:5,000 orthoimages**, 20 cm colour pixels (Yucatán peninsula, 2020-2022 flights).
- **1:10,000 digital orthophotos**, 1 m colour or black and white and 0.5 m colour (2001-2011).
- **1:20,000 digital orthophotos**, 1.5 m and 2 m black and white (1985-2005).

All editions are listed with their flight date, datum and size. The tiles are converted to Cloud
Optimized GeoTIFF with the coordinate reference system and corners taken from INEGI's own metadata,
merged by series, clipped to the area and added to the project. Coverage: Mexico only. It needs an
internet connection and no external Python libraries. The user interface and the rest of this README are
in Spanish. Install it from the QGIS plugin manager, or with *Plugins ▸ Manage and Install Plugins ▸
Install from ZIP*.

## En español

A partir de una capa vectorial —el shape de un predio, una cuenca, un trazo— consulta en el catálogo en
línea del INEGI qué ortoimágenes hay para esa zona, las lista todas (cada edición, con su fecha de vuelo,
resolución, datum y tamaño) y descarga las que marques. Cada carta se convierte a GeoTIFF optimizado con el
sistema de referencia correcto, se unen las de una misma serie en un mosaico recortado al área y se cargan al
proyecto, con la edición más reciente arriba.

| Escala | Producto de INEGI | Píxel | Ediciones | Cobertura | Archivo de INEGI |
|---|---|---|---|---|---|
| 1:5 000 | Ortoimágenes del proyecto Mapa topográfico en la península de Yucatán | 20 cm, color | 2024 (vuelos 2020-2022) | 454 cartas en Campeche, Yucatán, Quintana Roo y norte de Chiapas | TIF en ZIP, 100-600 MB |
| 1:10 000 | Ortofoto digital | 1 m (color o blanco y negro) y 0.5 m (color) | 2001-2011 | Parcial: unas 14 000 cartas | BIL en ZIP, 35-425 MB |
| 1:20 000 | Ortofoto digital | 1.5 m y 2 m, blanco y negro | 1985-2005 | Casi todo el país: unas 12 900 cartas | BIL en ZIP, 30-70 MB |

Usa el mismo catálogo que la pestaña **Descargas** de la página de
[Ortoimágenes del INEGI](https://www.inegi.org.mx/temas/imagenes/ortoimagenes/): 31 255 productos (unos
2.2 TB) en diciembre de 2026, porque muchas cartas tienen dos o más ediciones.

## Instalación

1. En QGIS: **Complementos ▸ Administrar e instalar complementos ▸ Instalar a partir de ZIP**.
2. Elige `descarga_ortoimagenes_inegi.zip` y pulsa **Instalar complemento**.
3. Queda en los menús **Ráster** y **Complementos**, en ambos como **Descarga Ortoimágenes INEGI ▸
   Descargar ortoimágenes de INEGI…**, y como botón en la barra de complementos.

QGIS 3 y QGIS 4 guardan sus complementos en carpetas distintas: si tienes los dos, instala el ZIP desde
cada uno.

## Uso

1. **Área de interés.** Elige la capa (o «Abrir shape…»). Con «Sólo objetos seleccionados» se limita a la
   selección. Con «Usar la forma de los objetos» sólo cuentan las cartas que tocan los objetos más el
   margen, no todo el rectángulo de la capa (útil con trazos largos). La capa puede estar en cualquier
   sistema de coordenadas.
2. **Buscar en INEGI.** Marca las escalas y si quieres todas las ediciones o sólo la más
   reciente de cada carta. La tabla lista cada ortoimagen (escala, resolución, color, clave, edición, fecha
   de vuelo, datum y tamaño). La bitácora dice cuántas cartas del área tienen ortoimagen en cada escala y
   cuáles no. **Ver en el mapa** agrega una capa temporal con el contorno de las cartas encontradas.
3. **Descargar lo marcado.** Desmarca lo que no quieras (o usa **Sólo lo más reciente**) y descarga.
   La barra de avance dice qué carta va, cuántos MB lleva, a qué velocidad y cuánto falta, más o menos.
   En pantallas bajas puedes arrastrar la división entre la tabla y «3. Salida» para ver más renglones.

### Qué queda en la carpeta de salida

```
Orto10k_2007_1m_color_<capa>.tif            mosaico de la serie, recortado al área
Orto10k_2004_1m_byn_<capa>.tif              otra serie (otra edición o tipo)
Orto20k_1995_2m_byn_NAD27_<capa>.tif        serie antigua en NAD27
Orto5k_2024_20cm_color_<capa>.tif           ortoimágenes de 20 cm
Indice_ortoimagenes_<capa>.gpkg             contorno de cada carta descargada y sus datos
cartas/Orto10k_2007_1m_color/G14C26a1_2007_1m_color.tif     cada carta completa
cartas/Orto10k_2007_1m_color/metadatos/G14C26a1_2007_1m_color/   ficha y metadatos de INEGI
descargas/                                  los ZIP, sólo si marcaste «Conservar los ZIP»
```

Una **serie** es lo que se une en un mismo mosaico: misma escala, edición, resolución, color y datum.
Si vuelves a descargar, las cartas ya convertidas se reutilizan.

## Qué hace con cada archivo

- **Descarga reanudable.** Los archivos pesan de 30 a 600 MB. Se guardan en disco conforme llegan y, si la
  conexión se corta, la descarga sigue desde donde se quedó (hasta cuatro veces por archivo). Una descarga
  interrumpida en otra sesión también se continúa.
- **Sistema de referencia.** Se toma de la ficha de cada carta (`DATUM`, `ZONA UTM`, `PROYECCION`) y, si no
  la trae, del catálogo: UTM ITRF92 (EPSG:4484-4489), UTM ITRF2008 (EPSG:6366-6371), UTM NAD27
  (EPSG:26711-26716) o geográficas ITRF2008 (EPSG:6365) para las de 20 cm. El `.prj` de las ortofotos BIL
  está en el formato antiguo de ESRI y GDAL no lo interpreta: sin esto quedarían sin sistema de referencia.
- **Esquinas exactas.** Las esquinas de la ficha y del `.aux` de INEGI son el borde exterior de la imagen; el
  `.hdr` repite ese número como si fuera el centro del primer píxel, lo que la correría medio píxel. Se usan
  las de la ficha.
- **Bandas.** Los BIL a color se leen con el driver EHdr (3 bandas, intercaladas por renglón). GDAL, por sí
  solo, prefiere el `.aux` de PCI que los acompaña, que declara una sola banda, y la imagen saldría revuelta.
  Quedan como rojo, verde y azul.
- **GeoTIFF optimizado (COG)** con vistas generales, para que QGIS lo dibuje rápido. Compresión JPEG de
  calidad 90 (visualmente igual, unas 10 veces más ligero) o sin pérdida (DEFLATE).
- **Huecos negros.** Algunas cartas traen zonas sin imagen en negro puro (la ficha de INEGI lo avisa:
  «presenta píxeles negros»). En las cartas a color esos píxeles (0, 0, 0) quedan transparentes, así no tapan
  a la carta vecina en el mosaico.
- **Mosaico.** Las cartas de una serie se unen y, si se pide, se recortan al rectángulo del área. Lo que
  ninguna carta cubre queda transparente, no negro. Si las cartas caen en dos zonas UTM, se reproyectan a la
  de la mayoría.
- **Carga al proyecto** en el grupo «Ortoimágenes INEGI (<capa>)»: arriba la escala más fina y la edición más
  reciente; las series anteriores quedan debajo y rellenan donde la nueva no cubre. El índice se carga
  apagado.

Las ediciones en **NAD27** (algunas 1:20 000 de 1985-1999) se dejan en su datum: QGIS las transforma al vuelo
con parámetros fijos y quedan a unos 10 m de las ediciones en ITRF (medido en Monterrey correlacionando la
1:20 000 de 1994 con la 1:10 000 de 2007). En el norte del país QGIS puede avisar «No se puede usar la
transformación preferida entre EPSG:267xx y …»: la preferida usa una malla de EUA que no cubre México y la
que usa en su lugar es la correcta; el aviso se puede ignorar.

## Cómo encuentra las ortoimágenes

El catálogo de INEGI busca por clave de carta. El complemento calcula qué hojas 1:50 000 toca el área (por
ejemplo G14C26) y pregunta por cada una, como la página de Ortoimágenes (tema 192): la respuesta trae todas
las ortoimágenes 1:20 000 (G14C26a), 1:10 000 (G14C26a1) y 1:5 000 (e15b18b2d) de la hoja, de todas las
ediciones. Con la clave calcula el contorno de cada carta y se queda con las que tocan el área. Si el
buscador no contesta, prueba la Biblioteca digital de mapas de INEGI. Las respuestas se guardan media hora.

La malla 1:5 000 (cuartos A, B, C y D de la carta 1:10 000) se comprobó contra las coordenadas de las fichas
de INEGI.

## Datos y licencia

Los datos son del INEGI y se usan conforme a sus [términos de libre uso](https://www.inegi.org.mx/inegi/terminos.html);
cita la fuente, por ejemplo: *INEGI. Ortofoto digital G14C26a1, escala 1:10 000, vuelo de octubre de 2007.*
Complemento independiente, sin relación oficial con el INEGI.

Licencia del código: GNU GPL versión 2 o posterior (archivo `LICENSE`).

Autores: HIDRODAEL Ingeniería — M.C. David Clemente López Pérez, M.C. Eliud Ricardo Fernández Enríquez y
Dr. Adrián Leonardo Ferriño Fierro. Contacto: dclp@hotmail.com.

## Qué se ha probado

- Las consultas, los textos de las fichas y los encabezados se revisaron contra el catálogo y los archivos
  reales de INEGI (diciembre de 2026).
- Búsqueda, descarga (también una descarga cortada a la mitad que se reanuda), conversión, mosaicos (también
  entre dos zonas UTM y con huecos negros), índice, cancelación y el flujo completo de la ventana, en QGIS
  3.34 (Linux), con un servidor local que imita al de INEGI y archivos con la misma estructura que los reales;
  también con las excepciones de GDAL activadas, como arrancan QGIS 3.44 y QGIS 4.
- Instalación desde el ZIP en un perfil limpio de QGIS de escritorio, menús Ráster y Complementos, búsqueda,
  descarga y carga de las capas al proyecto.
- Prueba real (7 de diciembre de 2026) en Windows 11 con QGIS 3.40.12 (Qt 5.15, GDAL 3.11) y QGIS 4.0.2
  (Qt 6), contra los servidores de INEGI, con un polígono de 569 km² del área metropolitana de Monterrey:
  4 hojas 1:50 000 y 68 ortoimágenes encontradas (3.9 GB) en los dos QGIS; se descargaron y convirtieron 44
  (3.1 GB, unos 55 minutos: la 1:10 000 de 2007 a color y las 1:20 000 de 1999, 1995 y 1994), incluida una
  descarga que el servidor dejó de enviar a la mitad y que se reanudó sola. Con esas 44 cartas, QGIS 4 armó
  los mosaicos en unos 4.5 minutos (sin volver a descargar): el de 2007 a color, de 36 048 × 23 255 píxeles de
  1 m (388 MB), y los de 1999, 1995 y 1994, que juntos cubren el 100 % del polígono, sin huecos negros entre
  cartas; se cargaron al proyecto con su índice.
- Alineación de las ediciones en NAD27: correlacionando la 1:20 000 de 1994 con la 1:10 000 de 2007 en
  Monterrey, quedan a unos 10 m (con la transformación que usa QGIS); sin transformación de datum serían ~55 m.
