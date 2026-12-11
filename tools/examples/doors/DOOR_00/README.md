# DOOR_00 — legacy GLB fixture

> **Not the production FIX Camera reference.** This bundled GLB predates the
> generic FIX Camera reconstruction and contains a manually corrected camera
> node. Do not copy its camera rotation or child transform into other doors.
> The current pipeline no longer uses this file when building DOOR GLBs.

The fixture remains only as an example of the older rigid hierarchy and
Blender 2.79 import path. To inspect the corrected camera for any door,
re-extract its HMD so `animation.json` contains the camera metadata, then run
`tools/build_door_glbs.py`. The generic builder now creates a `GameCamera`
child from the FIX driver's inverse view matrix for every entry.

## Open in Blender 2.79

1. Install the official [Khronos glTF-Blender-IO 2.79 release](https://github.com/KhronosGroup/glTF-Blender-IO/releases/tag/2.79).
2. In Blender 2.79, open `tools/open_DOOR_00_in_blender279.py` in the Text Editor.
3. Run the script. It finds this bundled GLB relative to the helper.
4. Press Space to play frames 0–320.

The script uses 30 FPS and a 640x480 render size. The source game's camera
projection is 320x240 (4:3); the doubled render resolution preserves that
aspect ratio and FOV.

## Camera calibration

The HMD supplies a GTE projection distance of 400, not a physical sensor size.
The source game configures a 320x240 viewport, which corresponds to:

- Horizontal FOV: **43.602819°**
- Vertical FOV: **33.398488°**
- Aspect ratio: **4:3**

`camera_calibration.json` contains the formulas and a UE 4.23 CineCamera
filmback/focal-length equivalent (24.89 x 18.67 mm / approximately 31.1125 mm).
Those filmback values are an equivalent chosen for Unreal, not data stored in
the PlayStation asset. The HMD does not provide a physical sensor or lens.

## Validation

`VALIDATION.json` records the GLB structure: 2 meshes, 472 triangles, 1 camera,
1 embedded image, 1 animation, 6 channels, and a 321-sample timeline. Structural
validation does not replace visual inspection in Blender or an eventual UE
4.23 importer test.
