#!/usr/bin/env python3
"""Regression test for unresolved door texture associations."""
from __future__ import annotations
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import export_door_assets as exporter  # noqa: E402


class DoorTextureFallbackTests(unittest.TestCase):
    def test_unresolved_texture_keeps_polygon_geometry_exportable(self):
        good = SimpleNamespace(clut=1, tpage=0x80, uvs=((1, 2),),
                               material_owner=None, material_index=None,
                               palette_row=0, normalized_uvs=())
        bad = SimpleNamespace(clut=2, tpage=0x81, uvs=((3, 4),),
                              material_owner="stale", material_index=4,
                              palette_row=2, normalized_uvs=((0.5, 0.5),))
        group = SimpleNamespace(block_index=7, kind="FT3")
        def resolve(poly, _catalog):
            if poly is good:
                return "DOOR.BIN", 1, 0, ((0.1, 0.2),)
            raise ValueError("synthetic CLUT/TPAGE mismatch")
        with mock.patch.object(exporter.stage, "resolve_polygon_texture", side_effect=resolve):
            count, failures = exporter.resolve_door_textures([(group, [good, bad])], [])
        self.assertEqual(count, 1)
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["block_index"], 7)
        self.assertEqual(failures[0]["polygon_index"], 1)
        self.assertIsNone(bad.material_index)
        self.assertEqual(bad.normalized_uvs, ())
        self.assertEqual(good.material_index, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
