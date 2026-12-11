# RESpeCt PS1 Door Exporter

`export_door_assets.py` extracts door assets indexed by `modfs_pc.h` from
`B/DOORANM.BIN` on the matching USA PS1 disc revision. It validates the CRC
for every HMD/BIN segment before parsing it. The script reuses the stage
exporter's TIM decoding and PS1 texture-coordinate helpers.

## Usage

From the repository root on Windows:

```powershell
py tools\export_door_assets.py "H:\Games\Resident Evil Survivor\extract\B\DOORANM.BIN" --door 00 --output ".\door_export"
```

Extract every complete door pair listed in `modfs_pc.h`:

```powershell
py tools\export_door_assets.py "H:\Games\Resident Evil Survivor\extract\B\DOORANM.BIN" --all --output ".\door_export"
```

Options:

- `--door XX`: one hexadecimal door ID, such as `00`, `2A`, or `A4`.
- `--all`: all complete door pairs in the table.
- `--rotation-x DEGREES`: axis correction for exported mesh vertices; **default is 180**.
- `--face-direction inward|outward`: triangle winding; default is `inward`.
- `--no-raw`: omit duplicate HMD/BIN source copies.
- `--table PATH`: alternate `modfs_pc.h`-format table.

The default geometry conversion is:

```text
PS1 vertex (X, Y, Z) -> exported vertex (X, -Y, -Z)
```

This is the corrective 180-degree rotation around X. It is baked into the OBJ
vertices, not an extra rotation that must be added in Unreal. Reimport the
corrected OBJ rather than stacking another 180-degree actor rotation on top.

## What changed in the HMD parser

The extractor no longer searches all of the HMD for candidate primitive
folders and chooses the candidate with the largest polygon count. That global
ranking was the reason a complete part could disappear. Instead it follows
the HMD root directory exactly as `n_model_Bind()` does:

1. Read every non-null model-block root slot from the HMD header.
2. Walk every unit in that slot's linked unit chain.
3. Read every category-0 primitive descriptor in the chain.
4. Decode the textured PS1 polygon types (`FT3`, `FT4`, `GT3`, `GT4`,
   plus the previously missed `FT4L` and `GT4L`) and the untextured types
   (`F3L`, `F4L`, `F4_DIV`, `G4_DIV`).
5. Retain unsupported descriptors in the manifest, but fail the export if any
   unsupported descriptor has a non-zero polygon count. Never replace an
   undecoded surface with a vertex cloud and call it a finished door.
6. Associate model-block slot `b` with coordinate record `b - 1`, matching
   `n_model_Bind()`'s `coords + (i - 1) * 0x50` mapping.

The exported OBJ remains one combined file for easy inspection, but each
active HMD model block is emitted as a separate named OBJ object. This allows
Blender's OBJ importer to preserve rigid parts as separate objects. The
manifest and `animation.json` include block index, HMD root pointer, unit
chain, primitive groups, and coordinate-node word offset.

## Output per door

- `geometry/DOOR_XX_textured.obj`: complete triangulated surfaces, with one
  descriptively named OBJ object per active HMD model block (for example
  `DoorPanel` or `DoorAccessory`). Source block/coordinate identifiers are
  stored in a metadata comment, not exposed in the object name. It is emitted
  when all textured polygons have a resolved TIM/CLUT/TPAGE/UV association.
- `geometry/DOOR_XX_geometry.obj`: complete geometry-only output, always
  emitted with the same object split and naming. It is the safe fallback when
  any textured polygon has an unresolved texture association.
- `geometry/DOOR_XX.mtl`: material definitions.
- `textures/TIM_XX.png`: TIM images decoded from the paired BIN.
- `animation.json`: original animation tracks, coordinate hierarchy, explicit
  `model_blocks[]` ownership, and the raw FIX Camera parameters/coordinate link.
- `manifest.json`: source CRCs, geometry groups, model-block mappings,
  textures, animation summary, unsupported descriptors, expected triangle
  count, actual OBJ face count, and per-polygon unresolved texture diagnostics.
- `raw/`: original HMD/BIN source copies unless `--no-raw` is used.

