# PC loose stage-room exporter V2

V2 is isolated from `export_pc_stage_rooms.py`. The V1 exporter and its shared parser/writer are not modified. The V2 entry point is:

```bat
py tools\export_pc_stage_rooms_v2.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --room 0006 --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc_v2"
```

The default output root is `stage_export_pc_v2`; keep it separate from the V1 output.

## Processing order

1. Read every file below the selected PC room directory.
2. Parse and retain every geometry HMD as a separate model/object.
3. Inventory embedded images from each geometry HMD, plus TIM blocks and image-only HMD sidecars found in the room resources.
4. Run a room-wide diagnostic pass over every textured polygon against the complete image inventory.
5. Run the existing source-scoped resolver for actual material assignment. This preserves the current safeguards: a sibling geometry HMD is not allowed to supply a polygon's material automatically.
6. Write the combined room OBJ/MTL and the additional `texture_resolution_audit.json`.

The geometries are collected as a room before texture analysis, but their vertices are not welded. Each HMD remains its own OBJ object. Joining vertex buffers is not required to compare the polygons' CLUT, TPAGE and UV metadata against image entries.

## Global texture audit

For every textured polygon, `texture_resolution_audit.json` reports:
- source HMD and primitive group/polygon index;
- CLUT, decoded TPAGE and UV coordinates;
- every image entry that satisfies the full CLUT/TPAGE/UV constraints;
- source owner and class (own geometry HMD, sibling geometry HMD, room TIM, or room image-HMD sidecar);
- image rectangle, CLUT rectangle, image index, palette row and normalized UVs;
- whether the global inventory produced no match, one classified match, or an ambiguity;
- the result of the unchanged source-scoped resolver, for direct comparison.

**Diagnostic-only rule:** matches from a sibling geometry HMD are reported, never assigned. A metadata match does not prove that two HMDs share the same image pixels; overlapping VRAM/CLUT coordinates may be coincidental. V2 therefore does not cross-assign A/B textures.

The room `manifest.json` includes the audit summary and points to the full report. The OBJ material assignments continue to follow the V1 resolver until the diagnostics are reviewed and a different policy is justified by actual PC assets.

## Tests

```bat
py tools\tests\pc_stage_exporter_v2_test.py
```

The synthetic tests check sibling-HMD candidate reporting without material assignment, global ambiguity, own-HMD matches, and room-TIM classification. These tests do not replace validation against the actual PC `STAGE00\0006` files.
