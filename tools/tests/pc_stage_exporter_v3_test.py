#!/usr/bin/env python3
"""Tests for the game-wide lazy texture pool and PC stage exporter V3."""
import struct
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import pc_stage_shared as shared
import pc_texture_pool_v3 as pool_v2
import export_pc_stage_rooms_v3 as pc


def make_image(index=0):
    return shared.ImageEntry(
        index, 0, 0, 8, 16, 0,
        32, 480, 16, 1, 64, True, 4,
    )


def make_model(name, images=None):
    group = shared.PrimitiveGroup("FT3", 0x49, 1, 0, 20, 0)
    polygon = shared.Polygon(
        "FT3",
        (0, 1, 2),
        ((0, 0), (8, 0), (0, 8)),
        (480 << 6) | 2,
        0,
    )
    return shared.HmdModel(
        name,
        bytes(256),
        [],
        [group],
        [],
        [(0, 0, 0), (1, 0, 0), (0, 1, 0)],
        list(images or []),
        [(group, [polygon])],
    )


def make_split_vram_model(
    name="0006_A.HMD",
    pixel_values=(0x1111, 0x2222, 0x3333),
):
    """A 4bpp polygon whose UV rectangle spans three separate VRAM uploads."""
    raw = bytearray(40000)

    def fill_words(offset, count, value):
        raw[offset:offset + count * 2] = struct.pack("<H", value) * count

    fill_words(0, 18 * 64, pixel_values[0])
    fill_words(3000, 18 * 128, pixel_values[1])
    fill_words(9000, 14 * 48, pixel_values[2])
    fill_words(30000, 16, 0x001F)
    fill_words(30032, 16, 0x03E0)
    fill_words(30064, 16, 0x7C00)

    images = [
        shared.ImageEntry(
            0, 782, 0, 18, 64, 0,
            320, 481, 16, 1, 30000, True, 4,
        ),
        shared.ImageEntry(
            1, 768, 64, 18, 128, 3000,
            320, 480, 16, 1, 30032, True, 4,
        ),
        shared.ImageEntry(
            2, 786, 64, 14, 48, 9000,
            368, 480, 16, 1, 30064, True, 4,
        ),
    ]
    polygon = shared.Polygon(
        "GT4",
        (0, 1, 2, 3),
        ((56, 0), (126, 0), (56, 66), (126, 66)),
        (481 << 6) | 20,
        0x000C,
    )
    group = shared.PrimitiveGroup("GT4", 0x2C, 1, 0, 36, 0)
    return shared.HmdModel(
        name, bytes(raw), [], [group], [],
        [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0)],
        images, [(group, [polygon])],
    )


def pool_resource_from_model(model, relative_path):
    identity = relative_path + "|HMD images"
    import hashlib
    import re
    digest = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:12]
    safe = re.sub(r"[^A-Za-z0-9_-]+", "__", relative_path)
    owner = f"GAMEPOOL_{digest}_{safe}_HMD_IMAGES"
    return pool_v2.TexturePoolResource(
        identity,
        owner,
        relative_path,
        "HMD images",
        None,
        [
            pool_v2.PoolImage("HMD images", image.index, image)
            for image in model.images
        ],
        len(model.raw),
        model.raw,
    )


