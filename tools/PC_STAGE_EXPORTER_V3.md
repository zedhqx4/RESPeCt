# PC stage-room exporter V3 — game-wide lazy texture pool

V3 is isolated from `export_pc_stage_rooms.py` and `pc_stage_shared.py`. The V1 exporter and its shared parser/writer are not modified.

## Export every room

The input directory is the PC stage tree. When its parent is `PSX_DATA`, the default texture pool root is the parent of `PSX_DATA` (normally the complete `PCDELETE` game-data tree), not only the `stage` subfolder.

```bat
py tools\export_pc_stage_rooms_v3.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc_v3"
```

No `--stage` or `--room` filter means every discovered stage and room is exported. The complete-game texture index is built once and reused for all rooms.

To use a different complete-game resource root, pass `--resource-root` explicitly:

```bat
py tools\export_pc_stage_rooms_v3.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --resource-root "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA" --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc_v3"
```

## Texture architecture: one game-wide pool, loaded lazily

Textures are **not exclusive to the HMD or room whose geometry references them**. The V3 pool indexes texture-bearing resources across the complete resource root, including HMD image primitives and TIM data embedded in supported containers such as BIN/DAT/PAK and extensionless files.

The index stores only:
- source path and resource identity;
- resource kind (HMD image bank or TIM bank);
- pixel/CLUT upload rectangles and offsets;
- pixel depth, palette dimensions and palette coordinates.

It does not create PNGs, export all images, or expand every source into a full VRAM page during indexing. Each source file is inspected one at a time to parse resource metadata; its original payload is discarded after indexing. The source file is read again only if its metadata can satisfy a polygon's requested TPAGE, UV bounds and CLUT.

The default resource root is `PCDELETE`, so the index also sees game resources outside `PSX_DATA/stage` (for example common/resource folders) when they exist. Each indexed file/image bank remains an independent candidate resource. The pool is global for lookup, **not one giant VRAM assembled by mixing every file together**. This distinction is important because different assets can reuse the same VRAM coordinates for different pictures.

Pixel data and palette data are indexed independently. A polygon may find the complete pixel region in one resource and the exact CLUT in another resource. V3 tests those source pairs as separate candidates, reconstructs the page using the pixel source and the palette using the CLUT source, then compares the sampled pixels plus palette. It records both paths in the audit and material provenance. It does not assume that pixels and CLUT must be embedded in the same HMD or TIM file.

For each textured polygon:
1. Preserve its original UV coordinates.
2. Decode TPAGE and CLUT.
3. Find resource banks whose metadata can collectively cover the polygon's UV word bounds and required CLUT.
4. Read only those candidate resource payloads and reconstruct the required page from their image uploads.
5. Compare candidates using the sampled pixel region plus palette data.
6. Select a candidate only when it is unique, or when multiple candidates are byte-identical over the region sampled by that polygon.
7. If candidates disagree, record an ambiguity instead of guessing.
8. If no complete match exists, export a conspicuous diagnostic magenta material **with the polygon's UVs still present in OBJ**.

A texture resource may therefore be reused by different HMDs, different rooms or different stages without a manually maintained room-to-room sharing table. There is no hard-coded `1002 -> 1001` exception.

## UV preservation

Original UVs are never discarded just because a texture lookup failed. V3 writes normalized coordinates in the 256×256 UV address space:
- `u = U / 256`
- `v = 1 - V / 256`

Coordinates are not clamped to an individual image rectangle. For an unresolved or ambiguous lookup, V3 assigns a diagnostic material so the OBJ writer still emits `vt` entries and `v/vt` faces. The diagnostic texture is magenta to make unresolved mappings visible in Blender rather than silently appearing as untextured geometry.

The audit records both raw UVs and exported normalized UVs for every textured polygon.

## Candidate conflicts and safety

- Resource files are independent candidate banks. Identical VRAM coordinates in unrelated files are never merged automatically.
- Pixel-source and CLUT-source combinations are evaluated separately; both source paths are preserved.
- Two combinations that contain different pixels or palette values for the same polygon region produce `ambiguous_game_pool_candidates_differ`.
- Multiple candidates with identical sampled pixels and palette are equivalent for that polygon; one stable source is selected.
- Partial banks that do not cover the complete UV bounds and CLUT are not accepted as a valid texture.
- Only selected page/CLUT variants and diagnostic placeholders are written as PNGs.
- Original source payloads are loaded only for viable candidates and reused through a bounded 64 MiB LRU cache; all other payloads are discarded after metadata indexing.
- HMD geometry remains in its own room and HMD OBJ object; the game-wide pool supplies texture data only.
- The existing per-image resolver remains in the audit as a legacy comparison, not as the production assignment policy.

## Reports

The top-level `pc_stage_scan_report.json` records:
- rooms discovered, exported and failed;
- complete-game resource root;
- files scanned for metadata;
- texture resource banks and image records found.

Each room contains:
- combined geometry and textured OBJ/MTL;
- only the texture PNGs referenced by polygons in that room, plus diagnostic placeholders;
- raw room HMDs and all other room resources;
- `manifest.json` and `texture_resolution_audit.json`.

The room audit's `game_wide_lazy_pool` section reports, per polygon:
- raw and normalized UVs;
- TPAGE, CLUT and requested VRAM region;
- candidate resources and their sampled-data fingerprints;
- selected source, equivalent candidates, ambiguity or missing-resource reason;
- whether UVs were preserved in the OBJ.

## Tests

```bat
py tools\tests\pc_stage_exporter_v3_test.py
```

Synthetic tests cover cross-room/global resource lookup, reconstruction from multiple image blocks in one resource, pixel data and CLUT data coming from different resources, bounded lazy payload reuse, equivalent candidates, conflicting candidates, diagnostic UV preservation in OBJ and the legacy resolver audit.
