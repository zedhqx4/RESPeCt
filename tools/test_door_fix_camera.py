#!/usr/bin/env python3
"""Unit tests for the validated DOORANM FIX camera profile."""
import math
import unittest

from door_fix_camera import camera_projection, fix_camera_local_pose


def make_camera(view=(0, 0, 0), look_at=(0, 0, 1), projection=400):
    return {
        "view_local_raw": list(view),
        "lookat_local_raw": list(look_at),
        "projection_value": projection,
    }


class FixCameraTests(unittest.TestCase):
    def test_validated_camera_child_is_identity(self):
        pose = fix_camera_local_pose(make_camera())
        self.assertEqual(pose["translation_gltf_meters"], [0.0, 0.0, 0.0])
        self.assertEqual(pose["rotation_gltf_xyzw"], [0.0, 0.0, 0.0, 1.0])
        self.assertEqual(
            pose["rotation_gltf_matrix"],
            [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
        )
        self.assertEqual(pose["expected_forward_gltf"], [0.0, 0.0, -1.0])
        self.assertEqual(pose["actual_forward_gltf"], [0.0, 0.0, -1.0])
        self.assertEqual(pose["actual_up_gltf"], [0.0, 1.0, 0.0])
        self.assertEqual(pose["forward_alignment_dot"], 1.0)

    def test_non_default_view_is_rejected_not_guessed(self):
        with self.assertRaisesRegex(ValueError, "Refusing to approximate"):
            fix_camera_local_pose(make_camera(view=(1, 0, 0)))

    def test_non_default_lookat_is_rejected_not_guessed(self):
        with self.assertRaisesRegex(ValueError, "Refusing to approximate"):
            fix_camera_local_pose(make_camera(look_at=(0, 1, 0)))

    def test_projection_distance_400(self):
        projection = camera_projection(make_camera())
        self.assertEqual(projection["aspect_ratio"], 4.0 / 3.0)
        self.assertAlmostEqual(
            projection["horizontal_fov_degrees"], 43.6028189727, places=8
        )
        self.assertAlmostEqual(
            projection["vertical_fov_degrees"], 33.3984884680, places=8
        )
        self.assertAlmostEqual(
            math.degrees(projection["gltf_yfov_radians"]),
            33.3984884680,
            places=8,
        )

    def test_invalid_projection_distance_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "must be positive"):
            camera_projection(make_camera(projection=0))


if __name__ == "__main__":
    unittest.main()
