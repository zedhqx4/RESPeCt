#!/usr/bin/env python3
"""Synthetic tests for the door HMD block walker and coordinate binding."""
from __future__ import annotations

import struct
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import export_door_assets as exporter  # noqa: E402


def _put_u32(buf: bytearray, offset: int, value: int) -> None:
    struct.pack_into("<I", buf, offset, value & 0xFFFFFFFF)


def _put_u16(buf: bytearray, offset: int, value: int) -> None:
    struct.pack_into("<H", buf, offset, value & 0xFFFF)


def make_two_block_hmd() -> tuple[bytes, list[list[int]]]:
    """A minimal HMD with two model roots and two category-0 unit chains.

    Slot 1 contains FT3 plus an unknown descriptor and FT4 in a second unit.
    Slot 2 contains GT3. The expected coordinate records are nodes 1 and 21.
    """
    data = bytearray(0x1000)
    _put_u32(data, 0x00, 0x50)
    _put_u32(data, 0x08, 0x10)       # pointer header at byte 0x40
    _put_u32(data, 0x0C, 4)          # four root slots
    _put_u32(data, 0x10, 0)          # slot 0: null
    _put_u32(data, 0x14, 0x40)       # slot 1: unit at 0x100
    _put_u32(data, 0x18, 0x60)       # slot 2: unit at 0x180
    _put_u32(data, 0x1C, 0)          # slot 3: null

    # One pointer section: primitive, vertex, normal and coordinate tables.
    _put_u32(data, 0x40, 1)
    _put_u32(data, 0x44, 4)
    for i, byte_offset in enumerate((0x400, 0x800, 0x818, 0x300)):
        _put_u32(data, 0x48 + i * 4, byte_offset // 4)

    # Slot 1, unit 1: FT3 descriptor; link to unit 2.
    _put_u32(data, 0x100, 0x50)
    _put_u32(data, 0x108, 0x80000001)
    _put_u32(data, 0x10C, 0x00040049)  # FT3
    _put_u32(data, 0x110, 0x80010000)  # one polygon
    _put_u32(data, 0x114, 0)           # records at primitive_base

    # Slot 1, unit 2: unknown category-0 descriptor is retained, followed by FT4.
    _put_u32(data, 0x140, 0xFFFFFFFF)
    _put_u32(data, 0x148, 0x80000002)
    _put_u32(data, 0x14C, 0x0000000D)  # intentionally unsupported
    _put_u32(data, 0x150, 0x80020000)  # two records, kept as unsupported metadata
    _put_u32(data, 0x154, 0x20)
    _put_u32(data, 0x158, 0x00040051)  # FT4
    _put_u32(data, 0x15C, 0x80010000)  # one polygon
    _put_u32(data, 0x160, 0x80)       # records at 0x600

    # Slot 2: one GT3 descriptor, records at 0x700.
    _put_u32(data, 0x180, 0xFFFFFFFF)
    _put_u32(data, 0x188, 0x80000001)
    _put_u32(data, 0x18C, 0x0084004D)  # GT3
    _put_u32(data, 0x190, 0x80010000)
    _put_u32(data, 0x194, 0xC0)

    # Three source vertices (8-byte PS1 coordinate records).
    for i, xyz in enumerate(((0, 0, 0), (100, 0, 0), (0, 100, 0))):
        at = 0x800 + i * 8
        struct.pack_into("<3h", data, at, *xyz)

    # One FT3 record (stride 20), with referenced vertex indexes at 14/16/18.
    for off, index in zip((14, 16, 18), (0, 1, 2)):
        _put_u16(data, 0x400 + off, index)
    # One FT4 record (stride 24), indexes at 14/18/20/22.
    for off, index in zip((14, 18, 20, 22), (0, 1, 2, 2)):
        _put_u16(data, 0x600 + off, index)
    # One GT3 record (stride 28), indexes at 22/24/26.
    for off, index in zip((22, 24, 26), (0, 1, 2)):
        _put_u16(data, 0x700 + off, index)

    # Parent field of both coordinate records = 0 (root coordinates).
    _put_u32(data, 0x304 + 0x4C, 0)
    _put_u32(data, 0x354 + 0x4C, 0)
    sections = exporter.parse_door_pointer_sections(bytes(data))
    return bytes(data), sections


class DoorModelBlockTests(unittest.TestCase):
    def test_walks_every_active_block_and_every_category_zero_unit(self):
        data, sections = make_two_block_hmd()
        blocks = exporter.parse_active_model_blocks(data, sections)
        self.assertEqual([b["block_index"] for b in blocks], [1, 2])
        self.assertEqual([b["coordinate_node_word_offset"] for b in blocks], [1, 21])
        self.assertEqual(
            [[(g.kind, g.count) for g in b["groups"]] for b in blocks],
            [[("FT3", 1), ("FT4", 1)], [("GT3", 1)]],
        )
        self.assertEqual(len(blocks[0]["unit_offsets"]), 2)
        self.assertEqual(len(blocks[0]["unsupported_groups"]), 1)
        self.assertEqual(blocks[0]["unsupported_groups"][0]["raw_type"], "0x0000000D")

    def test_static_model_parts_still_export_coordinate_nodes_without_tracks(self):
        data, sections = make_two_block_hmd()
        model = exporter.parse_door_hmd("SYNTHETIC.HMD", data)
        animation = {"present": False, "tracks": []}
        coordinates = exporter.parse_door_coordinates(
            data, sections, animation, model.model_blocks
        )
        self.assertEqual([n["node_word_offset"] for n in coordinates], [1, 21])
        self.assertEqual(
            [n["parent_node_word_offset"] for n in coordinates], [None, None]
        )
        self.assertEqual(sum(g.count for g in model.groups), 3)
        self.assertEqual(len(model.model_blocks), 2)


class DoorAnimationUnitDiscoveryTests(unittest.TestCase):
    def test_ignores_aligned_marker_without_a_valid_track_directory(self):
        data = bytearray(0x100)

        # A valid one-track unit: 1 + 7 words and a 7-word track record.
        _put_u32(data, 0x20, 0x03800000)
        _put_u32(data, 0x24, 0x80010008)
        _put_u16(data, 0x2C, 7)

        # This marker is aligned, but its following header is not an animation directory.
        _put_u32(data, 0x80, 0x03800000)
        _put_u32(data, 0x84, 0)

        self.assertEqual(exporter.find_door_animation_units(bytes(data)), [0x20])


if __name__ == "__main__":
    unittest.main(verbosity=2)
