# PC loose stage-room exporter

tools/export_pc_stage_rooms.py is an independent extractor for the PC release's loose resources under:

PCDELETE/PSX_DATA/stage/STAGExx/ROOMCODE/ (for example, `STAGE0D/0D00/`).

It does not read PS1 STGBG*.BIN archives and does not use the PS1 modfs_pc.h segment table. It uses its own `pc_stage_shared.py` HMD/TIM decoding and OBJ/MTL helpers. The PS1 archive exporter is restored to its earlier known-good geometry baseline; PC source discovery and texture scanning remain isolated.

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
- Texture resolution is source-scoped, not a flat search across every HMD in the room. Each polygon first searches image primitives embedded in its own geometry HMD. Only when that HMD has no matching image does it search room-local TIM banks, then image-only HMD sidecars, then explicit fallback sources. Different HMDs can reuse the same VRAM/CLUT coordinates for different pictures. Within a source tier, a polygon is assigned only when exactly one complete CLUT/TPAGE/UV candidate matches; ambiguities are recorded, never ranked by image size. The manifest reports `textures.resolution_scope_counts`. Unused images and palette rows are not written into the room's texture folder.
- Unresolved polygons keep their diagnostic information in manifest.json. The PC inventory lists every scanned file and all recognized TIM/HMD image sources.
- Every readable source file is preserved, even when it is not currently recognized or referenced by a polygon. HMD files are copied to `raw_hmd/`; all other files (including BIN, DAT, TIM, PAK, extensionless, and nested resources) are copied to `raw_resources/room/`, preserving their relative paths. `used_by_room` remains a separate manifest flag and does not control whether a file is archived.

Each room output contains the geometry OBJ, textured OBJ, MTL, selected PNG textures, every raw HMD and other room resource, and the manifest with PC-specific source inventory. The manifest records each file's scan result, archive destination, and whether it contributed texture data used by the room.

Output defaults to stage_export_pc, deliberately separate from the PS1 stage_export output.

## Tests

```bat
py tools\tests\pc_stage_exporter_test.py
```

The tests cover all-extension recursive room discovery, TIM blocks embedded in BIN and unknown extensions, stage/room filtering, and preservation of every readable room file (including unused BIN/DAT and nested resources). They use synthetic assets; a full validation still needs to be run against the actual PC PSX_DATA\stage directory.
