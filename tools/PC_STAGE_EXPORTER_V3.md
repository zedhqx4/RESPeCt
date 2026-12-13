# PC stage-room exporter V3 — stage-scoped shared VRAM

V3 is isolated from `export_pc_stage_rooms.py` and `pc_stage_shared.py`. The V1 exporter and its shared parser/writer are not modified.

## Export every room

The input directory is the PC stage tree. When its parent is `PSX_DATA`, the default path root is the parent of `PSX_DATA` (normally `PCDELETE`), used to create stable source paths. Texture data is scanned separately inside each `STAGExx` directory.

```bat
py tools\export_pc_stage_rooms_v3.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc_v3"
```

No `--stage` or `--room` filter means every discovered stage and room is exported. One metadata index is built per `STAGExx`; the active VRAM pool grows in room order. A room's own texture banks are admitted before that room's first atlas pass, so its local resources are available immediately.

To use a different path root containing the stage tree, pass `--resource-root` explicitly. The metadata scan itself remains restricted to each `STAGExx` directory:

```bat
py tools\export_pc_stage_rooms_v3.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --resource-root "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA" --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc_v3"
```

## Resolution and atlas export: atlas first, same VRAM-page output as V2

V3 runs V2's local resolver in its original order and records the result for the audit: geometry HMD images, room TIM resources, then room HMD sidecars. As in V2, those temporary image-relative assignments are cleared before the VRAM atlas pass. Every textured polygon then goes through the stage VRAM pool, including polygons that matched locally.

**Atlas creation is not conditional on successful texture resolution.** For each referenced TPAGE/CLUT combination, V3 builds and writes the full 256×256 page atlas from all available same-stage uploads immediately:

- Available pixel fragments are composed into their VRAM coordinates. Missing words stay empty; they do not prevent the PNG from being written.
- If the CLUT is available, it is included. If it is still missing, a diagnostic magenta palette is written so the page still has a material and PNG.
- If competing uploads overlap, the atlas is still written using deterministic first-writer composition, but it remains marked incomplete rather than being treated as a verified texture.
- Invalid TPAGE/UV cases still get a UV-preserving diagnostic page.

The OBJ/MTL writer receives the generated atlas textures, not the original local images as substitute materials. A polygon with an incomplete atlas still has a real atlas material and UVs, so Blender can display the currently recovered pieces. The audit keeps the missing/conflicting pieces as pending work.

Each atlas has two independent states: `generated` and `complete`. A partially populated atlas is **generated=true, status=pending**. It is never omitted just because one word, one pixel upload, or its CLUT is missing.

## Texture architecture: one shared VRAM pool per stage

Textures are **not exclusive to the HMD or room whose geometry references them**. Each `STAGExx` pool indexes texture-bearing resources across that stage's directory, including HMD image primitives and TIM data embedded in supported containers such as BIN/DAT/PAK and extensionless files.

The index stores only:
- source path and resource identity;
- resource kind (HMD image bank or TIM bank);
- pixel/CLUT upload rectangles and offsets;
- pixel depth, palette dimensions and palette coordinates.

It does not create PNGs, export all images, or expand every source into a full VRAM page during indexing. Each source file is inspected one at a time to parse resource metadata; its original payload is discarded after indexing. The source file is read again only when one of its upload rectangles intersects the requested 256×256 VRAM page or its CLUT matches the requested palette.

The default path root is `PCDELETE`, but each scan is restricted to one directory such as `PSX_DATA/stage/STAGE10`. Thus rooms `1000`, `1001`, `1002`, `1003`, `1004`, and the other rooms in `STAGE10` can contribute uploads to the same VRAM context. Other directories such as `STAGE02` or `STAGE0D` are isolated and are not candidates for `STAGE10`. V3 composes the complete 256×256 VRAM page from uploads in the stage; it does not merge whole files or the entire 1024×512 VRAM into one giant atlas. Files outside the stage directory (such as a possible common-resource folder) are not included yet; add them only if the actual game data demonstrates they participate in the stage's VRAM setup.

