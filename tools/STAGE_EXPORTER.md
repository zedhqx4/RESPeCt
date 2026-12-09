# PS1 stage-room exporter

tools/export_stage_rooms.py exports static room meshes and embedded HMD images from PS1 B/STGBG*.BIN stage archives. It reads segment offsets and CRC32 values from port/src/mods/tables/modfs_pc.h; no PC-version data is needed.

## Requirements

- Python 3.9 or newer
- No third-party Python packages
- A legally obtained USA Resident Evil Survivor PS1 disc image (SLUS-01087), from which you extract the relevant B/STGBG*.BIN file

## Usage

From the repository root, export every room represented in an archive:

```sh
python3 tools/export_stage_rooms.py /path/to/STGBG7.BIN --output ./stage_export
```

To export only one room:

```sh
python3 tools/export_stage_rooms.py /path/to/STGBG7.BIN --room 0700 --output ./stage_export
```

Each exported room contains:

- geometry/Room_<room>_textured.obj
- geometry/Room_<room>_geometry.obj
- geometry/Room_<room>.mtl
- textures/<HMD-name>/tex_XX.png
- raw_hmd/ with the unmodified source HMD segments
- manifest.json with CRC, geometry, texture and skipped-group information

The default transform rotates geometry 180 degrees around X: (x,y,z) -> (x,-y,-z). The default face direction is inward; use --face-direction outward only when outward-facing geometry is required.

## Geometry rules

- FT4, GT4, FT3 and GT3 polygon records are decoded from their HMD primitive blocks.
- Quads are split over the shared corner-1/corner-2 diagonal. With HMD corner order q0,q1,q2,q3, the outward pair is q0,q1,q2 and q1,q3,q2. For the common HMD vertex list [0,1,3,2], this yields source-vertex triangles [0,1,3] and [1,2,3].
- The default inward setting reverses the winding of every generated triangle, including native triangles; UV corners follow their original vertices.
- Texture lookup is room-wide across sibling A/B HMD files, because a polygon in one HMD can reference an image/CLUT embedded in the other.

## Known fidelity limits

The exporter preserves static geometry, per-corner UVs, CLUT/TPAGE texture association and transparent zero-colour texels. It does not yet reconstruct Gouraud vertex colours, PS1 semi-transparency/STP blend modes, lighting, fog, animated textures, or camera transforms. Unknown non-mesh HMD group types are listed in the manifest and skipped rather than guessed.

## Validation

The exporter and its asset-independent tests were checked against all five rooms in STGBG7.BIN (0700-0704). Run the tests with:

```sh
python3 tools/tests/stage_exporter_test.py
```
