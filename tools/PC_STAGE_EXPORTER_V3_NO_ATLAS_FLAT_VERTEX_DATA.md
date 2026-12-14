# PC Stage Exporter — No-atlas, flat textures and HMD vertex data

This is a separate companion to the accepted no-atlas UV-repeat exporter and its flat sequential texture layout.

- Baseline UV-repeat: `tools/export_pc_stage_rooms_v3_no_atlas.py`
- Flat texture layout: `tools/export_pc_stage_rooms_v3_no_atlas_flat_textures.py`
- New color/data variant: `tools/export_pc_stage_rooms_v3_no_atlas_flat_vertex_data.py`

Neither baseline exporter is modified. The V2 and V3 recovery exporters are also untouched.

## What this variant preserves

It runs the no-atlas UV-repeat exporter first, then uses the flat sequential texture layout. It adds:

1. A second textured OBJ, `Room_NNNN_textured_vertex_color.obj`, with HMD RGB values emitted as the Wavefront vertex-color extension:
   `v x y z r g b`, with RGB normalized to 0..1.
2. A per-room `Room_NNNN_geometry_attributes.json` containing decoded colors and the other parsed geometry/texture metadata.
3. Byte-exact raw primitive records in the JSON sidecar, including byte ranges not yet interpreted by the current parser.
4. A binary copy of the bounded data window beginning at each HMD normal pointer, plus tentative 8-byte XYZ record views when its size permits.

The original textured OBJ, geometry OBJ, MTL, UVs, and flat texture files are retained.

## Color layouts decoded

The currently supported PC stage-room primitive table has four well-understood color layouts:

| Type | Primitive | Color interpretation |
|---|---|---|
| `0x49` | FT3 | One flat RGB packet repeated across the 3 corners |
| `0x4D` | GT3 | Three RGB packets, one per corner |
| `0x51` | FT4 | One flat RGB packet repeated across the 4 corners |
| `0x55` | GT4 | Four RGB packets, one per corner |

Each decoded color packet is retained as four raw bytes: RGB8 plus the fourth control/reserved byte. The raw packet is preserved even though the companion OBJ emits only RGB. This follows the standard PlayStation Gouraud packet structure, where each color entry carries RGB plus a control/pad byte.

For primitive layouts outside those four verified room types, the exporter does not guess color offsets. It retains the entire primitive record and reports the color decode status as raw-only. Those layouts can be added once their byte structure is confirmed from real HMD samples.

## Colored OBJ semantics

Colors are attached to polygon corners, not blindly assigned to the shared source vertex table. The exporter duplicates an OBJ position only when the same source position is used with a different color. This avoids destroying Gouraud seams where adjacent polygons share a geometric vertex but assign different RGB values.

The colored OBJ retains the source material directives and texture-coordinate references, including UV values outside 0..1. The MTL paths point to the same flat sequential PNGs as the original OBJ.

Where the current primitive type has no decoded color layout, the companion OBJ uses neutral white for that corner. The sidecar clearly records that white as a fallback, not as a source color. The original OBJ remains untouched.

## Other geometry information retained

The sidecar records:

- HMD file size and SHA-256.
- All parsed pointer-section offsets and the primary primitive, vertex, and normal pointers.
- Every 8-byte vertex record: signed XYZ, trailing raw 16-bit word, source offset, and exported transformed position.
- Primitive-group descriptors: full raw type, kind, record count/stride, descriptor bytes, and record start.
- Per polygon: source record offset and full raw hex, vertex indices and positions, raw UVs, normalized UVs, CLUT and decoded coordinates, TPAGE and decoded page/depth, selected texture source/image/palette row, resolution scope/error, and per-corner RGB packets.
- Every unclaimed byte range in each primitive record.
- The HMD data window beginning at the normal pointer, bounded by the next known section pointer.

### Important normal-data limitation

The current parser establishes the normal pointer but does not establish a trustworthy normal count, stride, or normal-index relationship for these room records. Therefore this exporter saves that bounded byte window and offers tentative 8-byte XYZ interpretations only as candidates. It does **not** label them as verified normals or attach them to vertices. The raw bytes remain available for a later format-specific pass.

Likewise, the complete source HMD remains in the existing `raw_hmd/` output. Animation/hierarchy and any primitive layouts not yet understood are therefore not discarded.

## Run

From the repository root in PowerShell, use a fresh output directory:

```powershell
py tools\export_pc_stage_rooms_v3_no_atlas_flat_vertex_data.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --room 0A00 --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc_no_atlas_flat_vertex_data"
```

Omit `--room 0A00` to process all discovered PC rooms. The output is independent of the previous no-atlas and flat-texture output directories. The known room 1002 issue involving texture uploads from neighboring rooms is unchanged; this exporter does not merge or invent those missing RAM uploads.

## Tests

```powershell
py tools\tests\pc_stage_exporter_v3_no_atlas_test.py
py tools\tests\pc_stage_exporter_v3_no_atlas_flat_textures_test.py
py tools\tests\pc_stage_exporter_v3_no_atlas_flat_vertex_data_test.py
```

The new tests cover FT/GT triangle and quad RGB decoding, preservation of each color packet's fourth byte, raw-only handling for unrecognized primitive types, vertex splitting at color seams, and global OBJ position indices across multiple HMD objects.

## Format references

- Sony's *Run-Time Library Reference*, Chapter 17, HMD Library Structures, describes HMD primitive type attributes including light mode (normal use), flat/Gouraud interpolation, per-polygon/per-vertex color, and texture mapping. The type word itself is preserved in the sidecar rather than partially guessed from this room-specific descriptor table.
- Sony's *Run-Time Library Reference*, Chapter 7, describes the PS1 `POLY_GT3`/`POLY_GT4` color packets as RGB plus a fourth control/reserved byte for each corner.

References:
- https://psx.arthus.net/sdk/Psy-Q/DOCS/LibRef47.pdf#page=1145
- https://psx.arthus.net/sdk/Psy-Q/DOCS/LibRef47.pdf#page=260
