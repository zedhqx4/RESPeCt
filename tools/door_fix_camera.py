#!/usr/bin/env python3
"""Reconstruct the PS1 FIX Camera pose for a door HMD.

The camera node is parented to the animated coordinate selected by the HMD's
FIX camera driver. This module computes only the camera-local transform:
inverse(view_matrix_local), followed by the PS1-to-glTF basis conversion.
"""
from __future__ import annotations

import math
from typing import Any

from door_glb_core import UNIT, quat_from_matrix

BASIS = (1.0, -1.0, -1.0)
VIEWPORT_WIDTH = 320
VIEWPORT_HEIGHT = 240
DEFAULT_GLTF_ZNEAR_METERS = 0.01


def _trunc_div(numerator: int, denominator: int) -> int:
    """C/MIPS signed integer division, truncated toward zero."""
    if denominator == 0:
        raise ZeroDivisionError("FIX camera division by zero")
    quotient = abs(numerator) // abs(denominator)
    return -quotient if (numerator < 0) != (denominator < 0) else quotient


def _mat_mul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    return [[sum(a[r][k] * b[k][c] for k in range(3))
             for c in range(3)] for r in range(3)]


def _transpose(m: list[list[float]]) -> list[list[float]]:
    return [[m[c][r] for c in range(3)] for r in range(3)]


def _normalize(v: tuple[float, float, float]) -> tuple[float, float, float]:
    length = math.sqrt(sum(x * x for x in v))
    if length <= 1e-15:
        return (0.0, 0.0, 0.0)
    return tuple(x / length for x in v)


def _rotate_vector(m: list[list[float]],
                   v: tuple[float, float, float]) -> tuple[float, float, float]:
    return tuple(sum(m[r][c] * v[c] for c in range(3)) for r in range(3))


def _axis_x(sine_q12: int, cosine_q12: int) -> list[list[float]]:
    s, c = sine_q12 / 4096.0, cosine_q12 / 4096.0
    return [[1.0, 0.0, 0.0],
            [0.0, c, -s],
            [0.0, s, c]]


def _axis_y(sine_q12: int, cosine_q12: int) -> list[list[float]]:
    s, c = sine_q12 / 4096.0, cosine_q12 / 4096.0
    return [[c, 0.0, s],
            [0.0, 1.0, 0.0],
            [-s, 0.0, c]]


def _rotate_z_from_ps1_degrees(angle_degrees: int) -> list[list[float]]:
    # n_gs_RotateZDeg divides its signed degree argument by 360 before
    # passing that result to the PS1 4096-units-per-turn trig routines.
    angle_units = _trunc_div(int(angle_degrees), 360)
    angle = angle_units * (2.0 * math.pi / 4096.0)
    c, s = math.cos(angle), math.sin(angle)
    return [[c, -s, 0.0],
            [s, c, 0.0],
            [0.0, 0.0, 1.0]]


def fix_camera_local_pose(camera: dict[str, Any]) -> dict[str, Any]:
    """Mirror n_gs_SetRefViewL and return a glTF camera child transform.

    The source camera driver constructs a world-to-view matrix from View,
    LookAt and screen twist, then composes it with the inverse of its super
    coordinate. Inverting that result yields the camera pose relative to the
    super coordinate; the super coordinate itself remains the animated
    Coordinate_Node in the exported scene.
    """
    view = tuple(int(v) for v in camera.get("view_local_raw", (0, 0, 0)))
    look_at = tuple(int(v) for v in camera.get("lookat_local_raw", (0, 0, 1)))
    if len(view) != 3 or len(look_at) != 3:
        raise ValueError("FIX camera View and LookAt must each contain three signed words")
    if int(camera.get("projection_value", 0)) <= 0:
        raise ValueError("FIX camera projection distance must be positive")

    # n_gs_Fit16At8 scales all six source coordinates together only when
    # required to fit the signed 16-bit input range. The common scale cancels
    # from the direction ratios but is retained here to mirror that step.
    source_values = view + look_at
    max_abs = max(abs(value) for value in source_values)
    shift = max(0, max_abs.bit_length() - 15)
    fitted = tuple(value >> shift for value in source_values)
    fitted_view, fitted_look_at = fitted[:3], fitted[3:]
    dx = fitted_look_at[0] - fitted_view[0]
    dy = fitted_look_at[1] - fitted_view[1]
    dz = fitted_look_at[2] - fitted_view[2]
    distance = math.isqrt(dx * dx + dy * dy + dz * dz)
    horizontal = math.isqrt(dx * dx + dz * dz)

    rotation_view = _rotate_z_from_ps1_degrees(-look_at[2])
    if distance:
        # These are the signed Q12 sine/cosine values passed to AxisMatrix
        # by n_gs_SetRefViewL (axis 0x78, then axis 0x79).
        sin_x = _trunc_div(dy * 4096, distance)
        cos_x = _trunc_div(horizontal * 4096, distance)
        rotation_x = _axis_x(sin_x, cos_x)
        rotation_view = _mat_mul(rotation_view, rotation_x)
        if horizontal:
            sin_y = _trunc_div(-dx * 4096, horizontal)
            cos_y = _trunc_div(dz * 4096, horizontal)
            rotation_y = _axis_y(sin_y, cos_y)
            rotation_view = _mat_mul(rotation_view, rotation_y)

    # The view transform is [R, -R*View]. Its inverse is [R^T, View].
    # Convert the camera-local pose with S=diag(1,-1,-1), the same basis
    # already baked into the exported mesh and coordinate animation.
    camera_rotation_ps1 = _transpose(rotation_view)
    camera_rotation_gltf = [
        [camera_rotation_ps1[r][c] * BASIS[r] * BASIS[c]
         for c in range(3)] for r in range(3)
    ]
    translation_gltf = [
        view[0] * UNIT, -view[1] * UNIT, -view[2] * UNIT
    ]
    quaternion = quat_from_matrix(camera_rotation_gltf)

    expected_forward = None
    actual_forward = _rotate_vector(camera_rotation_gltf, (0.0, 0.0, -1.0))
    alignment = None
    if distance:
        expected_forward = _normalize((float(dx), -float(dy), -float(dz)))
        alignment = sum(actual_forward[i] * expected_forward[i] for i in range(3))
        if alignment < 0.99999:
            raise ValueError(
                "FIX camera orientation does not face its LookAt point "
                f"(forward dot={alignment:.8f})"
            )

    return {
        "translation_gltf_meters": translation_gltf,
        "rotation_gltf_xyzw": quaternion,
        "rotation_gltf_matrix": camera_rotation_gltf,
        "expected_forward_gltf": list(expected_forward) if expected_forward else None,
        "actual_forward_gltf": list(actual_forward),
        "forward_alignment_dot": alignment,
        "source_view_raw": list(view),
        "source_lookat_raw": list(look_at),
        "view_fit_shift": shift,
        "projection": camera_projection(camera),
        "transform_source": "inverse(n_gs_SetRefViewL local view matrix)",
        "basis_conversion": "S=diag(1,-1,-1); camera pose = S * inverse(ViewRotation) * S",
    }


def camera_projection(camera: dict[str, Any]) -> dict[str, Any]:
    """Convert the HMD GTE projection distance to glTF perspective fields."""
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