Pixel data and palette data are indexed independently. Pixel data may be assembled from several resource files within the same stage, while the exact CLUT may come from another file in that same stage. V3 preserves the upload order of image records within each source file. When two different files overlap VRAM words used by a polygon, identical bytes are safe to merge; differing bytes are reported as a conflict because the runtime load order is not encoded in the extracted metadata. Palette candidates are then compared by their actual CLUT bytes. Every contributing pixel source and the selected palette source are recorded in the audit and material provenance.

For every textured polygon, just like V2's pool pass:
1. Preserve its original UV coordinates.
2. Decode TPAGE and CLUT.
3. Find every pixel upload intersecting the complete 256×256 TPAGE window, within the current `STAGExx` directory.
4. Compose the complete VRAM page atlas from those uploads, retaining regions outside this polygon's UV bounds. Disjoint fragments can come from different rooms in the same stage; identical overlaps are equivalent.
5. Check coverage and conflicting bytes inside the polygon's UV word bounds. Differing overlaps there remain unresolved rather than guessing their runtime order.
6. Find the exact CLUT independently and compare all readable palette candidates by their bytes.
7. Always assign and export the composed 256×256 page atlas for the decoded page/CLUT, even when only some uploads are currently available.
8. Mark that atlas complete only when the polygon's UV region is fully covered, non-conflicting and paired with an unambiguous palette. Otherwise keep the written atlas assigned, preserve its recovered fragments and original UVs, and record the missing/conflicting pieces as pending. A missing CLUT uses a diagnostic palette; it does not replace the page atlas.

A texture resource may therefore be reused by different HMDs and rooms within the same stage without a manually maintained room-to-room sharing table. There is no hard-coded `1002 -> 1001` exception.

## Sequential VRAM establishment and atlas backtracking

Each `STAGExx` has an isolated VRAM timeline. A full-stage run follows this sequence:

1. Start with resources stored directly under the stage directory.
2. Enter the next room and add that room's own texture uploads to the active pool **before** its atlas pass.
3. Run the local V2 lookup for audit, then generate and write every atlas referenced by the room. Complete atlases are marked complete; partial atlases are written and marked pending. Missing textures are not a reason to skip atlas creation or abandon the room.
4. Once the current room's atlas pass is finished, revisit earlier rooms whose atlas registry still contains pending entries. Rebuild and overwrite those atlases with the larger active VRAM pool. The order is oldest pending room first.
5. If an atlas is still missing any required piece, keep it registered and revisit it after the next room. Continue until all its atlases are complete, the retry limit is reached, or there are no more rooms to inspect.

For example, rooms 1 and 2 are exported first, each with their atlases written even if partial. Room 3 is then exported and its atlases written. After room 3's pass, V3 revisits rooms 1 and 2. If either still has pending atlas pieces, it stays on the ledger and gets another pass after room 4. This continues through the stage.

The ledger tracks **atlases**, not only failed polygons. Each record includes a stable atlas ID derived from decoded TPAGE page/depth and CLUT coordinates, whether it was generated, whether it is complete, the missing/conflicting reasons, contributing pixel sources, palette source, and the polygons that reference it. Every pass is saved in the room history with the atlas IDs written and counts before/after.

The retry ceiling is **20 look-back passes per room** by default. Override it with `--max-retries N`. The look-back also ends when there are no more rooms in that stage. A geometry/export failure is recorded separately; its room is not mistaken for a successfully exported room, and the already indexed stage resources remain available for older pending rooms.

A deliberate `--room XXXX` diagnostic is a special case: because no sequence of rooms is being traversed, that room gets one pass against the complete stage index. For cross-room backtracking, run the stage without `--room` (or use `--stage XX` to process every room in one stage).
## UV preservation

Original UVs are never discarded just because some texture pieces are missing. The local V2 result is diagnostic only; final OBJ materials use the generated VRAM page/CLUT atlas and normalized coordinates in the 256×256 UV address space:
- `u = U / 256`
- `v = 1 - V / 256`

