from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR))

from export_pc_stage_rooms_v3_no_atlas_flat_textures import flatten_texture_exports  # noqa: E402


class NoAtlasFlatTextureTests(unittest.TestCase):
    def test_a_and_b_sources_get_one_global_sequence_and_mtl_is_rewritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            room_root = Path(temporary) / "STAGE00" / "0006"
            textures_root = room_root / "textures"
            geometry_root = room_root / "geometry"
            geometry_root.mkdir(parents=True)

            owner_a = "PC__STAGE00__0006__0006_A__HMD"
            owner_b = "PC__STAGE00__0006__0006_B__HMD"
            dir_a = textures_root / owner_a
            dir_b = textures_root / owner_b
            dir_a.mkdir(parents=True)
            dir_b.mkdir(parents=True)

            for index in range(12):
                (dir_a / f"tex_{index:02d}.png").write_bytes(f"A{index}".encode())
            (dir_b / "tex_00.png").write_bytes(b"B0")

            mtl_path = geometry_root / "Room_0006.mtl"
            mtl_path.write_text(
                f"newmtl A0\nmap_Kd ../textures/{owner_a}/tex_00.png\n"
                f"map_d -imfchan a ../textures/{owner_a}/tex_00.png\n\n"
                f"newmtl B0\nmap_Kd ../textures/{owner_b}/tex_00.png\n"
                f"map_d -imfchan a ../textures/{owner_b}/tex_00.png\n",
                encoding="utf-8",
            )

            obj_path = geometry_root / "Room_0006_textured.obj"
            # These UVs deliberately exceed the normalized 0..1 range.
            obj_bytes = (
                b"vt 1.25000000 -0.25000000\n"
                b"vt -2.00000000 3.50000000\n"
                b"f 1/1 2/2 3/3\n"
            )
            obj_path.write_bytes(obj_bytes)

            manifest = {
                "room": "0006",
                "textures": {
                    "image_inventory": [
                        {"source": owner_a, "image_index": i}
                        for i in range(12)
                    ] + [{"source": owner_b, "image_index": 0}],
                },
            }

            result = flatten_texture_exports(room_root, manifest)

            self.assertEqual(
                sorted(path.name for path in textures_root.glob("*.png")),
                [f"tex_{index:02d}.png" for index in range(13)],
            )
            self.assertEqual((textures_root / "tex_00.png").read_bytes(), b"A0")
            self.assertEqual((textures_root / "tex_11.png").read_bytes(), b"A11")
            self.assertEqual((textures_root / "tex_12.png").read_bytes(), b"B0")
            self.assertFalse(dir_a.exists())
            self.assertFalse(dir_b.exists())

            mtl_text = mtl_path.read_text(encoding="utf-8")
            self.assertEqual(mtl_text.count("../textures/tex_00.png"), 2)
            self.assertEqual(mtl_text.count("../textures/tex_12.png"), 2)
            self.assertIn("map_d -imfchan a ../textures/tex_12.png", mtl_text)

            # Flattening is a file-layout/MTL-path change only; OBJ UVs/faces
            # are retained byte-for-byte, including values outside 0..1.
            self.assertEqual(obj_path.read_bytes(), obj_bytes)
            self.assertEqual(result["textures"]["exported_texture_files"], 13)
            self.assertEqual(
                result["textures"]["flat_sequential_exports"][-1]["source_owner"],
                owner_b,
            )
            self.assertFalse(result["texture_layout"]["uv_geometry_modified"])

    def test_palette_rows_also_receive_unique_global_names(self):
        with tempfile.TemporaryDirectory() as temporary:
            room_root = Path(temporary) / "STAGE00" / "0006"
            textures_root = room_root / "textures"
            geometry_root = room_root / "geometry"
            geometry_root.mkdir(parents=True)
            owner_a = "OWNER_A"
            owner_b = "OWNER_B"
            (textures_root / owner_a).mkdir(parents=True)
            (textures_root / owner_b).mkdir(parents=True)
            (textures_root / owner_a / "tex_00.png").write_bytes(b"A0")
            (textures_root / owner_a / "tex_00_pal_01.png").write_bytes(b"A0P1")
            (textures_root / owner_b / "tex_00.png").write_bytes(b"B0")
            (geometry_root / "Room_0006.mtl").write_text(
                f"newmtl A\nmap_Kd ../textures/{owner_a}/tex_00.png\n"
                f"newmtl B\nmap_Kd ../textures/{owner_b}/tex_00.png\n",
                encoding="utf-8",
            )
            manifest = {
                "room": "0006",
                "textures": {"image_inventory": [
                    {"source": owner_a, "image_index": 0},
                    {"source": owner_b, "image_index": 0},
                ]},
            }

            flatten_texture_exports(room_root, manifest)

            self.assertEqual(
                sorted(path.name for path in textures_root.glob("*.png")),
                ["tex_00.png", "tex_01.png", "tex_02.png"],
            )
            self.assertEqual((textures_root / "tex_00.png").read_bytes(), b"A0")
            self.assertEqual((textures_root / "tex_01.png").read_bytes(), b"A0P1")
            self.assertEqual((textures_root / "tex_02.png").read_bytes(), b"B0")

    def test_existing_flat_png_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            room_root = Path(temporary) / "STAGE00" / "0006"
            textures_root = room_root / "textures"
            geometry_root = room_root / "geometry"
            textures_root.mkdir(parents=True)
            geometry_root.mkdir(parents=True)
            (textures_root / "tex_00.png").write_bytes(b"user-owned")
            (geometry_root / "Room_0006.mtl").write_text("", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                flatten_texture_exports(
                    room_root, {"room": "0006", "textures": {"image_inventory": []}}
                )
            self.assertEqual((textures_root / "tex_00.png").read_bytes(), b"user-owned")


if __name__ == "__main__":
    unittest.main(verbosity=2)
