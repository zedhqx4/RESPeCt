#!/usr/bin/env python3
"""Regression tests for exact V2 pass and V3's disk-backed loose/atlas catalog."""
import csv
import json
import sqlite3
import struct
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import export_pc_stage_rooms_v2 as v2
import export_pc_stage_rooms_v3 as v3
import pc_texture_catalog_v3 as catalog_mod
import pc_stage_shared as shared
import pc_vram_recovery_v3 as recovery_mod


def make_full_page_model(name="STAGE10/1001/donor.HMD"):
    page_size = 64 * 256 * 2
    clut_offset = page_size
    raw = bytearray(page_size + 16 * 2)
    # Make every nibble index 1 so the palette is visibly opaque.
    raw[:page_size] = b"\x11" * page_size
    raw[clut_offset:clut_offset + 32] = struct.pack("<16H", *([0x001F] * 16))
    entry = shared.ImageEntry(
        0, 0, 0, 64, 256, 0,
        320, 480, 16, 1, clut_offset, True, 4,
    )
    polygon = shared.Polygon(
        "FT3", (0, 1, 2), ((0, 0), (8, 0), (0, 8)),
        (480 << 6) | 20, 0,
    )
    group = shared.PrimitiveGroup("FT3", 0x49, 1, 0, 20, 0)
    return shared.HmdModel(
        name, bytes(raw), [], [group], [],
        [(0, 0, 0), (1, 0, 0), (0, 1, 0)],
        [entry], [(group, [polygon])],
    )


