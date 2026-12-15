# Investigación de recursos 3D de PCDELETE

**Estado:** inventario preliminar; todavía no es una especificación de formato ni un exportador implementado.  
**Fecha del inventario:** 2026-12-13.  
**Instalación inspeccionada:** `H:\Games\Resident Evil Survivor\PCDELETE`.  
**Directorio de recursos:** `H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA`.  
**Rama donde se documentó:** `feature/pc-stage-exporter-v3-exact-v2`.

Este documento conserva los datos observados y las conclusiones de la primera investigación para que el trabajo pueda retomarse sin volver a repetir el inventario. Los hechos observados se distinguen de las hipótesis y de las tareas pendientes.

---

## 1. Objetivo

Investigar y desarrollar, en una herramienta independiente, la extracción de objetos 3D de la versión PC de Resident Evil Survivor. El alcance de interés incluye objetos de inventario y del mundo: llaves, objetos recogibles, armas, munición, curativos y otros props.

Objetivos de exportación establecidos para la investigación:

- Exportar cada objeto como recurso individual, no juntar todo el catálogo en una sola malla.
- Para modelos estáticos, producir geometría OBJ/MTL y texturas PNG con transparencia cuando los datos originales lo permitan.
- Mantener las texturas individuales; no convertirlas arbitrariamente en atlas.
- Investigar por separado las jerarquías y animaciones cuando un recurso las tenga. Para recursos animados se prefiere un formato que conserve esa información, como FBX.
- Mantener compatibilidad práctica con Blender 2.79 y Unreal Engine 4.23.
- No modificar ni reutilizar de forma destructiva los exportadores de escenarios V2/V3. La herramienta de objetos debe ser independiente.

No se ha confirmado todavía qué archivos corresponden visualmente a cada pickup ni qué HMD contiene cada malla completa.

## 2. Directorios principales de PCDELETE

La enumeración de directorios de primer nivel bajo `PSX_DATA` produjo:

```text
Anm
avi
BGM
diary
diaryorig
DOORNEW
effect
eventmsg
eventmsgorig
item
map
mapOrig
menu
menuOrig
Message
MessageOrig
noise
people
RESULT
stage
wav
wavENG
wavOrig
```

Directorios de interés para la investigación de recursos 3D:

| Directorio | Observación / línea de investigación |
|---|---|
| `item` | Modelos de objetos y recursos asociados. |
| `people` | Recursos de personajes; hay modelos duplicados o compartidos con `item`. |
| `DOORNEW` | Gran colección de HMD de puertas. |
| `effect` | Modelos pequeños asociados a efectos. |
| `stage` | Geometría de cuartos y HMD auxiliares dentro de los cuartos. |
| `Anm` | Recursos de animación; formato y vínculos pendientes de inspección. |

## 3. Inventario de archivos con extensiones relacionadas con geometría

Se ejecutó un inventario recursivo de archivos con extensiones `.HMD`, `.HM`, `.MAT`, `.PLY` y `.RSD`. El resultado agrupado por primera carpeta bajo `PSX_DATA` fue:

| Carpeta | Archivos |
|---|---:|
| `DOORNEW` | 313 |
| `effect` | 20 |
| `item` | 125 |
| `people` | 2 |
| `stage` | 487 |
| **Total** | **947** |

El total corresponde únicamente a las extensiones incluidas en ese comando; no es el total de archivos del juego ni el total confirmado de mallas exportables. La presencia de un HMD tampoco garantiza por sí sola que contenga geometría renderizable.

### 3.1. Directorio `item`

El inventario inicial de HMD/TIM/BIN de `PSX_DATA\item` mostró dos familias claras.

**Familia `ITEM_XX`:** se encontraron 52 carpetas con un archivo `B.HMD` cada una. Los identificadores presentes fueron:

