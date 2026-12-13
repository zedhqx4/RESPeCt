#!/usr/bin/env python3
"""Tests for the dedicated STAGE10/1002 donor-texture exporter."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import pc_stage_shared as shared
import export_pc_stage_room_1002 as room_1002


def make_source(name, kind="TIM"):
    image = shared.ImageEntry(
        0, 0, 0, 4, 8, 0, 32, 480, 16, 1, 64, True, 4
    )
    return shared.TextureSource(name, kind, b"\0" * 128, [image])


class DonorCatalogTests(unittest.TestCase):
    def test_only_the_three_declared_rooms_are_donors(self):
        self.assertEqual(room_1002.TARGET_ROOM, "1002")
        self.assertEqual(room_1002.DONOR_ROOMS, ("1000", "1001", "1003"))

    def test_donor_sources_append_after_local_sources_and_only_once(self):
        local = [make_source("LOCAL_1002", "TIM")]
        donors = [
            make_source("DONOR_1000", "TIM"),
            make_source("DONOR_1001", "HMD images"),
            make_source("DONOR_1003", "TIM"),
        ]

        first = room_1002.attach_donor_sources(local, donors)
        second = room_1002.attach_donor_sources(local, donors)

        self.assertEqual(
            [source.filename for source in local],
            ["LOCAL_1002", "DONOR_1000", "DONOR_1001", "DONOR_1003"],
        )
        self.assertEqual(len(first), 3)
        self.assertEqual(second, [])

    def test_donors_are_fallback_only_during_resolution(self):
        local = [make_source("LOCAL_1002", "TIM")]
        donors = [make_source("DONOR_1000", "TIM")]
        seen = {}

        def fake_resolver(models, sources, fallback):
            seen["sources"] = [source.filename for source in sources]
            seen["fallback"] = [source.filename for source in fallback]
            return ["sentinel"]

        resolver = room_1002.make_donor_aware_resolver(
            donors, base_resolver=fake_resolver
        )
        # Simulate the production monkeypatch: even when the module-level
        # resolver name points back to this wrapper, it must call the captured
        # original implementation rather than recurse through the module.
        with mock.patch.object(
            room_1002.no_atlas,
            "resolve_room_textures_no_atlas",
            resolver,
        ):
            result = resolver([], local, [make_source("EXISTING_FALLBACK", "TIM")])

        self.assertEqual(result, ["sentinel"])
        self.assertEqual(seen["sources"], ["LOCAL_1002"])
        self.assertEqual(
            seen["fallback"], ["EXISTING_FALLBACK", "DONOR_1000"]
        )
        # The writer still receives the donor image sources after resolution.
        self.assertEqual(
            [source.filename for source in local],
            ["LOCAL_1002", "DONOR_1000"],
        )

    def test_donor_rooms_are_scanned_in_the_fixed_order(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for room in room_1002.DONOR_ROOMS:
                folder = root / "STAGE10" / room
                folder.mkdir(parents=True)
                (folder / f"{room}.HMD").write_bytes(room.encode("ascii"))

            def fake_extract(path, input_root, raw, allow_hmd_images=True):
                owner = room_1002.v2.source_key(path, input_root)
                source = make_source(owner + "__HMD_IMAGES", "HMD images")
                return [source], {
                    "status": "recognized",
                    "image_count": 1,
                    "recognized_as": ["HMD images"],
                    "tim_images": 0,
                    "hmd_images": 1,
                }

            with mock.patch.object(
                room_1002.v2,
                "resource_sources_from_bytes",
                side_effect=fake_extract,
            ):
                sources, owner_map, inventory = (
                    room_1002.collect_donor_texture_sources(root)
                )

        self.assertEqual(
            [owner_map[source.filename] for source in sources],
            ["1000", "1001", "1003"],
        )
        self.assertEqual(
            [item["room"] for item in inventory["donor_rooms"]],
            ["1000", "1001", "1003"],
        )
        self.assertEqual(inventory["files_read"], 3)
        self.assertEqual(inventory["image_entry_count"], 3)

    def test_recovery_summary_counts_assignments_by_donor(self):
        donors = [
            make_source("DONOR_1000", "TIM"),
            make_source("DONOR_1001", "TIM"),
            make_source("DONOR_1003", "TIM"),
        ]
        owner_map = {
            "DONOR_1000": "1000",
            "DONOR_1001": "1001",
            "DONOR_1003": "1003",
        }
        decisions = [
            {"status": "loose_image_selected", "selected_owner": "DONOR_1000"},
            {"status": "loose_image_selected", "selected_owner": "DONOR_1000"},
            {"status": "loose_image_selected", "selected_owner": "DONOR_1003"},
            {"status": "loose_image_selected", "selected_owner": "LOCAL_1002"},
            {"status": "no_clut_depth_compatible_loose_image"},
        ]

        report = room_1002.build_recovery_summary(
            donors, owner_map, decisions
        )

        self.assertEqual(
            report["resolved_polygons_from_donors"],
            {"1000": 2, "1001": 0, "1003": 1},
        )
        self.assertEqual(report["resolved_polygons_total_all_sources"], 4)
        self.assertEqual(
            report["unresolved_polygons_without_clut_bpp_compatible_image"], 1
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
