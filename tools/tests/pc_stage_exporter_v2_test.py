#!/usr/bin/env python3
"""Tests for the isolated PC stage-room exporter V2 diagnostic pass."""
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import export_pc_stage_rooms_v2 as pc


def make_image(index=0):
    return pc.shared.ImageEntry(
        index, 0, 0, 8, 16, 0,
        32, 480, 16, 1, 64, True, 4,
    )


def make_model(name, images=None):
    group = pc.shared.PrimitiveGroup("FT3", 0x49, 1, 0, 20, 0)
    polygon = pc.shared.Polygon(
        "FT3",
        (0, 1, 2),
        ((0, 0), (8, 0), (0, 8)),
        (480 << 6) | 2,
        0,
    )
    return pc.shared.HmdModel(
        name,
        bytes(256),
        [],
        [group],
        [],
        [(0, 0, 0), (1, 0, 0), (0, 1, 0)],
        list(images or []),
        [(group, [polygon])],
    )


class PCStageExporterV2Tests(unittest.TestCase):
    def test_sibling_hmd_match_is_reported_but_never_assigned(self):
        model_a = make_model("0006_A.HMD")
        model_b = make_model("0006_B.HMD", [make_image()])

        audit = pc.build_global_texture_audit([model_a, model_b], [])
        result = audit["polygons"][0]

        self.assertEqual(result["model"], "0006_A.HMD")
        self.assertEqual(result["global_status"], "unique_sibling_geometry_hmd")
        self.assertEqual(result["candidate_count"], 1)
        self.assertEqual(result["candidates"][0]["source"], "0006_B.HMD")
        self.assertEqual(result["candidates"][0]["image_index"], 0)
        self.assertIsNone(model_a.polygons_by_group[0][1][0].material_owner)
        self.assertEqual(
            audit["policy"]["sibling_geometry_hmd_matches"],
            "reported_only_never_auto_assigned",
        )

    def test_duplicate_global_candidates_are_marked_ambiguous(self):
        model_a = make_model("0006_A.HMD")
        model_b = make_model("0006_B.HMD", [make_image(0)])
        model_c = make_model("0006_C.HMD", [make_image(1)])

        audit = pc.build_global_texture_audit(
            [model_a, model_b, model_c], []
        )
        result = audit["polygons"][0]

        self.assertEqual(result["global_status"], "ambiguous")
        self.assertEqual(result["candidate_count"], 2)
        self.assertEqual(
            audit["summary"]["global_status_counts"]["ambiguous"], 3
        )

    def test_own_hmd_match_is_distinguished_from_room_tim(self):
        model_a = make_model("0006_A.HMD", [make_image()])
        polygon = model_a.polygons_by_group[0][1][0]
        audit = pc.build_global_texture_audit([model_a], [])

        self.assertEqual(
            audit["polygons"][0]["global_status"],
            "unique_own_geometry_hmd",
        )
        pc.shared.resolve_room_textures([model_a], [])
        pc.attach_scoped_resolution_to_audit(audit, [model_a])
        self.assertEqual(
            audit["polygons"][0]["existing_scoped_resolution"]["scope"],
            "model_hmd",
        )
        self.assertEqual(audit["summary"]["existing_scoped_resolved"], 1)

    def test_room_tim_is_reported_as_its_own_candidate_class(self):
        model_a = make_model("0006_A.HMD")
        tim_source = pc.shared.TextureSource(
            "ROOM_TEXTURES.BIN", "TIM", bytes(256), [make_image()]
        )
        audit = pc.build_global_texture_audit([model_a], [tim_source])

        self.assertEqual(
            audit["polygons"][0]["global_status"],
            "unique_room_tim",
        )
        self.assertEqual(
            audit["polygons"][0]["candidates"][0]["source"],
            "ROOM_TEXTURES.BIN",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
