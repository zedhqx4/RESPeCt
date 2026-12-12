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

To let the exporter locate all stage archives under a mounted or extracted PS1 CD root (for example D:/), run:

```sh
python3 tools/export_stage_rooms.py --disc-root "D:/"
```

The root scan follows archive names in `modfs_pc.h`, prefers exact relative paths (such as `B/STGBGD.BIN`), and falls back to a basename only when it is unique. Extracted segments are checked against their table CRC32 values. It then scans the contents of every file under the disc root, regardless of extension or filename, for standard PS1 TIM blocks and HMD image primitives. TIM signatures are searched at byte offsets (not only 4-byte boundaries), and concatenated TIM blocks are enumerated. Candidates are accepted only after validating the complete block sizes, VRAM rectangles, pixel payloads and CLUT data. Recognized resources are scoped to a `STAGExx` directory when available; only resources with no stage hint are treated as global fallback sources. A full `disc_scan_report.json` records every inspected file, detected TIM signature counts, recognition status and read/parse failures.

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
- Texture lookup is room-wide across sibling A/B HMD files, room resources, stage-shared resources, and validated disc-scan sources. Standard TIM files, count/offset TIM.BIN banks, concatenated TIM blocks and TIMs embedded at unaligned byte offsets are decoded into image entries and participate in the same CLUT/TPAGE/UV lookup.
- A TIM.BIN bank may contain a count followed by offsets to individual standard PS1 TIM images; offsets, block dimensions, pixel payloads, CLUT dimensions, and archive segment CRCs are validated before use.

## Known fidelity limits

The exporter preserves static geometry, per-corner UVs, CLUT/TPAGE texture association and transparent zero-colour texels. It does not yet reconstruct Gouraud vertex colours, PS1 semi-transparency/STP blend modes, lighting, fog, animated textures, or camera transforms. Unknown non-mesh HMD group types are listed in the manifest and skipped rather than guessed. Non-TIM proprietary banks that do not expose standard TIM images remain inventory candidates rather than being decoded speculatively.

## Missing or unresolved textures

Texture lookup is non-fatal to geometry export. If a textured polygon's CLUT/TPAGE/UV tuple cannot be matched to an image entry in the room's A/B HMDs or discovered banks, the exporter still writes both OBJ files and assigns a conspicuous diagnostic material unique to that PS1 CLUT/TPAGE pair. The material name includes the decoded CLUT VRAM coordinates and raw TPAGE value (for example, `DIAG_MISSING_CLUT_560_480_TPAGE_000D`), so missing faces remain easy to isolate in Blender and can later be matched against an emulator VRAM/texture capture. The `.mtl` contains a bright placeholder colour only; it is not claimed to be the recovered source texture. The manifest records each diagnostic material, raw/decoded CLUT and TPAGE, polygon references and original UV coordinates under `textures.diagnostic_materials` and `textures.unresolved_polygons`.

Unresolved faces remain in both OBJ exports and receive separate diagnostic materials by CLUT/TPAGE instead of being merged into one generic untextured bucket. HMD primitives that genuinely contain no texture coordinates use a separate `DIAG_NON_TEXTURED_GEOMETRY` material. Neither diagnostic material type represents a recovered game texture.

## Validation

The exporter and its asset-independent tests were checked against all five rooms in STGBG7.BIN (0700-0704). Run the tests with:

```sh
python3 tools/tests/stage_exporter_test.py
```
