#!/usr/bin/env python3
"""Synthetic tests for the runtime-ordered archive picture catalog."""
import struct
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import export_archive_pictures as catalog


def make_tim() -> bytes:
    clut_pixels = bytes(16 * 2)
    clut = struct.pack("<I4H", 12 + len(clut_pixels), 32, 480, 16, 1) + clut_pixels
    image_pixels = b"\x01\x00"
    image = struct.pack("<I4H", 12 + len(image_pixels), 64, 0, 1, 1) + image_pixels
    return struct.pack("<II", 0x10, 0x08) + clut + image


def make_hmd_image_block(base: int, total_size: int = 0x600) -> bytes:
    data = bytearray(total_size)
    struct.pack_into("<II", data, base, 0x50, 0)
    # One HMD pointer header with image and CLUT sections.
    struct.pack_into("<I", data, base + 0x20, 2)
    struct.pack_into("<II", data, base + 0x24, 0x80000040, 0x800000C0)

    picture_table = base + 0x40
    struct.pack_into("<I", data, picture_table - 8, 8)  # pointer-header word offset
    struct.pack_into("<I", data, picture_table - 4, 0x80000000)
    struct.pack_into("<II", data, picture_table, 0x02000001, 0x80010000)
    # One image: x/y/w/h; pixel section offset; CLUT x/y/w/h; CLUT section offset.
    struct.pack_into("<4HI4HI", data, picture_table + 8,
                     64, 0, 8, 1, 0,
                     32, 480, 16, 1, 0)
    data[base + 0x100:base + 0x100 + 16] = bytes(16)
    data[base + 0x300:base + 0x300 + 32] = bytes(32)
    return bytes(data)


class ArchivePictureCatalogTests(unittest.TestCase):
    def test_runtime_picture_order_is_all_tim_then_hmd_images(self):
        tim = make_tim()
        archive = bytearray(0x800)
        archive[:len(tim)] = tim
        hmd_base = 0x100
        hmd = make_hmd_image_block(hmd_base, len(archive))
        archive[hmd_base:] = hmd[hmd_base:]
        segments = [
            {"source_file": "STAGE/STAGE0D/0D00/TIM.BIN", "offset": 0, "size": len(tim)},
            {"source_file": "STAGE/STAGE0D/0D00/EXTRA.HMD",
             "offset": hmd_base, "size": len(archive) - hmd_base},
        ]

        pictures = catalog.enumerate_pictures(bytes(archive), segments)
        self.assertEqual([p.picture_index for p in pictures], [0, 1])
        self.assertEqual([p.kind for p in pictures], ["TIM", "HMD_IMAGE"])
        self.assertEqual(pictures[0].source_file, "STAGE/STAGE0D/0D00/TIM.BIN")
        self.assertEqual(pictures[0].source_image_index, 0)
        self.assertEqual(pictures[1].source_file, "STAGE/STAGE0D/0D00/EXTRA.HMD")
        self.assertEqual(pictures[1].source_image_index, 0)
        self.assertEqual(pictures[1].image_rect, [64, 0, 32, 1])
        self.assertEqual(pictures[1].clut_rect, [32, 480, 16, 1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
