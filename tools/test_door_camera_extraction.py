#!/usr/bin/env python3
"""Regression tests for FIX camera extraction from DOORANM pointer section 2."""
import struct
import unittest

from export_door_assets import parse_door_camera


class DoorCameraExtractionTests(unittest.TestCase):
    def make_hmd(self, include_drivers=False):
        # DOOR_00 values from the audited camera map:
        # params=0x9118, coordinate record=0x118, coordinate base=0x24.
        hmd = bytearray(0x9200)
        struct.pack_into("<I", hmd, 0x00, 0x50)
        struct.pack_into("<I", hmd, 0x0C, 1)
        struct.pack_into("<I", hmd, 0x10, 0x80 if include_drivers else 0)

        struct.pack_into(
            "<8i", hmd, 0x9118,
            400, 0,       # projection distance, camera flag
            0, 0, 0,      # View
            0, 0, 1,      # LookAt
        )
        if include_drivers:
            # Root chain at word offset 0x80 -> byte offset 0x200.
            struct.pack_into("<I", hmd, 0x200, 0x84)  # next unit word offset
            struct.pack_into("<I", hmd, 0x20C, 0x07020100)
            struct.pack_into("<I", hmd, 0x210, 0xFFFFFFFF)
            struct.pack_into("<I", hmd, 0x21C, 0x07000100)
        return bytes(hmd)

    def make_animation(self):
        return {
            "tracks": [{
                "track_index": 2,
                "coordinate_node_word_offset": 61,
                "key_count": 320,
                "speed_raw": 16,
            }]
        }

    def test_section_two_camera_data_is_accepted_without_chain_driver_words(self):
        camera = parse_door_camera(
            self.make_hmd(include_drivers=False),
            [[0x100, 0x200, 0x300, 0x24], [], [0x9118, 0x118]],
            self.make_animation(),
        )
        self.assertEqual(camera["projection_value"], 400)
        self.assertEqual(camera["camera_parameter_offset"], 0x9118)
        self.assertEqual(camera["camera_coordinate_record_offset"], 0x118)
        self.assertEqual(camera["coordinate_list_base"], 0x24)
        self.assertEqual(camera["coordinate_node_word_offset"], 61)
        self.assertEqual(camera["animation_track_index"], 2)
        self.assertFalse(camera["fix_camera_driver_found_in_unit_chains"])
        self.assertFalse(camera["projection_driver_found_in_unit_chains"])
        self.assertTrue(camera["driver_unit_scan_is_advisory"])

    def test_chain_driver_words_are_reported_when_present(self):
        camera = parse_door_camera(
            self.make_hmd(include_drivers=True),
            [[0x100, 0x200, 0x300, 0x24], [], [0x9118, 0x118]],
            self.make_animation(),
        )
        self.assertTrue(camera["fix_camera_driver_found_in_unit_chains"])
        self.assertTrue(camera["projection_driver_found_in_unit_chains"])
        self.assertEqual(
            camera["driver_unit_types"],
            ["0x07000100", "0x07020100"],
        )


if __name__ == "__main__":
    unittest.main()
