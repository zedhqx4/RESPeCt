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


if __name__ == "__main__":
    unittest.main(verbosity=2)