```text
ITEM_00 ITEM_01 ITEM_02 ITEM_03 ITEM_04 ITEM_05 ITEM_06 ITEM_07 ITEM_08
ITEM_0A ITEM_0B ITEM_0C ITEM_0D ITEM_0E ITEM_0F ITEM_10
ITEM_14 ITEM_15 ITEM_16 ITEM_17
ITEM_20 ITEM_21 ITEM_22 ITEM_23 ITEM_24 ITEM_25 ITEM_26 ITEM_27
ITEM_29
ITEM_2B ITEM_2C ITEM_2D ITEM_2E ITEM_2F ITEM_30 ITEM_31
ITEM_34 ITEM_35 ITEM_36 ITEM_37
ITEM_40 ITEM_41 ITEM_42 ITEM_43 ITEM_44 ITEM_45 ITEM_46 ITEM_47 ITEM_48 ITEM_49 ITEM_4A ITEM_4B
```

No se debe inferir el significado visual de los IDs solamente por su nombre. Tampoco se debe asumir que todos los objetos posibles están incluidos en esta familia.

**Familias con varios HMD y texturas:**

| Carpeta | Archivo | Tamaño (bytes) |
|---|---|---:|
| `IO301_0` | `A.HMD` | 12,824 |
| `IO301_0` | `B.HMD` | 78,416 |
| `IO301_1` | `A.HMD` | 11,828 |
| `IO301_1` | `B.HMD` | 77,420 |
| `IO301_2` | `A.HMD` | 12,312 |
| `IO301_2` | `B.HMD` | 77,904 |
| `KENK206` | `A.HMD` | 12,288 |
| `KENK206` | `B.HMD` | 78,928 |
| `SIVY208` | `A.HMD` | 11,152 |
| `SIVY208` | `B.HMD` | 44,064 |
| `VINC700` | `A.HMD` | 15,804 |
| `VINC700` | `B.HMD` | 82,444 |

TIM asociados observados:

| Carpeta | TIM | Tamaño (bytes) |
|---|---|---:|
| `IO301_0` | `IO301_0.TIM` | 65,556 |
| `IO301_0` | `EM2603.TIM` / `EM2604.TIM` | 32,788 cada uno |
| `IO301_1` | `IO301_1.TIM` | 65,556 |
| `IO301_1` | `EM2603.TIM` / `EM2604.TIM` | 32,788 cada uno |
| `IO301_2` | `IO301_2.TIM` | 65,556 |
| `IO301_2` | `EM2603.TIM` / `EM2604.TIM` | 32,788 cada uno |
| `KENK206` | `KENK206.TIM` | 66,592 |
| `KENK206` | `EM1600.TIM` / `EM1601.TIM` | 33,312 cada uno |
| `SIVY208` | `SIVY208.TIM` | 32,960 |
| `SIVY208` | `EM00_T.TIM` / `EM01_T.TIM` | 16,448 cada uno |
| `VINC700` | `VINC700.TIM` | 66,592 |
| `VINC700` | `SIN01.TIM` / `SIN11.TIM` | 33,312 cada uno |

En varios de estos directorios también existe una subcarpeta `TIM` con copias de los mismos TIM. Antes de procesarlas como recursos diferentes hay que comparar contenido/hash y conservar la ruta original en el inventario. No eliminar duplicados sólo por nombre.

### 3.2. Recursos auxiliares de texto en `item`

El inventario de extensiones geométricas encontró además estos archivos en grupos como `IO301_0`, `KENK206`, `SIVY208` y `VINC700`:

- `.PLY`
- `.MAT`
- `.RSD`

Se inspeccionaron los primeros bytes de ejemplos de `KENK206`:

| Archivo | Tamaño | Firma ASCII inicial |
|---|---:|---|
| `A.PLY` | 27,047 | `@PLY970401` |
| `A.MAT` | 11,211 | `@MAT970401` |
| `A.RSD` | 108 | `@RSD970401` |