class GameTexturePoolTests(unittest.TestCase):

    def test_v2_local_lookup_is_audit_only_and_vram_pool_processes_every_polygon(self):
        local_target = make_model("local_target.HMD", [make_image()])
        fallback_target = make_split_vram_model("fallback_target.HMD")
        fallback_target.images = []

        local_unresolved = shared.resolve_room_textures([local_target], [])
        local_poly = local_target.polygons_by_group[0][1][0]
        fallback_poly = fallback_target.polygons_by_group[0][1][0]

        self.assertEqual(local_unresolved, [])
        self.assertEqual(local_poly.material_owner, "local_target.HMD")
        self.assertEqual(local_poly.texture_resolution_scope, "model_hmd")

        # This is the same clear-and-rebuild step V2 uses before making
        # VRAM-space atlas pages. The local match remains in the audit, not
        # as the final OBJ material.
        pc.clear_local_texture_assignments([local_target])
        self.assertIsNone(local_poly.material_owner)
        self.assertIsNone(local_poly.material_index)

        donor = make_split_vram_model("stage10_donor.HMD")
        resource = pool_resource_from_model(
            donor, "STAGE10/1001/1001_A.HMD"
        )
        pool = pool_v2.GameTexturePool.from_resources([resource])
        session, audit = pool.resolve_models([local_target, fallback_target])

        self.assertEqual(
            audit["polygons"][0]["status"],
            "partial",
        )
        self.assertTrue(local_poly.material_owner.startswith("GAMEPOOL_COMPOSITE_"))
        self.assertTrue(audit["polygons"][0]["atlas_written"])
        self.assertIsNotNone(local_poly.texture_resolution_error)
        self.assertEqual(
            audit["polygons"][1]["status"],
            "resolved",
        )
        self.assertEqual(
            fallback_poly.texture_resolution_scope,
            "stage_shared_vram_composite",
        )
        self.assertTrue(fallback_poly.material_owner.startswith("GAMEPOOL_COMPOSITE_"))
        self.assertEqual(audit["summary"]["vram_atlas_resolved_polygons"], 1)
        self.assertEqual(audit["summary"]["unresolved_polygons"], 1)

        # A pool output is a VRAM page atlas, not the original local HMD image.
        atlas_source = next(
            source for source in session.texture_sources()
            if source.filename == fallback_poly.material_owner
        )
        self.assertEqual(atlas_source.images[fallback_poly.material_index].width, 256)
        self.assertEqual(atlas_source.images[fallback_poly.material_index].h, 256)

    def test_global_pool_finds_texture_in_another_room_and_stitches_image_blocks(self):
        donor = make_split_vram_model("1001_HMD.HMD")
        target = make_split_vram_model("1002_HMD.HMD")
        target.images = []
        polygon = target.polygons_by_group[0][1][0]
        # Existing local-style material data must not bypass the V2 atlas pass.
        polygon.material_owner = "LOCAL_ROOM_IMAGE"
        polygon.material_index = 99
        polygon.normalized_uvs = ((0.1, 0.1), (0.2, 0.1), (0.1, 0.2), (0.2, 0.2))
        polygon.texture_resolution_scope = "model_hmd"
        polygon.texture_resolution_error = None

        resource = pool_resource_from_model(
            donor, "stage/STAGE10/1001/1001_A.HMD"
        )
        pool = pool_v2.GameTexturePool.from_resources([resource])
        session, audit = pool.resolve_models([target])

        result = audit["polygons"][0]
        self.assertEqual(result["status"], "resolved")
        self.assertEqual(result["selected_pixel_source"], resource.relative_path)
        self.assertEqual(result["candidate_count"], 1)
        self.assertEqual(polygon.texture_resolution_scope, "stage_shared_vram_composite")
        self.assertTrue(polygon.material_owner.startswith("GAMEPOOL_COMPOSITE_"))
        self.assertNotEqual(polygon.material_owner, "LOCAL_ROOM_IMAGE")
        self.assertEqual(audit["summary"]["uv_preserved_polygons"], 1)

        source = next(
            item for item in session.texture_sources()
            if item.filename == polygon.material_owner
        )
        entry = source.images[polygon.material_index]
        self.assertEqual(entry.width, 256)
        self.assertEqual(entry.h, 256)
        data = source.raw
        # The page is 256 texels wide = 64 words at 4bpp.
        self.assertEqual(entry.width, 256)
        self.assertEqual(
            data[entry.pixels_offset + 14 * 2:
                 entry.pixels_offset + 14 * 2 + 2],
            b"\x11\x11",
        )
        self.assertEqual(
            data[entry.pixels_offset + 66 * 128 + 14 * 2:
                 entry.pixels_offset + 66 * 128 + 14 * 2 + 2],
            b"\x22\x22",
        )
        self.assertEqual(
            data[entry.pixels_offset + 66 * 128 + 31 * 2:
                 entry.pixels_offset + 66 * 128 + 31 * 2 + 2],
            b"\x33\x33",
        )

        # Exercise the actual OBJ/MTL/PNG writer, not only the in-memory page.
        with tempfile.TemporaryDirectory() as temp_dir:
            manifest = shared.export_room(
                "1002", "10", [target], Path(temp_dir),
                texture_sources=session.texture_sources(),
            )
            texture_root = (
                Path(temp_dir) / "STAGE10" / "1002" / "textures"
            )
            atlas_pngs = sorted(texture_root.rglob("tex_*.png"))
            self.assertEqual(manifest["textures"]["exported_texture_files"], 1)
            self.assertEqual(len(atlas_pngs), 1)
            png_data = atlas_pngs[0].read_bytes()
            self.assertEqual(png_data[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(struct.unpack(">II", png_data[16:24]), (256, 256))


    def test_vram_atlas_keeps_page_uploads_outside_current_polygon_uvs(self):
        donor = make_split_vram_model("donor_with_extra_atlas_region.HMD")
        raw = bytearray(donor.raw)
        extra_offset = 32000
        extra_words = 4 * 16
        raw[extra_offset:extra_offset + extra_words * 2] = (
            struct.pack("<H", 0x4444) * extra_words
        )
        donor.raw = bytes(raw)
        donor.images.append(
            shared.ImageEntry(
                3, 768, 200, 4, 16, extra_offset,
                0, 0, 0, 0, 0, False, 4,
            )
        )

        target = make_split_vram_model("atlas_target.HMD")
        target.images = []
        resource = pool_resource_from_model(
            donor, "STAGE10/1001/atlas_donor.HMD"
        )
        pool = pool_v2.GameTexturePool.from_resources([resource])
        session, audit = pool.resolve_models([target])

        result = audit["polygons"][0]
        self.assertEqual(result["status"], "resolved")
        self.assertEqual(
            result["pixel_upload_search"]["intersecting_image_count"],
            4,
        )

        polygon = target.polygons_by_group[0][1][0]
        atlas_source = next(
            source for source in session.texture_sources()
            if source.filename == polygon.material_owner
        )
        atlas_entry = atlas_source.images[polygon.material_index]
        self.assertEqual(atlas_entry.width, 256)
        self.assertEqual(atlas_entry.h, 256)

        # This image sits at page row 200, outside the polygon's UV bounds.
        # V2-style atlas output still retains the whole uploaded page region.
        atlas_byte_offset = (200 * 64) * 2
        self.assertEqual(
            atlas_source.raw[
                atlas_entry.pixels_offset + atlas_byte_offset:
                atlas_entry.pixels_offset + atlas_byte_offset + 2
            ],
            b"\x44\x44",
        )

    def test_shared_vram_composes_upload_fragments_across_rooms_in_same_stage(self):
        donor = make_split_vram_model("shared_source.HMD")
        target = make_split_vram_model("target.HMD")
        target.images = []

        stage_a = pool_resource_from_model(
            donor, "STAGE10/1001/1001_A.HMD"
        )
        stage_b = pool_resource_from_model(
            donor, "STAGE10/1003/1003_B.HMD"
        )
        stage_a.images = [image for image in stage_a.images if image.index == 0]
        stage_b.images = [image for image in stage_b.images if image.index in (1, 2)]

        pool = pool_v2.GameTexturePool.from_resources([stage_a, stage_b])
        _session, audit = pool.resolve_models([target])
        result = audit["polygons"][0]

        self.assertEqual(result["status"], "resolved")
        self.assertEqual(
            result["selected_pixel_sources"],
            ["STAGE10/1001/1001_A.HMD", "STAGE10/1003/1003_B.HMD"],
        )
        self.assertEqual(audit["summary"]["stitched_from_multiple_resources"], 1)
        self.assertEqual(result["pixel_composition"]["missing_words"], 0)

    def test_texture_payloads_are_loaded_only_for_metadata_candidates(self):
        donor = make_split_vram_model("donor.HMD")
        valid = pool_resource_from_model(donor, "STAGE10/1001/donor.HMD")

        wrong_clut_model = make_split_vram_model("irrelevant.HMD")
        wrong_images = list(wrong_clut_model.images)
        wrong_images = [
            shared.ImageEntry(
                image.index, 0, 400 + image.index * 20,
                image.w_words, image.h, image.pixels_offset,
                400, image.clut_y, image.clut_w,
                image.clut_h, image.clut_offset, True, 4,
            )
            for image in wrong_images
        ]
        irrelevant = pool_v2.TexturePoolResource(
            "irrelevant|HMD images", "GAMEPOOL_IRRELEVANT",
            "common/irrelevant.HMD", "HMD images", None,
            [
                pool_v2.PoolImage("HMD images", image.index, image)
                for image in wrong_images
            ],
            len(wrong_clut_model.raw), wrong_clut_model.raw,
        )

        target = make_split_vram_model("target.HMD")
        target.images = []
        pool = pool_v2.GameTexturePool.from_resources([valid, irrelevant])
        _session, audit = pool.resolve_models([target])

        self.assertEqual(audit["polygons"][0]["status"], "resolved")
        self.assertEqual(valid.load_count, 1)
        self.assertEqual(irrelevant.load_count, 0)

    def test_pixels_and_clut_can_come_from_different_game_resources(self):
        pixels_model = make_split_vram_model("pixels_only.HMD")
        pixel_entries = [
            shared.ImageEntry(
                image.index, image.x, image.y, image.w_words, image.h,
                image.pixels_offset,
                0, 0, 0, 0, 0, False, 4,
            )
            for image in pixels_model.images
        ]
        pixel_resource = pool_resource_from_model(
            pixels_model, "STAGE10/1001/geometry_pixels.HMD"
        )
        pixel_resource.images = [
            pool_v2.PoolImage("HMD images", image.index, image)
            for image in pixel_entries
        ]

        palette_raw = bytearray(96)
        palette_raw[64:96] = struct.pack("<16H", *([0x001F] * 16))
        palette_entry = shared.ImageEntry(
            0, 0, 400, 1, 1, 0,
            320, 481, 16, 1, 64, True, 4,
        )
        palette_resource = pool_v2.TexturePoolResource(
            "COMMON/PALETTE.HMD|HMD images",
            "GAMEPOOL_COMMON_PALETTE",
            "COMMON/PALETTE.HMD",
            "HMD images",
            None,
            [pool_v2.PoolImage("HMD images", 0, palette_entry)],
            len(palette_raw),
            bytes(palette_raw),
        )

        target = make_split_vram_model("1002_A.HMD")
        target.images = []
        pool = pool_v2.GameTexturePool.from_resources(
            [pixel_resource, palette_resource]
        )
        session, audit = pool.resolve_models([target])

        result = audit["polygons"][0]
        polygon = target.polygons_by_group[0][1][0]
        self.assertEqual(result["status"], "resolved")
        self.assertEqual(
            result["selected_pixel_source"],
            "STAGE10/1001/geometry_pixels.HMD",
        )
        self.assertEqual(
            result["selected_palette_source"],
            "COMMON/PALETTE.HMD",
        )
        self.assertEqual(polygon.texture_resolution_scope,
                         "stage_shared_vram_composite")
        self.assertEqual(pixel_resource.load_count, 1)
        self.assertEqual(palette_resource.load_count, 1)
        self.assertEqual(
            audit["summary"]["selected_texture_resource_count"], 2
        )
        self.assertEqual(len(session.texture_sources()), 1)

    def test_selected_resource_payload_is_reused_by_the_bounded_cache(self):
        donor = make_split_vram_model("donor.HMD")
        resource = pool_resource_from_model(
            donor, "STAGE10/1001/donor.HMD"
        )
        target_a = make_split_vram_model("target_a.HMD")
        target_b = make_split_vram_model("target_b.HMD")
        target_a.images = []
        target_b.images = []

        pool = pool_v2.GameTexturePool.from_resources([resource])
        _session, audit = pool.resolve_models([target_a, target_b])

        self.assertEqual(audit["summary"]["resolved_polygons"], 2)
        self.assertEqual(resource.load_count, 1)
        self.assertGreaterEqual(pool.payload_cache.cache_hits, 1)
        self.assertEqual(pool.payload_cache.cache_misses, 1)

    def test_identical_candidates_from_different_game_resources_are_equivalent(self):
        first_model = make_split_vram_model("first.HMD")
        second_model = make_split_vram_model("second.HMD")
        first = pool_resource_from_model(first_model, "STAGE10/1001/first.HMD")
        second = pool_resource_from_model(second_model, "STAGE10/1003/second.HMD")
        target = make_split_vram_model("target.HMD")
        target.images = []

        pool = pool_v2.GameTexturePool.from_resources([first, second])
        session, audit = pool.resolve_models([target])

        self.assertEqual(audit["polygons"][0]["status"], "resolved")
        self.assertEqual(audit["polygons"][0]["candidate_count"], 2)
        self.assertEqual(audit["polygons"][0]["equivalent_candidate_count"], 2)
        self.assertEqual(len(session.texture_sources()), 1)

    def test_different_global_candidates_are_ambiguous_not_arbitrarily_selected(self):
        first_model = make_split_vram_model(
            "first.HMD", (0x1111, 0x2222, 0x3333)
        )
        second_model = make_split_vram_model(
            "second.HMD", (0x1111, 0x2222, 0x7777)
        )
        first = pool_resource_from_model(first_model, "STAGE10/1001/first.HMD")
        second = pool_resource_from_model(second_model, "STAGE10/1003/second.HMD")
        target = make_split_vram_model("target.HMD")
        target.images = []

        pool = pool_v2.GameTexturePool.from_resources([first, second])
        session, audit = pool.resolve_models([target])
        result = audit["polygons"][0]
        polygon = target.polygons_by_group[0][1][0]

        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["candidate_count"], 2)
        self.assertEqual(result["reason"], "ambiguous_game_pool_pixel_uploads_conflict")
        self.assertGreater(result["pixel_composition"]["conflicting_words"], 0)
        self.assertTrue(result["atlas_written"])
        self.assertEqual(polygon.texture_resolution_scope,
                         "stage_shared_vram_composite_partial")
        self.assertEqual(polygon.texture_resolution_error,
                         "ambiguous_game_pool_pixel_uploads_conflict")
        self.assertEqual(session.placeholder_count, 0)

    def test_missing_texture_still_exports_original_uvs_and_obj_vt(self):
        target = make_split_vram_model("target.HMD")
        target.images = []
        pool = pool_v2.GameTexturePool.from_resources([])
        session, audit = pool.resolve_models([target])
        polygon = target.polygons_by_group[0][1][0]

        self.assertEqual(audit["polygons"][0]["status"], "partial")
        self.assertTrue(audit["polygons"][0]["uv_preserved"])
        self.assertTrue(audit["polygons"][0]["atlas_written"])
        self.assertEqual(audit["summary"]["generated_atlas_count"], 1)
        self.assertEqual(audit["summary"]["pending_atlas_count"], 1)
        self.assertEqual(
            polygon.normalized_uvs,
            (
                (56 / 256, 1.0),
                (126 / 256, 1.0),
                (56 / 256, 1.0 - 66 / 256),
                (126 / 256, 1.0 - 66 / 256),
            ),
        )
        self.assertIsNotNone(polygon.material_index)
        self.assertEqual(session.placeholder_count, 0)

        with tempfile.TemporaryDirectory() as temp_dir:
            export_manifest = shared.export_room(
                "1002", "10", [target], Path(temp_dir),
                texture_sources=session.texture_sources(),
            )
            pngs = sorted(
                (Path(temp_dir) / "STAGE10" / "1002" / "textures").rglob("tex_*.png")
            )
            self.assertEqual(export_manifest["textures"]["exported_texture_files"], 1)
            self.assertEqual(len(pngs), 1)
            self.assertEqual(pngs[0].read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(
                struct.unpack(">II", pngs[0].read_bytes()[16:24]),
                (256, 256),
            )
            obj_path = (
                Path(temp_dir) / "STAGE10" / "1002" /
                "geometry" / "Room_1002_textured.obj"
            )
            obj_text = obj_path.read_text(encoding="utf-8")
            self.assertEqual(
                sum(line.startswith("vt ") for line in obj_text.splitlines()),
                4,
            )
            faces = [line for line in obj_text.splitlines()
                     if line.startswith("f ")]
            self.assertTrue(faces)
            self.assertTrue(all("/" in token for line in faces
                                for token in line.split()[1:]))


    def test_build_scans_only_the_requested_stage_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            resource_root = Path(temp_dir)
            stage_root = resource_root / "PSX_DATA" / "stage"
            stage10 = stage_root / "STAGE10"
            stage02 = stage_root / "STAGE02"
            (stage10 / "1001").mkdir(parents=True)
            (stage02 / "0200").mkdir(parents=True)
            def make_tim() -> bytes:
                clut = (
                    struct.pack("<IHHHH", 12 + 16 * 2, 320, 481, 16, 1)
                    + bytes(16 * 2)
                )
                pixel_bytes = 8 * 16 * 2
                image = (
                    struct.pack("<IHHHH", 12 + pixel_bytes, 0, 0, 8, 16)
                    + bytes(pixel_bytes)
                )
                return struct.pack("<II", 0x10, 0x08) + clut + image

            (stage10 / "1001" / "only_stage10.TIM").write_bytes(make_tim())
            (stage02 / "0200" / "must_not_be_indexed.TIM").write_bytes(make_tim())

            pool = pool_v2.GameTexturePool.build(
                resource_root, scan_root=stage10
            )
            summary = pool.summary()

            self.assertEqual(pool.resource_root, resource_root.resolve())
            self.assertEqual(pool.scan_root, stage10.resolve())
            self.assertEqual(summary["scanned_file_count"], 1)
            self.assertEqual(summary["resource_bank_count"], 1)
            self.assertEqual(summary["image_record_count"], 1)
            self.assertEqual(
                pool.resources[0].relative_path,
                "PSX_DATA/stage/STAGE10/1001/only_stage10.TIM",
            )

    def test_pending_polygon_can_resolve_after_later_room_adds_vram_uploads(self):
        donor = make_split_vram_model("donor.HMD")
        target = make_split_vram_model("pending_target.HMD")
        target.images = []

        first_room = pool_resource_from_model(
            donor, "STAGE10/1001/1001_A.HMD"
        )
        first_room.images = [
            image for image in first_room.images if image.index == 0
        ]
        later_room = pool_resource_from_model(
            donor, "STAGE10/1003/1003_B.HMD"
        )
        later_room.images = [
            image for image in later_room.images if image.index in (1, 2)
        ]

        pool = pool_v2.GameTexturePool.from_resources([first_room])
        _first_session, first_audit = pool.resolve_models([target])
        polygon = target.polygons_by_group[0][1][0]

        self.assertEqual(first_audit["polygons"][0]["status"], "partial")
        self.assertTrue(first_audit["polygons"][0]["atlas_written"])
        self.assertEqual(first_audit["summary"]["generated_atlas_count"], 1)
        self.assertEqual(first_audit["summary"]["pending_atlas_count"], 1)
        self.assertEqual(
            polygon.texture_resolution_scope,
            "stage_shared_vram_composite_partial",
        )
        self.assertTrue(polygon.material_owner.startswith("GAMEPOOL_COMPOSITE_"))
        self.assertIsNotNone(polygon.texture_resolution_error)
        first_atlas = first_audit["atlases"][0]
        self.assertTrue(first_atlas["generated"])
        self.assertEqual(first_atlas["status"], "pending")
        first_source = next(
            source for source in _first_session.texture_sources()
            if source.filename == polygon.material_owner
        )
        first_entry = first_source.images[polygon.material_index]
        self.assertEqual((first_entry.width, first_entry.h), (256, 256))
        # The first available upload is already inside the written atlas.
        first_word = first_entry.pixels_offset + 14 * 2
        self.assertEqual(first_source.raw[first_word:first_word + 2], b"\x11\x11")

        added = pool.add_resources([later_room])
        self.assertEqual(added, [later_room])

        _retry_session, retry_audit = pool.resolve_models([target])
        self.assertEqual(retry_audit["polygons"][0]["status"], "resolved")
        self.assertIsNone(polygon.texture_resolution_error)
        self.assertEqual(
            polygon.texture_resolution_scope,
            "stage_shared_vram_composite",
        )
        self.assertEqual(retry_audit["summary"]["unresolved_polygons"], 0)
        self.assertEqual(retry_audit["summary"]["complete_atlas_count"], 1)
        self.assertEqual(retry_audit["summary"]["pending_atlas_count"], 0)
        self.assertEqual(retry_audit["atlases"][0]["status"], "complete")

    def test_stage_resource_partition_separates_room_banks_from_stage_banks(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            resource_root = Path(temp_dir)
            stage_dir = (
                resource_root / "PSX_DATA" / "stage" / "STAGE10"
            )
            stage_dir.mkdir(parents=True)

            model = make_split_vram_model("resource.HMD")
            resources = [
                pool_resource_from_model(
                    model, "PSX_DATA/stage/STAGE10/STGBG10.BIN"
                ),
                pool_resource_from_model(
                    model, "PSX_DATA/stage/STAGE10/1001/1001_A.HMD"
                ),
                pool_resource_from_model(
                    model, "PSX_DATA/stage/STAGE10/1003/1003_B.HMD"
                ),
            ]
            pool = pool_v2.GameTexturePool.from_resources(
                resources, resource_root=resource_root
            )

            stage_shared, by_room = pc.partition_stage_texture_resources(
                pool, stage_dir
            )

            self.assertEqual(
                [item.relative_path for item in stage_shared],
                ["PSX_DATA/stage/STAGE10/STGBG10.BIN"],
            )
            self.assertEqual(
                [item.relative_path for item in by_room["1001"]],
                ["PSX_DATA/stage/STAGE10/1001/1001_A.HMD"],
            )
            self.assertEqual(
                [item.relative_path for item in by_room["1003"]],
                ["PSX_DATA/stage/STAGE10/1003/1003_B.HMD"],
            )

    def test_pending_texture_ledger_keeps_exact_polygon_identity_and_reason(self):
        records = pc.pending_texture_records({
            "polygons": [
                {
                    "status": "local_resolved",
                    "model": "resolved.HMD",
                    "polygon_index": 0,
                },
                {
                    "status": "partial",
                    "atlas_id": "PAGE_768_256_D0_CLUT_096_000",
                    "model": "pending.HMD",
                    "group_index": 2,
                    "group_kind": "GT4",
                    "polygon_index": 7,
                    "reason": "no_stage_vram_uploads_cover_uv_region",
                    "clut_raw": "0x1234",
                    "tpage_raw": "0x000C",
                    "raw_uvs": [[1, 2], [3, 4], [5, 6], [7, 8]],
                },
            ]
        })

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["model"], "pending.HMD")
        self.assertEqual(records[0]["group_index"], 2)
        self.assertEqual(records[0]["polygon_index"], 7)
        self.assertEqual(
            records[0]["reason"],
            "no_stage_vram_uploads_cover_uv_region",
        )
        self.assertEqual(
            records[0]["raw_uvs"],
            [[1, 2], [3, 4], [5, 6], [7, 8]],
        )

    def test_pending_atlas_ledger_tracks_generated_incomplete_atlases_only(self):
        records = pc.pending_atlas_records({
            "atlases": [
                {"atlas_id": "partial-page", "generated": True, "status": "pending"},
                {"atlas_id": "complete-page", "generated": True, "status": "complete"},
                {"atlas_id": "not-written", "generated": False, "status": "pending"},
            ]
        })
        self.assertEqual([item["atlas_id"] for item in records], ["partial-page"])

    def test_pool_summary_is_metadata_only_until_a_polygon_matches(self):
        donor = make_split_vram_model("donor.HMD")
        resource = pool_resource_from_model(donor, "STAGE10/1001/1001_A.HMD")
        pool = pool_v2.GameTexturePool.from_resources([resource])

        summary = pool.summary()
        self.assertEqual(summary["resource_bank_count"], 1)
        self.assertEqual(summary["image_record_count"], 3)
        self.assertIn("metadata indexed", summary["payload_policy"])
        self.assertEqual(resource.load_count, 0)


    def test_backtracking_starts_after_room_three_then_runs_after_each_later_room(self):
        # Rooms 1 and 2 are exported without a look-back. After room 3,
        # rooms 1 and 2 are revisited. Every later room triggers another pass.
        self.assertFalse(pc.should_backtrack_after_room(0, 4))
        self.assertFalse(pc.should_backtrack_after_room(1, 4))
        self.assertTrue(pc.should_backtrack_after_room(2, 4))
        self.assertTrue(pc.should_backtrack_after_room(3, 4))

    def test_two_room_stage_gets_one_final_lookback_after_room_two(self):
        self.assertFalse(pc.should_backtrack_after_room(0, 2))
        self.assertTrue(pc.should_backtrack_after_room(1, 2))


class ExistingDiagnosticTests(unittest.TestCase):
    def test_sibling_hmd_match_is_reported_but_never_assigned_by_old_audit(self):
        model_a = make_model("0006_A.HMD")
        model_b = make_model("0006_B.HMD", [make_image()])

        audit = pc.build_global_texture_audit([model_a, model_b], [])
        result = audit["polygons"][0]

        self.assertEqual(result["model"], "0006_A.HMD")
        self.assertEqual(result["global_status"], "unique_sibling_geometry_hmd")
        self.assertEqual(result["candidate_count"], 1)
        self.assertIsNone(model_a.polygons_by_group[0][1][0].material_owner)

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

    def test_old_scoped_resolver_remains_a_diagnostic_baseline(self):
        model_a = make_model("0006_A.HMD", [make_image()])
        audit = pc.build_global_texture_audit([model_a], [])
        shared.resolve_room_textures([model_a], [])
        pc.attach_scoped_resolution_to_audit(audit, [model_a])

        self.assertEqual(
            audit["polygons"][0]["existing_scoped_resolution"]["scope"],
            "model_hmd",
        )
        self.assertEqual(audit["summary"]["existing_scoped_resolved"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