class CatalogTests(unittest.TestCase):
    def test_loose_texture_is_retained_as_loose_when_equivalent_atlas_also_matches(self):
        donor = make_full_page_model()
        atlas_sources, audit = v2.reconstruct_hmd_vram_pages([donor])
        self.assertEqual(audit["summary"]["resolved_polygons"], 1)
        target = make_full_page_model("STAGE10/1002/target.HMD")
        target_poly = target.polygons_by_group[0][1][0]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "STAGE10" / "1001" / "raw_hmd" / "donor.HMD"
            archive.parent.mkdir(parents=True)
            archive.write_bytes(donor.raw)
            catalog = catalog_mod.TextureCatalog(root / "pc_texture_catalog.sqlite3", root)
            self.addCleanup(catalog.close)
            registered = catalog.register_room(
                "10", "1001", 0, [donor], atlas_sources,
                {donor.filename: "STAGE10/1001/donor.HMD"},
                {"STAGE10/1001/donor.HMD": "STAGE10/1001/raw_hmd/donor.HMD"},
                audit, "STAGE10/1001/manifest.json",
            )
            self.assertEqual({x["kind"] for x in registered}, {"loose", "atlas"})
            result = catalog.find_match(target_poly, stage="10")
            self.assertEqual(result["status"], "resolved")
            self.assertEqual(result["match"]["row"]["texture_kind"], "loose")
            self.assertEqual(result["equivalent_candidate_count"], 2)
            summary = catalog.summary()
            self.assertEqual(summary["texture_records"], {"atlas": 1, "loose": 1})
            self.assertEqual(summary["atlas_upload_rows"], 1)
            construction = json.loads(catalog.db.execute(
                "SELECT construction_json FROM texture_records WHERE texture_kind='atlas'"
            ).fetchone()[0])
            self.assertEqual(construction["method"], "V2.reconstruct_hmd_vram_pages")
            self.assertEqual(len(construction["upload_order"]), 1)

    def test_polygon_footprint_equivalence_ignores_unused_texture_pixels(self):
        donor = make_full_page_model()
        atlas_sources, audit = v2.reconstruct_hmd_vram_pages([donor])
        target = make_full_page_model("STAGE10/1002/target.HMD")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "STAGE10" / "1001" / "raw_hmd" / "donor.HMD"
            archive.parent.mkdir(parents=True)
            archive.write_bytes(donor.raw)
            atlas = atlas_sources[0]
            atlas_mutable = bytearray(atlas.raw)
            outside_pixel_offset = (20 * 64 + 20) * 2
            atlas_mutable[outside_pixel_offset:outside_pixel_offset + 2] = b"\x22\x22"
            clut_offset = 64 * 256 * 2
            atlas_mutable[clut_offset + 4:clut_offset + 6] = struct.pack("<H", 0x03E0)
            atlas_sources[0] = shared.TextureSource(
                atlas.filename, atlas.kind, bytes(atlas_mutable), atlas.images
            )
            catalog = catalog_mod.TextureCatalog(root / "catalog.sqlite3", root)
            self.addCleanup(catalog.close)
            catalog.register_room(
                "10", "1001", 0, [donor], atlas_sources,
                {donor.filename: "STAGE10/1001/donor.HMD"},
                {"STAGE10/1001/donor.HMD": "STAGE10/1001/raw_hmd/donor.HMD"},
                audit, "STAGE10/1001/manifest.json",
            )
            result = catalog.find_match(target.polygons_by_group[0][1][0], stage="10")
            self.assertEqual(result["status"], "resolved")
            self.assertEqual(result["equivalent_candidate_count"], 2)
            self.assertEqual(result["match"]["row"]["texture_kind"], "loose")

    def test_v2_success_records_are_immutable_and_csv_tables_are_written(self):
        donor = make_full_page_model()
        atlas_sources, audit = v2.reconstruct_hmd_vram_pages([donor])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "STAGE10" / "1001" / "raw_hmd" / "donor.HMD"
            archive.parent.mkdir(parents=True)
            archive.write_bytes(donor.raw)
            catalog = catalog_mod.TextureCatalog(root / "catalog.sqlite3", root)
            self.addCleanup(catalog.close)
            catalog.register_room(
                "10", "1001", 0, [donor], atlas_sources,
                {donor.filename: "STAGE10/1001/donor.HMD"},
                {"STAGE10/1001/donor.HMD": "STAGE10/1001/raw_hmd/donor.HMD"},
                audit, "STAGE10/1001/manifest.json",
            )
            row = catalog.db.execute(
                "SELECT status FROM polygon_results WHERE stage='10' AND room='1001'"
            ).fetchone()
            self.assertEqual(row["status"], "v2_resolved_atlas")
            with self.assertRaises(sqlite3.IntegrityError):
                catalog.db.execute(
                    "UPDATE polygon_results SET status='recovered_global' "
                    "WHERE stage='10' AND room='1001'"
                )
            catalog.db.rollback()

            catalog.db.execute(
                "INSERT INTO polygon_results(stage,room,model,group_index,group_kind,"
                "polygon_index,status,reason) VALUES('10','1002','pending.HMD',0,'FT3',0,"
                "'unresolved','no initial V2 match')"
            )
            catalog.update_unresolved_attempt(
                "10", "1002", "pending.HMD", 0, 0,
                [{"texture_id": 1, "status": "does_not_match_v2_lookup"}],
                "still_pending",
            )
            audit_row = catalog.db.execute(
                "SELECT candidate_audit,reason FROM polygon_results "
                "WHERE stage='10' AND room='1002'"
            ).fetchone()
            self.assertIn("does_not_match_v2_lookup", audit_row["candidate_audit"])
            self.assertEqual(audit_row["reason"], "still_pending")

            tables = catalog.export_tables()
            self.assertEqual(set(tables), {
                "texture_catalog", "texture_correspondence", "atlas_assembly"
            })
            for name in tables.values():
                self.assertTrue((root / name).is_file())
            with (root / tables["atlas_assembly"]).open(
                newline="", encoding="utf-8-sig"
            ) as stream:
                self.assertEqual(len(list(csv.DictReader(stream))), 1)

    def test_recovery_exports_matching_loose_texture_with_v2_filename(self):
        donor = make_full_page_model()
        atlas_sources, audit = v2.reconstruct_hmd_vram_pages([donor])
        target = make_full_page_model("STAGE10/1002/target.HMD")
        target_poly = target.polygons_by_group[0][1][0]
        target_poly.material_owner = None
        target_poly.material_index = None
        target_poly.palette_row = 0
        target_poly.normalized_uvs = ()
        target_poly.texture_resolution_error = "synthetic pending"
        target_poly.texture_resolution_scope = None

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "STAGE10" / "1001" / "raw_hmd" / "donor.HMD"
            archive.parent.mkdir(parents=True)
            archive.write_bytes(donor.raw)
            catalog = catalog_mod.TextureCatalog(root / "catalog.sqlite3", root)
            self.addCleanup(catalog.close)
            catalog.register_room(
                "10", "1001", 0, [donor], atlas_sources,
                {donor.filename: "STAGE10/1001/donor.HMD"},
                {"STAGE10/1001/donor.HMD": "STAGE10/1001/raw_hmd/donor.HMD"},
                audit, "STAGE10/1001/manifest.json",
            )
            # Register the target room's unresolved V2 polygon before recovery,
            # just as the V3 orchestration does after its exact V2 first pass.
            target.images = []
            target_archive = root / "STAGE10" / "1002" / "raw_hmd" / "target.HMD"
            target_archive.parent.mkdir(parents=True)
            target_archive.write_bytes(target.raw)
            catalog.register_room(
                "10", "1002", 1, [target], [],
                {target.filename: "STAGE10/1002/target.HMD"},
                {"STAGE10/1002/target.HMD": "STAGE10/1002/raw_hmd/target.HMD"},
                {}, "STAGE10/1002/manifest.json",
            )
            manifest = shared.export_room("1002", "10", [target], root)
            state = {
                "stage": "10", "room": "1002", "manifest": manifest,
                "models": [target],
                "polygon_sequence": v3.build_polygon_export_sequence([target]),
                "pending": v3.unresolved_polygon_records([target]),
                "recovered": [], "history": [],
            }
            event = v3.recover_room(catalog, state, root, "10", "inward")
            owner_stem = Path(donor.filename).stem
            expected_texture = (
                root / "STAGE10" / "1002" / "textures" / owner_stem / "tex_00.png"
            )
            expected_material = f"{owner_stem}_tex_00"
            mtl = (root / "STAGE10" / "1002" / manifest["files"]["mtl"]).read_text()
            obj = (root / "STAGE10" / "1002" / manifest["files"]["textured_obj"]).read_text()
            self.assertEqual(event["recovered_polygon_count"], 1)
            self.assertEqual(state["pending"], [])
            recovered_db_row = catalog.db.execute(
                "SELECT status,texture_kind,target_texture_path FROM polygon_results "
                "JOIN texture_records ON texture_records.id=polygon_results.selected_texture_id "
                "WHERE polygon_results.stage='10' AND polygon_results.room='1002'"
            ).fetchone()
            self.assertEqual(recovered_db_row["status"], "recovered_global")
            self.assertEqual(recovered_db_row["texture_kind"], "loose")
            self.assertTrue(recovered_db_row["target_texture_path"].endswith("tex_00.png"))
            self.assertTrue(expected_texture.is_file())
            self.assertIn(f"newmtl {expected_material}", mtl)
            self.assertIn(f"usemtl {expected_material}", obj)
            self.assertEqual(target_poly.texture_resolution_scope, "global_loose_texture")

    def test_conflicting_loose_and_atlas_pixels_remain_ambiguous(self):
        donor = make_full_page_model()
        atlas_sources, audit = v2.reconstruct_hmd_vram_pages([donor])
        target = make_full_page_model("STAGE10/1002/target.HMD")
        target_poly = target.polygons_by_group[0][1][0]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "STAGE10" / "1001" / "raw_hmd" / "donor.HMD"
            archive.parent.mkdir(parents=True)
            archive.write_bytes(donor.raw)
            catalog = catalog_mod.TextureCatalog(root / "catalog.sqlite3", root)
            self.addCleanup(catalog.close)
            # Keep the original HMD as a loose image but make the catalogued
            # reconstructed page visibly different to force an ambiguity.
            atlas = atlas_sources[0]
            atlas_mutable = bytearray(atlas.raw)
            atlas_mutable[:64 * 256 * 2] = b"\x22" * (64 * 256 * 2)
            atlas_mutable[64 * 256 * 2:64 * 256 * 2 + 32] = struct.pack(
                "<16H", *([0x03E0] * 16)
            )
            atlas_sources[0] = shared.TextureSource(
                atlas.filename, atlas.kind, bytes(atlas_mutable), atlas.images
            )
            catalog.register_room(
                "10", "1001", 0, [donor], atlas_sources,
                {donor.filename: "STAGE10/1001/donor.HMD"},
                {"STAGE10/1001/donor.HMD": "STAGE10/1001/raw_hmd/donor.HMD"},
                audit, "STAGE10/1001/manifest.json",
            )
            result = catalog.find_match(target_poly, stage="10")
            self.assertEqual(result["status"], "unresolved")
            self.assertEqual(result["reason"], "ambiguous_global_texture_candidates")


