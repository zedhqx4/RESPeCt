# DOORANM camera socket review (2026-12-11)

This directory preserves the calibration record and inputs used for the reviewed GLB package.

## Recorded output

- Archive: `RESPeCt_DOORANM_154_GLB_CAMERA_SOCKET_REVIEWED.zip`
- Size recorded by the generation audit: 12,824,850 bytes
- SHA-256 recorded by the generation audit: `29c8808e0d4a5e6abb658c36112888962c554b15fb6853f4c0db95024d0ef088`
- GLBs in the audit: 155
- Animation samples checked by the calibration script: 47983
- Per-door corrections applied: 25
- Script-reported errors: 0
- ZIP integrity test at generation time: passed

## Files preserved here

- `tools/dooranm/calibrate_door_camera_sockets.py`: calibration/rebuild script.
- `tools/dooranm/RESPeCt_DOORANM_CAMERA_RIG_MAP_UE423.csv`: per-door camera/animation map.
- `docs/dooranm/RESPeCt_DOORANM_154_GLB_CAMERA_SOCKET_REVIEWED_AUDIT.json`: full per-door audit.

## Important recovery note

The final reviewed ZIP itself was not present in the persistent Library or repository when this backup was made. The Library does contain an earlier `RESPeCt_DOORANM_154_GLB_CM_MOTION_FIXED.zip`, but its accompanying audit shows that only the DOOR_00 scene had a `GameCamera`; the other 153 regular door scenes did not. It is **not** the `CAMERA_SOCKET_WORLDSPACE` input named in the reviewed audit and must not be fed to the calibration script as though it were that input.

This commit preserves the exact tool, map, and audit so the work is not lost again. It does not pretend that the 12.8 MB reviewed archive is included.

## Import status and known observations

The audit records the GLB-side sampled-transform checks only. It is not proof of a successful import into Blender 2.79 or Unreal Engine 4.23; those imports still need to be tested.

The archive contained both `DOOR_00/scene/DOOR_00.glb` and the additional `DOOR_00/scene/DOOR_00_SKELETAL_CAMERA_CM_SCALE1.glb` variant. They are two package entries for different purposes, not two separate doors. The first DOOR_00 orientation was reported as lying sideways and remains a separate root-orientation adjustment; do not rotate the other doors to compensate.
