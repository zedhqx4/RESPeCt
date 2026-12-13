#!/usr/bin/env python3
"""Tests for V2-compatible V3 atlas output and incremental PNG reuse."""
import hashlib
import struct
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import pc_stage_shared as shared
import pc_texture_pool_v3 as pool_v3
import pc_atlas_reuse_v3 as reuse


def make_model(name="room.HMD"):
    raw = bytearray(40000)
    def fill(offset, words, value):
        raw[offset:offset + words * 2] = struct.pack("<H", value) * words
    fill(0, 18 * 64, 0x1111)
    fill(3000, 18 * 128, 0x2222)
    fill(9000, 14 * 48, 0x3333)
    fill(30000, 16, 0x001F)
    fill(30032, 16, 0x03E0)
    fill(30064, 16, 0x7C00)
    images = [
        shared.ImageEntry(0, 782, 0, 18, 64, 0, 320, 481, 16, 1, 30000, True, 4),
        shared.ImageEntry(1, 768, 64, 18, 128, 3000, 320, 480, 16, 1, 30032, True, 4),
        shared.ImageEntry(2, 786, 64, 14, 48, 9000, 368, 480, 16, 1, 30064, True, 4),
    ]
    polygon = shared.Polygon(
        "GT4", (0, 1, 2, 3),
        ((56, 0), (126, 0), (56, 66), (126, 66)),
        (481 << 6) | 20, 0x000C,
    )
    group = shared.PrimitiveGroup("GT4", 0x2C, 1, 0, 36, 0)
    return shared.HmdModel(
        name, bytes(raw), [], [group], [],
        [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0)],
        images, [(group, [polygon])],
    )


def make_resource(model, path, images=None):
    identity = path + "|HMD images"
    digest = hashlib.sha1(identity.encode()).hexdigest()[:12]
    safe = "".join(c if c.isalnum() or c in "_-" else "__" for c in path)
    owner = f"GAMEPOOL_{digest}_{safe}_HMD_IMAGES"
    items = list(model.images if images is None else images)
    return pool_v3.TexturePoolResource(
        identity, owner, path, "HMD images", None,
        [pool_v3.PoolImage("HMD images", item.index, item) for item in items],
        len(model.raw), model.raw,
    )


def fake_png(path):
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n" + bytes(8)
        + struct.pack(">II", 256, 256)
        + path.name.encode("utf-8")[:8].ljust(8, bytes([0]))
    )


class V2PoolTests(unittest.TestCase):
    def test_single_complete_resource_builds_v2_atlas(self):
        donor, target = make_model("donor.HMD"), make_model("target.HMD")
        target.images = []
        resource = make_resource(donor, "STAGE10/1001/donor.HMD")
        session, audit = pool_v3.GameTexturePool.from_resources([resource]).resolve_models([target])
        poly = target.polygons_by_group[0][1][0]
        self.assertEqual(audit["polygons"][0]["status"], "resolved")
        self.assertEqual(poly.texture_resolution_scope, "v2_complete_resource_pool")
        source = next(x for x in session.texture_sources() if x.filename == poly.material_owner)
        self.assertEqual((source.images[poly.material_index].width, source.images[poly.material_index].h), (256, 256))

    def test_separate_pixel_and_palette_files_are_not_stitched(self):
        donor = make_model("donor.HMD")
        pixels_only = [
            shared.ImageEntry(
                x.index, x.x, x.y, x.w_words, x.h, x.pixels_offset,
                0, 0, 0, 0, 0, False, x.bpp,
            ) for x in donor.images
        ]
        px = make_resource(donor, "STAGE10/1001/pixels.HMD", pixels_only)
        pal = shared.ImageEntry(0, 0, 400, 1, 1, 0, 320, 481, 16, 1, 30000, True, 4)
        clut = make_resource(donor, "STAGE10/1001/palette.HMD", [pal])
        target = make_model("target.HMD")
        target.images = []
        session, audit = pool_v3.GameTexturePool.from_resources([px, clut]).resolve_models([target])
        self.assertEqual(audit["polygons"][0]["status"], "unresolved")
        self.assertEqual(audit["polygons"][0]["reason"], "no_game_resource_covers_uv_bounds_and_clut")
        self.assertEqual(session.placeholder_count, 1)

    def test_unresolved_polygon_writes_v2_diagnostic_png(self):
        target = make_model("pending.HMD")
        target.images = []
        session, audit = pool_v3.GameTexturePool.from_resources([]).resolve_models([target])
        with tempfile.TemporaryDirectory() as tmp:
            manifest = shared.export_room(
                "1002", "10", [target], Path(tmp),
                texture_sources=session.texture_sources(),
                emit_polygon_markers=True,
            )
            root = Path(tmp) / "STAGE10" / "1002"
            pngs = list((root / "textures").rglob("tex_*.png"))
            self.assertEqual(audit["summary"]["unresolved_polygons"], 1)
            self.assertEqual(len(pngs), 1)
            self.assertTrue(reuse.is_v2_page(pngs[0]))
            obj = (root / manifest["files"]["textured_obj"]).read_text()
            self.assertIn("# RESPECT_POLYGON 0 0 0", obj)


