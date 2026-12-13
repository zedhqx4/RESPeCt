#!/usr/bin/env python3
"""Tests for the V2-style loose-texture-only exporter."""
import struct
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import pc_stage_shared as shared
import export_pc_stage_rooms_v3_no_atlas as no_atlas


def make_polygon(tpage=0, clut=(480 << 6) | 2, uvs=((0, 0), (20, 0), (0, 20))):
    return shared.Polygon(
        "FT3", (0, 1, 2), tuple(uvs), clut, tpage,
    )


def make_4bpp_entry(index=0, width_pixels=8, height=8):
    return shared.ImageEntry(
        index, 0, 0, width_pixels // 4, height, 0,
        32, 480, 16, 1, 32, True, 4,
    )


class NoAtlasUvTests(unittest.TestCase):
    def test_uv_outside_image_bounds_is_not_rejected(self):
        polygon = make_polygon()
        entry = make_4bpp_entry(width_pixels=8, height=8)

        candidates = no_atlas.polygon_texture_candidates_no_atlas(
            polygon, [("SMALL_TIM", entry)]
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["in_image_corners"], 1)

        owner, image_index, palette_row, uvs = (
            no_atlas.resolve_polygon_texture_no_atlas(
                polygon, [("SMALL_TIM", entry)]
            )
        )
        self.assertEqual((owner, image_index, palette_row), ("SMALL_TIM", 0, 0))
        self.assertAlmostEqual(uvs[1][0], 20 / 8)
        self.assertAlmostEqual(uvs[2][1], 1 - 20 / 8)
        self.assertGreater(uvs[1][0], 1.0)
        self.assertLess(uvs[2][1], 0.0)

    def test_multiple_compatible_images_are_ranked_not_rejected(self):
        polygon = make_polygon()
        small = make_4bpp_entry(index=0, width_pixels=8, height=8)
        large = make_4bpp_entry(index=1, width_pixels=32, height=32)

        candidates = no_atlas.polygon_texture_candidates_no_atlas(
            polygon, [("SMALL_TIM", small), ("LARGE_TIM", large)]
        )
        self.assertEqual(len(candidates), 2)
        self.assertEqual(
            [candidate["in_image_corners"] for candidate in candidates],
            [1, 3],
        )

        owner, image_index, _palette_row, _uvs = (
            no_atlas.resolve_polygon_texture_no_atlas(
                polygon, [("SMALL_TIM", small), ("LARGE_TIM", large)]
            )
        )
        self.assertEqual((owner, image_index), ("LARGE_TIM", 1))

    def test_8bpp_and_16bpp_uvs_are_also_unbounded(self):
        cases = [
            {
                "name": "8bpp",
                "tpage": 1 << 7,
                "entry": shared.ImageEntry(
                    0, 0, 0, 2, 8, 0, 32, 480, 256, 1, 64, True, 8
                ),
                "clut": (480 << 6) | 2,
            },
            {
                "name": "16bpp",
                "tpage": 2 << 7,
                "entry": shared.ImageEntry(
                    0, 0, 0, 2, 8, 0, 0, 0, 0, 0, 0, False, 16
                ),
                "clut": 0,
            },
        ]
        for case in cases:
            with self.subTest(case=case["name"]):
                polygon = make_polygon(
                    tpage=case["tpage"],
                    clut=case["clut"],
                    uvs=((0, 0), (40, 0), (0, 20)),
                )
                result = no_atlas.resolve_polygon_texture_no_atlas(
                    polygon, [(case["name"], case["entry"])]
                )
                self.assertEqual(result[0], case["name"])
                self.assertGreater(result[3][1][0], 1.0)
                self.assertLess(result[3][2][1], 0.0)

    def test_no_atlas_hook_returns_no_texture_pages(self):
        models = []
        pages, audit = no_atlas.no_atlas_reconstruction(models)
        self.assertEqual(pages, [])
        self.assertEqual(audit["mode"], "disabled_no_atlas_experiment")
        self.assertEqual(audit["summary"]["virtual_texture_count"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