Los tres son archivos de texto legible, no binarios opacos. El comienzo observado de `A.RSD` incluye el comentario `# include files` y referencias a `PLY` (la salida mostrada comienza con `PLY`). Esto sugiere que RSD funciona como archivo de descripción/listado de recursos, pero su gramática completa y la relación exacta entre PLY/MAT/HMD todavía no han sido documentadas. No tratar esta sugerencia como una conclusión confirmada.

**Siguiente inspección requerida:** obtener un bloque de líneas de `A.RSD`, `A.PLY` y `A.MAT` (por ejemplo, sus primeras 80–120 líneas) para identificar nombres, cantidades, vértices, caras, materiales, texturas y referencias. Esta vía textual podría facilitar la recuperación de geometría sin tener que reconstruir todo desde HMD.

## 4. Firmas HMD observadas

Se inspeccionaron 32 bytes iniciales de tres archivos:

**`ITEM_00\B.HMD` — 5,412 bytes**

```text
50 00 00 00 00 00 00 00 1C 00 00 00 03 00 00 00
20 02 00 00 25 00 00 00 00 00 00 00 01 00 00 00
```

**`IO301_0\A.HMD` — 12,824 bytes**

```text
50 00 00 00 00 00 00 00 1C 00 00 00 03 00 00 00
00 00 00 00 22 00 00 00 00 00 00 00 01 00 00 00
```

**`IO301_0\B.HMD` — 78,416 bytes**

```text
50 00 00 00 00 00 00 00 1C 00 00 00 03 00 00 00
89 0C 00 00 25 00 00 00 00 00 00 00 01 00 00 00
```

Los tres empiezan con el marcador little-endian `0x50`, compatible con la validación de cabecera HMD usada por los parsers actuales de RESPeCt. Esto no demuestra que la organización de sus bloques, directorios de primitivas, unidades o coordenadas sea la misma que la de HMD de cuartos o puertas.

**Precaución:** no elegir un parser sólo porque acepta la firma inicial. Deben comprobarse límites de secciones, conteos, referencias, índices de vértice, tipos de primitiva y superficies exportadas.

## 5. Archivos empaquetados de PCDELETE

Se localizaron estos archivos en `PCDELETE\Resource`:

| Archivo | Tamaño en PCDELETE |
|---|---:|
| `EV_OBJ.DAT` | 8,935,424 bytes |
| `ITEMDAT.DAT` | 530,432 bytes |
| `OBJ.DAT` | 6,420,480 bytes |

Primeros 32 bytes observados:

**`ITEMDAT.DAT`**

```text
40 1B 00 00 F5 02 80 00 0C 00 01 80 08 00 00 55
50 84 02 1C 00 03 03 04 04 22 04 05 85 01 25 06
```

**`OBJ.DAT`**

```text
03 00 00 00 10 00 00 00 4C 9E 00 00 FC 48 02 00
14 00 01 00 F5 10 80 00 02 00 01 0C 00 01 00 FF
```

**`EV_OBJ.DAT`**

```text
02 00 00 00 0C 00 00 00 40 58 00 00 54 43 05 11
05 00 00 80 00 00 01 00 05 00 0C 00 0A 00 0C 00
```

### 5.1. Comparación con la tabla de archivos de PS1

La tabla `port/src/disc_ids.h` de RESPeCt registra estos tamaños:

| Archivo | Tamaño PCDELETE | Tamaño en `disc_ids.h` | Diferencia |
|---|---:|---:|---:|
| `OBJ.DAT` | 6,420,480 | 6,420,480 | 0 |
| `EV_OBJ.DAT` | 8,935,424 | 9,003,008 | -67,584 |
| `ITEMDAT.DAT` | 530,432 | 565,248 | -34,816 |

Sólo `OBJ.DAT` coincide en tamaño. Los tamaños diferentes de `EV_OBJ.DAT` e `ITEMDAT.DAT` son una señal de que no se deben aplicar directamente a los archivos de PC los offsets y CRC de tablas construidas para la imagen de PS1.

