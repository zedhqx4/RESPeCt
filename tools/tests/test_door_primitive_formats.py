#!/usr/bin/env python3
"""Regression coverage for the previously unsupported door HMD primitive types."""
from __future__ import annotations

import struct
import sys
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import export_door_assets as exporter  # noqa: E402

stage = exporter.stage


class DoorPrimitiveFormatTests(unittest.TestCase):
    EXPECTED = {
        0x08: ("F3L", 12, (6, 8, 10), False),
        0x10: ("F4L", 16, (6, 8, 10, 12), False),
        0x11: ("FT4L", 24, (16, 18, 20, 22), True),
        0x15: ("GT4L", 28, (14, 18, 22, 26), True),
        0x50: ("F4_DIV", 12, (4, 6, 8, 10), False),
        0x54: ("G4_DIV", 24, (16, 18, 20, 22), False),
    }

    def test_primitive_layouts_are_explicit_and_have_expected_record_sizes(self):
        for raw_type, (kind, stride, indices, textured) in self.EXPECTED.items():
            with self.subTest(raw_type=hex(raw_type)):
                spec = stage.DOOR_PRIMITIVES[raw_type]
                self.assertEqual(spec["kind"], kind)
                self.assertEqual(spec["stride"], stride)
                self.assertEqual(spec["index_offsets"], indices)
                self.assertEqual(spec.get("textured", True), textured)

    def test_parser_reads_all_supported_door_types_as_faces(self):
        data = bytearray(0x800)
        vertex_base, normal_base = 0x100, 0x120
        for i, point in enumerate(((0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0))):
            struct.pack_into("<3h", data, vertex_base + i * 8, *point)

        groups = []
        expected = {}
        for i, (raw_type, (kind, stride, index_offsets, textured)) in enumerate(self.EXPECTED.items()):
            start = 0x200 + i * 0x40
            spec = stage.DOOR_PRIMITIVES[raw_type]
            for corner, offset in enumerate(index_offsets):
                struct.pack_into("<H", data, start + offset, corner)
            for uv_offset in spec["uv_offsets"]:
                data[start + uv_offset] = 16
                data[start + uv_offset + 1] = 32
            if textured:
                struct.pack_into("<H", data, start + spec["clut_offset"], 0x1234)
                struct.pack_into("<H", data, start + spec["tpage_offset"], 0x0080)
            group = stage.PrimitiveGroup(kind, raw_type, 1, start, stride, 0)
            groups.append(group)
            expected[kind] = textured

        parsed, vertices = stage.parse_polygons(bytes(data), groups, [[0, vertex_base, normal_base, 0]], primitive_specs=stage.DOOR_PRIMITIVES)
        self.assertEqual(len(vertices), 4)
        self.assertEqual(len(parsed), len(self.EXPECTED))
        for group, polygons in parsed:
            with self.subTest(kind=group.kind):
                self.assertEqual(len(polygons), 1)
                poly = polygons[0]
                self.assertEqual(len(poly.vertex_indices), 4 if group.raw_type not in (0x08,) else 3)
                self.assertEqual(poly.textured, expected[group.kind])
                if expected[group.kind]:
                    self.assertEqual(len(poly.uvs), 4)
                else:
                    self.assertEqual(poly.uvs, ())

    def test_untextured_primitives_are_not_sent_to_tim_uv_resolver(self):
        poly = mock.Mock()
        poly.textured = False
        group = mock.Mock()
        group.block_index = 1
        group.kind = "F4L"
        with mock.patch.object(stage, "resolve_polygon_texture",
                               side_effect=AssertionError("must not resolve UVs")):
            count, unresolved = exporter.resolve_door_textures([(group, [poly])], [])
        self.assertEqual(count, 0)
        self.assertEqual(unresolved, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
