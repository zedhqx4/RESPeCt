#!/usr/bin/env python3
"""Regression tests for the strict door GLB geometry validator."""
from __future__ import annotations
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import validate_door_glb as validator  # noqa: E402


def valid_document(mode=4):
    return {
        "asset": {"version": "2.0"},
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "Root"}],
        "meshes": [{"primitives": [
            {"attributes": {"POSITION": 0}, "mode": mode}
        ]}],
        "accessors": [{"count": 3}, {"count": 2}, {"count": 2}],
        "animations": [{
            "name": "OpenDoor",
            "samplers": [{"input": 1, "output": 2}],
            "channels": [{"sampler": 0,
                          "target": {"node": 0, "path": "translation"}}]
        }],
        "cameras": [],
        "images": [],
    }


class DoorGlbValidationTests(unittest.TestCase):
    def test_rejects_point_cloud_primitive(self):
        with self.assertRaisesRegex(ValueError, "non-triangle primitive mode 0"):
            validator.validate(valid_document(mode=0), b"", b"")

    def test_rejects_triangle_count_mismatch(self):
        with self.assertRaisesRegex(ValueError, "contains 1 triangles; expected 2"):
            validator.validate(valid_document(), b"", b"", expected_triangle_count=2)

    def test_accepts_exact_surface_triangle_count(self):
        report = validator.validate(valid_document(), b"", b"", expected_triangle_count=1)
        self.assertEqual(report["triangle_count_total"], 1)
        self.assertEqual(report["animation_count"], 1)
        self.assertEqual(report["animation_channel_count"], 1)

    def test_requires_single_open_door_clip(self):
        doc = valid_document()
        doc["animations"][0]["name"] = "DoorSequence"
        with self.assertRaisesRegex(ValueError, "exactly one OpenDoor animation"):
            validator.validate(doc, b"", b"")


if __name__ == "__main__":
    unittest.main(verbosity=2)
