# PC loose stage-room exporter

tools/export_pc_stage_rooms.py is an independent extractor for the PC release's loose resources under:

PCDELETE/PSX_DATA/stage/STAGExx/ROOM/

It does not read PS1 STGBG*.BIN archives and does not use the PS1 modfs_pc.h segment table. It reuses the common HMD/TIM decoding and OBJ/MTL writer so PC and PS1 exports have comparable output structure, while source discovery remains independent.

## Usage

Export all room folders:

```bat
py tools\export_pc_stage_rooms.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc"
```

Export one stage:

```bat
py tools\export_pc_stage_rooms.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --stage 0D --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc"
```

Export one room:

```bat
py tools\export_pc_stage_rooms.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --room 0D00 --output "H:\Games\Resident Evil Survivor\extract\stage_export_pc"
```

## Discovery scope

For each STAGExx/ROOM directory, the exporter recursively inspects every file inside that room directory, independent of extension or filename, including HMD, BIN, DAT, TIM, PAK, extensionless files, and nested subfolders.

- Every HMD is examined for supported room geometry. All HMDs with supported mesh groups are exported as separate mesh objects, not just the conventional _A / _B pair.
- HMDs that do not parse as room meshes are checked for embedded HMD image primitives.
- Every file's bytes are searched for valid standard TIM blocks and HMD image primitives. This includes TIM data embedded inside arbitrary BIN or other wrapper files.
- Resources from sibling room directories or the parent stage directory are not mixed into a room. The room folder is the complete candidate set for that export.
- The same strict CLUT/pixel-depth/TPAGE/UV resolver used by the PS1 exporter assigns only a uniquely matching image. It does not rank ambiguous candidates by size. A polygon with multiple possible image matches remains unresolved, and the manifest records the candidate details instead of silently assigning a potentially unrelated texture. Unused images and palette rows are not written into the room's texture folder.
- Unresolved polygons keep their separate diagnostic CLUT/TPAGE materials and report their original UVs in manifest.json. `textures.candidate_image_inventory` lists every parsed image entry with its source file, image index, pixel depth, VRAM rectangle and CLUT rectangle, even when it was not assigned.

Each room output contains the same geometry OBJ, textured OBJ, MTL, selected PNG textures, raw HMD copies, used raw resources, and manifest structure as the PS1 exporter, plus PC-specific source inventory. The manifest records every file scanned and whether it contributed texture data used by the room.

Output defaults to stage_export_pc, deliberately separate from the PS1 stage_export output.

## Tests

```bat
py tools\tests\pc_stage_exporter_test.py
```

The tests cover all-extension recursive room discovery, TIM blocks embedded in BIN and unknown extensions, and stage/room filtering. They use synthetic assets; a full validation still needs to be run against the actual PC PSX_DATA\stage directory.
