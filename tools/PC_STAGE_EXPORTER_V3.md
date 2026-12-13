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

1. Complete the unchanged V2 export for every discovered room. No retry or
   recovery runs inside the room-export loop.
2. Write `V2_UNRESOLVED_ROOMS.txt` and
   `V2_UNRESOLVED_POLYGONS.csv`. The latter records raw PS1 UV bytes, page-
   normalized UVs, CLUT, TPAGE, model and polygon identity.
3. Create a separate `v3_recovery/` workspace only for rooms with unresolved
   textured polygons. The original V2 OBJ, MTL, PNGs and manifest are not
   patched.
4. Rebuild external TIM/HMD-image upload banks as VRAM in source order. A
   complete PS1 TPAGE is 256x256 texels; its physical VRAM word width depends
   on 4/8/16-bpp packing (64/128/256 words). Split image/CLUT blocks can thus
   contribute to the same page.
5. Run one global second pass over only the polygons recorded as unresolved
   by V2. Already-resolved V2 polygons never enter this pass.
6. Preserve repeatable UVs. A UV coordinate outside the candidate image's
   normalized 0..1 tile is not rejected; normalized UVs remain unbounded and
   pixel-equivalence sampling uses repeat addressing (modulo image width and
   height). The PS1 polygon's raw U/V bytes remain in the unresolved report.
7. Compare decoded RGBA pixels over the polygon UV footprint. If matching
   candidates disagree, keep the polygon unresolved rather than guessing.
8. Keep verified loose textures loose; reconstructed multi-upload VRAM pages
   stay atlases. Recovered materials and PNGs are written only under the
   separate recovery workspace.

A run is complete only when all discovered rooms export and the final catalog
contains zero unresolved textured polygons. Otherwise V3 returns exit code 2
and records exactly which polygons remain pending and which texture records
were considered.

## Persistent texture and correspondence tables

The canonical table is `pc_texture_catalog.sqlite3`. It contains:

- `texture_records`: one record per loose source image or V2-reconstructed page,
  including source file, owner, image index, VRAM rectangle, BPP, CLUT, payload
  reference and image hash.
- `atlas_uploads`: ordered HMD/TIM image and CLUT upload records used to
  reconstruct each V2 or V3 external-bank atlas, including byte offsets and
  upload order.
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
