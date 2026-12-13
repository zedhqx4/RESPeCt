# PC Stage Exporter — No-atlas UV-repeat experiment

This is a separate comparison exporter. It does not replace V2 or the V3
recovery exporter.

## What it changes

- Reuses V2's PC room discovery, HMD/TIM parsing, file inventory, raw-resource
  archiving, OBJ/MTL writer, PNG decoder/exporter, alpha behavior and names.
- Disables `reconstruct_hmd_vram_pages()`: it creates no VRAM atlases.
- Resolves polygons against individual geometry-HMD, TIM and HMD-sidecar image
  records using CLUT and pixel-depth compatibility.
- Never rejects an otherwise compatible image because one or more UV corners
  fall outside the image rectangle or because normalized UVs are outside 0..1.
- Prefers the candidate containing the most UV corners, but accepts a candidate
  with zero in-rectangle corners. Stable image/source order breaks ties.
- Keeps those normalized UV coordinates unbounded so the OBJ reader can apply
  repeat addressing.
- If no image has compatible CLUT/BPP metadata, the polygon remains unresolved,
  but its UV coordinates are written into the OBJ instead of being discarded.

This experiment deliberately uses a loose image as the whole face's texture.
It does not stitch partial TIM blocks together. The output lets us visually
compare whether per-image repeat mapping is sufficient without atlas creation.

## Run

From the repository root in PowerShell:

```powershell
py tools\export_pc_stage_rooms_v3_no_atlas.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --room 0A00 --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc_no_atlas"
```

For the complete game, omit `--room 0A00`. Use a fresh output directory for
each run.

## Outputs

The room hierarchy and OBJ/MTL/PNG naming follow V2. In addition, each room
contains `NO_ATLAS_TEXTURE_DECISIONS.json`, recording the selected source,
candidate count, raw UVs and normalized UVs outside 0..1. The output root
contains `pc_stage_no_atlas_report.json`.

The original V2 exporter, V2 branch and V3 recovery exporter are not modified
by this experimental script.
