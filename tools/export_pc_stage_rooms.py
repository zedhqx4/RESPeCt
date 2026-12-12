#!/usr/bin/env python3
"""Export Resident Evil Survivor PC loose stage-room HMD assets.

This is deliberately separate from export_stage_rooms.py: it reads the loose
PCDELETE/PSX_DATA/stage/STAGExx/ROOM directory tree and never reads PS1 archives
or the PS1 modfs segment table. It reuses only the shared HMD/TIM parsers and
OBJ/MTL writer from export_stage_rooms.py.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import struct
import sys
from collections import defaultdict
from pathlib import Path
from typing import Optional

import export_stage_rooms as shared


STAGE_RE = re.compile(r"STAGE([0-9A-F]{2})", re.IGNORECASE)
ROOM_RE = re.compile(r"[0-9A-F]{4}", re.IGNORECASE)


def source_key(path: Path, root: Path) -> str:
    """Give each loose file a stable, collision-resistant owner name."""
    relative = path.relative_to(root).as_posix()
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "__", relative)
    return "PC__" + safe


def resource_source(path: Path, root: Path, allow_hmd_images: bool = False
                    ) -> tuple[Optional[shared.TextureSource], dict]:
    """Read a loose file and identify validated TIM or HMD image payloads."""
    relative = path.relative_to(root).as_posix()
    record = {
        "file": relative,
        "size_bytes": 0,
        "recognized_as": None,
        "image_count": 0,
        "status": "not_read",
    }
    try:
        raw = path.read_bytes()
    except OSError as exc:
        record.update(status="read_error", error=str(exc))
        return None, record

    record["size_bytes"] = len(raw)
    try:
        source = shared.discover_texture_source(
            source_key(path, root),
            raw,
            scan_fallback=True,
            allow_hmd_images=allow_hmd_images,
        )
    except (ValueError, struct.error) as exc:
        record.update(status="parse_error", error=str(exc))
        return None, record

    if source is None:
        record["status"] = "no_supported_texture_data"
        return None, record

    record.update(
        status="recognized",
        recognized_as=source.kind,
        image_count=len(source.images),
    )
    return source, record


def stage_shared_candidates(stage_dir: Path) -> list[Path]:
    """Only direct files in STAGExx are stage-shared; never recurse into rooms."""
    candidates = []
    for path in sorted(stage_dir.iterdir(), key=lambda item: item.name.lower()):
        if not path.is_file():
            continue
        suffix = path.suffix.upper()
        has_tim_name = "TIM" in path.name.upper()
        if suffix in (".BIN", ".TIM", ".HMD") or has_tim_name:
            candidates.append(path)
    return candidates


def room_candidates(room_dir: Path) -> list[Path]:
    """All files inside this room are eligible; sibling room folders are excluded."""
    return sorted(
        (path for path in room_dir.rglob("*") if path.is_file()),
        key=lambda item: item.as_posix().lower(),
    )


def export_pc_room(
    input_root: Path,
    stage_dir: Path,
    room_dir: Path,
    output_root: Path,
    rotation_x: int = 180,
    face_direction: str = "inward",
) -> dict:
    stage_match = STAGE_RE.fullmatch(stage_dir.name)
    if not stage_match:
        raise ValueError(f"Invalid PC stage directory name: {stage_dir}")
    stage = stage_match.group(1).upper()
    room = room_dir.name.upper()
    if not ROOM_RE.fullmatch(room):
        raise ValueError(f"Invalid PC room directory name: {room_dir}")

    mesh_models = []
    local_texture_sources: list[shared.TextureSource] = []
    stage_texture_sources: list[shared.TextureSource] = []
    hmd_inventory = []
    room_resource_inventory = []
    stage_resource_inventory = []

    room_files = room_candidates(room_dir)
    hmd_files = [path for path in room_files if path.suffix.upper() == ".HMD"]

    # Every HMD in the room folder is examined, not just ROOM_A/ROOM_B.
    # An HMD may be geometry, an image-only sidecar, or both.
    for path in hmd_files:
        relative = path.relative_to(input_root).as_posix()
        try:
            raw = path.read_bytes()
        except OSError as exc:
            hmd_inventory.append({
                "file": relative, "role": "read_error", "error": str(exc),
            })
            continue

        owner = source_key(path, input_root)
        try:
            model = shared.parse_hmd(owner, raw)
        except (ValueError, struct.error) as exc:
            model = None
            parse_error = str(exc)
        else:
            parse_error = None

        if model is not None and model.groups:
            mesh_models.append(model)
            hmd_inventory.append({
                "file": relative,
                "role": "geometry_hmd",
                "vertices": len(model.vertices),
                "primitive_groups": len(model.groups),
                "polygons": sum(group.count for group in model.groups),
                "embedded_images": len(model.images),
            })
            continue

        # Some auxiliary HMDs do not have a room mesh directory but still
        # contain PS1 image primitives used by the room's polygons.
        images = shared.parse_hmd_images(raw)
        if images:
            local_texture_sources.append(shared.TextureSource(
                owner, "HMD images", raw, images
            ))
            hmd_inventory.append({
                "file": relative,
                "role": "image_only_hmd",
                "embedded_images": len(images),
                "geometry_parse_error": parse_error,
            })
        else:
            hmd_inventory.append({
                "file": relative,
                "role": "not_exported",
                "embedded_images": 0,
                "geometry_parse_error": parse_error,
            })

    # Scan all non-HMD files in this room folder. This is intentionally local:
    # the PC room folder is the authoritative candidate set for this room.
    for path in room_files:
        if path.suffix.upper() == ".HMD":
            continue
        source, record = resource_source(path, input_root, allow_hmd_images=False)
        room_resource_inventory.append(record)
        if source is not None:
            local_texture_sources.append(source)

    # Stage-level files are fallback candidates shared only by rooms in this
    # same STAGExx folder. They are not copied unless a room polygon uses them.
    for path in stage_shared_candidates(stage_dir):
        source, record = resource_source(path, input_root,
                                         allow_hmd_images=path.suffix.upper() == ".HMD")
        stage_resource_inventory.append(record)
        if source is not None:
            stage_texture_sources.append(source)

    if not mesh_models:
        raise ValueError(
            f"{stage}/{room}: no HMD containing supported room geometry was found; "
            f"inspect hmd_inventory in the PC scan report"
        )

    unresolved = shared.resolve_room_textures(
        mesh_models, local_texture_sources, stage_texture_sources
    )
    all_texture_sources = local_texture_sources + stage_texture_sources
    used_owners = {
        polygon.material_owner
        for model in mesh_models
        for _group, polygons in model.polygons_by_group
        for polygon in polygons
        if polygon.material_index is not None
    }

    # Use the shared OBJ/MTL writer so the output structure and diagnostic
    # CLUT/TPAGE materials are identical to the PS1 export. It exports only
    # image entries/palette rows referenced by the polygons.
    manifest = shared.export_room(
        room, stage, mesh_models, output_root,
        rotation_x, face_direction, all_texture_sources,
    )

    room_output = output_root / f"STAGE{stage}" / room
    raw_hmd_dir = room_output / "raw_hmd"
    for path in hmd_files:
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        relative = path.relative_to(room_dir)
        destination = raw_hmd_dir / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(raw)

    used_room_records = []
    for record in room_resource_inventory:
        used = any(
            source_key(path, input_root) in used_owners
            for path in room_files
            if path.relative_to(input_root).as_posix() == record["file"]
        )
        record["used_by_room"] = used
        if used:
            used_room_records.append(record)

    used_stage_records = []
    for record in stage_resource_inventory:
        used = any(
            source_key(path, input_root) in used_owners
            for path in stage_shared_candidates(stage_dir)
            if path.relative_to(input_root).as_posix() == record["file"]
        )
        record["used_by_room"] = used
        if used:
            used_stage_records.append(record)

    raw_resources_dir = room_output / "raw_resources"
    for group_name, records, candidate_paths in (
        ("room", used_room_records, room_files),
        ("stage_shared", used_stage_records, stage_shared_candidates(stage_dir)),
    ):
        record_names = {record["file"] for record in records}
        for path in candidate_paths:
            relative = path.relative_to(input_root).as_posix()
            if relative not in record_names:
                continue
            destination = raw_resources_dir / group_name / path.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)

    manifest.update({
        "source_version": "PC loose files",
        "source_root": str(input_root.resolve()),
        "source_stage_directory": stage_dir.relative_to(input_root).as_posix(),
        "source_room_directory": room_dir.relative_to(input_root).as_posix(),
        "source_models": [
            {
                "file": model.filename,
                "vertices": len(model.vertices),
                "primitive_groups": [
                    {"kind": group.kind, "count": group.count, "stride": group.stride}
                    for group in model.groups
                ],
                "unsupported_groups": model.unsupported_groups,
                "embedded_images": len(model.images),
            }
            for model in mesh_models
        ],
        "pc_hmd_inventory": hmd_inventory,
        "pc_room_resources": room_resource_inventory,
        "pc_stage_shared_resources": stage_resource_inventory,
        "pc_texture_sources_used": [
            {
                "source": source.filename,
                "kind": source.kind,
                "images_in_source": len(source.images),
            }
            for source in all_texture_sources
            if source.filename in used_owners
        ],
        "textures": {
            **manifest["textures"],
            "unresolved_polygon_count": len(unresolved),
        },
    })
    (room_output / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )

    print(
        f"[PC-OK] {stage}/{room}: {len(mesh_models)} geometry HMD(s), "
        f"{manifest['geometry']['vertices']} vertices, "
        f"{manifest['geometry']['output_triangles']} triangles, "
        f"{manifest['textures']['exported_texture_files']} referenced texture file(s), "
        f"{len(unresolved)} unresolved polygon texture(s)"
    )
    return manifest


def discover_pc_rooms(
    input_root: Path,
    stage_filter: Optional[str] = None,
    room_filter: Optional[str] = None,
) -> list[tuple[Path, Path]]:
    root = input_root.resolve()
    if not root.is_dir():
        raise ValueError(f"PC stage root is not a directory: {root}")

    normalized_stage = None
    if stage_filter:
        normalized_stage = stage_filter.upper().removeprefix("STAGE")
        if not re.fullmatch(r"[0-9A-F]{2}", normalized_stage):
            raise ValueError(f"Invalid stage filter: {stage_filter}")

    normalized_room = room_filter.upper() if room_filter else None
    if normalized_room and not ROOM_RE.fullmatch(normalized_room):
        raise ValueError(f"Invalid room filter: {room_filter}")
    if normalized_room:
        room_stage = normalized_room[:2]
        if normalized_stage and normalized_stage != room_stage:
            raise ValueError(
                f"Room {normalized_room} does not belong to requested stage {normalized_stage}"
            )
        normalized_stage = room_stage

    rooms = []
    for stage_dir in sorted(root.iterdir(), key=lambda item: item.name.lower()):
        match = STAGE_RE.fullmatch(stage_dir.name)
        if not stage_dir.is_dir() or not match:
            continue
        stage = match.group(1).upper()
        if normalized_stage and stage != normalized_stage:
            continue
        for room_dir in sorted(stage_dir.iterdir(), key=lambda item: item.name.lower()):
            if not room_dir.is_dir() or not ROOM_RE.fullmatch(room_dir.name):
                continue
            if normalized_room and room_dir.name.upper() != normalized_room:
                continue
            if room_dir.name[:2].upper() != stage:
                continue
            rooms.append((stage_dir, room_dir))

    if not rooms:
        raise ValueError("No PC stage-room folders matched the requested filters")
    return rooms


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "stage_root", type=Path,
        help="PC loose asset root, e.g. PCDELETE/PSX_DATA/stage",
    )
    parser.add_argument("--stage", help="Optional stage code, e.g. 0D or STAGE0D")
    parser.add_argument("--room", help="Optional room code, e.g. 0D00")
    parser.add_argument(
        "--output", type=Path, default=Path("stage_export_pc"),
        help="Output root (default: ./stage_export_pc; separate from PS1 output)",
    )
    parser.add_argument("--rotation-x", type=int, default=180)
    parser.add_argument(
        "--face-direction", choices=("inward", "outward"), default="inward"
    )
    args = parser.parse_args(argv)

    try:
        root = args.stage_root.resolve()
        rooms = discover_pc_rooms(root, args.stage, args.room)
        args.output.mkdir(parents=True, exist_ok=True)
        reports = []
        failures = []
        for stage_dir, room_dir in rooms:
            try:
                reports.append(export_pc_room(
                    root, stage_dir, room_dir, args.output,
                    args.rotation_x, args.face_direction,
                ))
            except (OSError, ValueError, struct.error) as exc:
                failures.append({
                    "stage": stage_dir.name,
                    "room": room_dir.name,
                    "error": str(exc),
                })
                print(f"[PC-SKIP] {stage_dir.name}/{room_dir.name}: {exc}",
                      file=sys.stderr)

        report = {
            "source_version": "PC loose files",
            "source_root": str(root),
            "rooms_discovered": len(rooms),
            "rooms_exported": len(reports),
            "failures": failures,
        }
        (args.output / "pc_stage_scan_report.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        print(
            f"[PC] Exported {len(reports)}/{len(rooms)} room(s) to "
            f"{args.output.resolve()}"
        )
        if failures:
            print(f"[PC-WARN] {len(failures)} room(s) failed; see "
                  f"{(args.output / 'pc_stage_scan_report.json').resolve()}",
                  file=sys.stderr)
        return 0 if reports else 2
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