## Animation data

`animation.json` is the extracted source data, not an Unreal animation asset.
The generated GLB is the complete animated scene: its nodes preserve the rigid
part hierarchy, transforms, synchronized `OpenDoor` channels, and FIX camera.
For Blender 2.79 / Unreal 4.23, use the GLB-to-FBX converter below. It turns
the GLB node hierarchy into an armature and binds each rigid mesh to its
corresponding bone with full vertex weight; it does not approximate the motion
by rebuilding an OBJ or by discarding the existing GLB animation.

- `tracks[]`: one animation track per animated coordinate node.
- `coordinate_list_index`: which coordinate list the track targets.
- `coordinate_node_word_offset`: the node's word offset inside that list; it
  is not a simple sequential bone number.
- `keys[]`: source transform samples. `translation_raw` is signed PS1 X/Y/Z;
  `rotation_raw` is signed PS1 RX/RY/RZ.
- `duration_units`: source duration (`duration_byte * 16`). The original runtime
  advances the track by `speed_raw` each game update. Runtime duration is
  `duration_units / abs(speed_raw)` updates.
- `coordinate_nodes[]`: initial transform and parent word offset for animated
  nodes, their ancestors, nodes that own geometry blocks, and the FIX Camera node.
  Static model parts are retained even when the HMD has no animation driver.
- `model_blocks[]`: the active HMD blocks and the coordinate node to which the
  game binds each model part.
- `camera`: the FIX Camera and projection driver IDs, pointer offsets, PS1
  View/LookAt values, camera coordinate-node offset, and matching animation
  track index. This data is extracted from HMD pointer section 2; it is not a
  manually authored per-door camera table.

## Generated rig and geometry names

The visible asset hierarchy no longer exposes raw labels such as
`Coordinate_Node_61` or `ModelBlock_03`. The builder assigns names from each
HMD's actual coordinate relationships, animation changes, and model-block
geometry:

| Generated name | Meaning |
|---|---|
| `DoorAssetRoot` | Scene root |
| `DoorPivot` | Transform ancestor whose track changes rotation but not translation |
| `DoorSlide` | Transform ancestor whose track changes translation but not rotation |
| `DoorMotionRoot` | Transform ancestor whose track changes both |
| `DoorAssemblyRoot` | Static root for the geometry hierarchy |
| `DoorPanel` | Dominant rigid surface part |
| `DoorPanel_02` etc. | Additional panel-sized rigid parts |
| `DoorAccessory` | Clearly smaller secondary part; not automatically called a handle |
| `CameraRig` | HMD coordinate node that drives the FIX camera |
| `CameraMotionRoot` | Animated ancestor of the camera coordinate |
| `CameraRigTransform` | Static intermediate coordinate in the camera chain |
| `GameCamera` | Perspective camera child of `CameraRig` |
| `DoorRigTransform` | Structural coordinate with no more specific inferred role |
| `DoorPartAssembly` | One coordinate shared by multiple rigid geometry parts |
| `DoorAuxiliaryMotion` | Animated coordinate not classified as camera or door-part motion |

Repeated roles receive a readable suffix such as `_02`. These are structural
names, not guesses about a specific handle, hinge, or sliding mechanism. For
example, the exporter only calls a node `DoorPivot` when its source track
actually rotates without translating.

The same names are used for OBJ objects and GLB meshes/nodes. Original
identifiers remain available as metadata: `ps1CoordinateNodeWordOffset`,
`sourceModelBlockIndex`, `sourceCoordinateNodeWordOffset`, animation track
indices, and the exported manifest's `display_parts[]`. This keeps exact
source traceability without cluttering the Blender/Unreal hierarchy with
binary offsets.

## Door animation entity semantics

Each HMD entry is one complete door-animation entity. DoorA-Entry and
DoorB-Exit are separate entities/assets, not two clips on one combined door.
All transform tracks from one HMD (leaf, handle, camera or other driven
coordinates) stay synchronized as channels in that entity's single opening
clip. Model blocks are rigid parts belonging to the entity; they are not
independent doors. Distinct HMD entries are never merged, even when they share
the same BIN geometry or textures.

