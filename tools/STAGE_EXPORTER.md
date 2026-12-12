# PS1 stage-room exporter

tools/export_stage_rooms.py exports static room meshes and texture images from PS1 B/STGBG*.BIN stage archives. It reads segment offsets and CRC32 values from port/src/mods/tables/modfs_pc.h. The table includes room-scoped and stage-shared resources such as external TIM.BIN banks, alongside HMD files; no PC-version data is needed.

## Requirements

- Python 3.9 or newer
- No third-party Python packages
- A legally obtained USA Resident Evil Survivor PS1 disc image (SLUS-01087), from which you extract the relevant B/STGBG*.BIN file

## Usage

From the repository root, export every room represented in an archive:

```sh
python3 tools/export_stage_rooms.py /path/to/STGBG7.BIN --output ./stage_export
```

To let the exporter locate all stage archives under a mounted or extracted PS1 CD root (for example D:\\), run:

```sh
python3 tools/export_stage_rooms.py --disc-root "D:\\"
```

The root scan follows archive names in `modfs_pc.h`, prefers exact relative paths (such as `B/STGBGD.BIN`), and falls back to a basename only when it is unique. Extracted segments are checked against their table CRC32 values. It also inspects other `.BIN` files for valid TIM offset tables and files whose names contain `TIM` for embedded TIM data. Stage-shared banks are made available to all rooms in that stage. A file is not accepted as a texture merely because its extension is `.BIN`.

To export only one room:

```sh
python3 tools/export_stage_rooms.py /path/to/STGBG7.BIN --room 0700 --output ./stage_export
```

Each exported room contains:

- geometry/Room_<room>_textured.obj
- geometry/Room_<room>_geometry.obj
- geometry/Room_<room>.mtl
- textures/<source-name>/tex_XX.png from both HMD-embedded images and external TIM banks
- raw_hmd/ with the unmodified A/B source HMD segments
- raw_resources/ with recognized external texture-bearing room resources
- manifest.json with CRC, geometry, texture and skipped-group information

The default transform rotates geometry 180 degrees around X: (x,y,z) -> (x,-y,-z). The default face direction is inward; use --face-direction outward only when outward-facing geometry is required.

## Geometry rules

- FT4, GT4, FT3 and GT3 polygon records are decoded from their HMD primitive blocks.
- Quads are split over the shared corner-1/corner-2 diagonal. With HMD corner order q0,q1,q2,q3, the outward pair is q0,q1,q2 and q1,q3,q2. For the common HMD vertex list [0,1,3,2], this yields source-vertex triangles [0,1,3] and [1,2,3].
- The default inward setting reverses the winding of every generated triangle, including native triangles; UV corners follow their original vertices.
- Texture lookup is room-wide across sibling A/B HMD files, room resources, and stage-shared resources. Standard TIM files and count/offset TIM.BIN banks are decoded into image entries and participate in the same CLUT/TPAGE/UV lookup. Disc-root mode can also discover TIM images in other BINs and TIM-named files.
- A TIM.BIN bank may contain a count followed by offsets to individual standard PS1 TIM images; offsets, block dimensions, pixel payloads, CLUT dimensions, and archive segment CRCs are validated before use.

## Known fidelity limits

The exporter preserves static geometry, per-corner UVs, CLUT/TPAGE texture association and transparent zero-colour texels. It does not yet reconstruct Gouraud vertex colours, PS1 semi-transparency/STP blend modes, lighting, fog, animated textures, or camera transforms. Unknown non-mesh HMD group types are listed in the manifest and skipped rather than guessed. Non-TIM proprietary banks that do not expose standard TIM images remain inventory candidates rather than being decoded speculatively.

## Missing or unresolved textures

Texture lookup is non-fatal to geometry export. If a polygon's CLUT/TPAGE/UV tuple cannot be matched to an image entry in the room's A/B HMDs, the exporter still writes both OBJ files. That polygon is emitted without UV references and uses a neutral fallback material; its original texture coordinates and lookup failure are recorded in `manifest.json` under `textures.unresolved_polygons`.

This keeps valid room geometry available for Blender/Unreal work without claiming that the texture has been reconstructed. The unresolved records are diagnostic evidence for improving the HMD image parser or texture mapping. They must not be treated as proof that the original polygon is untextured.

## Validation

The exporter and its asset-independent tests were checked against all five rooms in STGBG7.BIN (0700-0704). Run the tests with:

```sh
python3 tools/tests/stage_exporter_test.py
```
