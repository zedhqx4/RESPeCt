#!/usr/bin/env python3
"""Tests for the isolated PC stage-room exporter V2 diagnostic pass."""
import sys
import tempfile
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



def make_split_vram_model(name="0006_A.HMD", pixel_values=(0x1111, 0x2222, 0x3333)):
    """A 4bpp polygon whose UV rectangle spans three separate VRAM uploads."""
    raw = bytearray(40000)

    def fill_words(offset, count, value):
        import struct
        raw[offset:offset + count * 2] = struct.pack("<H", value) * count

    # Image #13: upper strip, VRAM words X=782..799, rows 0..63.
    fill_words(0, 18 * 64, pixel_values[0])
    # Image #14: lower-left strip, VRAM words X=768..785, rows 64..191.
    fill_words(3000, 18 * 128, pixel_values[1])
    # Image #5: lower-right strip, VRAM words X=786..799, rows 64..111.
    fill_words(9000, 14 * 48, pixel_values[2])

    # The polygon's selected CLUT is at (320,481), independent of the
    # pixel uploads. The other two image records carry CLUTs at Y=480.
    fill_words(30000, 16, 0x001F)
    fill_words(30032, 16, 0x03E0)
    fill_words(30064, 16, 0x7C00)

    images = [
        pc.shared.ImageEntry(
            0, 782, 0, 18, 64, 0,
            320, 481, 16, 1, 30000, True, 4,
        ),
        pc.shared.ImageEntry(
            1, 768, 64, 18, 128, 3000,
            320, 480, 16, 1, 30032, True, 4,
        ),
        pc.shared.ImageEntry(
            2, 786, 64, 14, 48, 9000,
            368, 480, 16, 1, 30064, True, 4,
        ),
    ]
    polygon = pc.shared.Polygon(
        "GT4",
        (0, 1, 2, 3),
        ((56, 0), (126, 0), (56, 66), (126, 66)),
        (481 << 6) | 20,
        0x000C,
    )
    group = pc.shared.PrimitiveGroup("GT4", 0x2C, 1, 0, 36, 0)
    return pc.shared.HmdModel(
        name, bytes(raw), [], [group], [],
        [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0)],
        images, [(group, [polygon])],
    )


