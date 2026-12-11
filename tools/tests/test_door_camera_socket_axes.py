#!/usr/bin/env python3
"""Regression tests for source-aligned Unreal camera socket transforms."""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "dooranm"))

import door_glb_scene as scene  # noqa: E402
import calibrate_door_camera_sockets as sockets  # noqa: E402


def quaternion_z(degrees: float):
    angle = math.radians(degrees) * 0.5
    return [0.0, 0.0, math.sin(angle), math.cos(angle)]


class CameraSocketAxisTests(unittest.TestCase):
    def assert_axes_match(self, camera, socket):
        dots, position_error = sockets.validate_axes(camera, socket)
        self.assertGreaterEqual(min(dots), 0.99999)
        self.assertLessEqual(position_error, 1e-5)

    def test_identity_camera_maps_to_ue_forward_right_up(self):
        camera = sockets.ident4()
        camera[0][3], camera[1][3], camera[2][3] = 12.0, -4.0, 7.5

        socket = sockets.socket_matrix_from_camera(camera)

        self.assert_axes_match(camera, socket)
        self.assertEqual(
            [socket[i][3] for i in range(3)],
            [12.0, -4.0, 7.5],
        )
        # glTF -Z forward and +Y up become UE +X forward and +Z up.
        self.assertEqual([socket[i][0] for i in range(3)], [0.0, 0.0, -1.0])
        self.assertEqual([socket[i][2] for i in range(3)], [0.0, 1.0, 0.0])

    def test_rotated_camera_keeps_its_own_per_door_orientation(self):
        camera_a = sockets.trs([1.0, 2.0, 3.0], quaternion_z(0.0), [1, 1, 1])
        camera_b = sockets.trs([1.0, 2.0, 3.0], quaternion_z(90.0), [1, 1, 1])

        socket_a = sockets.socket_matrix_from_camera(camera_a)
        socket_b = sockets.socket_matrix_from_camera(camera_b)

        self.assert_axes_match(camera_a, socket_a)
        self.assert_axes_match(camera_b, socket_b)
        self.assertNotEqual(
            [[socket_a[r][c] for c in range(3)] for r in range(3)],
            [[socket_b[r][c] for c in range(3)] for r in range(3)],
        )

    def test_orthogonal_but_wrong_yaw_is_rejected(self):
        camera = sockets.trs([0.0, 0.0, 0.0], quaternion_z(25.0), [1, 1, 1])
        socket = sockets.socket_matrix_from_camera(camera)

        # A 180-degree rotation around socket-local Z keeps an orthogonal,
        # right-handed frame, but makes forward/right disagree with GameCamera.
        for row in range(3):
            socket[row][0] *= -1.0
            socket[row][1] *= -1.0

        dots, position_error = sockets.validate_axes(camera, socket)
        self.assertLess(min(dots), 0.0)
        self.assertEqual(position_error, 0.0)

    def test_displaced_socket_is_rejected(self):
        camera = sockets.ident4()
        socket = sockets.socket_matrix_from_camera(camera)
        socket[0][3] += 0.01

        dots, position_error = sockets.validate_axes(camera, socket)
        self.assertGreaterEqual(min(dots), 0.99999)
        self.assertGreater(position_error, 1e-5)

    def test_builder_socket_tracks_static_camera_via_animated_ancestor(self):
        identity = [4096, 0, 0, 0, 4096, 0, 0, 0, 4096]
        coords = {
            10: {
                "parent_node_word_offset": None,
                "initial_transform_raw": {
                    "translation_s32": [0, 0, 0],
                    "matrix_rotation_3x3_s16": identity,
                },
            },
            20: {
                "parent_node_word_offset": 10,
                "initial_transform_raw": {
                    "translation_s32": [0, 0, 0],
                    "matrix_rotation_3x3_s16": identity,
                },
            },
        }
        ancestor_track = (
            [0, 1, 2],
            [[0.0, 0.0, 0.0]] * 3,
            [
                [0.0, 0.0, 0.0, 1.0],
                quaternion_z(90.0),
                quaternion_z(180.0),
            ],
            False,
        )

        frames, positions, rotations = scene._camera_socket_world_samples(
            coords, 20, {10: ancestor_track}
        )

        self.assertEqual(frames, [0, 1, 2])
        self.assertEqual(positions, [[0.0, 0.0, 0.0]] * 3)
        up_at_frame_one = [
            scene._quat_matrix(rotations[1])[row][2]
            for row in range(3)
        ]
        for actual, expected in zip(up_at_frame_one, [-1.0, 0.0, 0.0]):
            self.assertAlmostEqual(actual, expected, places=5)
        self.assertNotEqual(rotations[0], rotations[1])


    def test_static_camera_node_still_follows_animated_ancestors(self):
        # Node 2 is the camera coordinate. It has no track, but ancestor 1
        # animates, so the root-space camera socket still needs those samples.
        parents = {2: 1, 1: 0}
        channels = {
            (1, "translation"): {"times": [0.0, 1.0, 2.0]},
            (1, "rotation"): {"times": [0.0, 1.0, 2.0]},
        }

        times = sockets.camera_hierarchy_sample_times(
            2, parents, channels, camera_track_static=True
        )

        self.assertEqual(times, [0.0, 1.0, 2.0])

    def test_animated_camera_track_and_ancestor_timelines_are_merged(self):
        parents = {2: 1, 1: 0}
        channels = {
            (2, "translation"): {"times": [0.0, 1.0]},
            (2, "rotation"): {"times": [0.0, 1.0]},
            (1, "translation"): {"times": [0.0, 2.0]},
            (1, "rotation"): {"times": [0.0, 2.0]},
        }

        times = sockets.camera_hierarchy_sample_times(
            2, parents, channels, camera_track_static=False
        )

        self.assertEqual(times, [0.0, 1.0, 2.0])


if __name__ == "__main__":
    unittest.main()
