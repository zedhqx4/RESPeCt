# PC loose stage-room exporter V2

V2 is isolated from `export_pc_stage_rooms.py` and `pc_stage_shared.py`. The V1 exporter and its shared parser/writer are not modified. The V2 entry point is:

```bat
py tools\export_pc_stage_rooms_v2.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --room 0006 --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc_v2"
```

Keep the V2 output root separate from V1.

## V2 processing order

1. Read every file below the selected PC room directory.
2. Parse and retain every geometry HMD as a separate model/object.
3. Inventory embedded image records, TIM blocks and image-only HMD sidecars.
4. Run the original per-image candidate audit for comparison.
5. Run the original source-scoped resolver and record its result as a legacy baseline.
6. Reconstruct a separate 1024×512-word VRAM bank for each geometry HMD from that HMD's embedded pixel and CLUT uploads.
7. Resolve each textured polygon against its own HMD bank using TPAGE, UV and the independently addressed CLUT.
8. Generate a virtual TPAGE texture for each used page/depth/CLUT combination and export the OBJ/MTL.

A and B never share reconstructed VRAM. Identical VRAM coordinates in two different HMDs do not cause pixels or palettes to cross over. Geometry objects remain separate in the combined OBJ; vertices are not welded.

## Why reconstruct VRAM?

An HMD image record is an upload rectangle, not necessarily a complete standalone texture. A polygon may sample a region assembled from multiple image uploads. Its TPAGE chooses a VRAM page, its UVs address texels inside that page, and its CLUT independently selects palette words.

The old resolver required one `ImageEntry` to contain every UV and the requested CLUT at once. That rejects valid cases where the polygon crosses adjacent image uploads. V2 therefore assembles the HMD's VRAM word plane first and samples the page after all of that HMD's uploads have been applied.

Image uploads are applied in the order returned by the HMD image parser. Later writes overwrite earlier words. The audit reports overlapping word writes; their actual runtime ordering should be verified against the game's upload path before treating overlap behavior as fully confirmed.

For each polygon, V2 records:
- its original CLUT, TPAGE and UV values;
- the owning HMD memory bank;
- the reconstructed TPAGE origin and logical dimensions;
- missing VRAM words inside the UV bounding rectangle;
- missing palette words;
- the virtual texture/material selected, or the reason it remained unresolved;
- normalized UV coordinates relative to the reconstructed TPAGE image, not an individual source image rectangle.

The original per-image/global candidate audit remains available in `texture_resolution_audit.json` for side-by-side comparison. The same file now also contains a `vram_reconstruction` section with per-polygon results and per-HMD upload/overlap summaries.

## Safety and limitations

- A and B have completely independent VRAM banks.
- Sibling-HMD image candidates are diagnostic only and are never assigned to another HMD's polygons.
- Missing words are not silently filled with guessed pixels. Polygons whose UV bounds or CLUT are not populated remain unresolved unless the legacy resolver independently found a safe match.
- UVs are kept in page coordinates and normalized against the generated page image. V2 does not clamp them to fit an individual source image.
- The current reconstruction applies embedded image records from the geometry HMD. Room-level TIM/sidecar resources remain available to the legacy fallback path; their relationship to a given HMD's VRAM bank is not inferred.
- Overlapping uploads are applied in parser order and flagged in the audit. This is an explicit testable assumption, not yet a claim that parser order has been proven identical to runtime upload order.
- The generated page represents the selected TPAGE and CLUT; it is not a full-room atlas.

## Tests

```bat
py tools\tests\pc_stage_exporter_v2_test.py
```

Synthetic tests cover sibling-bank isolation, global per-image ambiguity, TIM diagnostics, a polygon sampling three separate image uploads, independent CLUT lookup, preservation of page UVs, and unresolved VRAM holes. These tests do not replace validation against the actual PC `STAGE00\0006` HMDs.