The OBJ mesh gets the X=180 basis conversion by default. The Unreal importer
must apply the corresponding basis conversion to animation transforms too.
In matrix form, `S = diag(1,-1,-1)`: translations use `S * T`, and rotation
matrices use `S * R * inverse(S)`. Convert the game's rotation convention to
matrices/quaternions rather than guessing sign changes to Euler angles.

## FIX Camera rig generation

The extractor follows HMD pointer section 2 for each door. It reads
the eight signed words at the camera-parameter pointer and resolves the
camera-coordinate pointer against the coordinate-list base. It then requires
exactly one animation track for that coordinate node and retains the node even
when it is not attached to a drawable model part.

The category-7 driver scan (`0x07020100` FIX Camera and `0x07000100`
projection) is recorded as corroborating metadata, not used as a fatal gate:
valid camera pointer records can exist even when those driver words are not
visible in the model-block root-chain scan. The generated `animation.json`
and GLB preserve whether each driver type was actually observed.

The GLB builder creates one real glTF perspective camera node named
`GameCamera` for every door. That node is a child of `CameraRig`, the semantically named HMD
coordinate node driven by the camera's animation track. Its exact word offset
remains in `ps1CoordinateNodeWordOffset`. The coordinate node supplies the
animated position and orientation; `GameCamera` supplies only the
camera-local transform.

The complete 154-entry camera map was checked against the extracted
HMD camera records. All 154 use the same local FIX parameters:
`View=(0,0,0)` and `LookAt=(0,0,1)`. Therefore the source driver's local
view matrix is identity for every currently mapped entry:

- screen twist is `-1` degree, and `n_gs_RotateZDeg` integer-divides its
  angle by 360, producing zero;
- the X-axis and Y-axis alignment rotations both resolve to identity because
  the reference direction is exactly local +Z;
- the translated view point is zero;
- the driver then composes the inverse of the animated super-coordinate.

Consequently, inverting the source view matrix gives exactly the evaluated
camera coordinate's world transform. The glTF GameCamera child must have
**zero local translation and identity local rotation**. For a coordinate
with an animation track, the game's animation handler rebuilds that node's
local matrix from the interpolated key rotation and translation; it does not
multiply the key rotation by the coordinate record's static initial matrix.
Untracked ancestors still contribute their initial transforms when the camera
hierarchy is composed. The node offset and track index vary; they must be read
from each HMD, not hardcoded. DOOR_15 and DOOR_16 have a camera track with zero
key samples, so their camera coordinate is retained as a static node rather
than discarded.

The glTF camera's local forward axis is -Z and up is +Y. The genuine
FIX camera remains GameCamera, an identity-local child of the HMD camera
coordinate node. That coordinate node's evaluated world transform is the
source camera transform for each door.

The HMD's projection value is the GTE projection distance, not an FOV. For the
source 320x240 viewport and projection distance 400, the exporter creates a
4:3 glTF perspective camera with a vertical yfov of 33.398488 degrees
(equivalent horizontal FOV 43.602819 degrees). The HMD does not supply clip
planes; the GLB's 1 cm near plane is an exporter default, not recovered game
data.

The GLB validator requires exactly one GameCamera, checks that its parent is
the HMD camera coordinate node, verifies that this parent is driven by the
recorded camera track, and checks the identity camera-local transform and
forward/up axes. This is a structural/source-profile check; Blender 2.79 and
Unreal 4.23 visual/import testing remain separate.

### Unreal CameraComponent socket

A universal child quaternion is not valid for all HMD entries. The socket is
therefore a separate node directly under DoorAssetRoot, not a child of
GameCamera. For each door and every camera-track sample, its world transform
is rebuilt from the evaluated GameCamera world matrix:

- socket +X follows the evaluated camera's transformed glTF -Z forward vector;
- socket +Z follows the evaluated camera's transformed glTF +Y up vector;
- socket +Y is +Z cross +X, preserving a right-handed frame;
- socket translation is the evaluated camera position.

