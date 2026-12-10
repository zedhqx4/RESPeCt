# Door Exporter v2 — source bundle

This directory stores a compact source snapshot for the door HMD exporter v2. The archive is split into six ordered pieces so Git can store the binary payload without changing its bytes:
- `source.tar.xz.part00` through `part04`: raw binary slices.
- `source.tar.xz.part05.b64`: Base64 text for the final slice.

Run the restore helper from the repository root.

**Windows PowerShell**
```powershell
py .\tools\releases\door-exporter-v2\restore_source.py
py .\tools\tests\test_door_exporter.py
```

**Linux**
```sh
python3 tools/releases/door-exporter-v2/restore_source.py
python3 tools/tests/test_door_exporter.py
```

The restore script rebuilds the archive and extracts only its `tools/` subtree. It deliberately ignores the archive's top-level README so it cannot replace the repository README. Existing local tool files are not overwritten.

The door exporter uses the existing `tools/export_stage_rooms.py` module on this branch for shared HMD/texture parsing. Keep that dependency in place.

## DOOR_00 camera reference

The original HMD stores a GTE projection distance of 400; it does not store a physical sensor size. The game configures a 320×240 projection viewport:
- Horizontal FOV: 43.602819°
- Vertical FOV: 33.398488°
- Aspect ratio: 4:3

For Unreal Engine 4.23's default CineCamera filmback (24.89×18.67 mm), the horizontal FOV corresponds to approximately 31.1125 mm focal length. Those sensor dimensions are an Unreal equivalent, not physical values from the PS1 asset.

The Blender 2.79 workflow uses the Khronos glTF-Blender-IO release tagged `2.79`:
https://github.com/KhronosGroup/glTF-Blender-IO/releases/tag/2.79
