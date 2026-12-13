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

It does not create PNGs, export all images, or expand every source into a full VRAM page during indexing. Each source file is inspected one at a time to parse resource metadata; its original payload is discarded after indexing. The source file is read again only when one of its upload rectangles intersects the requested UV region or its CLUT matches the requested palette.

The default resource root is `PCDELETE`, so the index sees resources from all stages plus common/resource folders outside `PSX_DATA/stage`. Texture uploads from those files use the same PS1 VRAM coordinate space. For one polygon, V3 gathers all pixel uploads intersecting its requested TPAGE/UV region and can compose the required region from non-overlapping fragments in different files and stages. It does not merge whole files into a single atlas. Only the small part of each upload that intersects the requested region is applied.

Pixel data and palette data are indexed independently. Pixel data may be assembled from several resource files, while the exact CLUT may come from another file. V3 preserves the upload order of image records within each source file. When two different files overlap the same requested VRAM words, identical bytes are safe to merge; differing bytes are reported as a conflict because the runtime load order is not encoded in the extracted metadata. Palette candidates are then compared by their actual CLUT bytes. Every contributing pixel source and the selected palette source are recorded in the audit and material provenance.

For each textured polygon:
1. Preserve its original UV coordinates.
2. Decode TPAGE and CLUT.
3. Find every pixel upload intersecting the polygon's UV word bounds, across the complete game resource root.
4. Compose the requested VRAM region from those uploads. Disjoint fragments can come from different rooms or stages; identical overlaps are equivalent.
5. If uploads from different files disagree on overlapping words, record a conflict rather than guessing their runtime order.
6. Find the exact CLUT independently and compare all readable palette candidates by their bytes.
7. Select only a fully covered, non-conflicting pixel region with an unambiguous palette.
8. If coverage is missing or conflicting, export a conspicuous diagnostic magenta material **with the polygon's UVs still present in OBJ**.

A texture resource may therefore be reused by different HMDs, different rooms or different stages without a manually maintained room-to-room sharing table. There is no hard-coded `1002 -> 1001` exception.

## UV preservation

Original UVs are never discarded just because a texture lookup failed. V3 writes normalized coordinates in the 256×256 UV address space:
- `u = U / 256`
- `v = 1 - V / 256`

Coordinates are not clamped to an individual image rectangle. For an unresolved or ambiguous lookup, V3 assigns a diagnostic material so the OBJ writer still emits `vt` entries and `v/vt` faces. The diagnostic texture is magenta to make unresolved mappings visible in Blender rather than silently appearing as untextured geometry.

The audit records both raw UVs and exported normalized UVs for every textured polygon.

## Candidate conflicts and safety

- Resource files remain independent sources, but their pixel uploads can contribute to one shared VRAM region.
- Non-overlapping uploads can be combined across rooms and stages.
- Identical overlapping words are accepted; different overlapping words produce `ambiguous_game_pool_pixel_uploads_conflict` because no reliable cross-file load order is known.
- Pixel uploads and CLUT sources are resolved separately; all contributing pixel paths and the chosen palette path are preserved.
- Missing pixel words or a missing/ambiguous CLUT are not accepted as a valid texture.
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
- contributing pixel uploads from any stage and their coverage;
- pixel overlap conflicts, palette candidates and sampled-data fingerprints;
- selected pixel-source set, selected palette source, ambiguity or missing-resource reason;
- whether UVs were preserved in the OBJ.

## Tests

```bat
py tools\tests\pc_stage_exporter_v3_test.py
```

Synthetic tests cover cross-room/global resource lookup, reconstruction from multiple image blocks in one resource, pixel data and CLUT data coming from different resources, bounded lazy payload reuse, equivalent candidates, conflicting candidates, diagnostic UV preservation in OBJ and the legacy resolver audit.
