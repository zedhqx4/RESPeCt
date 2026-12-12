#!/usr/bin/env python3
"""Synthetic tests for the PS1 room-event extractor; no disc image required."""
from __future__ import annotations

import importlib.util
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "extract_room_events.py"
SPEC = importlib.util.spec_from_file_location("extract_room_events", SCRIPT)
assert SPEC and SPEC.loader
extractor = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = extractor
SPEC.loader.exec_module(extractor)


class RoomEventExporterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "tools" / "recomp").mkdir(parents=True)
        (self.root / "tools" / "recomp" / "native.txt").write_text(
            "test 800861C8 op_CutsceneStart\n"
            "test 8008A194 op_CameraPlace\n"
            "test 80089450 op_ActorAnim\n"
            "test 80086204 op_ThreadEnd\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def make_fixture(self):
        test_bin = bytearray(0x57D30)
        pointers = [0x800861C8, 0x8008A194, 0x80089450, 0x80086204]
        lengths = [1, 13, 5, 1]
        for index, pointer in enumerate(pointers):
            struct.pack_into(
                "<I", test_bin, extractor.OPCODE_TABLE_OFFSET + index * 4, pointer
            )
            test_bin[extractor.OPCODE_LENGTH_OFFSET + index] = lengths[index]

        # Slot 0 / room 0 occupies sector 0. The trailing boundary is set
        # to 155, matching the synthetic 155-sector ROOMENV.DAT.
        sectors = [0, 1] + [1] * 538 + [155]
        self.assertEqual(len(sectors), 541)
        for index, sector in enumerate(sectors):
            struct.pack_into(
                "<I",
                test_bin,
                extractor.ROOM_SECTOR_TABLE_OFFSET + index * 4,
                sector,
            )

        event = bytearray(extractor.SECTOR_SIZE)
        for offset, value in (
            (0x04, 0x40),
            (0x08, 0x48),
            (0x0C, 0x50),
            (0x10, 0),
            (0x14, 0x60),
            (0x18, 0x80),
        ):
            struct.pack_into("<I", event, offset, value)
        struct.pack_into("<HH", event, 0x80, 1, 0)
        struct.pack_into("<hH", event, 0x84, 0x80, 0)  # script PC = 0x80 + 0x80

        pc = 0x100
        struct.pack_into("<h", event, pc, 0)
        pc += 2
        struct.pack_into("<13h", event, pc, *([1] + [0] * 12))
        pc += 26
        struct.pack_into("<5h", event, pc, *([2] + [0] * 4))
        pc += 10
        struct.pack_into("<h", event, pc, 3)  # ThreadEnd

        room_env = bytearray(155 * extractor.SECTOR_SIZE)
        room_env[:len(event)] = event
        test_path = self.root / "TEST.BIN"
        env_path = self.root / "ROOMENV.DAT"
        test_path.write_bytes(test_bin)
        env_path.write_bytes(room_env)
        return test_path, env_path

    def test_export_and_cutscene_candidate_decode(self):
        test_path, env_path = self.make_fixture()
        output = self.root / "out"
        catalog = extractor.export(
            test_path,
            env_path,
            output,
            self.root,
            stage_count=18,
            selected_stages=[0],
        )
        room_json = output / "STAGE_00" / "ROOM_00" / "room.json"
        self.assertTrue(room_json.is_file())
        data = json.loads(room_json.read_text(encoding="utf-8"))
        self.assertTrue(data["cutscene_candidate"])
        self.assertEqual(data["scripts"][0]["status"], "ok")
        self.assertTrue(data["scripts"][0]["terminator_found"])
        self.assertEqual(
            [op["handler_name"] for op in data["scripts"][0]["instructions"]],
            [
                "op_CutsceneStart",
                "op_CameraPlace",
                "op_ActorAnim",
                "op_ThreadEnd",
            ],
        )
        self.assertEqual(catalog["summary"]["rooms_extracted"], 1)
        self.assertEqual(catalog["summary"]["empty_room_slots"], 29)

    def test_sector_table_stops_before_following_pointer_data(self):
        test_bin = bytearray(0x57D30)
        sector_count = 155
        boundaries = [min(i, sector_count) for i in range(514)]
        for index, value in enumerate(boundaries):
            struct.pack_into(
                "<I", test_bin,
                extractor.ROOM_SECTOR_TABLE_OFFSET + index * 4,
                value,
            )
        # The next DWORD belongs to a different table/structure in TEST.BIN.
        struct.pack_into(
            "<I", test_bin,
            extractor.ROOM_SECTOR_TABLE_OFFSET + 514 * 4,
            0x800FC7B4,
        )
        values, warnings = extractor.read_room_sector_table(
            bytes(test_bin), 18, sector_count
        )
        self.assertEqual(len(values), 514)
        self.assertEqual(len(values) - 1, 513)
        self.assertEqual((len(values) - 1 + 29) // 30, 18)
        self.assertEqual((len(values) - 1) - 17 * 30, 3)
        self.assertTrue(any("boundary entry 514" in warning for warning in warnings))

    def test_bad_non_monotonic_sector_table_is_rejected(self):
        with self.assertRaises(extractor.ExtractionError):
            extractor.validate_sector_table(
                [0, 2, 1], bytes(3 * extractor.SECTOR_SIZE)
            )

    def test_negative_script_offsets_use_source_rounding(self):
        self.assertEqual(extractor.aligned_script_offset(-3), -2)
        self.assertEqual(extractor.aligned_script_offset(-2), -2)
        self.assertEqual(extractor.aligned_script_offset(3), 2)


if __name__ == "__main__":
    unittest.main()
