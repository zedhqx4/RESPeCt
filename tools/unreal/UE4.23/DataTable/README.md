# UE 4.23 DataTable schema for camera attachment rotations

The derived attachment-rotation CSV must be imported with the row struct
`FRESPeCtDoorCameraRotationRow`, added to the glTFForUE4 runtime module in
`Overlay/Source/glTFForUE4/Public/glTF/glTFImporter.h`.

This is **not** the raw PS1 camera-parameter struct `FRESPeCtDoorCameraRow`
from `RESPeCtDoorCameraData.h`. That raw struct describes source HMD values
(`ProjectionValue`, `InitialMatrix00...`, etc.) and does not match the
derived rotation CSV.

## Import

1. Build/rebuild the UE 4.23 plugin so UHT registers
   `FRESPeCtDoorCameraRotationRow`.
2. In the Content Browser, create a DataTable and select
   `RESPeCtDoorCameraRotationRow` as its row type.
3. Import `RESPeCt_Camera_Attach_Rotations_UE_DataTable.csv`.
4. The first CSV column is `Name` and becomes the DataTable row key
   (`DOOR_00` ... `DOOR_A4`). The remaining 19 CSV columns map exactly,
   in order, to the 19 UPROPERTY fields in the row struct.

## Validation performed

- 154 records; 154 unique row names.
- CSV columns and UPROPERTY names match exactly (19/19, including order).
- First column is `Name`; `DoorID` remains available as a normal FString
  property.
- The quaternion is stored as XYZW; the companion Euler fields are
  Roll/Pitch/Yaw degrees.

Schema validation is not a substitute for testing the DataTable import in
the target UE 4.23 editor. The plugin must compile first so the row type is
available to Unreal.