El comienzo de `OBJ.DAT` sí coincide con la condición inicial del desempaquetador existente para reconocer un bloque comprimido dividido: primer entero little-endian igual a `3`, segundo entero igual a `16`. Esto es únicamente una coincidencia estructural prometedora; no prueba que las tablas de sectores de PS1 sean válidas para los DAT de PC.

Los encabezados de `ITEMDAT.DAT` y `EV_OBJ.DAT` son diferentes de esa firma inicial. Su formato de contenedor debe determinarse con inspección adicional y límites/CRC verificables.

### 5.2. `TEST.BIN` encontrado fuera de PCDELETE

Se encontró un archivo:

```text
H:\Games\Resident Evil Survivor\extract\Events\TEST.BIN
Tamaño: 359,728 bytes
```

Ese tamaño coincide con la entrada de `TEST.BIN` en `disc_ids.h`. Sin embargo, está en `extract\Events`, no dentro de `PCDELETE`, y no se ha comparado su hash/contenido con una imagen de disco conocida. No debe tratarse automáticamente como la tabla de bloques correspondiente a los DAT instalados en PCDELETE.

## 6. Lo que ya existe en RESPeCt y sus límites

Las siguientes herramientas y tablas fueron inspeccionadas en la rama `feature/pc-stage-exporter-v3-exact-v2`.

### 6.1. Tabla de recursos empaquetados

`port/src/mods/tables/modfs_pack.h` relaciona rutas PC con bloques dentro de `ITEMDAT.DAT`, `OBJ.DAT` y `EV_OBJ.DAT`. Entre las entradas verificadas en la tabla aparecen:

- `ITEM/IO301_0/A.HMD`: `ITEMDAT.DAT`, bloque 90, parte -1, offset 12, tamaño 12,824, CRC `6E7CD64F`.
- `ITEM/IO301_1/A.HMD`: bloque 91, offset 12, tamaño 11,828, CRC `ADC95950`.
- `ITEM/IO301_2/A.HMD`: bloque 92, offset 12, tamaño 12,312, CRC `44C46CCC`.
- `ITEM/KENK206/A.HMD`: bloque 94, offset 12, tamaño 12,288, CRC `24B9BC3A`.
- `ITEM/SIVY208/A.HMD`: bloque 95, offset 12, tamaño 11,152, CRC `0C8FA19F`.
- `ITEM/VINC700/A.HMD`: bloque 93, offset 12, tamaño 15,804, CRC `9E8D6273`.
- `RESOURCE/ITEM_00/A.HMD`: `ITEMDAT.DAT`, bloque 0, offset 12, tamaño 2,164, CRC `91F22282`.
- También aparecen rutas `PEOPLE/VIC700/A.HMD`, `RESOURCE/VINC700/A.HMD` y varios TIM dentro de `ITEMDAT.DAT`, `OBJ.DAT` y `EV_OBJ.DAT`.

Estas entradas demuestran que la tabla conoce recursos empacados y rutas PC. No demuestran que los offsets/sectores de la edición PS1 se puedan aplicar sin más a los archivos de PCDELETE.

### 6.2. Extractor genérico de archivos del disco

`tools/extract_disc_assets.py` concatena la implementación de `tools/extract_disc_assets_impl/part*.pyfrag`. La documentación correspondiente es `tools/DISC_ASSET_EXTRACTION.md`.

El extractor actual:

- Está pensado para un directorio completo de disco PS1 ya extraído, con archivos raíz y carpetas `B/`, `M/`, `X/`.
- Lee `disc_ids.h`, `modfs_pc.h`, `modfs_bmp.h` y `modfs_pack.h`.
- Para los DAT empaquetados utiliza offsets de tablas en `TEST.BIN` y los valores `ARCHIVE_TABLES` compilados en el script.
- Implementa desempaquetado LZSS y extracción de recursos registrados con validación CRC.
- Convierte TIM a PNG y extrae imágenes HMD reconocidas.
- **No convierte geometría HMD a OBJ** ni decodifica la animación de puertas.

