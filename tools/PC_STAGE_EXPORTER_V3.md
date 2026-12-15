# PC Stage Exporter V3 — V2 first, unresolved-only recovery

V3 is built on the uploaded, known-good V2 source at commit
`235845f5ec8a7823c1795c52fc8d4a72353f2df1`.

## First pass: call V2, do not imitate it

For each selected room, V3 calls the original
`export_pc_stage_rooms_v2.export_pc_room()` directly. That means V2 remains
responsible for all first-pass parsing, image discovery, loose texture matching,
per-HMD VRAM reconstruction, page/CLUT creation, alpha decoding, material
naming, OBJ/MTL generation, texture folder layout and PNG filenames.

The first-pass files keep V2's names and structure:

- `STAGExx/ROOM/geometry/Room_ROOM_textured.obj`
- `STAGExx/ROOM/geometry/Room_ROOM_geometry.obj`
- `STAGExx/ROOM/geometry/Room_ROOM.mtl`
- `STAGExx/ROOM/textures/<V2 owner stem>/tex_XX.png`
- `STAGExx/ROOM/textures/<V2 owner stem>/tex_XX_pal_YY.png`
- `STAGExx/ROOM/texture_resolution_audit.json`
- `STAGExx/ROOM/manifest.json`

V3 does not rerun resolution or rewrite any polygon that V2 resolved. Its
recovery ledger only accepts polygons whose original V2 material assignment
was unresolved.

## Recovery order

1. After V2 has completed and written a room, register every individual loose
   image entry from its geometry HMDs and room TIM/HMD sidecar resources, plus
   every reconstructed `VRAM page` source created by V2.
2. Try only unresolved polygons against the accumulated texture catalog for
   that stage. The matching test calls V2's own
   `pc_stage_shared.resolve_polygon_texture()` for each individual image/page
   record, so TPAGE, CLUT and the complete polygon UV coordinates must fit.
3. Once all selected rooms/stages have completed their V2 first pass, make one
   final pass for all remaining polygons against the entire catalog from all
   processed stages.
4. Compare decoded RGBA pixels only over the polygon's UV footprint. If all
   matching candidates render the same texels for that face, select one. If
   they disagree or cannot be proven equivalent, leave that polygon unresolved.
5. When an equivalent loose image exists, keep it as a loose image. Do not
   convert it to an atlas. A V2 atlas remains an atlas only when the selected
   source is an atlas.
6. Export any recovered image using V2's owner-derived texture folder, image
   index filename, palette-row suffix and material name. Patch only the
   unresolved face's material and UV records; keep successful V2 face/material
   assignments intact.

A run is complete only when all discovered rooms export and the final catalog
contains zero unresolved textured polygons. Otherwise V3 returns exit code 2
and records exactly which polygons remain pending and which texture records
were considered.

## Persistent texture and correspondence tables

The canonical table is `pc_texture_catalog.sqlite3`. It contains:

- `texture_records`: one record per loose source image or V2-reconstructed page,
  including source file, owner, image index, VRAM rectangle, BPP, CLUT, payload
  reference and image hash.
- `atlas_uploads`: ordered HMD image/CLUT upload records used to reconstruct
  each V2 atlas, including original byte offsets and overlap order.
- `texture_exports`: V2 first-pass and V3-recovered PNG paths and hashes for
  each room/palette row.
- `polygon_results`: the V2 first-pass decision for every polygon, selected
  texture record, recovery result, donor location, normalized UVs and candidate
  audit. V2-resolved and non-textured polygon rows are protected from updates.
- `catalog_events`: room registration and recovery history.

V3 also writes UTF-8 CSV tables beside the database:

- `texture_catalog.csv`: all loose images and atlas records.
- `texture_correspondence.csv`: polygon-to-texture assignment, including
  unresolved records and candidate audit.
- `atlas_assembly.csv`: the upload list and page/CLUT construction details for
  every atlas.

## Run

```bat
py tools\export_pc_stage_rooms_v3.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc_v3"
```

Optional filters `--stage 10` or `--room 1002` restrict which rooms are run.
Use a fresh output directory for a new extraction; V3 refuses to overwrite
existing room output or an existing catalog.

V2 files remain unchanged. V3 imports and calls the V2 exporter instead of
maintaining a parallel implementation of its first-pass pipeline.
