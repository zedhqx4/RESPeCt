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

## Resolution order: V2 local first, shared VRAM second

V3 first runs the same local resolver used by V2, without resetting or replacing its assignments. The local order is:
1. Images embedded in the geometry HMD itself.
2. TIM images discovered in files in that room.
3. HMD-image sidecars in that room.

Only polygons that remain unresolved after those local tiers are passed to the stage-shared VRAM fallback. A local material keeps its original owner, image index, palette row and image-relative UV mapping. The fallback never re-evaluates or overwrites it. For fallback-resolved polygons, the stage pool supplies the synthesized VRAM page and CLUT.

Both local resource sources and synthesized fallback textures are passed to the OBJ/MTL writer so neither class of material loses its source pixels.

## Texture architecture: one shared VRAM pool per stage

Textures are **not exclusive to the HMD or room whose geometry references them**. Each `STAGExx` pool indexes texture-bearing resources across that stage's directory, including HMD image primitives and TIM data embedded in supported containers such as BIN/DAT/PAK and extensionless files.

The index stores only:
- source path and resource identity;
- resource kind (HMD image bank or TIM bank);
- pixel/CLUT upload rectangles and offsets;
- pixel depth, palette dimensions and palette coordinates.

It does not create PNGs, export all images, or expand every source into a full VRAM page during indexing. Each source file is inspected one at a time to parse resource metadata; its original payload is discarded after indexing. The source file is read again only when one of its upload rectangles intersects the requested UV region or its CLUT matches the requested palette.

The default path root is `PCDELETE`, but each scan is restricted to one directory such as `PSX_DATA/stage/STAGE10`. Thus rooms `1000`, `1001`, `1002`, `1003`, `1004`, and the other rooms in `STAGE10` can contribute uploads to the same VRAM context. Other directories such as `STAGE02` or `STAGE0D` are isolated and are not candidates for `STAGE10`. V3 composes only the requested UV region; it does not merge whole files into a giant atlas. Files outside the stage directory (such as a possible common-resource folder) are not included yet; add them only if the actual game data demonstrates they participate in the stage's VRAM setup.

Pixel data and palette data are indexed independently. Pixel data may be assembled from several resource files within the same stage, while the exact CLUT may come from another file in that same stage. V3 preserves the upload order of image records within each source file. When two different files overlap the same requested VRAM words, identical bytes are safe to merge; differing bytes are reported as a conflict because the runtime load order is not encoded in the extracted metadata. Palette candidates are then compared by their actual CLUT bytes. Every contributing pixel source and the selected palette source are recorded in the audit and material provenance.

For each polygon that the local V2 resolver did not resolve:
1. Preserve its original UV coordinates.
2. Decode TPAGE and CLUT.
3. Find every pixel upload intersecting the polygon's UV word bounds, within the current `STAGExx` directory.
4. Compose the requested VRAM region from those uploads. Disjoint fragments can come from different rooms in the same stage; identical overlaps are equivalent.
5. If uploads from different files disagree on overlapping words, record a conflict rather than guessing their runtime order.
6. Find the exact CLUT independently and compare all readable palette candidates by their bytes.
7. Select only a fully covered, non-conflicting pixel region with an unambiguous palette.
8. If coverage is missing or conflicting, export a conspicuous diagnostic magenta material **with the polygon's UVs still present in OBJ**.

A texture resource may therefore be reused by different HMDs and rooms within the same stage without a manually maintained room-to-room sharing table. There is no hard-coded `1002 -> 1001` exception.

## Sequential VRAM establishment and backtracking

A full-stage run does not expose every room's texture banks to the first room immediately. It uses this sequence independently inside each `STAGExx`:

1. Start with banks stored directly under the stage directory (stage-wide banks).
2. Export the next room. Its V2 local resolution runs first; the active VRAM fallback can use only stage-wide banks and banks from rooms that completed before it.
3. If geometry parsing/export succeeds, admit that room's texture banks into the active stage VRAM pool. A room may still have unresolved texture polygons; those polygons are deferred rather than treated as a fatal geometry/export failure.
4. Retry the pending list against the enlarged pool. This includes the room that just completed (now that its own banks are established) and any older rooms still pending. Only unresolved polygons are eligible for fallback; any local V2 material remains untouched.
5. Keep a room pending if some polygons still fail. Every successfully exported room that adds new texture banks can trigger another retry.

Each pending polygon is recorded by model/HMD, primitive-group index and kind, polygon index, TPAGE, CLUT, original UVs and unresolved reason. The room manifest retains the latest pending list and a retry history showing which later room contributed the new VRAM information, how many polygons were resolved, and how many remain.

The retry ceiling is **20 retries per pending room** by default. Override it with `--max-retries N`. The loop also stops naturally when there are no more rooms that can contribute new VRAM. A room that fails geometry parsing or export is not admitted to the active VRAM pool.

A deliberate `--room XXXX` diagnostic is a special case: because no other rooms are being processed, that one room gets one pass against the complete stage index. It cannot perform sequential look-back. To test cross-room backtracking, run the stage without `--room` (or use `--stage XX` to limit the run to one stage while processing all its rooms).
## UV preservation

Original UVs are never discarded just because a texture lookup failed. Locally resolved polygons keep the image-relative UV mapping produced by V2. Only the VRAM fallback path uses normalized coordinates in the 256×256 UV address space:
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
- The V2 local resolver is the first production pass. The stage-shared pool is a fallback-only pass for unresolved polygons.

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

The room audit records the V2 local result separately. The `stage_shared_vram_pool` section then marks locally resolved polygons as `local_resolved` and reports VRAM fallback candidates only for the unresolved remainder. Each room's `manifest.json` also contains `textures.pending_polygons` and a `texture_backtracking` retry ledger:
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

Synthetic tests cover V2 local-first preservation, stage VRAM fallback for unresolved polygons, retrying a previously unresolved polygon after a later room contributes the missing uploads, stage/room resource partitioning, exact pending-polygon tracking, cross-room same-stage resource lookup, reconstruction from multiple image blocks in one resource, pixel data and CLUT data coming from different resources, bounded lazy payload reuse, equivalent candidates, conflicting candidates, and diagnostic UV preservation in OBJ.