Por tanto, sirve como referencia de LZSS, lectura de tablas, CRC y TIM, pero no se debe ejecutar directamente contra `PCDELETE` suponiendo que los DAT de PC tienen la misma estructura o los mismos índices de bloque.

### 6.3. Exportadores HMD existentes

- `tools/export_stage_rooms.py`: parser/exportador orientado a HMD de cuartos PS1 y su directorio de grupos de primitivas. Reconoce layouts de primitivas específicos de escenarios.
- `tools/export_pc_stage_rooms_v2.py` y `tools/export_pc_stage_rooms_v3.py`: pipeline especializado en escenarios de PC. V3 llama primero a V2 y trabaja con recuperación de texturas no resueltas. No son exportadores genéricos de objetos.
- `tools/export_door_assets.py` y sus módulos relacionados: parser específico de HMD de puertas, cadenas de unidades, bloques de modelo, jerarquía de coordenadas y animaciones. Sus conceptos pueden servir de referencia, pero el parser no se debe aplicar a objetos sin comprobar primero que la estructura sea equivalente.

La documentación de puertas explica que un HMD de puerta puede contener varias piezas rígidas y tracks sincronizados. También documenta una política fail-closed ante primitivas dibujables no decodificadas. Ese principio de no inventar geometría ni UV debe mantenerse en el nuevo exportador.

## 7. Conclusiones confirmadas y cuestiones abiertas

### Hechos confirmados

1. PCDELETE contiene HMD sueltos en `item`, `people`, `DOORNEW`, `effect` y `stage`.
2. El filtro de extensiones `.HMD/.HM/.MAT/.PLY/.RSD` devolvió 947 archivos.
3. `item` incluye 52 HMD `ITEM_XX/B.HMD`, además de grupos con HMD A/B, TIM y archivos PLY/MAT/RSD.
4. Los HMD de muestra empiezan por la firma little-endian `0x50`.
5. Los archivos PLY/MAT/RSD de muestra son texto con firmas `@PLY970401`, `@MAT970401` y `@RSD970401`.
6. Los tres DAT están presentes en `PCDELETE\Resource`.
7. Los tamaños de `EV_OBJ.DAT` e `ITEMDAT.DAT` difieren de los registrados para la imagen PS1 en `disc_ids.h`.
8. `modfs_pack.h` contiene mapeos de recursos dentro de los archivos empaquetados.
9. Las herramientas actuales de extracción de disco/escenarios/puertas no ofrecen por sí solas un exportador universal de objetos PC.

### No confirmado todavía

- Si `A.HMD` y `B.HMD` son partes de un mismo modelo, variantes, modelos separados o recursos con papeles distintos.
- Si los HMD de `ITEM_XX` contienen toda la geometría del objeto o dependen de datos externos.
- La semántica exacta de los archivos PLY/MAT/RSD y si son una fuente de geometría/materiales independiente del HMD.
- La estructura interna real de los DAT de PC y cómo se relacionan sus bloques con los índices de `modfs_pack.h`.
- La correspondencia entre cada ID de objeto y su nombre/identidad visual en el juego.
- Si cada HMD conserva jerarquía/animación o si es estrictamente estático.

## 8. Siguientes pasos de investigación

