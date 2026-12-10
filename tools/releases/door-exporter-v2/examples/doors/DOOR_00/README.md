# DOOR_00 — animated GLB scene sample

This is a scene reconstruction from the PS1 `DOOR_00.HMD` / `DOOR_00.BIN`
pair. It is a rigid-object hierarchy, not a skeletal animation.

## Contents

- Two independent geometry blocks: the main leaf and the smaller
  handle/lever-like part.
- Original coordinate hierarchy: pivot → leaf → handle.
- The three source animation tracks, represented as six `LINEAR` glTF
  channels (translation and rotation for each animated coordinate node).
- The FIX camera as a real glTF camera parented to its own animated Empty.
- One texture image embedded in the GLB.

The GLB contains 321 samples per channel: the initial state plus 320 source
updates at 30 updates per second. Blender 2.79's Khronos glTF I/O add-on
imports the node hierarchy, Empty objects, Camera object and transform actions.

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
