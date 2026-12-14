#!/usr/bin/env python3
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import pc_stage_shared as shared
import export_pc_stage_rooms_v3_no_atlas_flat_vertex_data as vertex_data


class HmdVertexColorTests(unittest.TestCase):
    def setUp(self):
        vertex_data.ORIGINAL_PARSE_POLYGONS = shared.parse_polygons

    def parse_one(self, raw_type, kind, stride, index_offsets, color_values):
        vertex_base = 0
        normal_base = 4 * 8
        start = 64
        data = bytearray(start + stride + 8)
        for index, xyz in enumerate(((10, 20, 30), (40, 50, 60),
                                     (70, 80, 90), (100, 110, 120))):
            import struct
            struct.pack_into("<3hH", data, vertex_base + index * 8, *xyz, 0xA000 + index)

        for packet_index, offset in enumerate(color_values):
            red, green, blue = (20 + packet_index, 40 + packet_index, 60 + packet_index)
            data[start + offset:start + offset + 4] = bytes(
                (red, green, blue, 0xC0 + packet_index)
            )
        for corner, offset in enumerate(index_offsets):
            data[start + offset:start + offset + 2] = int(corner).to_bytes(2, "little")

        group = shared.PrimitiveGroup(
            kind=kind, raw_type=raw_type, count=1, start=start,
            stride=stride, descriptor_offset=32,
        )
        polygons_by_group, vertices = vertex_data.parse_polygons_with_vertex_data(
            bytes(data), [group], [[64, vertex_base, normal_base]]
        )
        return bytes(data), polygons_by_group[0][1][0], vertices, group

    def test_ft3_and_ft4_expand_flat_color_to_each_corner(self):
        cases = [
            (0x49, "FT3", 20, (14, 16, 18), (0,), 3),
            (0x51, "FT4", 24, (14, 18, 20, 22), (0,), 4),
        ]
        for raw_type, kind, stride, indices, color_offsets, corners in cases:
            with self.subTest(kind=kind):
                _raw, polygon, _vertices, _group = self.parse_one(
                    raw_type, kind, stride, indices, color_offsets
                )
                expected = [[20, 40, 60] for _ in range(corners)]
                self.assertEqual(polygon.vertex_color_mode, "flat")
                self.assertEqual(polygon.vertex_colors_rgb, expected)
                self.assertEqual(polygon.color_packets[0]["control_byte"], 0xC0)
                self.assertEqual(
                    polygon.vertex_color_decode_status,
                    "decoded_from_hmd_primitive_rgb_packets",
                )

    def test_gt3_and_gt4_preserve_per_corner_gouraud_rgb(self):
        cases = [
            (0x4D, "GT3", 28, (22, 24, 26), (0, 4, 8), 3),
            (0x55, "GT4", 36, (26, 30, 32, 34), (0, 4, 8, 12), 4),
        ]
        for raw_type, kind, stride, indices, color_offsets, corners in cases:
            with self.subTest(kind=kind):
                _raw, polygon, _vertices, _group = self.parse_one(
                    raw_type, kind, stride, indices, color_offsets
                )
                expected = [
                    [20 + index, 40 + index, 60 + index]
                    for index in range(corners)
                ]
                self.assertEqual(polygon.vertex_color_mode, "gouraud")
                self.assertEqual(polygon.vertex_colors_rgb, expected)
                self.assertEqual(
                    [packet["control_byte"] for packet in polygon.color_packets],
                    [0xC0 + index for index in range(corners)],
                )

    def test_unknown_primitive_keeps_exact_raw_record_without_guessing_color(self):
        _raw, polygon, _vertices, _group = self.parse_one(
            0x15, "GT4L", 28, (14, 18, 22, 26), ()
        )
        self.assertIsNone(polygon.vertex_colors_rgb)
        self.assertEqual(
            polygon.vertex_color_decode_status,
            "raw_only_unrecognized_primitive_layout",
        )
        self.assertTrue(polygon.source_record_hex)

    def test_colored_obj_splits_positions_at_per_corner_color_seams(self):
        polygon = shared.Polygon(
            "GT3", (0, 1, 2), ((0, 0), (64, 0), (0, 64)),
            0, 0, material_owner="TEST", material_index=0,
            normalized_uvs=((0.0, 1.0), (1.0, 1.0), (0.0, 0.0)),
        )
        polygon.vertex_colors_rgb = [
            [255, 0, 0], [0, 255, 0], [0, 0, 255]
        ]
        polygon.normal_i16 = (0, 0, 4096)
        group = shared.PrimitiveGroup(
            kind="GT3", raw_type=0x4D, count=1, start=64,
            stride=28, descriptor_offset=32,
        )
        model = SimpleNamespace(
            filename="ROOM_GT3.HMD",
            vertices=[(1, 2, 3), (4, 5, 6), (7, 8, 9)],
            polygons_by_group=[(group, [polygon])],
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "Room_0006_textured.obj"
            target = root / "Room_0006_textured_vertex_color.obj"
            source.write_text(
                "mtllib Room_0006.mtl\n"
                "o ROOM_GT3\n"
                "v 1.000000 2.000000 3.000000\n"
                "v 4.000000 5.000000 6.000000\n"
                "v 7.000000 8.000000 9.000000\n"
                "usemtl TEST_tex_00\n"
                "vt 0.0 1.0\nvt 1.0 1.0\nvt 0.0 0.0\n"
                "f 1/1 3/2 2/3\n",
                encoding="utf-8",
            )
            result = vertex_data.make_vertex_color_obj(
                source, target, [model], "inward", rotation_x=0
            )
            output = target.read_text(encoding="utf-8")
            vertex_lines = [line for line in output.splitlines() if line.startswith("v ")]
            self.assertEqual(len(vertex_lines), 3)
            self.assertIn("1.00000000 0.00000000 0.00000000", vertex_lines[0])
            self.assertIn("0.00000000 0.00000000 1.00000000", vertex_lines[1])
            self.assertIn("0.00000000 1.00000000 0.00000000", vertex_lines[2])
            self.assertIn("vn 0.00000000 0.00000000 1.00000000", output)
            self.assertIn("f 1/1/1 2/2/1 3/3/1", output)
            self.assertEqual(result["corners_with_source_rgb"], 3)
            self.assertEqual(result["corners_with_neutral_white_fallback"], 0)
            self.assertEqual(result["faces_with_verified_source_normal"], 1)

    def test_normal_section_is_preserved_without_assuming_polygon_mapping(self):
        vertex_base = 0x60
        normal_base = 0x78
        group_start = 0x20
        stride = 20
        data = bytearray(normal_base + 2 * 8)

        import struct
        for index, position in enumerate(((10, 20, 30), (40, 50, 60), (70, 80, 90))):
            struct.pack_into(
                "<3hH", data, vertex_base + index * 8, *position, 0
            )

        for polygon_index in range(2):
            record_offset = group_start + polygon_index * stride
            data[record_offset:record_offset + 4] = bytes((255, 255, 255, 0x24))
            for corner, index_offset in enumerate((14, 16, 18)):
                struct.pack_into("<H", data, record_offset + index_offset, corner)

        struct.pack_into("<4h", data, normal_base, 0, 0, 4096, 0)
        struct.pack_into("<4h", data, normal_base + 8, -4096, 0, 0, 0)

        group = shared.PrimitiveGroup(
            kind="FT3", raw_type=0x49, count=2, start=group_start,
            stride=stride, descriptor_offset=0x10,
        )
        source = bytes(data)
        polygons_by_group, _vertices = vertex_data.parse_polygons_with_vertex_data(
            source, [group], [[0x10, vertex_base, normal_base]]
        )
        polygons = polygons_by_group[0][1]
        info = vertex_data.inspect_normal_section(
            source, [[0x10, vertex_base, normal_base]], [group]
        )

        self.assertIsNone(polygons[0].normal_i16)
        self.assertIsNone(polygons[1].normal_i16)
        self.assertEqual(
            polygons[0].normal_decode_status,
            "raw_preserved_unclassified_not_assigned",
        )
        self.assertEqual(info["status"], "raw_preserved_unclassified_not_assigned")
        self.assertEqual(info["raw"], source[normal_base:normal_base + 16])
        self.assertEqual(info["records"], [])

    def test_normal_section_size_mismatch_is_preserved_raw_only(self):
        vertex_base = 0x60
        normal_base = 0x78
        data = bytearray(normal_base + 3 * 8)
        import struct
        for index, position in enumerate(((10, 20, 30), (40, 50, 60), (70, 80, 90))):
            struct.pack_into(
                "<3hH", data, vertex_base + index * 8, *position, 0
            )
        record_offset = 0x20
        data[record_offset:record_offset + 4] = bytes((255, 255, 255, 0x24))
        for corner, index_offset in enumerate((14, 16, 18)):
            struct.pack_into("<H", data, record_offset + index_offset, corner)
        struct.pack_into(
            "<12h", data, normal_base,
            0, 0, 4096, 0, 0, 0, 4096, 0, 0, 0, 4096, 0
        )
        group = shared.PrimitiveGroup(
            kind="FT3", raw_type=0x49, count=1, start=0x20,
            stride=20, descriptor_offset=0x10,
        )
        polygons_by_group, _vertices = vertex_data.parse_polygons_with_vertex_data(
            bytes(data), [group], [[0x10, vertex_base, normal_base]]
        )
        polygon = polygons_by_group[0][1][0]

        self.assertIsNone(polygon.normal_i16)
        self.assertEqual(
            polygon.normal_decode_status,
            "raw_preserved_unclassified_not_assigned",
        )

    def test_colored_obj_uses_global_vertex_indices_across_models(self):
        def make_model(name, base):
            polygon = shared.Polygon(
                "FT3", (0, 1, 2), ((0, 0), (1, 0), (0, 1)),
                0, 0, material_owner=name, material_index=0,
                normalized_uvs=((0.0, 1.0), (1.0, 1.0), (0.0, 0.0)),
            )
            polygon.vertex_colors_rgb = [[base, 0, 0]] * 3
            group = shared.PrimitiveGroup(
                kind="FT3", raw_type=0x49, count=1, start=64,
                stride=20, descriptor_offset=32,
            )
            return SimpleNamespace(
                filename=name + ".HMD",
                vertices=[(0, 0, 0), (1, 0, 0), (0, 1, 0)],
                polygons_by_group=[(group, [polygon])],
            )

        models = [make_model("A", 32), make_model("B", 64)]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "Room_0006_textured.obj"
            target = root / "Room_0006_textured_vertex_color.obj"
            source.write_text(
                "mtllib Room_0006.mtl\n"
                "o A\nv 0 0 0\nv 1 0 0\nv 0 1 0\n"
                "usemtl A\nvt 0 1\nvt 1 1\nvt 0 0\nf 1/1 3/2 2/3\n"
                "o B\nv 0 0 0\nv 1 0 0\nv 0 1 0\n"
                "usemtl B\nvt 0 1\nvt 1 1\nvt 0 0\nf 4/4 6/5 5/6\n",
                encoding="utf-8",
            )
            vertex_data.make_vertex_color_obj(source, target, models, "inward")
            output = target.read_text(encoding="utf-8")
            faces = [line for line in output.splitlines() if line.startswith("f ")]
            self.assertEqual(len(faces), 2)
            self.assertIn("f 1/1 2/2 3/3", faces[0])
            self.assertIn("f 4/4 5/5 6/6", faces[1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
