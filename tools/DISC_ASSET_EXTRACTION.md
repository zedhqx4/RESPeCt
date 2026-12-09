# Offline PS1 asset extraction

This tool complements RESPeCt's in-game “Write the originals” feature. It reads an already extracted Resident Evil Survivor disc directory and uses the checked-in tables in port/src. It does not edit or rebuild the source disc.

## Requirements

- Python 3.9 or newer; standard library only.
- Run from a complete RESPeCt checkout, so the tool can read port/src/disc_ids.h and the three mapping tables under port/src/mods/tables/.
- The full extracted PS1 disc directory, containing the root files and B/, M/, X/ folders. A partial folder such as B/ is accepted for B-only assets.

## Run

From the repository root on Windows:

    py tools\extract_disc_assets.py --source "H:\Games\Resident Evil Survivor\extract" --output "H:\Games\Resident Evil Survivor\survivor_assets"

On Linux:

    python3 tools/extract_disc_assets.py --source /path/to/disc_extract --output ./survivor_assets

For B-only assets:

    py tools\extract_disc_assets.py --source ".\B" --output ".\survivor_assets"

The full-disc run is needed for root containers such as TEST.BIN, OBJ.DAT, EV_OBJ.DAT, ITEMDAT.DAT, ROOMENV.DAT and NOISE.BIN. A B-only run still extracts stage archives, MAPTIM, BIGTIM, DOORANM and other B assets. The script locates the input files by relative path or unique filename, so a folder containing only B's contents also works.

ZNULL.DAT is excluded by default because it is a dummy/filler file, as identified for this disc. Use --include-dummy to preserve it too.

## Output structure

    survivor_assets/
      raw_disc/                 original registered disc files in their paths
      assets/pc/                CRC-verified mapped resources (including DOOR_xx.HMD/.BIN)
      assets/pc_variants/       alternate table copies kept separately
      images/pc/                named TIMs from modfs_bmp.h (MAPTIM maps, etc.)
      images/disc/              standalone TIMs found in registered disc files
      images/BIGTIM/            numbered aliases 00.png through 63.png
      images/HMD/               embedded HMD image primitives as PNG
      images/packed/            TIMs found inside unpacked object/item blocks
      extraction_manifest.json  copy, CRC, offset, warning and count details
      image_index.csv           generated image index
      asset_index.csv            extracted mapped-file index
      README.txt                short output-folder guide

## What is extracted

### B folder

- Every registered B file is preserved in raw_disc/B/.
- modfs_pc.h offsets and CRCs split mapped room HMD segments and DOORANM door HMD/BIN resources into PC-style folders under assets/pc/.
- modfs_bmp.h maps named TIM pictures to PNG. This includes named MAPTIM map graphics.
- BIGTIM.BIN is scanned for TIMs; the first 64 receive BIGTIM/00.png to BIGTIM/63.png aliases.
- Images embedded as HMD image primitives are converted to PNG, including those in mapped door and room HMD files.

The tool does not yet convert HMD geometry or door .BIN animation data. Use tools/export_stage_rooms.py for static room OBJ geometry.

### Root packed archives

OBJ.DAT, EV_OBJ.DAT and ITEMDAT.DAT are indexed by block-sector tables in TEST.BIN. The tool implements the game's LZSS unpacking, including split blocks with three parts. It extracts the PC-path resources listed in modfs_pack.h with CRC checks and scans unpacked blocks for TIM images.

Other registered root files—including ROOMENV.DAT, STAGPROG.BIN, ENEMPROG.BIN, TEST.BIN, NOISE.BIN, CONFFILE.BIN and UI resources—are retained as raw files. Their full internal formats are not all decoded to human-readable data by this release.

### M and X folders

Registered M/*.STR and X/*.STR streams are preserved raw in their original paths. This offline tool does not decode MDEC movie frames or XA/VAG audio channels. RESPeCt's in-game extraction and movie_dump functionality remain the route for runtime-synchronized movie frames and stream WAVs.

## TIM conversion

The converter supports the 4-bit indexed, 8-bit indexed and 16-bit direct-colour TIM formats recognized by RESPeCt's current TIM scanner. All CLUT palettes are written as additional -01.png, -02.png, etc. Zero-valued RGB555 pixels are transparent; non-zero values (including STP black) are opaque. 24-bit TIMs are not converted by this release. PNG is the normalized image format; original TIM/HMD/BIN data remains preserved separately.

## Scope and known limits

- Input must already be extracted from the disc; ISO/BIN/CUE/CHD reading is not implemented.
- The tool uses the 120 file entries currently registered in disc_ids.h; unlisted files are not considered known resources.
- Raw originals are retained, but unknown BIN/DAT formats are not guessed or parsed.
- Door .BIN animation, HMD model geometry, STR video frames and XA/VAG-to-WAV conversion are not implemented here.
- ROOMENV.DAT is retained raw; this release does not yet emit room scripts, door links, spawn lists or stage metadata as human-readable files.

## Reports and test coverage

Exit codes: 0 means no warnings; 3 means extraction completed with warnings such as missing inputs or CRC mismatches; 1 is a fatal I/O/format error; 2 means required tables are missing.

Run the asset extraction fixtures with:

    py tools\tests\test_disc_asset_extractor.py

Run the room geometry exporter tests with:

    py tools\tests\stage_exporter_test.py

The six asset-extractor tests use synthetic TIM, HMD, table and LZSS fixtures. The tool has not yet been run end-to-end against the complete original disc directory in this development session; the manifest and CRC warnings will show which table mappings match the specific extracted disc revision.
