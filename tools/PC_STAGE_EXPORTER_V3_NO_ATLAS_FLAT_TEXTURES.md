# PC Stage Exporter — No-atlas UV-repeat with flat sequential textures

This is a separate companion to the accepted no-atlas UV-repeat exporter:

- Baseline: `tools/export_pc_stage_rooms_v3_no_atlas.py`
- New layout variant: `tools/export_pc_stage_rooms_v3_no_atlas_flat_textures.py`

The baseline no-atlas exporter is not modified. The ordinary V2 exporter and the V3 recovery exporter are not modified.

## Why this variant exists

The no-atlas exporter correctly keeps individual HMD/TIM images loose and allows UVs outside an image's normalized 0..1 tile so that the receiving OBJ/material pipeline can apply repeat addressing. Its existing output stores each source's PNGs in a separate owner folder. For example:

```text
STAGE00/0006/textures/PC__STAGE00__0006__0006_A__HMD/tex_00.png
STAGE00/0006/textures/PC__STAGE00__0006__0006_B__HMD/tex_00.png
```

Some importers flatten/copy those files into one mesh-level texture directory. In that operation the repeated `tex_00.png` basenames can collide.

## New output layout

The companion exporter retains the individual loose images but moves their PNGs to one directory per room and assigns globally unique sequential names:

```text
STAGE00/0006/
├── geometry/
│   ├── Room_0006_textured.obj
│   ├── Room_0006_geometry.obj
│   └── Room_0006.mtl
└── textures/
    ├── tex_00.png
    ├── tex_01.png
    ├── ...
    ├── tex_11.png
    ├── tex_12.png
    └── ...
```

Numbering follows the no-atlas/V2 image-source order, then source image index, then palette row. Therefore, if source A exports twelve PNGs as `tex_00.png` through `tex_11.png`, source B starts at `tex_12.png`. Every additional palette-row PNG also receives its own unique number. Numbering restarts for each room.

The exporter rewrites the MTL's `map_Kd` and `map_d` paths to the corresponding `../textures/tex_NN.png` files. Material names and material-to-image identity remain intact. The manifest records each flat filename and its original owner, image index and palette row.

## Preserved no-atlas behavior

This variant calls `export_pc_stage_rooms_v3_no_atlas.export_pc_room_no_atlas()` first. It does not recreate or approximate that logic.

It therefore inherits the baseline's behavior:

- No reconstructed VRAM atlases are generated.
- Textures remain individual HMD/TIM image records; partial TIM blocks are not stitched.
- Image candidacy uses CLUT and pixel-depth compatibility.
- UV bounds are a preference score, not a rejection condition.
- A compatible image may be selected even when zero UV corners lie inside its image rectangle.
- Normalized UV coordinates remain unbounded and are not clamped or wrapped in the exporter; repeat addressing is left to the consuming material/import pipeline.
- Unresolved polygons retain their UV coordinates in the OBJ through the original no-atlas recovery helper.

The new companion changes only the PNG directory layout, PNG basenames, MTL image paths, and additional manifest/report metadata. It does not edit OBJ geometry, face records, `vt` values, or `usemtl` assignments.

## Run

From the repository root in PowerShell, use a fresh output directory:

```powershell
py tools\export_pc_stage_rooms_v3_no_atlas_flat_textures.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --room 0A00 --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc_no_atlas_flat_textures"
```

Omit `--room 0A00` to process every discovered PC room. Do not reuse the original no-atlas output directory or a V2/V3 output directory.

The output root contains `pc_stage_no_atlas_flat_report.json`; each room retains `NO_ATLAS_TEXTURE_DECISIONS.json` and the texture-resolution audit from the baseline, with additional flat-layout metadata.

## Test

```powershell
py tools\tests\pc_stage_exporter_v3_no_atlas_test.py
py tools\tests\pc_stage_exporter_v3_no_atlas_flat_textures_test.py
```

The additional layout tests cover sequential naming across A/B owners, palette-row PNGs, MTL diffuse/alpha path updates, no-overwrite behavior, and byte-for-byte preservation of an OBJ containing UVs outside 0..1. They complement, rather than replace, the baseline no-atlas UV-repeat tests.
