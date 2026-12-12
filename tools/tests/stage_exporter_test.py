#!/usr/bin/env python3
"""Unit tests for tools/export_stage_rooms.py (no game assets required)."""
import importlib.util
import sys
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "export_stage_rooms.py"
SPEC = importlib.util.spec_from_file_location("export_stage_rooms", SCRIPT)
assert SPEC and SPEC.loader
exporter = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = exporter
SPEC.loader.exec_module(exporter)


class StageExporterTests(unittest.TestCase):
    def test_room_namespace_excludes_door_only_unit_formats(self):
        self.assertEqual(set(exporter.ROOM_PRIMITIVES), {0x51, 0x55, 0x4D, 0x49})
        self.assertNotIn(0x08, exporter.ROOM_PRIMITIVES)
        self.assertNotIn(0x10, exporter.ROOM_PRIMITIVES)
        self.assertIn(0x08, exporter.DOOR_PRIMITIVES)
        self.assertIn(0x10, exporter.DOOR_PRIMITIVES)

    def test_room_polygon_parser_rejects_door_only_descriptor_ids(self):
        data = bytes(0x200)
        group = exporter.PrimitiveGroup("F4L", 0x10, 1, 0x100, 16, 0)
        with self.assertRaisesRegex(ValueError, "No primitive layout"):
            exporter.parse_polygons(data, [group], [[0, 0x40, 0x60, 0]])

    def test_quad_uses_shared_diagonal_1_2(self):
        poly = exporter.Polygon("FT4", (0, 1, 3, 2),
                                ((0, 0), (10, 0), (0, 10), (10, 10)), 0, 0)
        outward = exporter.quad_triangles(poly, inward=False)
        self.assertEqual([face for face, _ in outward], [(0, 1, 3), (1, 2, 3)])

    def test_inward_winding_reverses_every_quad_triangle(self):
        poly = exporter.Polygon("GT4", (10, 11, 13, 12),
                                ((0, 0), (10, 0), (0, 10), (10, 10)), 0, 0)
        inward = exporter.quad_triangles(poly, inward=True)
        self.assertEqual([face for face, _ in inward], [(10, 13, 11), (11, 13, 12)])

    def test_triangle_winding_is_reversed_for_inward(self):
        poly = exporter.Polygon("GT3", (4, 9, 2), ((0, 0), (1, 0), (0, 1)), 0, 0)
        self.assertEqual(exporter.triangle_face(poly, inward=True)[0], (4, 2, 9))
        self.assertEqual(exporter.triangle_face(poly, inward=False)[0], (4, 9, 2))

    def test_ps1_clut_and_tpage_decoding(self):
        self.assertEqual(exporter.decode_clut_xy(0x7857), (368, 481))
        self.assertEqual(exporter.decode_tpage(0x000C), (768, 0, 0))

    def test_zero_rgb555_texel_is_transparent(self):
        self.assertEqual(exporter.decode_ps1_color(0), (0, 0, 0, 0))
        self.assertEqual(exporter.decode_ps1_color(0x7FFF)[3], 255)


if __name__ == "__main__":
    unittest.main(verbosity=2)
