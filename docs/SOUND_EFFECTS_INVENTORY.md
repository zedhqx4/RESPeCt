# RESPeCt — inventario de audio y efectos

Rama consultada: `fix/blender-door-rig-v1.1.1`  
HEAD consultado: `050c69a2b897e8d5ca6574be27e1dee763ce60e6`

## Resumen de efectos que ya tienen una ruta identificada

Las tablas actuales contienen **790 referencias PC** sin rutas duplicadas por nombre. Representan **546 pares distintos banco/onda**; no equivalen necesariamente a 546 audios distintos porque una misma muestra VAG puede estar copiada en varios bancos.

| Familia | Referencias | Dónde está en el PC | Dónde apunta en PS1 |
|---|---:|---|---|
| Enemigos | 194 | `WAV/ENEMY/<tipo>/SND-NNN.WAV` | Bancos de enemigos, región 20–42; determinados mediante `TEST.BIN` |
| Puertas | 248 | `WAV/DOOR/XY-n.WAV` | Bloque `0x3C + XY` de `NOISE.BIN` |
| Pasos | 310 | `WAV/FOOT/NNN-fL.WAV` y `-fR.WAV` | Bloque `0x10E + stage_bank[stage] + room`, waveform `f` |
| Armas | 28 | `WAV/WEAP/<arma>-<acción>.WAV` | Bloque `weapon_id + 1`; el sonido depende de la acción |
| Llaves/menús | 9 | `WAV/KEY1/KEY-NNN.WAV` | Bloque 0, waveform `NNN` |
| Evento identificado | 1 | `WAV/EVENT/080-E0.WAV` | Bloque 365, waveform 2 |

**Importante:** los pasos L/R son aliases de evento del PC; en PS1 ambos pies usan el sonido del piso. En armas, `ATTACK`, `NO`, `BACK` y `RELOAD` son eventos distintos; las variantes de color del lanzagranadas apuntan al mismo sonido de disparo. La tabla CSV conserva las rutas originales y el destino exacto en `NOISE.BIN`.

Los 45 registros de `modfs_pc_sfx.h` son coincidencias directas entre WAVs sueltos del PC y muestras PS1. Los 745 registros de `modfs_pc_sfx_events.h` se resuelven siguiendo el evento del juego que los reproduce. No son el mismo tipo de evidencia.

## Dónde están los datos en los archivos del disco

### `NOISE.BIN` — fuente principal de efectos

El archivo es un conjunto de bancos VAB/SPU. Cada bloque contiene la cabecera VAB, programas/tonos y una tabla de tamaños; las muestras ADPCM VAG están agrupadas al final del bloque. El código también identifica secuencias musicales dentro de esos bancos.

- Tamaño del `NOISE.BIN` nativo PS1/USA que espera el extractor de footsteps: **16,625,664 bytes**.
- El perfil del `NOISE.BIN` de PC guardado por RESPeCt tiene **16,355,328 bytes**; no deben confundirse los dos layouts.
- Waveform-level catalog: [`tools/NOISE_WAVEFORM_INVENTORY.csv`](../tools/NOISE_WAVEFORM_INVENTORY.csv) lists every one of the **1693 waveform slots** by block and 1-based waveform index, and marks whether one of the current PC SFX tables references it.
- Current SFX mapping tables reference **546 exact block/waveform pairs**; **1147 slots** do not appear in those two tables. This does **not** mean 1147 unexplained SFX: 568 belong to BGM sound-set banks, 44 belong to the six still-unclassified blocks, and the remaining 535 are slots in known SFX bank families that have no direct PC WAV route in these tables. A not-named slot may still contain a copy of a sample stored in another bank.

| Bank family | Waveform slots | Pairs referenced by current SFX tables |
|---|---:|---:|
| Keys/menus | 12 | 9 |
| Weapons | 65 | 25 |
| Enemies | 150 | 110 |
| Doors | 346 | 248 |
| BGM sound sets | 568 | 0 (not an SFX mapping family) |
| Room sound sets / footsteps | 508 | 154 |
| Unclassified blocks 16–19 and 266–267 | 44 | 0 |
- La tabla actual registra **376 bloques presentes**, IDs 0–411, con **1693 slots de waveform** sumados entre bancos. Esos slots incluyen muestras repetidas entre bancos.
- IDs sin entrada en el catálogo actual, dentro de 0–411: 10, 11, 12, 13, 14, 15, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 216, 217, 218, 225, 226, 227, 228, 229, 268, 269, 320, 331, 382.
- Hay seis bloques presentes fuera de las familias que las tablas de ruta clasifican: 16–19 y 266–267. El inventario los deja deliberadamente como pendientes de investigación.

