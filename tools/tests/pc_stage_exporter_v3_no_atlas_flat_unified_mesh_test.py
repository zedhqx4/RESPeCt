#!/usr/bin/env python3
from __future__ import annotations

import struct
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import pc_stage_shared as shared
import export_pc_stage_rooms_v3_no_atlas_flat_unified_mesh as unified


class ExactWeldUnifiedMeshTests(unittest.TestCase):
    def make_model(self, name, positions, pad_values, colors, raw_type, kind):
        raw = bytearray(len(positions) * 8 + 128)
        for index, (position, pad) in enumerate(zip(positions, pad_values)):
            struct.pack_into(
                "<3hH", raw, index * 8,
                int(position[0]), int(position[1]), int(position[2]), int(pad),
            )
        polygon = shared.Polygon(
            kind, (0, 1, 2), ((0, 0), (10, 0), (0, 10)),
            0, 0, material_owner=name, material_index=0,
            normalized_uvs=((0.0, 1.0), (1.0, 1.0), (0.0, 0.0)),
        )
        polygon.vertex_colors_rgb = colors
        polygon.vertex_color_mode = "gouraud" if kind.startswith("G") else "flat"
        polygon.vertex_color_decode_status = "decoded_from_hmd_primitive_rgb_packets"
        polygon.source_record_offset = 64
        polygon.source_record_hex = "00" * (20 if kind == "FT3" else 28)
        group = shared.PrimitiveGroup(
            kind=kind, raw_type=raw_type, count=1, start=64,
            stride=(20 if kind == "FT3" else 28), descriptor_offset=32,
        )
        return SimpleNamespace(
            filename=name + ".HMD",
            raw=bytes(raw),
            sections=[[0, 0, len(positions) * 8]],
            groups=[group],
            unsupported_groups=[],
            vertices=[tuple(position) for position in positions],
            images=[],
            polygons_by_group=[(group, [polygon])],
        )

    def make_source_obj(self, path):
        path.write_text(
            "# synthetic two-HMD room\n"
            "mtllib Room_0006.mtl\n"
            "o A_HMD\n"
            "v 0.000000 0.000000 0.000000\n"
            "v 1.000000 0.000000 0.000000\n"
            "v 0.000000 1.000000 0.000000\n"
            "g A_FT3\n"
            "usemtl A_tex_00\n"
            "vt 0.0 1.0\n"
            "vt 1.0 1.0\n"
            "vt 0.0 0.0\n"
            "f 1/1 3/2 2/3\n"
            "o B_HMD\n"
            "v 0.000000 0.000000 0.000000\n"
            "v 0.000000 0.000000 1.000000\n"
            "v 0.000000 0.000000 2.000000\n"
            "g B_GT3\n"
            "usemtl B_tex_00\n"
            "vt 0.0 1.0\n"
            "vt 1.0 1.0\n"
            "vt 0.0 0.0\n"
            "f 4/4 6/5 5/6\n",
            encoding="utf-8",
        )

    def test_only_exact_positions_merge_and_corner_attributes_survive(self):
        model_a = self.make_model(
            "A",
            [(0, 0, 0), (1, 0, 0), (0, 1, 0)],
            [0x1234, 0x1111, 0x2222],
            [[255, 0, 0], [0, 255, 0], [0, 0, 255]],
            0x49,
            "FT3",
        )
        model_b = self.make_model(
            "B",
            [(0, 0, 0), (0, 0, 1), (0, 0, 2)],
            [0x5678, 0x3333, 0x4444],
            [[0, 255, 255], [255, 255, 0], [255, 0, 255]],
            0x4D,
            "GT3",
        )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "Room_0006_textured.obj"
            output = root / "Room_0006_unified.obj"
            self.make_source_obj(source)

            report = unified.build_unified_mesh_obj(
                source, output, [model_a, model_b], "0006",
                rotation_x=0, face_direction="inward",
            )
            text = output.read_text(encoding="utf-8")
            vertex_lines = [line for line in text.splitlines() if line.startswith("v ")]
            face_lines = [line for line in text.splitlines() if line.startswith("f ")]
            object_lines = [line for line in text.splitlines() if line.startswith("o ")]
            group_lines = [line for line in text.splitlines() if line.startswith("g ")]

            self.assertEqual(len(vertex_lines), 5)  # 6 source records, 1 exact duplicate.
            self.assertEqual(len(face_lines), 2)
            self.assertEqual(len(object_lines), 1)
            self.assertEqual(group_lines, [])
            self.assertIn("f 1/1 3/2 2/3", face_lines[0])
            # The exact duplicate (B vertex 0) reuses welded vertex 1.
            # The one-unit offset (0, 0, 1) stays a separate welded vertex 4.
            self.assertIn("f 1/4 5/5 4/6", face_lines[1])

            self.assertEqual(report["mesh_count"], 1)
            self.assertTrue(report["vertices_welded_by_exact_position_only"])
            self.assertEqual(report["weld_tolerance"], 0)
            self.assertEqual(report["source_vertex_records"], 6)
            self.assertEqual(report["welded_vertex_count"], 5)
            self.assertEqual(report["exact_duplicate_source_vertex_records_merged"], 1)
            self.assertFalse(report["near_or_approximate_positions_merged"])
            self.assertTrue(report["uvs_remain_per_corner"])
            self.assertTrue(report["vertex_colors_remain_per_corner"])

            # Both faces point to the same welded coordinate but preserve
            # different RGB data on their respective corners.
            first_shared_corner = report["face_corner_attributes"][0]["corners"][0]
            second_shared_corner = report["face_corner_attributes"][1]["corners"][0]
            self.assertEqual(first_shared_corner["welded_vertex_index"], 0)
            self.assertEqual(second_shared_corner["welded_vertex_index"], 0)
            self.assertEqual(first_shared_corner["color_rgb_u8"], [255, 0, 0])
            self.assertEqual(second_shared_corner["color_rgb_u8"], [0, 255, 255])

            # Unknown source-vertex metadata is retained for both records even
            # though equality of that metadata is not part of the weld key.
            welded_zero = report["welded_vertices"][0]
            self.assertEqual(len(welded_zero["source_vertices"]), 2)
            self.assertEqual(
                [item["trailing_u16_raw"] for item in welded_zero["source_vertices"]],
                [0x1234, 0x5678],
            )

            # No guessed source vn data is emitted; the Blender mesh calculates
            # geometric normals after exact-position welding.
            self.assertFalse(any(line.startswith("vn ") for line in text.splitlines()))
            self.assertIn("s off", text)
            self.assertIn("s 1", text)

    def test_untextured_primitive_is_kept_without_invented_uvs(self):
        positions = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
        raw = bytearray(160)
        for index, position in enumerate(positions):
            struct.pack_into("<3hH", raw, index * 8, *position, 0x5000 + index)

        polygon = shared.Polygon(
            "F3L", (0, 1, 2), (), 0, 0, textured=False,
        )
        group = shared.PrimitiveGroup(
            kind="F3L", raw_type=0x08, count=1, start=64,
            stride=12, descriptor_offset=32,
        )
        model = SimpleNamespace(
            filename="ROOM_F3L.HMD",
            raw=bytes(raw),
            sections=[[0, 0, 24]],
            groups=[group],
            unsupported_groups=[],
            vertices=positions,
            images=[],
            polygons_by_group=[(group, [polygon])],
        )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "Room_0006_textured.obj"
            output = root / "Room_0006_unified.obj"
            source.write_text(
                "mtllib Room_0006.mtl\n"
                "o ROOM_F3L\n"
                "v 0.000000 0.000000 0.000000\n"
                "v 1.000000 0.000000 0.000000\n"
                "v 0.000000 1.000000 0.000000\n"
                "usemtl DIAG_NON_TEXTURED_GEOMETRY\n"
                "f 1 3 2\n",
                encoding="utf-8",
            )

            report = unified.build_unified_mesh_obj(
                source, output, [model], "0006",
                rotation_x=0, face_direction="inward",
            )
            output_text = output.read_text(encoding="utf-8")
            face_line = next(
                line for line in output_text.splitlines() if line.startswith("f ")
            )
            self.assertEqual(face_line, "f 1 3 2")
            self.assertEqual(report["faces"], 1)
            corners = report["face_corner_attributes"][0]["corners"]
            self.assertEqual(len(corners), 3)
            for corner in corners:
                self.assertIsNone(corner["obj_uv_index"])
                self.assertFalse(corner["uv_source_known"])
                self.assertIsNone(corner["uv_raw_u8"])
                self.assertIsNone(corner["uv_normalized"])

    def test_source_vertex_table_uses_original_integer_coordinates(self):
        model = self.make_model(
            "T",
            [(100, -200, 300), (100, -200, 300), (100, -200, 301)],
            [0, 0, 0],
            [[255, 255, 255]] * 3,
            0x49,
            "FT3",
        )
        records, bases = unified.source_vertex_table([model])
        self.assertEqual(bases, [0])
        self.assertEqual(records[0]["position_i16"], [100, -200, 300])
        self.assertEqual(records[1]["position_i16"], [100, -200, 300])
        self.assertEqual(records[2]["position_i16"], [100, -200, 301])


if __name__ == "__main__":
    unittest.main(verbosity=2)
