#!/usr/bin/env python3
"""Regression tests for the strict door GLB geometry validator."""
from __future__ import annotations
import sys
import struct
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import validate_door_glb as validator  # noqa: E402


def valid_document(mode=4):
    return {
        "asset": {"version": "2.0"},
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "Root", "children": [1]},
                  {"name": "SkinnedMesh", "mesh": 0, "skin": 0}],
        "meshes": [{"primitives": [
            {"attributes": {"POSITION": 0, "JOINTS_0": 3, "WEIGHTS_0": 4},
             "mode": mode}
        ]}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": 24},
            {"buffer": 0, "byteOffset": 24, "byteLength": 48},
            {"buffer": 0, "byteOffset": 72, "byteLength": 64},
        ],
        "accessors": [
            {"count": 3, "type": "VEC3", "componentType": 5126},
            {"count": 1, "type": "SCALAR", "componentType": 5126},
            {"count": 1, "type": "VEC3", "componentType": 5126},
            {"count": 3, "type": "VEC4", "componentType": 5123, "bufferView": 0},
            {"count": 3, "type": "VEC4", "componentType": 5126, "bufferView": 1},
            {"count": 1, "type": "MAT4", "componentType": 5126, "bufferView": 2},
        ],
        "skins": [{"name": "TestSkin", "skeleton": 0, "joints": [0],
                   "inverseBindMatrices": 5}],
        "animations": [{
            "name": "OpenDoor",
            "samplers": [{"input": 1, "output": 2}],
            "channels": [{"sampler": 0,
                          "target": {"node": 0, "path": "translation"}}]
        }],
        "cameras": [],
        "images": [],
    }


def valid_binary():
    joints = struct.pack("<12H", *([0] * 12))
    weights = struct.pack("<12f", *([1.0, 0.0, 0.0, 0.0] * 3))
    identity = struct.pack("<16f", 1,0,0,0, 0,1,0,0,
                           0,0,1,0, 0,0,0,1)
    return joints + weights + identity


class DoorGlbValidationTests(unittest.TestCase):
    def test_rejects_point_cloud_primitive(self):
        with self.assertRaisesRegex(ValueError, "non-triangle primitive mode 0"):
            validator.validate(valid_document(mode=0), valid_binary(), b"")

    def test_rejects_triangle_count_mismatch(self):
        with self.assertRaisesRegex(ValueError, "contains 1 triangles; expected 2"):
            validator.validate(valid_document(), valid_binary(), b"", expected_triangle_count=2)

    def test_accepts_exact_surface_triangle_count(self):
        report = validator.validate(valid_document(), valid_binary(), b"", expected_triangle_count=1)
        self.assertEqual(report["triangle_count_total"], 1)
        self.assertEqual(report["animation_count"], 1)
        self.assertEqual(report["animation_channel_count"], 1)

    def test_rejects_inverse_bind_that_moves_the_bind_pose(self):
        binary = bytearray(valid_binary())
        struct.pack_into('<f', binary, 72 + 12 * 4, 2.0)
        with self.assertRaisesRegex(ValueError, 'do not preserve the bind pose'):
            validator.validate(valid_document(), bytes(binary), b'')

    def test_requires_single_open_door_clip(self):
        doc = valid_document()
        doc["animations"][0]["name"] = "DoorSequence"
        with self.assertRaisesRegex(ValueError, "exactly one OpenDoor animation"):
            validator.validate(doc, valid_binary(), b"")


if __name__ == "__main__":
    unittest.main(verbosity=2)