class ReuseTests(unittest.TestCase):
    def candidate(self, path, name, clut_y, resource):
        fake_png(path)
        return {
            "atlas_id": name, "stage": "10", "room": "1001",
            "page_x": 768, "page_y": 0, "depth": 0, "bpp": 4,
            "palette_x": 320, "palette_y": clut_y, "palette_width": 16,
            "image_path": path, "image_path_relative": path.name,
            "image_hash": hashlib.sha256(path.read_bytes()).hexdigest(),
            "_resource": resource,
        }

    def test_all_compatible_cluts_are_examined_exact_first(self):
        target = make_model("target.HMD")
        donor = make_model("donor.HMD")
        resource = make_resource(donor, "STAGE10/1001/donor.HMD")
        with tempfile.TemporaryDirectory() as tmp:
            alt = self.candidate(Path(tmp) / "alt.png", "alt", 480, resource)
            exact = self.candidate(Path(tmp) / "exact.png", "exact", 481, resource)
            result = reuse.choose_atlas("10", target.polygons_by_group[0][1][0], [alt, exact])
            self.assertEqual(result["status"], "resolved")
            self.assertEqual(result["candidate"]["atlas_id"], "exact")
            self.assertEqual(len(result["attempts"]), 2)

    def test_conflicting_alternate_cluts_stay_pending(self):
        target, donor = make_model("target.HMD"), make_model("donor.HMD")
        resource = make_resource(donor, "STAGE10/1001/donor.HMD")
        with tempfile.TemporaryDirectory() as tmp:
            a = self.candidate(Path(tmp) / "a.png", "a", 480, resource)
            b = self.candidate(Path(tmp) / "b.png", "b", 482, resource)
            result = reuse.choose_atlas("10", target.polygons_by_group[0][1][0], [a, b])
            self.assertEqual(result["status"], "unresolved")
            self.assertEqual(result["reason"], "ambiguous_existing_atlas_clut_candidates")
            self.assertEqual(len(result["attempts"]), 2)

    def test_png_copy_is_write_once_and_obj_patch_preserves_geometry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src, dst = root / "src.png", root / "dst.png"
            src.write_bytes(b"atlas")
            self.assertTrue(reuse.copy_png_once(src, dst))
            self.assertFalse(reuse.copy_png_once(src, dst))
            self.assertEqual(src.read_bytes(), dst.read_bytes())

            obj = root / "model.obj"
            original = (
                "mtllib model.mtl\n"
                "o room\n"
                "g faces\n"
                "usemtl DIAG\n"
                "v 0 0 0\n"
                "vt 0 0\n"
                "# RESPECT_POLYGON 0 0 0\n"
                "f 1/1 2/1 3/1\n"
                "# RESPECT_POLYGON 0 0 1\n"
                "f 1/1 3/1 4/1\n"
            )
            obj.write_text(original)
            reuse.patch_obj_materials(obj, {(0, 0, 1): "RECOVERED"})
            changed = obj.read_text()
            self.assertIn("usemtl RECOVERED\nf 1/1 3/1 4/1", changed)
            for key in ("v ", "vt ", "f "):
                self.assertEqual(
                    [x for x in original.splitlines() if x.startswith(key)],
                    [x for x in changed.splitlines() if x.startswith(key)],
                )


    def test_pending_room_copies_existing_atlas_and_recovers_only_pending_polygon(self):
        target = make_model("pending.HMD")
        donor = make_model("donor.HMD")
        resource = make_resource(donor, "STAGE10/1001/donor.HMD")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            donor_png = root / "donor.png"
            candidate = self.candidate(donor_png, "donor-page", 481, resource)
            donor_before = donor_png.read_bytes()

            room_root = root / "STAGE10" / "1002"
            geometry = room_root / "geometry"
            geometry.mkdir(parents=True)
            obj_path = geometry / "Room_1002_textured.obj"
            obj_path.write_text(
                "mtllib Room_1002.mtl\\n"
                "o target\\n"
                "g faces\\n"
                "usemtl DIAGNOSTIC\\n"
                "v 0 0 0\\n"
                "vt 0 0\\n"
                "# RESPECT_POLYGON 0 0 0\\n"
                "f 1/1 2/1 3/1\\n",
                encoding="utf-8",
            )
            mtl_path = geometry / "Room_1002.mtl"
            mtl_path.write_text("newmtl DIAGNOSTIC\\nKd 1 0 1\\n", encoding="utf-8")
            pending = [{
                "model": "pending.HMD",
                "group_index": 0,
                "group_kind": "GT4",
                "polygon_index": 0,
                "reason": "no_game_resource_covers_uv_bounds_and_clut",
            }]
            manifest = {
                "files": {
                    "textured_obj": "geometry/Room_1002_textured.obj",
                    "mtl": "geometry/Room_1002.mtl",
                },
                "textures": {"pending_polygons": pending},
            }
            state = {
                "stage": "10",
                "room": "1002",
                "manifest": manifest,
                "runtime": {"models": [target]},
                "pending_polygons": pending,
                "recovered_polygons": [],
                "copied_atlas_ids": [],
                "atlas_reuse_events": [],
            }

            outcome = reuse.recover_pending_room(state, [candidate], root)
            recovered_png = (
                room_root / "textures" / "RECOVERED_ATLASES" / "donor-page.png"
            )
            updated_obj = obj_path.read_text(encoding="utf-8")
            updated_mtl = mtl_path.read_text(encoding="utf-8")

            self.assertEqual(outcome["pending_after"], 0)
            self.assertEqual(state["pending_polygons"], [])
            self.assertTrue(recovered_png.is_file())
            self.assertEqual(recovered_png.read_bytes(), donor_before)
            self.assertEqual(donor_png.read_bytes(), donor_before)
            self.assertIn("usemtl PCV3_ATLAS_donor-page", updated_obj)
            self.assertIn("map_Kd ../textures/RECOVERED_ATLASES/donor-page.png", updated_mtl)
            self.assertEqual(
                [x for x in updated_obj.splitlines() if x.startswith(("v ", "vt ", "f "))],
                [
                    "v 0 0 0",
                    "vt 0 0",
                    "f 1/1 2/1 3/1",
                ],
            )

if __name__ == "__main__":
    unittest.main()
