#!/usr/bin/env python3
"""Export only PC room 1002, borrowing loose texture images from 1000/1001/1003.

Geometry and room-local resources come exclusively from 1002. The three donor
rooms are scanned only for HMD/TIM image records; their geometry is never
imported. Donor images are a fallback after every 1002-local source tier. The
V2-style no-atlas resolver/writer is reused; all textures remain individual.

Example (run from the RESPeCt repository root):
  py tools/export_pc_stage_room_1002.py "H:/Games/Resident Evil Survivor/PCDELETE/PSX_DATA/stage" --output "H:/Games/Resident Evil Survivor/extract/stage_export_pc_1002_donors"
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

import export_pc_stage_rooms_v2 as v2
import export_pc_stage_rooms_v3_no_atlas as no_atlas
import pc_stage_shared as shared


TARGET_ROOM = "1002"
DONOR_ROOMS = ("1000", "1001", "1003")


def collect_donor_texture_sources(
    input_root: Path,
) -> tuple[list[shared.TextureSource], dict[str, str], dict]:
    """Read only image payloads from the three explicitly approved donor rooms."""
    discovered = v2.discover_pc_rooms(input_root, stage_filter="10")
    room_map = {
        room_dir.name.upper(): (stage_dir, room_dir)
        for stage_dir, room_dir in discovered
    }
    missing = [room for room in DONOR_ROOMS if room not in room_map]
    if missing:
        raise ValueError(
            "Required donor room folder(s) were not found under STAGE10: "
            + ", ".join(missing)
        )

    texture_sources: list[shared.TextureSource] = []
    source_owner_to_room: dict[str, str] = {}
    room_reports = []
    total_files = 0
    total_images = 0

    for room_code in DONOR_ROOMS:
        _stage_dir, room_dir = room_map[room_code]
        files = v2.room_candidates(room_dir)
        file_reports = []
        room_source_count = 0
        room_image_count = 0

        for path in files:
            relative = path.relative_to(input_root).as_posix()
            try:
                raw = path.read_bytes()
            except OSError as exc:
                file_reports.append({
                    "file": relative,
                    "status": "read_error",
                    "error": str(exc),
                    "image_count": 0,
                    "recognized_as": [],
                })
                continue

            # Same file recognizers as V2: standalone/embedded TIMs and HMD
            # image primitives. No donor HMD is parsed as target geometry.
            sources, record = v2.resource_sources_from_bytes(
                path, input_root, raw, allow_hmd_images=True
            )
            record["file"] = relative
            file_reports.append(record)
            total_files += 1
            for source in sources:
                texture_sources.append(source)
                source_owner_to_room[source.filename] = room_code
                room_source_count += 1
                room_image_count += len(source.images)

        room_reports.append({
            "room": room_code,
            "folder": room_dir.relative_to(input_root).as_posix(),
            "files_scanned": len(files),
            "texture_source_count": room_source_count,
            "image_entry_count": room_image_count,
            "files": file_reports,
        })
        total_images += room_image_count

    if not texture_sources:
        raise ValueError(
            "No HMD/TIM image records were found in donor rooms "
            + ", ".join(DONOR_ROOMS)
        )

    return texture_sources, source_owner_to_room, {
        "target_room": TARGET_ROOM,
        "donor_room_order": list(DONOR_ROOMS),
        "donor_rooms": room_reports,
        "files_read": total_files,
        "texture_source_count": len(texture_sources),
        "image_entry_count": total_images,
    }


def attach_donor_sources(
    room_sources: list[shared.TextureSource],
    donor_sources: list[shared.TextureSource],
) -> list[shared.TextureSource]:
    """Append donor image sources once, keeping room-local sources first."""
    known = {(source.filename, source.kind) for source in room_sources}
    added = []
    for source in donor_sources:
        key = (source.filename, source.kind)
        if key in known:
            continue
        room_sources.append(source)
        added.append(source)
        known.add(key)
    return added


def make_donor_aware_resolver(
    donor_sources: list[shared.TextureSource],
    base_resolver=None,
):
    """Try all 1002-local tiers first; consult donor rooms only as fallback.

    Capture the unwrapped resolver before installing this function as a
    temporary replacement. Looking it up through the module at call time
    would resolve to this wrapper itself and recurse indefinitely.
    """
    base_resolver = base_resolver or no_atlas.resolve_room_textures_no_atlas

    def resolve(models, texture_sources=None, fallback_texture_sources=None):
        room_sources = texture_sources if texture_sources is not None else []

        # Donors are deliberately passed in the fallback tier. This preserves
        # 1002's own geometry-HMD, TIM and HMD-sidecar choices without allowing
        # a coincidental sibling-room CLUT/TPAGE overlap to replace them.
        fallback_sources = list(fallback_texture_sources or [])
        fallback_keys = {
            (source.filename, source.kind) for source in fallback_sources
        }
        for source in donor_sources:
            key = (source.filename, source.kind)
            if key not in fallback_keys:
                fallback_sources.append(source)
                fallback_keys.add(key)

        unresolved = base_resolver(
            models, room_sources, fallback_sources
        )

        # The V2 writer consumes all sources from the local list. Add donor
        # sources only after resolution, so they are exportable without moving
        # them out of the fallback tier during matching.
        attach_donor_sources(room_sources, donor_sources)
        return unresolved
    return resolve


def build_recovery_summary(
    donor_sources: list[shared.TextureSource],
    owner_to_room: dict[str, str],
    decisions: list[dict],
) -> dict:
    selected_by_room = Counter()
    for decision in decisions:
        if decision.get("status") != "loose_image_selected":
            continue
        donor_room = owner_to_room.get(decision.get("selected_owner"))
        if donor_room:
            selected_by_room[donor_room] += 1

    resolved_total = sum(
        1 for item in decisions if item.get("status") == "loose_image_selected"
    )
    unresolved_total = sum(
        1 for item in decisions
        if item.get("status") == "no_clut_depth_compatible_loose_image"
    )
    return {
        "target_room": TARGET_ROOM,
        "donor_rooms": list(DONOR_ROOMS),
        "donor_texture_source_count": len(donor_sources),
        "donor_image_entry_count": sum(
            len(source.images) for source in donor_sources
        ),
        "resolved_polygons_from_donors": dict(
            (room, selected_by_room.get(room, 0)) for room in DONOR_ROOMS
        ),
        "resolved_polygons_total_all_sources": resolved_total,
        "unresolved_polygons_without_clut_bpp_compatible_image": unresolved_total,
        "atlas_creation": "disabled",
        "geometry_scope": "1002 only",
        "texture_source_scope": "1002 local resources plus rooms 1000, 1001 and 1003",
        "resolution_priority": (
            "1002 geometry-HMD images; 1002 local TIM images; 1002 local HMD "
            "sidecars; finally donor HMD/TIM images from rooms 1000, 1001, 1003"
        ),
        "donor_candidate_selection": (
            "among CLUT/BPP-compatible donor images, prefer the candidate covering "
            "the most UV corners; fixed room/file order breaks ties; zero UV "
            "coverage does not reject a compatible image"
        ),
        "uv_policy": (
            "UV bounds do not reject a CLUT/BPP-compatible image; coordinates "
            "remain unbounded for repeat sampling"
        ),
    }


def export_room_1002(
    input_root: Path,
    output_root: Path,
    rotation_x: int = 180,
    face_direction: str = "inward",
) -> dict:
    """Run the specialized 1002 export without modifying any other room."""
    matches = v2.discover_pc_rooms(
        input_root, stage_filter="10", room_filter=TARGET_ROOM
    )
    if len(matches) != 1:
        raise ValueError(
            f"Expected exactly one STAGE10/{TARGET_ROOM} folder; found {len(matches)}"
        )
    stage_dir, room_dir = matches[0]

    target_output = output_root / stage_dir.name / TARGET_ROOM
    if target_output.exists() and any(target_output.iterdir()):
        raise ValueError(
            "Refusing to overwrite existing room output. Choose a fresh --output: "
            + str(output_root)
        )

    donor_sources, owner_to_room, donor_inventory = (
        collect_donor_texture_sources(input_root)
    )

    original_resolver = no_atlas.resolve_room_textures_no_atlas
    no_atlas.resolve_room_textures_no_atlas = make_donor_aware_resolver(
        donor_sources, base_resolver=original_resolver
    )
    try:
        manifest = no_atlas.export_pc_room_no_atlas(
            input_root, stage_dir, room_dir, output_root,
            rotation_x=rotation_x, face_direction=face_direction,
        )
    finally:
        no_atlas.resolve_room_textures_no_atlas = original_resolver

    decisions = list(no_atlas.NO_ATLAS_DECISIONS)
    recovery_summary = build_recovery_summary(
        donor_sources, owner_to_room, decisions
    )
    donor_inventory["selected_polygons_by_donor_room"] = (
        recovery_summary["resolved_polygons_from_donors"]
    )
    donor_inventory["recovery_summary"] = recovery_summary

    room_output = output_root / stage_dir.name / TARGET_ROOM
    donor_report_path = room_output / "ROOM_1002_DONOR_TEXTURE_REPORT.json"
    donor_report_path.write_text(
        json.dumps(donor_inventory, indent=2), encoding="utf-8"
    )

    manifest["room_1002_donor_texture_recovery"] = recovery_summary
    manifest["room_1002_donor_texture_inventory"] = (
        "ROOM_1002_DONOR_TEXTURE_REPORT.json"
    )
    (room_output / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )

    audit_path = room_output / "texture_resolution_audit.json"
    if audit_path.is_file():
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        audit["room_1002_donor_texture_recovery"] = recovery_summary
        audit["room_1002_donor_texture_inventory"] = (
            "ROOM_1002_DONOR_TEXTURE_REPORT.json"
        )
        audit_path.write_text(json.dumps(audit, indent=2), encoding="utf-8")

    output_root.mkdir(parents=True, exist_ok=True)
    root_report = {
        "method": "room 1002 donor-assisted no-atlas export",
        "exported_room": f"{stage_dir.name}/{TARGET_ROOM}",
        "donor_inventory": "ROOM_1002_DONOR_TEXTURE_REPORT.json",
        "recovery_summary": recovery_summary,
    }
    (output_root / "pc_stage_room_1002_donor_report.json").write_text(
        json.dumps(root_report, indent=2), encoding="utf-8"
    )

    print(
        f"[PC-1002-OK] {stage_dir.name}/{TARGET_ROOM}: "
        f"{recovery_summary['resolved_polygons_total_all_sources']} textured "
        f"polygons assigned; "
        f"{sum(recovery_summary['resolved_polygons_from_donors'].values())} "
        f"assigned from donor rooms; "
        f"{recovery_summary['unresolved_polygons_without_clut_bpp_compatible_image']} "
        "without a CLUT/BPP-compatible image"
    )
    print(
        "[PC-1002-DONORS] "
        + ", ".join(
            f"{room}: {recovery_summary['resolved_polygons_from_donors'][room]}"
            for room in DONOR_ROOMS
        )
    )
    return manifest


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "stage_root", type=Path,
        help="PC loose asset root, e.g. PCDELETE/PSX_DATA/stage",
    )
    parser.add_argument(
        "--output", type=Path, default=Path("stage_export_pc_1002_donors"),
        help="Fresh output directory, separate from the general no-atlas export",
    )
    parser.add_argument("--rotation-x", type=int, default=180)
    parser.add_argument(
        "--face-direction", choices=("inward", "outward"), default="inward"
    )
    args = parser.parse_args(argv)

    try:
        root = args.stage_root.resolve()
        args.output.mkdir(parents=True, exist_ok=True)
        export_room_1002(
            root, args.output, args.rotation_x, args.face_direction
        )
        return 0
    except (OSError, ValueError, KeyError, RuntimeError, struct.error) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