class ObjRecoveryTests(unittest.TestCase):
    def test_only_pending_face_gets_new_material_and_uvs(self):
        raw = bytes(256)
        image = shared.ImageEntry(0, 0, 0, 8, 16, 0, 32, 480, 16, 1, 128, True, 4)
        source = shared.TextureSource("SRC_A", "TIM", raw + bytes(32), [image])
        group = shared.PrimitiveGroup("FT3", 0x49, 3, 0, 20, 0)
        polys = [
            shared.Polygon("FT3", (0, 1, 2), ((0, 0), (8, 0), (0, 8)), (480 << 6) | 2, 0),
            shared.Polygon("FT3", (3, 4, 5), ((0, 0), (8, 0), (0, 8)), (480 << 6) | 2, 0),
            shared.Polygon("FT3", (6, 7, 8), ((0, 0), (8, 0), (0, 8)), (480 << 6) | 2, 0),
        ]
        polys[0].material_owner = "SRC_A"
        polys[0].material_index = 0
        polys[0].normalized_uvs = ((0.0, 1.0), (0.25, 1.0), (0.0, 0.5))
        polys[0].texture_resolution_scope = "room_tim"
        polys[2].material_owner = "SRC_B"
        polys[2].material_index = 0
        polys[2].normalized_uvs = ((0.0, 1.0), (0.25, 1.0), (0.0, 0.5))
        polys[2].texture_resolution_scope = "room_tim"
        model = shared.HmdModel(
            "room.HMD", bytes(512), [], [group], [],
            [(i, 0, 0) for i in range(9)], [image], [(group, polys)],
        )
        source_b = shared.TextureSource("SRC_B", "TIM", raw + bytes(32), [image])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = shared.export_room(
                "1002", "10", [model], root,
                texture_sources=[source, source_b],
            )
            room = root / "STAGE10" / "1002"
            obj = room / manifest["files"]["textured_obj"]
            sequence = v3.build_polygon_export_sequence([model])
            original = obj.read_text(encoding="utf-8").splitlines()
            old_faces = [line for line in original if line.startswith("f ")]
            self.assertEqual(len(old_faces), 3)

            recoveries = {(0, 0, 1): {
                "material_name": "SRC_C_tex_00",
                "normalized_uvs": ((0.0, 1.0), (0.25, 1.0), (0.0, 0.5)),
            }}
            patched = v3.patch_textured_obj(obj, [model], sequence, recoveries, "inward")
            self.assertEqual(patched, 1)
            new_lines = obj.read_text(encoding="utf-8").splitlines()
            new_faces = [line for line in new_lines if line.startswith("f ")]
            self.assertEqual(len(new_faces), 3)
            self.assertEqual(new_faces[0], old_faces[0])
            self.assertIn("usemtl SRC_C_tex_00", new_lines)
            self.assertIn("vt 0.00000000 1.00000000", new_lines)
            # Every successful V2 face stays byte-for-byte identical. Only the
            # unresolved diagnostic face is replaced and appended as a recovered face.
            self.assertEqual(new_faces[:2], [old_faces[0], old_faces[2]])
            self.assertEqual(new_faces[1], old_faces[-1])
            self.assertTrue(
                all(line in new_lines for line in original
                    if line.startswith(("v ", "vt ")))
            )
            old_vts = [line for line in original if line.startswith("vt ")]
            new_vts = [line for line in new_lines if line.startswith("vt ")]
            self.assertEqual(new_vts[:len(old_vts)], old_vts)
            self.assertEqual(len(new_vts), len(old_vts) + 3)