The resulting socket gets its own per-door translation and rotation animation.
This is deliberately a world-space track, so Blender/FBX/Unreal do not have to
compose a fixed socket correction through a differently oriented parent bone.
DOOR_15 and DOOR_16 have zero keys on the camera coordinate itself. The
socket sampler still evaluates every animated ancestor in the camera chain;
the socket is static only when the complete camera hierarchy has no animated
tracks. Attach the Unreal CameraComponent to the CameraComponentSocket bone
with identity relative transform.

The socket node is a bone anchor in the FBX, not a serialized
USkeletalMeshSocket object. A named Unreal socket can be created in the UE
Editor on the CameraComponentSocket bone if the Blueprint requires a named
socket rather than direct bone attachment. No fixed yaw is applied.

**Rebuild existing exports:** previously generated animation.json files do
not include the FIX Camera pointer data. Re-run export_door_assets.py from
the original B/DOORANM.BIN before running build_door_glbs.py.

## Legacy Blender 2.79 scene fixture

`tools/examples/doors/DOOR_00/` retains an older DOOR_00 GLB for inspecting the
legacy Blender scene/import path. It is **not** the source of truth for camera
orientation and is not used by the current generic builder:

- `DOOR_00.glb`: legacy rigid meshes, coordinate hierarchy, animation tracks,
  and a manually prepared camera child.
- `camera_calibration.json`: projection math only; it does not define a
  universal Unreal camera rotation.
- `README.md`: explains the fixture's legacy status and current rebuild path.

Any older guide that tells you to apply a fixed `Yaw=270°` to the Unreal camera
component is deprecated. The socket orientation must be derived from the
per-door FIX camera node's forward/up vectors and the importer's actual
 glTF-to-UE coordinate conversion.

Run the helper from Blender 2.79's Text Editor:

```text
Text Editor -> open tools/open_DOOR_00_in_blender279.py -> Run Script
```

