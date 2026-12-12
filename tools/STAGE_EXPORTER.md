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

The root scan follows archive names in `modfs_pc.h`, prefers exact relative paths (such as `B/STGBGD.BIN`), and falls back to a basename only when it is unique. Extracted segments are checked against their table CRC32 values. It scans only plausible loose texture resources: TIM-named files anywhere on the disc, plus BIN/TIM/HMD sidecars inside a `STAGExx` tree. Indexed `STGBG*.BIN` archives are not scanned a second time; their room and stage resources are taken from the verified offsets in `modfs_pc.h`. TIM signatures are searched at byte offsets (not only 4-byte boundaries), and concatenated TIM blocks are enumerated. Candidates are accepted only after validating complete block sizes, VRAM rectangles, pixel payloads and CLUT data. Loose resources are assigned to their exact `STAGExx/room` folder when path information exists, to the stage when only a stage folder exists, or to the global fallback only for root-level TIM-named banks such as BIGTIM/TITTIM/TYPE_TIM. With `--room`, sidecars from other stages and sibling rooms are not read. `disc_scan_report.json` records the eligible resource files inspected and recognition/read failures.

To export only one room:

```sh
python3 tools/export_stage_rooms.py /path/to/STGBG7.BIN --room 0700 --output ./stage_export
```

Each exported room contains:

- geometry/Room_<room>_textured.obj
- geometry/Room_<room>_geometry.obj
- geometry/Room_<room>.mtl
- textures/<source-name>/tex_XX.png only for image entries and palette rows referenced by that room's polygons
- raw_hmd/ with the unmodified A/B source HMD segments
- raw_resources/ with recognized external texture-bearing room resources
- manifest.json with CRC, geometry, texture and skipped-group information; `textures.candidate_image_inventory` lists every parsed image entry (source, index, bpp, VRAM rectangle and CLUT rectangle), including entries that no polygon currently uses

The default transform rotates geometry 180 degrees around X: (x,y,z) -> (x,-y,-z). The default face direction is inward; use --face-direction outward only when outward-facing geometry is required.

## Geometry rules

- Stage-room HMDs are decoded only with the room-level group-directory formats FT4 (0x51), GT4 (0x55), GT3 (0x4D) and FT3 (0x49). Door model-unit descriptor IDs such as F3L/F4L/FT4L/GT4L and DIV formats belong to a separate descriptor namespace and are not accepted by the room directory scanner. The door exporter uses its own expanded map.
- Quads are split over the shared corner-1/corner-2 diagonal. With HMD corner order q0,q1,q2,q3, the outward pair is q0,q1,q2 and q1,q3,q2. For the common HMD vertex list [0,1,3,2], this yields source-vertex triangles [0,1,3] and [1,2,3].
- The default inward setting reverses the winding of every generated triangle, including native triangles; UV corners follow their original vertices.
- Texture lookup is room-wide across sibling A/B HMD files, that room's resources, stage-shared resources, and correctly scoped disc-scan sources. Standard TIM files, count/offset TIM.BIN banks, concatenated TIM blocks and TIMs embedded at unaligned byte offsets are decoded into image entries and participate in the same CLUT/TPAGE/UV lookup. A texture is assigned only when exactly one image satisfies the complete CLUT, pixel-depth, TPAGE and UV-rectangle constraints. Multiple matching images are reported as ambiguous; the resolver no longer picks the smallest image by area or silently hides a local ambiguity with a fallback bank. Candidate owners and image rectangles are included in the unresolved reason in `manifest.json`. The exporter writes only image entries and CLUT palette rows actually referenced by resolved polygons in that room; unused entries in a shared bank are not copied into every room's texture folder. On re-export, it removes only stale PNG files matching its own `tex_<index>[_pal_<row>].png` naming pattern and preserves unrelated user files. Raw external resource files are preserved only when a room polygon actually uses them.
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