Coordinates are not clamped to an individual image rectangle. A partial atlas remains assigned to the polygon, so the OBJ still references the generated page PNG and retains its `vt` entries and `v/vt` faces. Missing page words remain empty in the atlas; a missing CLUT gets a diagnostic palette. Only invalid TPAGE/UV cases that cannot form a normal page use the standalone UV-preserving diagnostic placeholder.

The audit records both raw UVs and exported normalized UVs for every textured polygon, and keeps each partial atlas pending for later replacement with a more complete page.

## Candidate conflicts and safety

- Resource files remain independent sources, but their pixel uploads can contribute to one shared VRAM region.
- Non-overlapping uploads can be combined across rooms in the same stage.
- Resources from different `STAGExx` directories are isolated in separate pools.
- Identical overlapping words are accepted; different overlapping words produce `ambiguous_game_pool_pixel_uploads_conflict` because no reliable cross-file load order is known. V3 still writes a deterministic first-writer atlas for inspection, but leaves that atlas pending rather than calling the conflict resolved.
- Pixel uploads and CLUT sources are resolved separately; all contributing pixel paths and the chosen palette path are preserved.
- Missing pixel words, conflicting overlaps, or a missing/ambiguous CLUT leave the generated atlas marked pending; they do not suppress the PNG.
- Every referenced page/CLUT atlas is written, including a page with only partial pixel coverage or a diagnostic palette.
- Original source payloads are loaded only for viable candidates and reused through a bounded 64 MiB LRU cache; all other payloads are discarded after metadata indexing.
- HMD geometry remains in its own room and HMD OBJ object; the shared stage pool supplies texture data only.
- The V2 local resolver is recorded first as an audit baseline, then its assignments are cleared; the VRAM pool constructs final page/CLUT atlases for every textured polygon.

## Reports

The top-level `pc_stage_scan_report.json` records:
- rooms discovered, exported and failed;
- the full per-stage metadata index and the room-by-room VRAM contributions;
- generated, complete and pending atlas counts, globally and per room;
- every pending atlas ID and the polygon references and reasons that keep it incomplete;
- every look-back pass, its triggering room, the atlas IDs rewritten, and the number of atlases completed during that attempt;
- retry failures and rooms that stopped because they reached the retry limit or ran out of later rooms.

Each room contains:
- combined geometry and textured OBJ/MTL;
- the generated 256×256 page/CLUT atlas PNGs referenced by polygons in that room, including partially populated atlases;
- raw room HMDs and all other room resources;
- `manifest.json` and `texture_resolution_audit.json`.

The room audit records the V2 local result separately. The `stage_shared_vram_pool` section records every generated page/CLUT atlas and the polygons that reference it. Each room's `manifest.json` contains `textures.atlas_registry`, `textures.pending_atlases`, `textures.pending_polygons` and a `texture_backtracking` ledger:
- raw and normalized UVs;
- TPAGE, CLUT and requested VRAM region;
- contributing pixel uploads from rooms in the same stage and their coverage;
- pixel overlap conflicts, palette candidates and sampled-data fingerprints;
- selected pixel-source set, selected palette source, ambiguity or missing-resource reason;
- whether UVs were preserved in the OBJ;
- for every export pass, the atlas IDs written and each atlas's generated/complete/pending state.

## Tests

```bat
py tools\tests\pc_stage_exporter_v3_test.py
```

Synthetic tests cover the V2 local resolver as an audit baseline, atlas generation even with missing pixel/CLUT data, actual 256×256 partial PNG writing, later completion of a partial atlas after another room contributes uploads, per-atlas pending-state tracking, the room 1-2-3 backtracking order (plus the two-room final pass), stage/room resource partitioning, cross-room same-stage resource lookup, multi-resource page composition, pixel/CLUT separation, bounded lazy payload reuse, equivalent candidates, conflicting candidates, and diagnostic UV preservation in OBJ.
