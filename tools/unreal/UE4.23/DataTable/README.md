# UE 4.23 DataTable — RESPeCt camera world transforms

The rotation-only table and `FRESPeCtDoorCameraRotationRow` are superseded.
Use the full world-transform table and `FRESPeCtDoorCameraWorldRow` declared
in the glTFForUE4 overlay header:

`Overlay/Source/glTFForUE4/Public/glTF/glTFImporter.h`

## Files

- `RESPeCt_CameraWorld_UE423_DataTable.csv`: 154 DataTable rows, one per door.
- `RESPeCt_CameraWorld_UE423_AllSamples.csv`: 47,730 evaluated camera world-transform samples, including animated positions and rotations.
- `RESPeCt_CameraWorld_UE423_AUDIT.json`: validation summary.
- `RespCameraWorldRow.h`: standalone copy of the same row schema for reference.

## Import

1. Rebuild the UE 4.23 plugin so UHT registers `FRESPeCtDoorCameraWorldRow`.
2. Create a DataTable and choose `FRESPeCtDoorCameraWorldRow` as the row type.
3. Import `RESPeCt_CameraWorld_UE423_DataTable.csv`. The first column `Name` is the row key (`DOOR_00` ... `DOOR_A4`). The dotted headers map to nested `FVector` and `FRotator` members.
4. For a CameraComponent attached to an imported camera anchor/socket, use `CameraLocalRotation` (yaw -90 degrees), set relative location to zero, and do not apply `CameraWorldLocation` as a relative offset. The animated socket supplies the position.
5. The `CameraWorldLocation` and `CameraWorldRotation` fields are the frame-0 transform in `DoorAssetRoot` space. They equal level world coordinates only when the door actor/root is at identity.
6. Use `AllSamples.csv` to reconstruct or audit the complete animated camera trajectory if the importer does not preserve the camera node's animation.

## Coordinate conversion used

- PS1 source to RESPeCt GLB payload: `S = diag(1,-1,-1)`; source unit conversion is `0.1 cm` per PS1 unit.
- glTFForUE4 UE 4.23 defaults: `bSwapYZ=true`, `bInverseX=false`. Translation becomes `(X,Z,Y)`; rotations are conjugated by the Y/Z-swap basis.
- Full world transform: evaluate every local node transform through its parent chain, then convert the accumulated matrix into UE space. This includes animated ancestor tracks.
- glTF camera axes are local `-Z forward`, `+Y up`; after the importer basis conversion these become UE `-Y forward`, `+Z up`. UE CameraComponent uses `+X forward`, so the local yaw correction is `-90°`. It is applied in UE local space after basis conversion, not baked into the PS1 matrices.

## Validation performed

- 154/154 doors processed.
- 47,730 world-transform samples evaluated.
- 150 doors have animated camera position.
- 26 doors have animated camera rotation.
- DOOR_15 and DOOR_16 have no camera animation keys and use their static source matrix.
- 0 missing camera coordinate nodes, hierarchy cycles, or invalid converted rotation matrices.

### Control values

- DOOR_00 frame 0: camera position `(0, 270, 130) cm`; camera rotation `(Roll=0, Pitch=0, Yaw=-90)`; Forward `(0,-1,0)`; Up `(0,0,1)`.
- DOOR_0A frame 0: camera position `(0, -498.8, 450) cm`; camera rotation approximately `(Roll=0, Pitch=-39.9902, Yaw=90)`; Forward approximately `(0,0.766154,0.642657)`; Up approximately `(0,-0.642657,0.766154)`.

Schema registration is in the plugin source. A real UE 4.23 editor import/build test is still required before calling the plugin package complete.
