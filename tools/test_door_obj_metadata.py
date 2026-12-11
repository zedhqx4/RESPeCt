#!/usr/bin/env python3
import tempfile
import unittest
from pathlib import Path

from door_glb_core import read_obj


class DoorObjMetadataTests(unittest.TestCase):
    def test_hmd_identifiers_are_hidden_in_metadata_not_object_name(self):
        source = """# RESPeCt door test
v 0 0 0
v 1 0 0
v 0 1 0
# RESPeCtPart block=3 coordinate=41 role=DoorPanel
o DoorPanel
g Surface_FT3
f 1 2 3
"""
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "door.obj"
            path.write_text(source, encoding="utf-8")
            vertices, uvs, objects = read_obj(path)

        self.assertEqual(len(vertices), 3)
        self.assertEqual(len(uvs), 0)
        self.assertEqual(len(objects), 1)
        part = objects[0]
        self.assertEqual(part["name"], "DoorPanel")
        self.assertEqual(part["source_block_index"], 3)
        self.assertEqual(part["source_coordinate_node_word_offset"], 41)
        self.assertEqual(part["source_display_name"], "DoorPanel")
        self.assertEqual(sum(len(faces) for faces in part["faces"].values()), 1)

    def test_legacy_obj_name_remains_readable_without_metadata(self):
        source = """v 0 0 0
v 1 0 0
v 0 1 0
o DOOR_00_Block_03_Node_41
f 1 2 3
"""
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "legacy.obj"
            path.write_text(source, encoding="utf-8")
            _vertices, _uvs, objects = read_obj(path)

        self.assertEqual(objects[0]["name"], "DOOR_00_Block_03_Node_41")
        self.assertNotIn("source_block_index", objects[0])


if __name__ == "__main__":
    unittest.main()
