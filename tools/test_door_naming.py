#!/usr/bin/env python3
import unittest

from door_naming import assign_part_roles, build_coordinate_node_names


class DoorNamingTests(unittest.TestCase):
    def test_main_panel_and_small_accessory_get_readable_names(self):
        roles = assign_part_roles([
            {"block_index": 3, "triangle_count": 332, "diagonal": 2.2},
            {"block_index": 2, "triangle_count": 140, "diagonal": 0.42},
        ])
        self.assertEqual(roles, {3: "DoorPanel", 2: "DoorAccessory"})

    def test_similar_sized_panels_remain_distinct_panels(self):
        roles = assign_part_roles([
            {"block_index": 1, "triangle_count": 250, "diagonal": 2.0},
            {"block_index": 2, "triangle_count": 190, "diagonal": 1.8},
            {"block_index": 3, "triangle_count": 20, "diagonal": 0.12},
        ])
        self.assertEqual(roles[1], "DoorPanel")
        self.assertEqual(roles[2], "DoorPanel_02")
        self.assertEqual(roles[3], "DoorAccessory")

    def test_rotation_only_parent_is_named_pivot(self):
        coords = {
            1: {"parent_node_word_offset": None},
            41: {"parent_node_word_offset": 1},
            21: {"parent_node_word_offset": 41},
            61: {"parent_node_word_offset": None},
        }
        tracks = [
            {"track_index": 0, "coordinate_node_word_offset": 1,
             "keys": [{"translation_raw": [0, 0, 0], "rotation_raw": [0, 0, 0]},
                      {"translation_raw": [0, 0, 0], "rotation_raw": [0, 200, 0]}]},
            {"track_index": 1, "coordinate_node_word_offset": 61,
             "keys": [{"translation_raw": [0, 0, -100], "rotation_raw": [0, 0, 0]},
                      {"translation_raw": [0, 0, 100], "rotation_raw": [0, 0, 0]}]},
        ]
        names = build_coordinate_node_names(
            coords, {41: "DoorPanel", 21: "DoorAccessory"}, 61, tracks
        )
        self.assertEqual(names[1], "DoorPivot")
        self.assertEqual(names[41], "DoorPanel")
        self.assertEqual(names[21], "DoorAccessory")
        self.assertEqual(names[61], "CameraRig")

    def test_translation_only_parent_is_named_slide(self):
        coords = {5: {"parent_node_word_offset": None},
                  10: {"parent_node_word_offset": 5}}
        tracks = [{
            "track_index": 0, "coordinate_node_word_offset": 5,
            "keys": [{"translation_raw": [0, 0, 0], "rotation_raw": [0, 0, 0]},
                     {"translation_raw": [0, 0, 100], "rotation_raw": [0, 0, 0]}],
        }]
        names = build_coordinate_node_names(coords, {10: "DoorPanel"}, 99, tracks)
        self.assertEqual(names[5], "DoorSlide")

    def test_duplicate_roles_get_unique_names(self):
        coords = {1: {"parent_node_word_offset": None},
                  2: {"parent_node_word_offset": None}}
        names = build_coordinate_node_names(coords, {}, 99, [])
        self.assertEqual(len(set(names.values())), 2)


if __name__ == "__main__":
    unittest.main()