class ExternalVramRecoveryTests(unittest.TestCase):
    def make_split_tim_bank(self):
        first_pixels_size = 64 * 48 * 2
        palette_size = 16 * 2
        second_pixels_offset = first_pixels_size + palette_size
        second_pixels_size = 64 * 208 * 2
        raw = bytearray(second_pixels_offset + second_pixels_size)
        raw[:first_pixels_size] = b"\\x11" * first_pixels_size
        raw[first_pixels_size:first_pixels_size + palette_size] = struct.pack(
            "<16H", *([0x001F] * 16)
        )
        raw[second_pixels_offset:] = b"\\x11" * second_pixels_size

        images = [
            shared.ImageEntry(
                0, 0, 0, 64, 48, 0,
                32, 480, 16, 1, first_pixels_size, True, 4,
            ),
            shared.ImageEntry(
                1, 0, 48, 64, 208, second_pixels_offset,
                0, 0, 0, 0, 0, False, 4,
            ),
        ]
        return bytes(raw), images

    def make_polygon_model(self):
        polygon = shared.Polygon(
            "FT3", (0, 1, 2), ((10, 10), (30, 10), (10, 60)),
            (480 << 6) | 2, 0,
        )
        group = shared.PrimitiveGroup("FT3", 0x49, 1, 0, 20, 0)
        model = shared.HmdModel(
            "STAGE10/1002/target.HMD", bytes(512), [], [group], [],
            [(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(group, [polygon])],
        )
        return model, polygon

    def test_external_tim_uploads_reconstruct_one_page_across_split_images(self):
        raw, images = self.make_split_tim_bank()
        target, polygon = self.make_polygon_model()
        atlas_sources, audit = recovery_mod.reconstruct_external_vram_bank(
            "TIMBANK.BIN", raw, images, [target]
        )

        self.assertEqual(audit["summary"]["resolved_polygons"], 1)
        self.assertEqual(audit["models"][0]["image_uploads"], 2)
        self.assertEqual(audit["models"][0]["clut_uploads"], 1)
        self.assertEqual(len(atlas_sources), 1)
        page = atlas_sources[0].images[0]
        self.assertEqual((page.x, page.y, page.w_words, page.h), (0, 0, 64, 256))
        self.assertEqual((page.clut_x, page.clut_y, page.clut_w), (32, 480, 16))

    def test_external_vram_page_is_catalogued_and_matches_pending_polygon(self):
        raw, images = self.make_split_tim_bank()
        target, polygon = self.make_polygon_model()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive_rel = Path("STAGE10/1001/raw_resources/TIM.BIN")
            archive = root / archive_rel
            archive.parent.mkdir(parents=True)
            archive.write_bytes(raw)
            source_file = "STAGE10/1001/TIM.BIN"
            base_owner = "PC__STAGE10__1001__TIM__BIN"
            source = shared.TextureSource(base_owner + "__TIM", "TIM", raw, images)

            catalog = catalog_mod.TextureCatalog(root / "catalog.sqlite3", root)
            self.addCleanup(catalog.close)
            catalog.register_room(
                "10", "1001", 0, [], [source],
                {base_owner: source_file},
                {source_file: archive_rel.as_posix()},
                {}, "STAGE10/1001/manifest.json",
            )
            bank = catalog.external_upload_banks()[0]
            atlas_sources, audit = recovery_mod.reconstruct_external_vram_bank(
                bank["owner"], raw, images, [target]
            )
            self.assertEqual(len(atlas_sources), 1)
            catalog.register_reconstructed_atlas(bank, atlas_sources[0], images, audit)

            result = catalog.find_match(polygon, stage="10")
            self.assertEqual(result["status"], "resolved")
            self.assertEqual(result["match"]["row"]["texture_kind"], "atlas")
            self.assertEqual(
                result["match"]["row"]["source_kind"],
                "TIM VRAM page",
            )


class UnresolvedUvPreservationTests(unittest.TestCase):
    def test_v3_recovery_copy_keeps_uvs_while_v2_obj_remains_unchanged(self):
        polygon = shared.Polygon(
            "FT3", (0, 1, 2), ((10, 20), (30, 20), (10, 60)),
            (480 << 6) | 2, 0,
        )
        group = shared.PrimitiveGroup("FT3", 0x49, 1, 0, 20, 0)
        model = shared.HmdModel(
            "STAGE10/1002/unresolved.HMD", bytes(512), [], [group], [],
            [(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(group, [polygon])],
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = shared.export_room(
                "1002", "10", [model], root,
                texture_sources=[],
            )
            room_output = root / "STAGE10" / "1002"
            v2_obj = room_output / manifest["files"]["textured_obj"]
            original_v2_obj = v2_obj.read_text(encoding="utf-8")
            sequence = v3.build_polygon_export_sequence([model])

            recovery_root, summary = recovery_mod.prepare_recovery_copy(
                room_output, manifest, [model], sequence, "inward"
            )
            recovery_obj = recovery_root / manifest["files"]["textured_obj"]
            recovery_text = recovery_obj.read_text(encoding="utf-8")

            self.assertEqual(v2_obj.read_text(encoding="utf-8"), original_v2_obj)
            self.assertIn("vt ", recovery_text)
            recovered_faces = [line for line in recovery_text.splitlines() if line.startswith("f ")]
            self.assertEqual(len(recovered_faces), 1)
            self.assertTrue(all("/" in token for token in recovered_faces[0].split()[1:]))
            self.assertEqual(summary["unresolved_polygons_with_uvs"], 1)
            self.assertEqual(summary["unresolved_uv_corners"], 3)
            self.assertEqual(
                polygon.normalized_uvs,
                ((10 / 256, 1 - 20 / 256), (30 / 256, 1 - 20 / 256), (10 / 256, 1 - 60 / 256)),
            )




class WrappedUvTests(unittest.TestCase):
    def test_out_of_range_normalized_uvs_are_kept_and_sampled_with_repeat(self):
        pixel_bytes = 2 * 8 * 2
        raw = bytearray(pixel_bytes + 16 * 2)
        raw[:pixel_bytes] = b"\\x11" * pixel_bytes
        raw[pixel_bytes:] = struct.pack("<16H", *([0x001F] * 16))
        entry = shared.ImageEntry(
            0, 0, 0, 2, 8, 0,
            32, 480, 16, 1, pixel_bytes, True, 4,
        )
        polygon = shared.Polygon(
            "FT3", (0, 1, 2),
            ((0, 0), (20, 0), (0, 8)),
            (480 << 6) | 2, 0,
        )

        owner, index, palette_row, normalized = catalog_mod.resolve_polygon_texture_wrapped(
            polygon, [("repeat_tile", entry)]
        )
        self.assertEqual((owner, index, palette_row), ("repeat_tile", 0, 0))
        self.assertAlmostEqual(normalized[1][0], 2.5)
        self.assertEqual(normalized[1][1], 1.0)

        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "repeat.png"
            shared.export_image(bytes(raw), entry, 0, png)
            # Sampling succeeds even though the polygon extends past the
            # image's 0..1 tile; sample coordinates repeat modulo 8x8.
            digest = catalog_mod.polygon_pixel_signature(
                png.read_bytes(), entry, polygon
            )
        self.assertEqual(len(digest), 64)

    def test_8bpp_and_16bpp_tpages_use_full_256_texel_uv_domain(self):
        cases = [
            (1, 8, 128, True, 256),
            (2, 16, 256, False, 0),
        ]
        for depth, bpp, page_words, has_clut, clut_width in cases:
            with self.subTest(depth=depth):
                pixel_bytes = page_words * 256 * 2
                clut_bytes = clut_width * 2 if has_clut else 0
                raw = bytearray(pixel_bytes + clut_bytes)
                raw[:pixel_bytes] = b"\\x01" * pixel_bytes
                if has_clut:
                    raw[pixel_bytes:] = struct.pack(
                        "<256H", *([0x001F] * 256)
                    )
                clut_x = 512 if has_clut else 0
                clut_y = 480 if has_clut else 0
                image = shared.ImageEntry(
                    0, 0, 0, page_words, 256, 0,
                    clut_x, clut_y, clut_width, 1 if has_clut else 0,
                    pixel_bytes if has_clut else 0, has_clut, bpp,
                )
                polygon = shared.Polygon(
                    "FT3", (0, 1, 2),
                    ((200, 10), (220, 10), (200, 40)),
                    ((clut_y << 6) | (clut_x // 16)) if has_clut else 0,
                    depth << 7,
                )
                group = shared.PrimitiveGroup("FT3", 0x49, 1, 0, 20, 0)
                model = shared.HmdModel(
                    f"STAGE10/100{depth}/target.HMD", bytes(raw), [],
                    [group], [], [(0, 0, 0), (1, 0, 0), (0, 1, 0)],
                    [], [(group, [polygon])],
                )
                pages, audit = recovery_mod.reconstruct_external_vram_bank(
                    f"external-{bpp}bpp.TIM", bytes(raw), [image], [model]
                )
                self.assertEqual(audit["summary"]["resolved_polygons"], 1)
                self.assertEqual(len(pages), 1)
                page = pages[0].images[0]
                self.assertEqual(page.w_words, page_words)
                self.assertEqual(page.width, 256)
                self.assertEqual(page.bpp, bpp)
                result = next(item for item in audit["polygons"] if item["status"] == "resolved")
                self.assertAlmostEqual(result["normalized_uvs"][0][0], 200 / 256)




class ExistingUvIndexStabilityTests(unittest.TestCase):
    def test_inserting_pending_uvs_keeps_successful_faces_on_same_texel_values(self):
        resolved = shared.Polygon(
            "FT3", (0, 1, 2), ((0, 0), (8, 0), (0, 8)),
            (480 << 6) | 2, 0,
        )
        resolved.material_owner = "V2_TEXTURE"
        resolved.material_index = 0
        resolved.normalized_uvs = ((0.1, 0.9), (0.2, 0.9), (0.1, 0.8))
        pending = shared.Polygon(
            "FT3", (3, 4, 5), ((10, 20), (40, 20), (10, 70)),
            (480 << 6) | 2, 0,
        )
        group = shared.PrimitiveGroup("FT3", 0x49, 2, 0, 20, 0)
        model = shared.HmdModel(
            "STAGE10/1002/uvs.HMD", bytes(512), [], [group], [],
            [(i, 0, 0) for i in range(6)], [],
            [(group, [resolved, pending])],
        )
        sequence = v3.build_polygon_export_sequence([model])

        with tempfile.TemporaryDirectory() as tmp:
            obj = Path(tmp) / "uv-index.obj"
            obj.write_text(
                "\\n".join([
                    "o uvs",
                    "v 0 0 0", "v 1 0 0", "v 0 1 0",
                    "v 2 0 0", "v 3 0 0", "v 2 1 0",
                    "vt 0.10000000 0.90000000",
                    "vt 0.20000000 0.90000000",
                    "vt 0.10000000 0.80000000",
                    "g original_success", "usemtl V2_TEXTURE",
                    "f 1/1 2/2 3/3",
                    "g original_pending", "usemtl DIAG_MISSING",
                    "f 4 5 6",
                ]) + "\\n",
                encoding="utf-8",
            )
            original_uvs = [
                (0.1, 0.9), (0.2, 0.9), (0.1, 0.8)
            ]
            summary = recovery_mod.preserve_unresolved_uvs_in_obj(
                obj, [model], sequence, "inward"
            )
            lines = obj.read_text(encoding="utf-8").splitlines()
            vt_values = [
                tuple(float(value) for value in line.split()[1:3])
                for line in lines if line.startswith("vt ")
            ]
            faces = [line for line in lines if line.startswith("f ")]

            self.assertEqual(summary["unresolved_polygons_with_uvs"], 1)
            self.assertEqual(len(vt_values), 6)
            self.assertEqual(vt_values[3:], original_uvs)
            self.assertEqual(faces[0], "f 1/4 2/5 3/6")
            self.assertEqual(faces[1], "f 4/1 6/3 5/2")

if __name__ == "__main__":
    unittest.main(verbosity=2)