class PCStageExporterV2Tests(unittest.TestCase):

    def test_vram_reconstruction_resolves_uvs_spanning_three_image_blocks(self):
        model = make_split_vram_model()
        sources, audit = pc.reconstruct_hmd_vram_pages([model])

        polygon = model.polygons_by_group[0][1][0]
        self.assertEqual(audit["summary"]["resolved_polygons"], 1)
        self.assertEqual(audit["polygons"][0]["missing_pixel_words_in_uv_bounds"], 0)
        self.assertEqual(audit["polygons"][0]["missing_palette_words"], 0)
        self.assertEqual(polygon.texture_resolution_scope, "hmd_vram_page")
        self.assertEqual(polygon.material_owner, sources[0].filename)
        self.assertEqual(len(sources), 1)
        self.assertEqual(len(sources[0].images), 1)

        entry = sources[0].images[0]
        page_data = sources[0].raw
        # U=56 maps to word X=782; U=126 maps to word X=799.
        self.assertEqual(
            page_data[entry.pixels_offset + 0 * 128 + 14 * 2:
                      entry.pixels_offset + 0 * 128 + 14 * 2 + 2],
            b"\x11\x11",
        )
        # At V=66 the same polygon crosses into the two lower uploads.
        self.assertEqual(
            page_data[entry.pixels_offset + 66 * 128 + 14 * 2:
                      entry.pixels_offset + 66 * 128 + 14 * 2 + 2],
            b"\x22\x22",
        )
        self.assertEqual(
            page_data[entry.pixels_offset + 66 * 128 + 31 * 2:
                      entry.pixels_offset + 66 * 128 + 31 * 2 + 2],
            b"\x33\x33",
        )
        self.assertEqual(
            polygon.normalized_uvs,
            (
                (56 / 256, 1.0),
                (126 / 256, 1.0),
                (56 / 256, 1.0 - 66 / 256),
                (126 / 256, 1.0 - 66 / 256),
            ),
        )


    def test_reconstructed_page_uvs_are_written_to_obj_faces(self):
        model = make_split_vram_model()
        sources, audit = pc.reconstruct_hmd_vram_pages([model])
        self.assertEqual(audit["summary"]["resolved_polygons"], 1)

        with tempfile.TemporaryDirectory() as temp_dir:
            pc.shared.export_room(
                "0006", "00", [model], Path(temp_dir),
                texture_sources=sources,
            )
            room_root = Path(temp_dir) / "STAGE00" / "0006"
            obj_path = room_root / "geometry" / "Room_0006_textured.obj"
            obj_text = obj_path.read_text(encoding="utf-8")
            uv_lines = [
                line for line in obj_text.splitlines()
                if line.startswith("vt ")
            ]
            face_lines = [
                line for line in obj_text.splitlines()
                if line.startswith("f ")
            ]
            self.assertEqual(len(uv_lines), 4)
            self.assertTrue(face_lines)
            self.assertTrue(
                all("/" in token for line in face_lines
                    for token in line.split()[1:])
            )
            self.assertTrue(list((room_root / "textures").rglob("tex_00.png")))

    def test_vram_reconstruction_keeps_hmd_banks_separate(self):
        model_a = make_split_vram_model("0006_A.HMD", (0x1111, 0x2222, 0x3333))
        model_b = make_split_vram_model("0006_B.HMD", (0x4444, 0x5555, 0x6666))
        sources, audit = pc.reconstruct_hmd_vram_pages([model_a, model_b])

        self.assertEqual(len(sources), 2)
        self.assertNotEqual(sources[0].filename, sources[1].filename)
        self.assertNotEqual(sources[0].raw, sources[1].raw)
        poly_a = model_a.polygons_by_group[0][1][0]
        poly_b = model_b.polygons_by_group[0][1][0]
        self.assertNotEqual(poly_a.material_owner, poly_b.material_owner)
        self.assertEqual(audit["summary"]["resolved_polygons"], 2)

    def test_vram_reconstruction_does_not_fill_unwritten_uv_regions(self):
        model = make_split_vram_model()
        model.images = model.images[:2]
        sources, audit = pc.reconstruct_hmd_vram_pages([model])

        self.assertEqual(audit["summary"]["unresolved_polygons"], 1)
        self.assertEqual(
            audit["polygons"][0]["reason"],
            "pixel_vram_has_unwritten_words_in_uv_bounds",
        )
        polygon = model.polygons_by_group[0][1][0]
        self.assertIsNone(polygon.material_index)
        self.assertEqual(sources, [])


    def test_linked_room_uploads_fill_missing_words_without_overwriting_target(self):
        target = make_split_vram_model("PC__STAGE10__1002__target")
        target.images = target.images[:2]
        donor_model = make_split_vram_model("PC__STAGE10__1001__donor")
        donor = pc.TextureUploadSource(
            donor_model.filename,
            "HMD images",
            donor_model.raw,
            [donor_model.images[2]],
        )

        sources, audit = pc.reconstruct_hmd_vram_pages([target], [donor])
        polygon = target.polygons_by_group[0][1][0]

        self.assertEqual(audit["summary"]["resolved_polygons"], 1)
        self.assertEqual(audit["polygons"][0]["status"], "resolved")
        self.assertTrue(
            audit["models"][0]["shared_pixel_words_filled"] > 0
        )
        self.assertIn(
            donor.filename,
            audit["models"][0]["shared_texture_sources_used"],
        )
        # Own-HMD top strip remains the target data.
        entry = sources[0].images[0]
        page = sources[0].raw
        sample_offset = entry.pixels_offset + 14 * 2
        self.assertEqual(page[sample_offset:sample_offset + 2], b"\x11\x11")
        self.assertEqual(polygon.texture_resolution_scope, "hmd_vram_page")

    def test_conflicting_linked_room_uploads_do_not_guess(self):
        target = make_split_vram_model("PC__STAGE10__1002__target")
        target.images = target.images[:2]

        donor_a_model = make_split_vram_model("PC__STAGE10__1001__donor_a")
        donor_b_model = make_split_vram_model(
            "PC__STAGE10__1001__donor_b", (0x1111, 0x2222, 0x7777)
        )
        donor_a = pc.TextureUploadSource(
            donor_a_model.filename, "HMD images", donor_a_model.raw,
            [donor_a_model.images[2]],
        )
        donor_b = pc.TextureUploadSource(
            donor_b_model.filename, "HMD images", donor_b_model.raw,
            [donor_b_model.images[2]],
        )

        sources, audit = pc.reconstruct_hmd_vram_pages(
            [target], [donor_a, donor_b]
        )
        self.assertEqual(audit["summary"]["unresolved_polygons"], 1)
        self.assertGreater(
            audit["summary"]["shared_conflicting_words"], 0
        )
        self.assertEqual(
            audit["polygons"][0]["reason"],
            "pixel_vram_has_conflicting_shared_uploads",
        )
        self.assertIsNone(
            target.polygons_by_group[0][1][0].material_index
        )
        self.assertEqual(sources, [])

    def test_only_confirmed_stage10_1002_to_1001_link_is_enabled(self):
        self.assertEqual(
            pc.DEFAULT_SHARED_TEXTURE_ROOM_LINKS.get(("10", "1002")),
            ("1001",),
        )
        self.assertIsNone(
            pc.DEFAULT_SHARED_TEXTURE_ROOM_LINKS.get(("10", "1003"))
        )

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
