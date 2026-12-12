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
            textured_text = textured_obj.read_text(encoding="utf-8")
            mtl_text = mtl.read_text(encoding="utf-8")
            diagnostic_name = "DIAG_MISSING_CLUT_560_480_TPAGE_000D"
            self.assertIn(f"g 0903_A_FT4_{diagnostic_name}", textured_text)
            self.assertIn(f"usemtl {diagnostic_name}", textured_text)
            self.assertIn(f"newmtl {diagnostic_name}", mtl_text)
            self.assertIn("Kd 1.0 0.0 1.0", mtl_text)
            self.assertNotIn("0903_A_Untextured", mtl_text)
            self.assertIn("f ", textured_text)
            self.assertEqual(manifest["textures"]["unresolved_polygon_count"], 1)
            self.assertEqual(len(manifest["textures"]["unresolved_polygons"]), 1)
            self.assertEqual(len(manifest["textures"]["diagnostic_materials"]), 1)
            diagnostic = manifest["textures"]["diagnostic_materials"][0]
            self.assertEqual(diagnostic["clut_raw"], "0x7823")
            self.assertEqual(diagnostic["clut_xy"], [560, 480])
            self.assertEqual(diagnostic["tpage_raw"], "0x000D")
            self.assertEqual(diagnostic["polygon_count"], 1)
            self.assertEqual(diagnostic["polygons"][0]["raw_uvs"], [
                [167, 157], [167, 204], [162, 157], [162, 204]
            ])

            saved_manifest = json.loads(
                (room_root / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(saved_manifest["textures"]["unresolved_polygon_count"], 1)


    def test_room_group_scanner_does_not_treat_door_unit_ids_as_room_groups(self):
        import struct

        data = bytearray(0x400)
        primitive_base, vertex_base, normal_base = 0x100, 0x180, 0x1A0

        # Correct room directory: one FT4 group.
        struct.pack_into("<I", data, 0x20, 0x80000001)
        struct.pack_into("<III", data, 0x24, 0x51, 0x80010000, 0)
        # Decoy directory: type 0x10 is a door-unit primitive ID, not a room
        # group ID. When the namespaces were mixed, this false table won
        # because its count (3) was larger than the real room table (1).
        struct.pack_into("<I", data, 0x40, 0x80000001)
        struct.pack_into("<III", data, 0x44, 0x10, 0x80030000, 0)

        # Valid FT4 vertex indices at the primitive record start.
        for offset, index in zip((14, 18, 20, 22), (0, 1, 2, 3)):
            struct.pack_into("<H", data, primitive_base + offset, index)

        groups, unsupported = exporter.parse_primitive_groups(
            bytes(data), [[primitive_base, vertex_base, normal_base]]
        )
        self.assertEqual([(g.kind, g.count, g.raw_type & 0xFFFF) for g in groups],
                         [("FT4", 1, 0x51)])
        self.assertNotIn(0x10, exporter.ROOM_PRIMITIVES)
        self.assertIn(0x10, exporter.DOOR_PRIMITIVES)

    def test_ambiguous_texture_match_is_not_ranked_by_image_area(self):
        def image(index, width_words):
            return exporter.ImageEntry(
                index=index, x=874, y=80, w_words=width_words, h=64,
                pixels_offset=0, clut_x=352, clut_y=482,
                clut_w=16, clut_h=1, clut_offset=0, has_clut=True,
                bpp_override=4,
            )

        poly = exporter.Polygon(
            "GT4", (0, 1, 2, 3),
            ((168, 80), (206, 80), (168, 142), (206, 142)),
            0x7896, 0x000D,
        )
        with self.assertRaises(exporter.AmbiguousTextureMatch) as caught:
            exporter.resolve_polygon_texture(
                poly, [("0D03_A.HMD", image(0, 10)), ("0D03_B.HMD", image(1, 20))]
            )
        self.assertIn("refusing to choose by image area", str(caught.exception))
        self.assertIn("0D03_A.HMD[0]", str(caught.exception))
        self.assertIn("0D03_B.HMD[1]", str(caught.exception))

    def test_uv_on_image_width_boundary_is_preserved_as_uv_edge(self):
        image = exporter.ImageEntry(
            index=0, x=874, y=80, w_words=10, h=64,
            pixels_offset=0, clut_x=352, clut_y=482,
            clut_w=16, clut_h=1, clut_offset=0, has_clut=True,
            bpp_override=4,
        )
        poly = exporter.Polygon(
            "GT4", (0, 1, 2, 3),
            ((168, 80), (208, 80), (168, 142), (208, 142)),
            0x7896, 0x000D,
        )
        owner, index, palette_row, uvs = exporter.resolve_polygon_texture(
            poly, [("ROOM_TIM.BIN", image)]
        )
        self.assertEqual((owner, index, palette_row), ("ROOM_TIM.BIN", 0, 0))
        self.assertEqual(uvs[1][0], 1.0)
        self.assertEqual(uvs[3][0], 1.0)

    def test_ambiguous_local_mapping_is_not_hidden_by_fallback_bank(self):
        raw = bytes(8192)
        images = [
            exporter.ImageEntry(
                index=0, x=874, y=80, w_words=10, h=64,
                pixels_offset=256, clut_x=352, clut_y=482,
                clut_w=16, clut_h=1, clut_offset=64,
                has_clut=True, bpp_override=4,
            ),
            exporter.ImageEntry(
                index=1, x=874, y=80, w_words=20, h=64,
                pixels_offset=2048, clut_x=352, clut_y=482,
                clut_w=16, clut_h=1, clut_offset=1900,
                has_clut=True, bpp_override=4,
            ),
        ]
        model = exporter.HmdModel(
            "0903_A.HMD", b"", [], [], [],
            [(0, 0, 0)] * 4, [],
            [(exporter.PrimitiveGroup("GT4", 0x55, 1, 0, 36, 0), [
                exporter.Polygon(
                    "GT4", (0, 1, 2, 3),
                    ((168, 80), (206, 80), (168, 142), (206, 142)),
                    0x7896, 0x000D,
                )
            ])],
        )
        local = exporter.TextureSource("ROOM_TEXTURES", "TIM", raw, images)
        fallback_image = exporter.ImageEntry(
            index=0, x=874, y=80, w_words=10, h=64,
            pixels_offset=256, clut_x=352, clut_y=482,
            clut_w=16, clut_h=1, clut_offset=64,
            has_clut=True, bpp_override=4,
        )
        fallback = exporter.TextureSource(
            "GLOBAL_FALLBACK", "TIM", raw, [fallback_image]
        )

        unresolved = exporter.resolve_room_textures([model], [local], [fallback])
        self.assertEqual(len(unresolved), 1)
        self.assertIsNone(model.polygons_by_group[0][1][0].material_index)
        self.assertIn("Ambiguous texture mapping", unresolved[0]["reason"])

    def test_zero_rgb555_texel_is_transparent(self):
        self.assertEqual(exporter.decode_ps1_color(0), (0, 0, 0, 0))
        self.assertEqual(exporter.decode_ps1_color(0x7FFF)[3], 255)


    def test_tim_container_with_offset_table(self):
        import struct
        # A 4-bpp TIM whose VRAM/CLUT coordinates match a real 0D03 polygon.
        clut_pixels = bytes(16 * 2)
        clut_block = struct.pack("<I4H", 12 + len(clut_pixels), 352, 482, 16, 1) + clut_pixels
        image_pixels = bytes(10 * 64 * 2)
        image_block = struct.pack("<I4H", 12 + len(image_pixels), 874, 80, 10, 64) + image_pixels
        tim = struct.pack("<II", 0x10, 0x08) + clut_block + image_block
        container = struct.pack("<II", 1, 8) + tim

        entries = exporter.parse_tim_container(container)
        self.assertEqual(len(entries), 1)
        image = entries[0]
        self.assertEqual((image.x, image.y, image.width, image.h, image.bpp), (874, 80, 40, 64, 4))
        self.assertEqual((image.clut_x, image.clut_y, image.clut_w, image.clut_h), (352, 482, 16, 1))

        poly = exporter.Polygon(
            "GT4", (0, 1, 2, 3),
            ((168, 80), (206, 80), (168, 142), (206, 142)),
            0x7896, 0x000D
        )
        owner, index, palette_row, _uvs = exporter.resolve_polygon_texture(
            poly, [("TIM.BIN", image)]
        )
        self.assertEqual((owner, index, palette_row), ("TIM.BIN", 0, 0))

    def test_export_room_writes_only_images_referenced_by_its_polygons(self):
        import tempfile

        raw = bytes(8192)
        first = exporter.ImageEntry(
            index=0, x=874, y=80, w_words=10, h=64,
            pixels_offset=256, clut_x=352, clut_y=482,
            clut_w=16, clut_h=1, clut_offset=64,
            has_clut=True, bpp_override=4,
        )
        second = exporter.ImageEntry(
            index=1, x=64, y=0, w_words=8, h=32,
            pixels_offset=2048, clut_x=0, clut_y=0,
            clut_w=16, clut_h=1, clut_offset=1900,
            has_clut=True, bpp_override=4,
        )
        source = exporter.TextureSource(
            "ROOM_TIM.BIN", "TIM", raw, [first, second]
        )
        poly = exporter.Polygon(
            "GT4", (0, 1, 2, 3),
            ((168, 80), (206, 80), (168, 142), (206, 142)),
            0x7896, 0x000D,
        )
        group = exporter.PrimitiveGroup("GT4", 0x55, 1, 0, 36, 0)
        model = exporter.HmdModel(
            "0903_A.HMD", b"", [], [group], [],
            [(0, 0, 0), (10, 0, 0), (0, 10, 0), (10, 10, 0)],
            [], [(group, [poly])],
        )

        unresolved = exporter.resolve_room_textures([model], [source])
        self.assertEqual(unresolved, [])
        self.assertEqual(poly.material_owner, "ROOM_TIM.BIN")
        self.assertEqual(poly.material_index, 0)

        with tempfile.TemporaryDirectory() as temp_dir:
            room_root = Path(temp_dir) / "STAGE09" / "0903"
            stale_png = room_root / "textures" / "OLD_BANK" / "tex_99.png"
            preserved_file = room_root / "textures" / "MY_NOTES" / "keep.txt"
            stale_png.parent.mkdir(parents=True)
            preserved_file.parent.mkdir(parents=True)
            stale_png.write_bytes(b"stale exporter output")
            preserved_file.write_text("keep this user file", encoding="utf-8")

            manifest = exporter.export_room(
                "0903", "09", [model], Path(temp_dir),
                texture_sources=[source],
            )
            texture_dir = (
                room_root / "textures" / "ROOM_TIM"
            )
            self.assertFalse(stale_png.exists())
            self.assertTrue(preserved_file.is_file())
            self.assertTrue((texture_dir / "tex_00.png").is_file())
            self.assertFalse((texture_dir / "tex_01.png").exists())
            self.assertEqual(manifest["textures"]["images"], 1)
            self.assertEqual(manifest["textures"]["exported_texture_files"], 1)
            candidates = manifest["textures"]["candidate_image_inventory"]
            self.assertEqual(len(candidates), 2)
            self.assertEqual([item["image_index"] for item in candidates], [0, 1])
            self.assertEqual(
                candidates[0]["image_rect"], [874, 80, 40, 64]
            )
            self.assertEqual(
                manifest["textures"]["external_sources"][0]["images_exported"], 1
            )
            self.assertEqual(
                manifest["textures"]["external_sources"][0]["images_in_source"], 2
            )

    def test_embedded_tim_scan_handles_unaligned_and_concatenated_images(self):
        import struct

        clut_pixels = bytes(16 * 2)
        clut_block = struct.pack("<I4H", 12 + len(clut_pixels), 352, 482, 16, 1) + clut_pixels
        image_pixels = bytes(10 * 64 * 2)
        image_block = struct.pack("<I4H", 12 + len(image_pixels), 874, 80, 10, 64) + image_pixels
        tim = struct.pack("<II", 0x10, 0x08) + clut_block + image_block

        # The first layout starts at byte zero and has no offset table.
        entries_at_zero = exporter.parse_tim_container(tim + tim)
        self.assertEqual(len(entries_at_zero), 2)

        # The second layout begins at an unaligned offset inside a wrapper.
        wrapped = b"X" + tim + tim
        entries_unaligned = exporter.parse_tim_container(wrapped)
        self.assertEqual(len(entries_unaligned), 2)
        self.assertEqual(entries_unaligned[0].pixels_offset, entries_at_zero[0].pixels_offset + 1)

    def test_table_parser_keeps_external_tim_bin_segments(self):
        import tempfile
        from pathlib import Path

        table = (
            'static const struct { const char *pc, *disc; uint32_t offset, size, crc; } modfs_pc[] = {\n'
            '    {"STAGE/STAGE0D/0D03/0D03_A.HMD", "B/STGBGD.BIN", 301084u, 11468u, 0x1B504C3Bu},\n'
            '    {"STAGE/STAGE0D/0D03/TIM.BIN", "B/STGBGD.BIN", 328600u, 129988u, 0xB5480398u},\n'
            '};\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            table_path = Path(tmp) / "modfs_pc.h"
            table_path.write_text(table, encoding="utf-8")
            segments = exporter.parse_modfs_table(table_path)
        self.assertEqual(len(segments), 2)
        self.assertEqual(segments[1].path, "STAGE/STAGE0D/0D03/TIM.BIN")
        self.assertEqual(exporter.room_code_from_path(segments[1].path), ("STAGE0D", "0D03"))

    def test_tim_container_rejects_bad_offsets(self):
        import struct
        bad = struct.pack("<II", 1, 0x1000) + bytes(32)
        self.assertEqual(exporter.parse_tim_container(bad), [])
        self.assertEqual(exporter.parse_tim_container(bad, scan_fallback=False), [])

    def test_stage_code_from_path_handles_shared_stage_banks(self):
        path = "STAGE/STAGE05/MORITIM.BIN"
        self.assertEqual(exporter.stage_code_from_path(path), "STAGE05")
        with self.assertRaises(ValueError):
            exporter.room_code_from_path(path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
