#!/usr/bin/env python3
"""Unit tests for RESPeCt's reconstructed FIX camera local transform."""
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
    def test_survivor_default_camera_points_down_glTF_negative_z(self):
        pose = fix_camera_local_pose(make_camera())
        self.assertEqual(pose["translation_gltf_meters"], [0.0, 0.0, 0.0])
        self.assertAlmostEqual(pose["rotation_gltf_xyzw"][0], 0.0, places=7)
        self.assertAlmostEqual(pose["rotation_gltf_xyzw"][1], 0.0, places=7)
        self.assertAlmostEqual(pose["rotation_gltf_xyzw"][2], 0.0, places=7)
        self.assertAlmostEqual(abs(pose["rotation_gltf_xyzw"][3]), 1.0, places=7)
        self.assertGreater(pose["forward_alignment_dot"], 0.99999)
        self.assertEqual(pose["actual_up_gltf"], [0.0, 1.0, 0.0])

    def test_camera_local_translation_uses_the_source_view_point(self):
        pose = fix_camera_local_pose(
            make_camera(view=(100, -200, 300), look_at=(100, -200, 301))
        )
        self.assertEqual(pose["translation_gltf_meters"], [0.1, 0.2, -0.3])
        self.assertGreater(pose["forward_alignment_dot"], 0.99999)

    def test_camera_aim_is_not_replaced_with_a_fixed_quaternion(self):
        pose = fix_camera_local_pose(make_camera(look_at=(100, 50, 100)))
        expected = (100 / math.sqrt(22500),
                    -50 / math.sqrt(22500),
                    -100 / math.sqrt(22500))
        for actual, wanted in zip(pose["actual_forward_gltf"], expected):
            self.assertAlmostEqual(actual, wanted, places=5)
        self.assertGreater(pose["forward_alignment_dot"], 0.99999)

    def test_vertical_look_direction(self):
        pose = fix_camera_local_pose(make_camera(look_at=(0, 1, 0)))
        self.assertAlmostEqual(pose["actual_forward_gltf"][1], -1.0, places=5)
        self.assertGreater(pose["forward_alignment_dot"], 0.99999)

    def test_projection_distance_400(self):
        projection = camera_projection(make_camera())
        self.assertEqual(projection["aspect_ratio"], 4.0 / 3.0)
        self.assertAlmostEqual(projection["horizontal_fov_degrees"], 43.6028189727, places=8)
        self.assertAlmostEqual(projection["vertical_fov_degrees"], 33.3984884680, places=8)
        self.assertAlmostEqual(math.degrees(projection["gltf_yfov_radians"]),
                               33.3984884680, places=8)


if __name__ == "__main__":
    unittest.main()