### `KERNEL.BIN` — directorio de bancos

El código lee en `KERNEL.BIN` la tabla de offsets de `NOISE.BIN`, asociada a la dirección PS1 `0x80058D2C`. Sin esta tabla no se pueden separar correctamente los bloques del archivo binario.

### `TEST.BIN` — relación entre eventos y bancos

Las herramientas de mapeo consultan aquí:
- La tabla de bancos por tipo de enemigo, desde la región `0x800A22BC` (el bloque de sonido se calcula con el desplazamiento usado por el juego).
- La tabla de bancos base por escenario, en `0x800A2364`, usada para ubicar los footsteps de cada cuarto.

Los sonidos de armas, puertas, llaves y pasos también requieren respetar las fórmulas de evento que documenta `tools/mod_tables/mod_sfxevents.py`.

## Bancos por familia (según las fórmulas/catálogos actuales)

| Bloques | Uso conocido |
|---|---|
| 0 | Llaves y menús |
| 1–9 | Armas |
| 16–19 | Presentes, pero sin familia confirmada en las tablas de ruta actuales |
| 20–42 | Bancos de enemigos |
| 60–224 | Bancos de puertas (`0x3C + door_scene_id`) |
| 230–265 | Bancos de sound sets / secuencias BGM (`0xE6 + set`) |
| 266–267 | Presentes, pero sin familia confirmada |
| 270–411 | Bancos de sonido de cuartos; incluyen los sonidos de piso/pasos |

Estos rangos indican el uso sustentado por las tablas y comentarios del código; no implican que cada ID del rango tenga necesariamente una entrada de sonido válida.

## Lo que todavía no está mapeado por evento

El comentario de `tools/mod_tables/mod_sfxevents.py` señala expresamente que **los sonidos de ítems y los eventos de cuarto no están enrutados todavía**: el PS1 los reproduce desde código que aún no se ha seguido. La coincidencia directa de `WAV/EVENT/080-E0.WAV` con block 365/waveform 2 no resuelve toda esa familia.

El comparador `tools/mod_tables/mod_sfxnames.py` inspecciona WAVs sueltos tanto bajo `WAV/` como bajo `ITEM/WAV/`, y excluye las voces/streams y BGM. Sin el árbol original completo `PSX_DATA` del PC no se puede asegurar cuántos WAVs de ítems/eventos faltan por clasificar. **Los 790 registros son el inventario de rutas reconocidas por las dos tablas, no un conteo total certificado de todos los archivos WAV de la edición PC.**

## Audio que no es SFX discreto

| Grupo | Cantidad en tabla | Ubicación / destino |
|---|---:|---|
| BGM | 42 referencias; 36 nombres PC | WAVs `BGM/` asociados a secuencias de sound sets en bloques 230–265 de `NOISE.BIN` |
| XA/STR | 114 canales; 29 streams | `X/*.STR`; la tabla asocia cada WAV PC con un stream y un canal. Incluye `X/BGM_32.STR` y streams de escenas `VC/VC2` |

Los canales XA/STR son audio transmitido (por ejemplo audio de escenas/voz), no muestras de efectos VAG independientes. La música BGM y los canales XA conviene mantenerlos como tareas separadas.

## Próximo paso recomendado

La forma más completa de no perder efectos sin nombre es **volcar todos los VAG de todos los bloques de `NOISE.BIN`**, no limitarse a las 790 rutas. La rutina de extracción ya presente en `port/src/mods/modfs_extract.inc` recorre los bancos, escribe cada waveform distinta una sola vez bajo `NOISE/NNN/NN.wav` y también extrae las secuencias musicales como `musicN.seq`. Después se puede cruzar ese volcado contra `SOUND_EFFECTS_INVENTORY.csv` y escuchar los WAVs que queden sin categoría.

Para segmentar el `NOISE.BIN` nativo se necesita su `KERNEL.BIN` correspondiente. Para recuperar el significado de enemigos y pasos se necesita además `TEST.BIN`. Para cerrar los pendientes de ítems/eventos hace falta rastrear las llamadas de sonido en el código PS1 y contrastarlas con el árbol `PSX_DATA` original del PC.

## Fuentes del repositorio

- `port/src/mods/tables/modfs_pc_sfx.h`
- `port/src/mods/tables/modfs_pc_sfx_events.h`
- `port/src/mods/tables/modfs_pc_noise.h`
- `port/src/mods/tables/modfs_pc_bgm.h`
- `port/src/mods/tables/modfs_wav.h`
- `tools/mod_tables/mod_sfxnames.py`
- `tools/mod_tables/mod_sfxevents.py`
- `port/src/mods/modfs_sound.inc`
- `port/src/mods/modfs_extract.inc`