Install the official [Khronos glTF-Blender-IO 2.79 release](https://github.com/KhronosGroup/glTF-Blender-IO/releases/tag/2.79).
The helper looks for the bundled sample at
`tools/examples/doors/DOOR_00/DOOR_00.glb`. It sets the scene to 30 FPS and
320 updates, and uses a 640x480 render size so the 4:3 projection is preserved
at double the game's 320x240 viewport resolution.

The checked-in `DOOR_00.glb` is a legacy scene fixture and is not used as an
output or camera-orientation reference by the current builder. Build every
door through the same generic path after re-extraction:

```powershell
py tools\build_door_glbs.py .\door_export --output-root .\door_glb_export
```

The output for each independent door entity is
`DOOR_XX/scene/DOOR_XX.glb`. Use `--door XX` (repeatable) to select entries.
There is no special-case door or bundled-camera substitution: DOOR_00 and all
other HMD entries are constructed from their freshly extracted source data.

The builder keeps the one-entity/one-clip rule: every HMD entry produces its
own GLB, and the rigid-part tracks from that HMD are synchronized in its one
`OpenDoor` clip. It never combines opposite-side HMD entries, even when they
share a BIN. OBJ V coordinates are converted to glTF T coordinates once
(`T = 1 - V`). Doors without a complete texture association use the complete
geometry-only OBJ rather than guessed UVs.


### Legacy camera-socket batches: do not use as final assets

Earlier camera-socket work aimed some sockets toward the centroid of the door
mesh when the source camera differed by more than a threshold. That was not a
valid reconstruction of the game's camera: the mesh centroid is not the
camera's look-at target, and the view is expected to continue through the
opening into the destination space. Those centroid-corrected socket packages
and their numeric audits are superseded. They must not be treated as accepted
camera orientation, even when their socket animation reproduces its own
calibration formula.

The correct source is the actual FIX Camera transform. Do not add a yaw,
aim-at, centroid, or other per-door visual correction. The root-level
`CameraComponentSocket` must be made from the evaluated `GameCamera` world
transform at each source camera sample:

- UE socket +X must match GameCamera's transformed glTF -Z forward axis.
- UE socket +Z must match GameCamera's transformed glTF +Y up axis.
- UE socket +Y must be +Z cross +X.
- The socket origin must equal the GameCamera origin.

The repository helper
`tools/dooranm/calibrate_door_camera_sockets.py` now only rebuilds that exact
axis mapping. It rejects missing camera/socket nodes, and its post-write audit
checks forward, right, up, and position at every source sample. It does not
use mesh geometry to choose a view direction.

The FBX converter repeats the same comparison after importing the GLB and at
every baked animation frame. A socket that is orthogonal but points in a
different direction is rejected. This is a numeric transform check, not a
substitute for final visual inspection in Blender 2.79 and Unreal 4.23.

The file
`docs/dooranm/RESPeCt_DOORANM_154_GLB_CAMERA_SOCKET_REVIEWED_AUDIT.json`
is retained as a correction record with status `SUPERSEDED_REJECTED`; it is
not a passing audit for the current pipeline. The old projection contact
sheets likewise do not count as a complete per-door visual review.

**Important:** the older GLB archives created before the per-door FIX Camera
pointer metadata are not valid input for this socket rebuild. They preserve
the original geometry and animation data, but most entries do not contain a
real `GameCamera` node. Re-extract the existing `DOORANM.BIN` with the current
`export_door_assets.py`, then rebuild every scene GLB through
`build_door_glbs.py`. Do not use the old centroid-corrected socket package
as a starting point or replace the door animation with a newly guessed one.

Attach Unreal's `CameraComponent` to the `CameraComponentSocket` bone with
identity relative transform. Do not rotate the component to compensate for
the asset. The converter exports the socket anchor as a bone; Unreal may
create a named `USkeletalMeshSocket` on that bone if the Blueprint needs a
named socket rather than direct bone attachment.

## Animated skeletal FBX for Blender 2.79 / Unreal 4.23

Do **not** export the OBJ as the animated asset. Keep the GLB produced by
`build_door_glbs.py`; it already contains the mesh nodes, hierarchy, animation
channels, and FIX camera. Convert that existing GLB directly:

```cmd
blender.exe --background --python tools\convert_door_glb_to_fbx_blender279.py -- ".\door_glb_export" ".\door_fbx_export"
```

A single file can be converted without rebuilding the directory:

```cmd
blender.exe --background --python tools\convert_door_glb_to_fbx_blender279.py -- ".\door_glb_export\DOOR_00\scene\DOOR_00.glb" ".\door_fbx_export"
```

The converter uses the Blender 2.79 Khronos glTF add-on to import the **GLB
itself**. It does not read OBJ files or regenerate animation from
`animation.json`. It then:

- creates an armature bone for every imported GLB transform node, retaining
  the GLB's semantic node names and parent hierarchy;
- binds each rigid mesh to its own corresponding bone with weight 1.0, so
  doors with sliding parts, rotating parts, accessories, or multiple moving
  sections keep their independent motion;
- bakes the imported synchronized node animation into one `OpenDoor` action
  at 30 FPS, using the frame range found in the imported GLB rather than a
  hard-coded duration;
- preserves `CameraRig`, `GameCamera`, and the root-level
  `CameraComponentSocket` node as bones. The socket bone has its own per-door
  world-space animation and is parented to `DoorAssetRoot`, not `GameCamera`.
  The converter does not create a second socket or apply a post-import
  quaternion. It validates the imported socket against the evaluated camera
  axes and position in the rest pose and on every baked animation frame; a
  mismatch aborts that door's FBX export.

Output per door:

- `DOOR_XX/DOOR_XX.fbx`: skeletal mesh, armature, rigid bone weights, and
  baked `OpenDoor` take.
- `DOOR_XX/DOOR_XX.camera_socket.json`: source coordinate/track metadata,
  camera bone names, socket axis mapping, and the instruction to attach the
  UE camera component with identity relative transform.
- `FBX_BUILD_REPORT.json`: batch success/failure report.

Import the FBX into UE as a **Skeletal Mesh** with its animation enabled. The
skeletal hierarchy includes `CameraComponentSocket`; attach the UE camera
component to that bone, or create a UE socket on that bone if your Blueprint
expects a named socket. The converter does not modify or replace the GLB files.

The converter requires the Khronos glTF-Blender-IO add-on compatible with
Blender 2.79 and Blender's FBX exporter. Structural code review is not a
substitute for running it in that exact Blender build and checking the result
in UE 4.23; those runtime import/playback checks remain outstanding until
performed.

## FIX camera calibration for DOOR_00

The HMD does not store a physical sensor size or focal length. It stores a GTE
projection distance of `400`, applied by `n_gs_ScreenBlock()` through
`n_gte_SetGeomScreen(400)`. The game's display initialization configures a
`320x240` drawing/display rectangle (`0x140 x 0xF0`). Therefore the equivalent
perspective fields are:

| Value | Result |
|---|---:|
| Projection distance | 400 source screen-space units |
| Viewport | 320 x 240 |
| Aspect ratio | 4:3 (1.333333) |
| Horizontal FOV | 43.602819 degrees |
| Vertical FOV | 33.398488 degrees |
| Diagonal FOV | 53.130102 degrees |

The formulas are `HFOV = 2 * atan(width / (2 * projection))` and
`VFOV = 2 * atan(height / (2 * projection))`.

For an ordinary UE 4.23 `CameraComponent`, use the horizontal FOV value
`43.602819` degrees and aspect ratio `4/3`. For a UE 4.23 `CineCameraComponent`,
a useful *equivalent* using the engine's default Super35 4-perf filmback
(24.89 x 18.67 mm) is approximately `31.1125 mm` focal length. This is only a
matching filmback/focal-length pair; it is not evidence that the PS1 game used
that physical sensor or lens. The original HMD contains no such physical
camera specification. Near/far clip planes are also not supplied by the HMD.

## Validation status

The HMD/BIN directory audit covers all **154 unique door IDs** in
`modfs_pc.h`. For every pair, the indexed HMD and BIN segments were extracted
from the uploaded `B/DOORANM.BIN` and passed their table CRC checks. The
structural pass also walked the HMD pointer sections, active model-block
chains, supported primitive descriptors and vertex-index bounds, coordinate
parent links, animation track directories, and each BIN's TIM block directory.

The transform-track audit shows why one fixed door rig would be wrong. Based
on time-varying tracks that affect a geometry node or one of its ancestors,
the 154 entries divide into 92 with rotational changes only, 32 with
translational changes only, 9 with both, and 21 with no varying mesh-affecting
track. These are source-transform signatures, not hand-assigned semantic
labels or a substitute for visual review.

The exporter preserves model blocks, coordinate hierarchy and raw animation
tracks; it does **not** assume every door has a handle or rotates on a hinge.
The GLB builder emits separate HMD entities with synchronized component
tracks and applies the OBJ-to-glTF V conversion once. Both the OBJ exporter and
GLB builder fail closed on undecoded drawable primitive descriptors.

Run the full geometry audit after extraction:

```powershell
py tools\audit_door_exports.py .\door_export
```

The audit compares the primitive-derived surface total, manifest, every
model-block face count, and both OBJ outputs. The GLB builder independently
checks the OBJ surface count against the generated GLB's indexed triangle
count. It rejects zero-face doors, point-cloud/line primitives, count
mismatches, GLBs without exactly one `OpenDoor` clip, and FIX camera nodes
whose parent or facing direction does not match the source HMD data.

The untextured PS1 formats are exported as actual polygon faces with a neutral
material. Their source vertex colours, Gouraud lighting and runtime shading
are not reconstructed yet. `DOOR_3A` and `DOOR_6B` also retain geometry but
use geometry-only fallback because their TIM/CLUT/UV associations remain
unresolved; the exporter records the exact affected polygons instead of
guessing texture links. Manual visual inspection in Blender 2.79 and
playback testing in Unreal 4.23 remain separate validation steps.

The synthetic tests cover all newly decoded primitive layouts, untextured
polygons, unresolved texture fallback, zero-face OBJ rejection, unsupported
primitive rejection, synchronized rigid-part tracks, distinct HMD entries
that share one BIN, UV conversion, GLB face-count enforcement, and point-cloud
rejection.
