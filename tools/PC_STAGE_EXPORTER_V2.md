# PC loose stage-room exporter V2

V2 is isolated from `export_pc_stage_rooms.py` and `pc_stage_shared.py`. The V1 exporter and its shared parser/writer are not modified.

## Export the complete PC stage tree

Run without `--stage` or `--room` to export every discovered stage and room:

```bat
py tools\export_pc_stage_rooms_v2.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc_v2"
```

The output root is separate from V1 and PS1 exports. The scan report `pc_stage_scan_report.json` lists discovered/exported rooms and any failures. A room that cannot be exported is recorded as a failure; the scan continues with later rooms.

To export only one stage or room, use `--stage 10` or `--room 1002`.

## Texture sharing between rooms

The confirmed PC dependency `STAGE10/1002 <- STAGE10/1001` is explicitly enabled. While exporting room 1002, V2 scans the complete room 1001 resource folder for embedded HMD image uploads and TIM blocks. Those are texture sources only; no geometry from room 1001 is imported into room 1002.

For every geometry HMD in room 1002:
- Its own embedded uploads are applied first.
- Explicitly linked room-1001 uploads can fill VRAM words that the target HMD did not upload.
- Linked uploads never overwrite words supplied by the target HMD.
- If two donor sources disagree on a word that the target HMD did not supply, that word is marked conflicting and remains unavailable; V2 does not choose one silently.
- The manifest and texture audit retain the donor room, source file, filled-word and conflict counts.

This relationship is a narrow data-driven exception, not a global cross-room texture search. Other rooms remain isolated until an additional sharing relationship is verified.

## V2 processing order

1. Read every file below the selected room directory.
2. Parse and retain every geometry HMD as a separate model/object.
3. Inventory embedded images, TIM blocks and image-only HMD sidecars.
4. Run the original per-image candidate audit for comparison.
5. Run the original source-scoped resolver and record its result as a legacy baseline.
6. Reconstruct a separate 1024×512-word VRAM bank for each geometry HMD from its own embedded pixel and CLUT uploads, with explicitly linked donor-room resources allowed to fill holes.
7. Resolve each textured polygon using its own TPAGE, UV and CLUT.
8. Generate a virtual TPAGE texture for each used page/depth/CLUT combination and export the OBJ/MTL.

A and B geometry HMDs within a room have separate VRAM banks. Different rooms also remain separate unless connected by an explicit relationship. Geometry objects remain separate in the combined OBJ; vertices are not welded.

## Why reconstruct VRAM?

An HMD image record is an upload rectangle, not necessarily a complete standalone texture. A polygon may sample a region assembled from multiple image uploads. Its TPAGE chooses a VRAM page, its UVs address texels inside that page, and its CLUT independently selects palette words.

The original resolver required one `ImageEntry` to contain every UV and the requested CLUT at once. That rejects valid cases where the polygon crosses adjacent image uploads. V2 assembles the HMD's VRAM word plane first and samples the page after the applicable uploads have been applied.

Target-HMD image uploads are applied in parser order, with later target uploads taking precedence. Explicit donor-room uploads fill holes only. Overlapping donor data that disagrees is marked as conflicting. Target-image overlap counts and donor conflicts are recorded for later runtime-order verification.

For each polygon, `texture_resolution_audit.json` reports:
- original CLUT, TPAGE and UV values;
- the owning HMD memory bank;
- reconstructed TPAGE origin and logical dimensions;
- missing and conflicting VRAM words inside the UV bounding rectangle;
- missing and conflicting palette words;
- donor resource contributions, if any;
- virtual texture/material selected, or the reason it remained unresolved;
- normalized UV coordinates relative to the reconstructed TPAGE image, not an individual source-image rectangle.

The audit includes per-HMD upload and overlap summaries and a `vram_reconstruction` section. Each room's `manifest.json` records the linked donor room and scanned texture-only source files.

## Safety and limitations

- A and B have independent VRAM banks.
- Only the explicit STAGE10/1002 to STAGE10/1001 relationship is enabled by default.
- Donor-room data fills empty target-HMD VRAM words only; it does not overwrite target-HMD data.
- Conflicting donor words remain unresolved.
- Missing words are not silently filled with guessed pixels. A polygon with an incomplete pixel region or CLUT remains unresolved unless its full required data is available.
- UVs are normalized against the generated TPAGE image. V2 does not clamp them to fit an individual source image.
- The current reconstruction applies embedded target-HMD uploads plus explicitly linked donor-room HMD/TIM uploads. Relationships not listed in `DEFAULT_SHARED_TEXTURE_ROOM_LINKS` are not inferred.
- Upload order is a code-level approximation and must be checked against the runtime upload sequence for cases where multiple records overlap.

## Tests

```bat
py tools\tests\pc_stage_exporter_v2_test.py
```

Synthetic tests cover:
- image blocks spanning one polygon's UV region;
- page UVs surviving into OBJ `vt` and `v/vt` faces;
- independent A/B VRAM banks;
- linked-room uploads filling holes without overwriting target data;
- conflicting linked-room uploads remaining unresolved;
- no automatic cross-room link beyond the confirmed STAGE10/1002 to STAGE10/1001 dependency;
- unresolved VRAM holes and the legacy per-image diagnostic path.
