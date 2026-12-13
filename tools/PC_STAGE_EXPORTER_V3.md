# PC stage-room exporter V3 — stage-scoped shared VRAM

V3 is isolated from `export_pc_stage_rooms.py` and `pc_stage_shared.py`. The V1 exporter and its shared parser/writer are not modified.

## Export every room

The input directory is the PC stage tree. When its parent is `PSX_DATA`, the default path root is the parent of `PSX_DATA` (normally `PCDELETE`), used to create stable source paths. Texture data is scanned separately inside each `STAGExx` directory.

```bat
py tools\export_pc_stage_rooms_v3.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc_v3"
```

No `--stage` or `--room` filter means every discovered stage and room is exported. One texture index is built per `STAGExx` directory and reused by every room in that stage.

To use a different path root containing the stage tree, pass `--resource-root` explicitly. The scan itself remains restricted to each `STAGExx` directory:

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
- the shared-VRAM scope and per-stage pool summary;
- files scanned in each stage;
- texture resource banks and image records found.

Each room contains:
- combined geometry and textured OBJ/MTL;
- only the texture PNGs referenced by polygons in that room, plus diagnostic placeholders;
- raw room HMDs and all other room resources;
- `manifest.json` and `texture_resolution_audit.json`.

The room audit records the V2 local result separately. The `stage_shared_vram_pool` section then marks locally resolved polygons as `local_resolved` and reports VRAM fallback candidates only for the unresolved remainder:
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

Synthetic tests cover V2 local-first preservation, stage VRAM fallback for unresolved polygons, cross-room same-stage resource lookup, reconstruction from multiple image blocks in one resource, pixel data and CLUT data coming from different resources, bounded lazy payload reuse, equivalent candidates, conflicting candidates, and diagnostic UV preservation in OBJ.
