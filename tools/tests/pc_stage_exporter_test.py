#!/usr/bin/env python3
"""Tests for the separate PC loose-file stage-room exporter."""
import importlib.util
import struct
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import export_pc_stage_rooms as pc


def make_small_tim():
    """Build a valid 4-bpp TIM with one CLUT and one 1x1 image."""
    clut_pixels = bytes(16 * 2)
    clut = struct.pack("<I4H", 12 + len(clut_pixels), 32, 480, 16, 1) + clut_pixels
    image_pixels = b"\x01\x00"
    image = struct.pack("<I4H", 12 + len(image_pixels), 64, 0, 1, 1) + image_pixels
    return struct.pack("<II", 0x10, 0x08) + clut + image


class PCStageExporterTests(unittest.TestCase):
    def test_pc_hmd_parser_retains_extended_mesh_primitive_formats(self):
        self.assertEqual(
            set(pc.shared.ROOM_PRIMITIVES), {0x51, 0x55, 0x4D, 0x49}
        )
        self.assertTrue({
            0x08, 0x10, 0x11, 0x15, 0x50, 0x54,
            0x51, 0x55, 0x4D, 0x49,
        }.issubset(pc.shared.PRIMITIVES))

        # Minimal HMD group directory containing a flat triangle (F3L).
        data = bytearray(0x20C)
        struct.pack_into("<I", data, 0x20, 0x80000001)  # one descriptor
        struct.pack_into("<III", data, 0x24, 0x08, 0x80010000, 0)
        struct.pack_into("<HHH", data, 0x206, 0, 1, 2)
        sections = [[0x200, 0x100, 0x118]]

        groups, unsupported = pc.shared.parse_primitive_groups(bytes(data), sections)
        self.assertEqual(unsupported, [])
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].kind, "F3L")
        self.assertEqual(groups[0].stride, 12)

        polygons_by_group, vertices = pc.shared.parse_polygons(
            bytes(data), groups, sections
        )
        self.assertEqual(len(vertices), 3)
        polygon = polygons_by_group[0][1][0]
        self.assertEqual(polygon.vertex_indices, (0, 1, 2))
        self.assertFalse(polygon.textured)

    def test_obj_offsets_second_hmd_faces_after_first_hmd_vertices(self):
        def make_model(name, base):
            group = pc.shared.PrimitiveGroup(
                "F3L", 0x08, 1, 0, 12, 0
            )
            polygon = pc.shared.Polygon(
                "F3L", (0, 1, 2), (), 0, 0, textured=False
            )
            vertices = [
                (base, 0, 0),
                (base + 100, 0, 0),
                (base, 100, 0),
            ]
            return pc.shared.HmdModel(
                name, b"", [], [group], [], vertices, [],
                [(group, [polygon])],
            )

        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            pc.shared.export_room(
                "0D03", "0D",
                [
                    make_model("0D03_A.HMD", 0),
                    make_model("0D03_B.HMD", 1000),
                ],
                output,
                rotation_x=0,
                face_direction="outward",
            )

            obj_path = (
                output / "STAGE0D" / "0D03" /
                "geometry" / "Room_0D03_geometry.obj"
            )
            current_object = None
            faces_by_object = {}
            for line in obj_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("o "):
                    current_object = line[2:]
                    faces_by_object[current_object] = []
                elif line.startswith("f "):
                    faces_by_object[current_object].append(
                        tuple(int(token.split("/")[0]) for token in line.split()[1:])
                    )

            self.assertEqual(faces_by_object["0D03_A"], [(1, 2, 3)])
            # The second model's local 0,1,2 indices must be offset by
            # the first model's three vertices in this combined OBJ.
            self.assertEqual(faces_by_object["0D03_B"], [(4, 5, 6)])

    def test_each_geometry_hmd_uses_its_own_embedded_images_first(self):
        def make_model(name, image_width_words):
            group = pc.shared.PrimitiveGroup("FT3", 0x49, 1, 0, 20, 0)
            polygon = pc.shared.Polygon(
                "FT3", (0, 1, 2), ((0, 0), (8, 0), (0, 8)),
                (480 << 6) | 2, 0,
            )
            image = pc.shared.ImageEntry(
                0, 0, 0, image_width_words, 16, 0,
                32, 480, 16, 1, 64, True, 4,
            )
            return pc.shared.HmdModel(
                name, bytes(256), [], [group], [],
                [(0, 0, 0), (1, 0, 0), (0, 1, 0)],
                [image], [(group, [polygon])],
            )

        model_a = make_model("0D02_A.HMD", 8)
        model_b = make_model("0D02_B.HMD", 16)

        # Both HMDs reuse the same CLUT/TPAGE/UV area, but their own image
        # tables are the authoritative source for their respective polygons.
        unresolved = pc.shared.resolve_room_textures([model_a, model_b])
        self.assertEqual(unresolved, [])
        poly_a = model_a.polygons_by_group[0][1][0]
        poly_b = model_b.polygons_by_group[0][1][0]
        self.assertEqual(poly_a.material_owner, "0D02_A.HMD")
        self.assertEqual(poly_b.material_owner, "0D02_B.HMD")
        self.assertEqual(poly_a.texture_resolution_scope, "model_hmd")
        self.assertEqual(poly_b.texture_resolution_scope, "model_hmd")

    def test_room_tim_bank_is_fallback_when_geometry_hmd_has_no_images(self):
        group = pc.shared.PrimitiveGroup("FT3", 0x49, 1, 0, 20, 0)
        polygon = pc.shared.Polygon(
            "FT3", (0, 1, 2), ((0, 0), (8, 0), (0, 8)),
            (480 << 6) | 2, 0,
        )
        model = pc.shared.HmdModel(
            "0D03_A.HMD", bytes(256), [], [group], [],
            [(0, 0, 0), (1, 0, 0), (0, 1, 0)],
            [], [(group, [polygon])],
        )
        image = pc.shared.ImageEntry(
            3, 0, 0, 8, 16, 0,
            32, 480, 16, 1, 64, True, 4,
        )
        bank = pc.shared.TextureSource("TIM.BIN", "TIM", bytes(256), [image])

        unresolved = pc.shared.resolve_room_textures([model], [bank])
        self.assertEqual(unresolved, [])
        self.assertEqual(polygon.material_owner, "TIM.BIN")
        self.assertEqual(polygon.material_index, 3)
        self.assertEqual(polygon.texture_resolution_scope, "room_tim")

    def test_ambiguity_inside_own_hmd_does_not_fall_through_to_tim(self):
        group = pc.shared.PrimitiveGroup("FT3", 0x49, 1, 0, 20, 0)
        polygon = pc.shared.Polygon(
            "FT3", (0, 1, 2), ((0, 0), (8, 0), (0, 8)),
            (480 << 6) | 2, 0,
        )
        image_a = pc.shared.ImageEntry(0, 0, 0, 8, 16, 0,
                                       32, 480, 16, 1, 64, True, 4)
        image_b = pc.shared.ImageEntry(1, 0, 0, 16, 16, 128,
                                       32, 480, 16, 1, 192, True, 4)
        model = pc.shared.HmdModel(
            "AMBIGUOUS.HMD", bytes(256), [], [group], [],
            [(0, 0, 0), (1, 0, 0), (0, 1, 0)],
            [image_a, image_b], [(group, [polygon])],
        )
        fallback_image = pc.shared.ImageEntry(
            7, 0, 0, 8, 16, 0,
            32, 480, 16, 1, 64, True, 4,
        )
        bank = pc.shared.TextureSource("TIM.BIN", "TIM", bytes(256), [fallback_image])

        unresolved = pc.shared.resolve_room_textures([model], [bank])
        self.assertEqual(len(unresolved), 1)
        self.assertIn("Ambiguous texture match", unresolved[0]["reason"])
        self.assertIsNone(polygon.material_owner)
        self.assertIsNone(polygon.texture_resolution_scope)

    def test_room_candidates_include_every_extension_and_nested_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            room = root / "STAGE0D" / "0D00"
            (room / "nested").mkdir(parents=True)
            names = [
                "0D00_A.HMD",
                "CAMERA.BIN",
                "TEXTURES.DAT",
                "ODD_RESOURCE.PAK",
                "NO_EXTENSION",
                "nested/EXTRA.HMD",
            ]
            for name in names:
                path = room / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"not a recognized resource")

            found = {
                path.relative_to(room).as_posix()
                for path in pc.room_candidates(room)
            }
            self.assertEqual(found, set(names))

    def test_tim_is_found_inside_bin_and_unknown_extension(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            room = root / "STAGE0D" / "0D00"
            room.mkdir(parents=True)
            tim = make_small_tim()

            for filename in ("RESOURCE.BIN", "MYSTERY.PAK"):
                path = room / filename
                path.write_bytes(b"prefix" + tim + b"suffix")
                sources, record = pc.resource_sources_from_bytes(
                    path, root / "STAGE0D", path.read_bytes(),
                    allow_hmd_images=True,
                )
                self.assertEqual(len(sources), 1)
                self.assertEqual(sources[0].kind, "TIM")
                self.assertEqual(len(sources[0].images), 1)
                self.assertEqual(record["status"], "recognized")
                self.assertEqual(record["tim_images"], 1)

    def test_indexed_tim_bank_is_found_inside_room_bin(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            room = root / "STAGE0D" / "0D03"
            room.mkdir(parents=True)
            tim_bank = struct.pack("<II", 1, 8) + make_small_tim()
            path = room / "TIM.BIN"
            path.write_bytes(tim_bank)

            sources, record = pc.resource_sources_from_bytes(
                path, root / "STAGE0D", path.read_bytes(),
                allow_hmd_images=True,
            )
            self.assertEqual(len(sources), 1)
            self.assertEqual(sources[0].kind, "TIM")
            self.assertEqual(len(sources[0].images), 1)
            self.assertEqual(record["status"], "recognized")
            self.assertEqual(record["tim_images"], 1)

    def test_ambiguous_texture_match_is_not_ranked_by_image_area(self):
        # Both TIM images cover the complete polygon lookup, but one is larger.
        # The resolver must report ambiguity instead of silently choosing one.
        polygon = pc.shared.Polygon(
            "FT3",
            (0, 1, 2),
            ((0, 0), (8, 0), (0, 8)),
            (480 << 6) | 2,
            0,
        )
        small = pc.shared.ImageEntry(
            0, 0, 0, 16, 16, 0,
            32, 480, 16, 1, 100, True, 4,
        )
        large = pc.shared.ImageEntry(
            1, 0, 0, 32, 32, 64,
            32, 480, 16, 1, 200, True, 4,
        )

        with self.assertRaisesRegex(
            pc.shared.AmbiguousTextureMatch,
            "Ambiguous texture match.*small.TIM.*large.TIM",
        ):
            pc.shared.resolve_polygon_texture(
                polygon,
                [("small.TIM", small), ("large.TIM", large)],
            )

    def test_room_discovery_keeps_stage_and_room_boundaries(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for relative in (
                "STAGE0D/0D00/0D00_A.HMD",
                "STAGE0D/0D03/0D03_A.HMD",
                "STAGE0E/0E00/0E00_A.HMD",
            ):
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"dummy")

            all_rooms = pc.discover_pc_rooms(root)
            self.assertEqual(
                [(stage.name, room.name) for stage, room in all_rooms],
                [("STAGE0D", "0D00"), ("STAGE0D", "0D03"), ("STAGE0E", "0E00")],
            )

            one_room = pc.discover_pc_rooms(root, room_filter="0D03")
            self.assertEqual(
                [(stage.name, room.name) for stage, room in one_room],
                [("STAGE0D", "0D03")],
            )

    def test_all_room_files_are_archived_even_when_not_texture_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            room = root / "STAGE0D" / "0D03"
            files = {
                "0D03_A.HMD": b"geometry HMD",
                "TIM.BIN": b"indexed texture bank",
                "CAMERA.BIN": b"unknown BIN payload",
                "ROOMENV.DAT": b"room environment data",
                "nested/EXTRA.PAK": b"unknown nested payload",
                "NO_EXTENSION": b"unclassified resource",
            }
            file_data = {}
            room_files = []
            for relative, payload in files.items():
                path = room / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(payload)
                room_files.append(path)
                file_data[path] = payload

            output = root / "export" / "STAGE0D" / "0D03"
            archived = pc.archive_room_files(
                root / "STAGE0D", room, output, room_files, file_data
            )

            self.assertEqual(len(archived), len(files))
            by_source = {item["file"]: item for item in archived}
            self.assertEqual(
                (output / "raw_hmd" / "0D03_A.HMD").read_bytes(),
                files["0D03_A.HMD"],
            )
            for relative in (
                "TIM.BIN", "CAMERA.BIN", "ROOMENV.DAT",
                "nested/EXTRA.PAK", "NO_EXTENSION",
            ):
                destination = output / "raw_resources" / "room" / relative
                self.assertEqual(destination.read_bytes(), files[relative])
                source_key = f"0D03/{relative}"
                self.assertEqual(by_source[source_key]["category"], "room_resource")
            self.assertEqual(by_source["0D03/0D03_A.HMD"]["category"], "hmd")

    def test_source_keys_do_not_collapse_extension_variants(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = root / "STAGE0D" / "0D00" / "EXTRA.HMD"
            second = root / "STAGE0D" / "0D00" / "EXTRA.BIN"
            self.assertNotEqual(pc.source_key(first, root), pc.source_key(second, root))


if __name__ == "__main__":
    unittest.main(verbosity=2)
