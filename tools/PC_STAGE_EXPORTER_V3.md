# PC stage-room exporter V3 — stage-scoped shared VRAM

V3 is isolated from `export_pc_stage_rooms.py` and `pc_stage_shared.py`. The V1 exporter and its shared parser/writer are not modified.

## Export every room

The input directory is the PC stage tree. When its parent is `PSX_DATA`, the default path root is the parent of `PSX_DATA` (normally `PCDELETE`), used to create stable source paths. Texture data is scanned separately inside each `STAGExx` directory.

```bat
py tools\export_pc_stage_rooms_v3.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc_v3"
```

No `--stage` or `--room` filter means every discovered stage and room is exported. One metadata index is built per `STAGExx`; the active VRAM pool then grows as rooms complete successfully. Each room's own texture banks become available to earlier pending rooms only after that room has completed its first export.

To use a different path root containing the stage tree, pass `--resource-root` explicitly. The metadata scan itself remains restricted to each `STAGExx` directory:

```bat
py tools\export_pc_stage_rooms_v3.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --resource-root "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA" --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc_v3"
```

## Resolution and atlas export: same material pipeline as V2

V3 keeps V2's texture-export pipeline instead of treating a successful local image match as the final OBJ material:

1. Run V2's local resolver in its original order and record its results in the audit: geometry HMD images, room TIM resources, then room HMD sidecars.
2. Clear those temporary image-relative assignments, exactly as V2 does before its texture-pool pass.
3. Run the stage VRAM pool over **every textured polygon**, including polygons that matched locally. The pool reconstructs the required VRAM page and CLUT and assigns the generated 256×256 page atlas as the final material.
4. Pass only the synthesized VRAM page/CLUT textures from the pool to the OBJ/MTL writer. Local source images are not substituted for the V2-style atlas output.

The local resolver's result remains available as diagnostic evidence in `existing_scoped_resolution`; it does not bypass atlas construction. If the pool cannot build a complete, unambiguous page and palette, the polygon remains pending with a diagnostic placeholder. The later-room backtracking pass retries that same atlas construction after more VRAM uploads have been established.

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
7. Assign the full page atlas only when the polygon's UV region is fully covered, non-conflicting and paired with an unambiguous palette.
8. If coverage is missing or conflicting, export a conspicuous diagnostic magenta material **with the polygon's UVs still present in OBJ**.

A texture resource may therefore be reused by different HMDs and rooms within the same stage without a manually maintained room-to-room sharing table. There is no hard-coded `1002 -> 1001` exception.

## Sequential VRAM establishment and backtracking

A full-stage run does not expose every room's texture banks to the first room immediately. It uses this sequence independently inside each `STAGExx`:

1. Start with banks stored directly under the stage directory (stage-wide banks).
2. Export the next room. Its V2 local resolution is recorded for audit, then the VRAM atlas pool processes every textured polygon using stage-wide banks and banks from rooms that completed before it.
3. If geometry parsing/export succeeds, admit that room's texture banks into the active stage VRAM pool. A room may still have unresolved texture polygons; those polygons are deferred rather than treated as a fatal geometry/export failure.
4. Retry the pending list against the enlarged pool. This includes the room that just completed (now that its own banks are established) and any older rooms still pending. Each retry rebuilds the VRAM page/CLUT atlas for the pending polygons.
5. Keep a room pending if some polygons still fail. Every successfully exported room that adds new texture banks can trigger another retry.

Each pending polygon is recorded by model/HMD, primitive-group index and kind, polygon index, TPAGE, CLUT, original UVs and unresolved reason. The room manifest retains the latest pending list and a retry history showing which later room contributed the new VRAM information, how many polygons were resolved, and how many remain.

The retry ceiling is **20 retries per pending room** by default. Override it with `--max-retries N`. The loop also stops naturally when there are no more rooms that can contribute new VRAM. A room that fails geometry parsing or export is not admitted to the active VRAM pool.

A deliberate `--room XXXX` diagnostic is a special case: because no other rooms are being processed, that one room gets one pass against the complete stage index. It cannot perform sequential look-back. To test cross-room backtracking, run the stage without `--room` (or use `--stage XX` to limit the run to one stage while processing all its rooms).
## UV preservation

Original UVs are never discarded just because a texture lookup failed. The local V2 result is diagnostic only; final OBJ materials use the VRAM page/CLUT atlas and normalized coordinates in the 256×256 UV address space:
- `u = U / 256`
- `v = 1 - V / 256`

Coordinates are not clamped to an individual image rectangle. For an unresolved or ambiguous lookup, V3 assigns a diagnostic material so the OBJ writer still emits `vt` entries and `v/vt` faces. The diagnostic texture is magenta to make unresolved mappings visible in Blender rather than silently appearing as untextured geometry.

The audit records both raw UVs and exported normalized UVs for every textured polygon.

## Candidate conflicts and safety

- Resource files remain independent sources, but their pixel uploads can contribute to one shared VRAM region.
- Non-overlapping uploads can be combined across rooms in the same stage.
- Resources from different `STAGExx` directories are isolated in separate pools.
- Identical overlapping words are accepted; different overlapping words produce `ambiguous_game_pool_pixel_uploads_conflict` because no reliable cross-file load order is known.
- Pixel uploads and CLUT sources are resolved separately; all contributing pixel paths and the chosen palette path are preserved.
- Missing pixel words or a missing/ambiguous CLUT are not accepted as a valid texture.
- Only selected page/CLUT variants and diagnostic placeholders are written as PNGs.
- Original source payloads are loaded only for viable candidates and reused through a bounded 64 MiB LRU cache; all other payloads are discarded after metadata indexing.
- HMD geometry remains in its own room and HMD OBJ object; the shared stage pool supplies texture data only.
- The V2 local resolver is recorded first as an audit baseline, then its assignments are cleared; the VRAM pool constructs final page/CLUT atlases for every textured polygon.

## Reports

The top-level `pc_stage_scan_report.json` records:
- rooms discovered, exported and failed;
- the full per-stage metadata index and the room-by-room VRAM contributions;
- the number of pending rooms and polygon textures left unresolved;
- every retry, its triggering room, and the number of polygons resolved during that attempt;
- retry failures and rooms that stopped because they reached the retry limit or ran out of later rooms.

Each room contains:
- combined geometry and textured OBJ/MTL;
- only the texture PNGs referenced by polygons in that room, plus diagnostic placeholders;
- raw room HMDs and all other room resources;
- `manifest.json` and `texture_resolution_audit.json`.

The room audit records the V2 local result separately. The `stage_shared_vram_pool` section records the page/CLUT atlas resolution attempted for every textured polygon. Each room's `manifest.json` also contains `textures.pending_polygons` and a `texture_backtracking` retry ledger:
- raw and normalized UVs;
- TPAGE, CLUT and requested VRAM region;
- contributing pixel uploads from rooms in the same stage and their coverage;
- pixel overlap conflicts, palette candidates and sampled-data fingerprints;
- selected pixel-source set, selected palette source, ambiguity or missing-resource reason;
- whether UVs were preserved in the OBJ.

## Tests

```bat
py tools\tests\pc_stage_exporter_v3_test.py
```

Synthetic tests cover the V2 local resolver as an audit baseline, clearing its temporary assignments before generating page/CLUT atlases for every polygon, retrying an unresolved atlas after a later room contributes the missing uploads, stage/room resource partitioning, exact pending-polygon tracking, cross-room same-stage resource lookup, reconstruction from multiple image blocks in one resource, pixel data and CLUT data coming from different resources, bounded lazy payload reuse, equivalent candidates, conflicting candidates, and diagnostic UV preservation in OBJ.