1. **Inspeccionar texto PLY/MAT/RSD:** extraer las primeras 80–120 líneas de `KENK206\A.PLY`, `A.MAT` y `A.RSD`; repetir con un segundo grupo para validar que el formato es consistente.
2. **Inventariar el contenido textual completo:** identificar nombres de archivos referenciados y resolver rutas relativas sin asumir convenciones.
3. **Comparar HMD A/B:** analizar headers, tablas de punteros, secciones, bloques/unidades, descriptores de primitivas, conteos y referencias de vértices de muestras pequeñas y grandes.
4. **Probar el parser contra casos independientes:** como mínimo `ITEM_00\B.HMD`, `IO301_0\A.HMD`, `IO301_0\B.HMD` y los HMD de `KENK206`, sin modificar exportadores V2/V3.
5. **Inspeccionar DAT de PC por separado:** identificar tablas de bloques/offsets directamente en archivos PC; validar cualquier extracción por límites, tamaños y CRC/hash. No reutilizar la tabla PS1 sólo por coincidencia de tamaño o firma.
6. **Relacionar texturas:** determinar cuáles están embebidas en HMD, cuáles son TIM externos y cuáles se recuperan de DAT; comparar copias TIM duplicadas mediante hash.
7. **Sólo después implementar** una herramienta separada para objetos, con inventario/diagnóstico primero y exportación OBJ/MTL/PNG en una etapa posterior.

## 9. Comandos PowerShell útiles reproducidos

Se comprobó que el terminal del usuario puede recibir los comandos como una sola línea con punto y coma y tuberías explícitas.

### Archivos geométricos por carpeta y ruta completa

```powershell
$root = "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA"; $f = Get-ChildItem $root -Recurse -File -ErrorAction SilentlyContinue | Where-Object { $_.Extension -match '^\.(HMD|HM|MAT|PLY|RSD)$' }; $f | Group-Object { ($_.FullName.Substring($root.Length).TrimStart('\') -split '\\')[0] } | Sort-Object Name | ForEach-Object { "{0,-20} {1,6} archivos" -f $_.Name,$_.Count }; ""; $f | Select-Object FullName,Length | Format-Table -AutoSize
```

### Localizar DAT

```powershell
Get-ChildItem "H:\Games\Resident Evil Survivor\PCDELETE" -Recurse -File -ErrorAction SilentlyContinue | Where-Object { $_.Name -match '^(ITEMDAT|OBJ|EV_OBJ)\.DAT$' } | Select-Object FullName, Length | Format-Table -AutoSize
```

### Inspeccionar firmas de archivos

```powershell
$root="H:\Games\Resident Evil Survivor"; $samples=@("$root\PCDELETE\PSX_DATA\item\ITEM_00\B.HMD","$root\PCDELETE\PSX_DATA\item\IO301_0\A.HMD","$root\PCDELETE\PSX_DATA\item\IO301_0\B.HMD","$root\PCDELETE\PSX_DATA\item\KENK206\A.PLY","$root\PCDELETE\PSX_DATA\item\KENK206\A.MAT","$root\PCDELETE\PSX_DATA\item\KENK206\A.RSD","$root\PCDELETE\Resource\ITEMDAT.DAT","$root\PCDELETE\Resource\OBJ.DAT","$root\PCDELETE\Resource\EV_OBJ.DAT"); foreach($p in $samples){if(Test-Path $p){$fs=[IO.File]::OpenRead($p);$b=New-Object byte[] 32;$n=$fs.Read($b,0,32);$fs.Dispose();$hex=($b[0..($n-1)]|ForEach-Object{$_.ToString('X2')})-join ' '; "{0}`t{1}`t{2}" -f $p,(Get-Item $p).Length,$hex}}
```

---

## 10. Referencias del repositorio

- `port/src/mods/tables/modfs_pack.h` — mapeos de recursos empaquetados.
- `port/src/disc_ids.h` — inventario/tamaños de archivos de la edición de PS1.
- `tools/DISC_ASSET_EXTRACTION.md` — alcance y limitaciones del extractor del disco.
- `tools/extract_disc_assets.py` y `tools/extract_disc_assets_impl/` — desempaquetado LZSS, extracción de tablas y TIM.
- `tools/PC_STAGE_EXPORTER_V3.md` — política V2-first y recuperación de texturas de escenarios PC.
- `tools/DOOR_EXPORTER.md` — estructura de HMD de puertas, bloques de modelo y animación.

Este documento es una libreta de investigación basada en el inventario local proporcionado. No representa todavía una validación de formatos ni una afirmación de que los recursos empaquetados de PC y PS1 sean intercambiables.
