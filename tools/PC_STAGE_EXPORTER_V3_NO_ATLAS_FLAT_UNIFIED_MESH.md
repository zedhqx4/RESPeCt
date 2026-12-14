# PC Stage Exporter — No-atlas, flat textures and one exact-welded room mesh

This is a separate companion to the no-atlas UV-repeat and sequential flat-texture exporters. It is isolated from V2, the existing V3 recovery exporter, and the accepted no-atlas baseline.

- UV-repeat baseline: `tools/export_pc_stage_rooms_v3_no_atlas.py`
- Flat sequential textures: `tools/export_pc_stage_rooms_v3_no_atlas_flat_textures.py`
- Color/attribute parser: `tools/export_pc_stage_rooms_v3_no_atlas_flat_vertex_data.py`
- New unified mesh exporter: `tools/export_pc_stage_rooms_v3_no_atlas_flat_unified_mesh.py`
- Blender preparation: `tools/prepare_pc_room_unified_mesh_blender.py`

## One mesh per room

The existing OBJ remains available as a source/reference export, but the new canonical import target is `Room_NNNN_unified.obj`. It contains one OBJ object for the entire room, across all geometry HMDs discovered for that room. HMD source boundaries do not become separate Blender objects.

### Exact position welding — no tolerance

Two source vertices are merged only when their original signed integer coordinates satisfy:

```python
(x_a, y_a, z_a) == (x_b, y_b, z_b)
```

This is exact tuple equality before the coordinate rotation. There is:

- no epsilon;
- no distance threshold;
- no rounding;
- no "close enough" comparison;
- no use of UVs, colors, normals, or material identity as part of the weld key.

Vertices that are merely near each other remain distinct. The OBJ contains one position record per exact coordinate tuple.

The sidecar keeps every source vertex record and maps it to its unified position. The trailing 16-bit word in each source vertex record is retained per original source vertex. If two exact-position records have different trailing metadata, the positions still weld as requested, and both original records remain in the sidecar.

The sidecar `Room_NNNN_corner_attributes.json` includes the complete `welded_vertices` table. Each unified position lists every contributing HMD, source-vertex index, original record offset/bytes, and trailing 16-bit value. Face corners separately reference the welded index and retain their UV/color data.

## Corner attributes stay per corner

Welding geometric positions must not erase discontinuous surface data. The exporter therefore does not split a welded position merely because one polygon uses different attributes.

- **UVs:** each textured face corner keeps its own OBJ `vt` index. Seams and repeat UVs outside 0..1 remain intact. Legitimately untextured primitive faces remain without UV references; the exporter does not invent placeholder UVs.
- **RGB colors:** each triangle corner is written to `Room_NNNN_corner_attributes.json`. The Blender helper creates a `SourceColor` attribute on the mesh's **CORNER** domain. Two faces may therefore share one position but carry different colors at that corner.
- **Flat/Gouraud mode:** the unified OBJ writes OBJ smoothing state from primitive family (`F*` flat, `G*` smooth); the sidecar also records the mode per output face.
- **Materials:** `usemtl` assignments and the same room MTL/flat sequential PNGs remain in use. Material boundaries do not split the object.

The sidecar face list follows the exact triangle order emitted to the OBJ. Quads are split using the same diagonal and corner mapping as the baseline exporter. The Blender helper checks polygon and loop counts before applying corner colors.

## Normals

The HMD normal-pointer data is saved in `geometry/attributes_raw/` and described in `Room_NNNN_geometry_attributes.json`, but it is not blindly attached to polygons or vertices.

A matching byte count of eight bytes per polygon and plausible signed values do not by themselves prove which primitive owns which normal record. The sample HMDs show that the records cannot safely be assigned merely by assuming directory order. The current output therefore recalculates geometric normals from the exact-welded topology in Blender, respecting flat/Gouraud smoothing state. The raw source normal data is preserved for later format-specific mapping.

As a real-data check, the uploaded `0d03_A.HMD` and `0d03_B.HMD` samples contain 364 and 423 source vertex records (787 total). Exact XYZ matching yields 631 unique room positions, merging 156 records: 26 duplicates within A, 100 within B, and 30 positions shared between A and B. This is exact integer-coordinate matching, not a proximity weld.

No Blender Merge by Distance operation is used. The positions are already welded by exact equality in the exporter.

## Optional lightmap UV

The Blender preparation script can create a second UV layer named `LightmapUV` with Smart UV Project. This is optional and off by default. It creates a UV layout only; it does not bake or create a lightmap image.

## Run the exporter

Use a fresh output directory:

```powershell
py tools\export_pc_stage_rooms_v3_no_atlas_flat_unified_mesh.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --room 0A00 --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc_no_atlas_flat_unified"
```

Omit `--room 0A00` to process all discovered rooms. The known 1002 dependency on texture uploads from neighbouring rooms is unchanged.

For every room, the manifest contains the unified OBJ, its corner-attribute sidecar, and the complete geometry-attribute sidecar. The room report counts source vertex records, exact-welded positions, merged duplicate records, and output triangles.

## Prepare a single Blender mesh

Run Blender in background mode:

```powershell
blender --background --python tools\prepare_pc_room_unified_mesh_blender.py -- --obj "H:\Games\Resident Evil Survivor\extract\stage_export_pc_no_atlas_flat_unified\STAGE00\0006\geometry\Room_0006_unified.obj" --attributes "H:\Games\Resident Evil Survivor\extract\stage_export_pc_no_atlas_flat_unified\STAGE00\0006\geometry\Room_0006_corner_attributes.json" --output "H:\Games\Resident Evil Survivor\extract\Room_0006.blend"
```

To also create the optional lightmap UV layer, add `--lightmap`. The helper refuses to proceed if Blender imports multiple mesh objects or changes the expected welded vertex/polygon counts. It never attempts a distance-based repair.

## Tests

```powershell
py tools\tests\pc_stage_exporter_v3_no_atlas_test.py
py tools\tests\pc_stage_exporter_v3_no_atlas_flat_textures_test.py
py tools\tests\pc_stage_exporter_v3_no_atlas_flat_vertex_data_test.py
py tools\tests\pc_stage_exporter_v3_no_atlas_flat_unified_mesh_test.py
```

The new tests verify exact duplicate merging, rejection of near-position welding, one-object output, preserved per-corner UV/color information across a welded position, retention of source-vertex metadata, and primitive smoothing state.
