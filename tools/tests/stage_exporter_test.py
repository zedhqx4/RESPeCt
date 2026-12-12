#!/usr/bin/env python3
"""Unit tests for tools/export_stage_rooms.py (no game assets required)."""
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "export_stage_rooms.py"
SPEC = importlib.util.spec_from_file_location("export_stage_rooms", SCRIPT)
assert SPEC and SPEC.loader
exporter = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = exporter
SPEC.loader.exec_module(exporter)


class StageExporterTests(unittest.TestCase):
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

    def test_unresolved_texture_does_not_block_geometry_export(self):
        poly = exporter.Polygon(
            "FT4",
            (0, 1, 2, 3),
            ((167, 157), (167, 204), (162, 157), (162, 204)),
            0x7823,
            0x000D,
        )
        group = exporter.PrimitiveGroup("FT4", 0x51, 1, 0, 24, 0)
        model = exporter.HmdModel(
            "0903_A.HMD",
            b"",
            [],
            [group],
            [],
            [(0, 0, 0), (10, 0, 0), (0, 10, 0), (10, 10, 0)],
            [],
            [(group, [poly])],
        )

        unresolved = exporter.resolve_room_textures([model])
        self.assertEqual(len(unresolved), 1)
        self.assertEqual(unresolved[0]["clut_xy"], [560, 480])
        self.assertEqual(unresolved[0]["tpage_raw"], "0x000D")
        self.assertIsNotNone(poly.texture_resolution_error)

        with tempfile.TemporaryDirectory() as temp_dir:
            manifest = exporter.export_room("0903", "09", [model], Path(temp_dir))
            room_root = Path(temp_dir) / "STAGE09" / "0903"
            geometry_obj = room_root / "geometry" / "Room_0903_geometry.obj"
            textured_obj = room_root / "geometry" / "Room_0903_textured.obj"
            mtl = room_root / "geometry" / "Room_0903.mtl"

            self.assertTrue(geometry_obj.is_file())
            self.assertTrue(textured_obj.is_file())
            self.assertTrue(mtl.is_file())
            self.assertIn("f ", geometry_obj.read_text(encoding="utf-8"))
            self.assertIn("0903_A_Untextured", mtl.read_text(encoding="utf-8"))
            self.assertEqual(manifest["textures"]["unresolved_polygon_count"], 1)
            self.assertEqual(len(manifest["textures"]["unresolved_polygons"]), 1)

            saved_manifest = json.loads(
                (room_root / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(saved_manifest["textures"]["unresolved_polygon_count"], 1)


    def test_zero_rgb555_texel_is_transparent(self):
        self.assertEqual(exporter.decode_ps1_color(0), (0, 0, 0, 0))
        self.assertEqual(exporter.decode_ps1_color(0x7FFF)[3], 255)


if __name__ == "__main__":
    unittest.main(verbosity=2)
