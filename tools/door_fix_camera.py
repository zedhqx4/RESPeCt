#!/usr/bin/env python3
"""Reconstruct the validated DOORANM FIX Camera child transform.

Reverse-engineering of all 154 mapped DOORANM entries found one shared
camera-local profile:
    projection distance = 400 (currently; retained per HMD)
    View              = (0, 0, 0)
    LookAt            = (0, 0, 1)

For this profile, n_gs_SetRefViewL builds an identity local view matrix:
the screen twist -1 degree is integer-divided by 360 to zero, both alignment
rotations are identity, and -View is zero. The resulting world view matrix
is the inverse of the camera's animated super-coordinate transform. Inverting
it therefore leaves the camera as an identity child of that animated
coordinate node.

This deliberately rejects other View/LookAt profiles until their exact PS1
AxisMatrix/GTE behaviour is independently implemented and tested.
"""
from __future__ import annotations

import math
from typing import Any

VIEWPORT_WIDTH = 320
VIEWPORT_HEIGHT = 240
DEFAULT_GLTF_ZNEAR_METERS = 0.01
VALIDATED_VIEW = (0, 0, 0)
VALIDATED_LOOKAT = (0, 0, 1)


def camera_projection(camera: dict[str, Any]) -> dict[str, Any]:
    """Convert HMD GTE projection distance to glTF perspective fields."""
    projection_distance = int(camera["projection_value"])
    if projection_distance <= 0:
        raise ValueError("FIX camera projection distance must be positive")
    aspect = VIEWPORT_WIDTH / VIEWPORT_HEIGHT
    horizontal_fov = 2.0 * math.atan(VIEWPORT_WIDTH / (2.0 * projection_distance))
    vertical_fov = 2.0 * math.atan(VIEWPORT_HEIGHT / (2.0 * projection_distance))
    return {
        "projection_distance_gte": projection_distance,
        "viewport_pixels": [VIEWPORT_WIDTH, VIEWPORT_HEIGHT],
        "aspect_ratio": aspect,
        "horizontal_fov_degrees": math.degrees(horizontal_fov),
        "vertical_fov_degrees": math.degrees(vertical_fov),
        "gltf_yfov_radians": vertical_fov,
        "gltf_znear_meters": DEFAULT_GLTF_ZNEAR_METERS,
        "znear_is_export_default": True,
    }


def fix_camera_local_pose(camera: dict[str, Any]) -> dict[str, Any]:
    """Return the exact camera-local identity transform for validated HMDs.

    The animated camera coordinate node is the parent. This child is a glTF
    camera (local -Z forward, +Y up), while the source coordinate node carries
    the HMD's initial transform and matching animation track.
    """
    view = tuple(int(v) for v in camera.get("view_local_raw", ()))
    look_at = tuple(int(v) for v in camera.get("lookat_local_raw", ()))
    if view != VALIDATED_VIEW or look_at != VALIDATED_LOOKAT:
        raise ValueError(
            "Unsupported FIX Camera View/LookAt profile: "
            f"View={view}, LookAt={look_at}; validated DOORANM profile is "
            f"View={VALIDATED_VIEW}, LookAt={VALIDATED_LOOKAT}. "
            "Refusing to approximate camera orientation."
        )

    projection = camera_projection(camera)
    identity = [
        [1.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
        [0.0, 0.0, 1.0],
    ]
    return {
        "translation_gltf_meters": [0.0, 0.0, 0.0],
        "rotation_gltf_xyzw": [0.0, 0.0, 0.0, 1.0],
        "rotation_gltf_matrix": identity,
        "expected_forward_gltf": [0.0, 0.0, -1.0],
        "actual_forward_gltf": [0.0, 0.0, -1.0],
        "actual_up_gltf": [0.0, 1.0, 0.0],
        "forward_alignment_dot": 1.0,
        "source_view_raw": list(view),
        "source_lookat_raw": list(look_at),
        "projection": projection,
        "transform_source": (
            "identity local FIX Camera view; inverse(world-to-view) "
            "equals the animated HMD super-coordinate transform"
        ),
        "basis_conversion": (
            "identity child transform; animated HMD coordinate already uses "
            "the exported S=diag(1,-1,-1) basis"
        ),
    }
