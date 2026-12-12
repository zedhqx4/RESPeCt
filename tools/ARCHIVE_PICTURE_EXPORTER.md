# Runtime archive picture catalog

\`tools/export_archive_pictures.py\` extracts the pictures from one original PS1
disc file in the same order used by \`port/src/mods/modfs_pictures.inc\`.

The runtime index is **not** a per-room or per-HMD image index:

1. Standard TIM pictures are found by a 4-byte aligned scan of the complete
   disc file. They are assigned indices first.
2. HMD image primitives are then found by scanning the complete file and are
   assigned indices immediately after the TIM pictures.
3. Images stored inside the packed archives \`OBJ.DAT\`, \`EV_OBJ.DAT\`, and
   \`ITEMDAT.DAT\` use a separate namespace containing block and part numbers.
   They are not part of the ordinary \`PICTURES/<disc-file>/<index>.png\` list.

## Usage

From the repository root:

\`\`\`bat
py tools\export_archive_pictures.py "H:\Games\Resident Evil Survivor\extract\B\STGBGD.BIN" --output ".\archive_picture_catalog"
\`\`\`

The exporter uses \`port/src/mods/tables/modfs_pc.h\` to label each picture with
the loose PC file segment that owns its bytes. Segment CRCs are checked before
an owner label is accepted. The table is only an ownership map; it does not
limit the whole-file TIM/HMD scan.

Output:

- \`PICTURES/B/STGBGD.BIN/000.png\` etc., matching runtime picture indices.
- \`picture_index.json\` with source file, local image index, archive offset,
  VRAM rectangle, CLUT rectangle, bit depth, and palette count.
- \`picture_index.csv\` with the same mapping in tabular form.

This tool extracts source pictures; it does not decide which picture a polygon
uses. Polygon resolution still needs CLUT, TPAGE, UV coordinates, and source
load context. A picture index is an identity/provenance key, not a replacement
for that resolver.

## Validation

\`\`\`bat
py tools\tests\archive_picture_catalog_test.py
\`\`\`

The synthetic test confirms TIM-first/HMD-second global ordering. A real archive
run should also be compared against the runtime counts in \`picture_index.json\`.
