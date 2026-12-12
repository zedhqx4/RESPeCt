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

import pc_stage_shared as shared


STAGE_RE = re.compile(r"STAGE([0-9A-F]{2})", re.IGNORECASE)
ROOM_RE = re.compile(r"[0-9A-F]{4}", re.IGNORECASE)


def source_key(path: Path, root: Path) -> str:
    """Give each loose file a stable, collision-resistant owner name."""
    relative = path.relative_to(root).as_posix()
    # Keep dots out of the owner token because the shared OBJ writer uses
    # Path(owner).stem to name texture folders; dots here could collapse
    # distinct sources such as file.HMD and file.HMD__TIM into one folder.
    safe = re.sub(r"[^A-Za-z0-9_-]+", "__", relative)
    return "PC__" + safe


def resource_sources_from_bytes(
    path: Path,
    root: Path,
    raw: bytes,
    allow_hmd_images: bool = True,
) -> tuple[list[shared.TextureSource], dict]:
    """Extract every recognized texture payload from one file, whatever its extension."""
    relative = path.relative_to(root).as_posix()
    owner = source_key(path, root)
    record = {
        "file": relative,
        "size_bytes": len(raw),
        "status": "scanned",
        "tim_images": 0,
        "hmd_images": 0,
        "recognized_as": [],
    }
    sources: list[shared.TextureSource] = []

    try:
        tim_images = shared.parse_tim_container(raw, scan_fallback=True)
    except (ValueError, struct.error) as exc:
        tim_images = []
        record.setdefault("parse_warnings", []).append(f"TIM: {exc}")
    if tim_images:
        sources.append(shared.TextureSource(
            owner + "__TIM", "TIM", raw, tim_images
        ))
        record["tim_images"] = len(tim_images)
        record["recognized_as"].append("TIM")

    if allow_hmd_images:
        try:
            hmd_images = shared.parse_hmd_images(raw)
        except (ValueError, struct.error) as exc:
            hmd_images = []
            record.setdefault("parse_warnings", []).append(f"HMD images: {exc}")
        if hmd_images:
            sources.append(shared.TextureSource(
                owner + "__HMD_IMAGES", "HMD images", raw, hmd_images
            ))
            record["hmd_images"] = len(hmd_images)
            record["recognized_as"].append("HMD images")

    if sources:
        record["status"] = "recognized"
    else:
        record["status"] = "no_supported_texture_data"
    record["image_count"] = sum(len(source.images) for source in sources)
    return sources, record



def room_candidates(room_dir: Path) -> list[Path]:
    """All files inside this room are eligible; sibling room folders are excluded."""
    return sorted(
        (path for path in room_dir.rglob("*") if path.is_file()),
        key=lambda item: item.as_posix().lower(),
    )


def archive_room_files(
    input_root: Path,
    room_dir: Path,
    room_output: Path,
    room_files: list[Path],
    file_data: dict[Path, bytes],
) -> list[dict]:
    """Preserve every readable source file, not only files that supplied textures.

    HMDs go to raw_hmd; every other file (BIN, DAT, TIM, PAK, extensionless,
    and nested resources) goes to raw_resources/room with its relative path.
    """
    archived = []
    for path in room_files:
        if path not in file_data:
            continue
        relative = path.relative_to(room_dir)
        if path.suffix.upper() == ".HMD":
            destination = room_output / "raw_hmd" / relative
        else:
            destination = room_output / "raw_resources" / "room" / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(file_data[path])
        archived.append({
            "file": path.relative_to(input_root).as_posix(),
            "copied_to": destination.relative_to(room_output).as_posix(),
            "size_bytes": len(file_data[path]),
            "category": "hmd" if path.suffix.upper() == ".HMD" else "room_resource",
        })
    return archived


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
    hmd_inventory = []
    room_resource_inventory = []

    # This room directory and all its descendants are the complete search
    # domain. Do not import siblings or files from the parent STAGExx folder.
    room_files = room_candidates(room_dir)
    file_data: dict[Path, bytes] = {}
    unreadable_files = set()
    for path in room_files:
        try:
            file_data[path] = path.read_bytes()
        except OSError as exc:
            unreadable_files.add(path)
            room_resource_inventory.append({
                "file": path.relative_to(input_root).as_posix(),
                "size_bytes": 0,
                "status": "read_error",
                "error": str(exc),
                "tim_images": 0,
                "hmd_images": 0,
                "image_count": 0,
                "recognized_as": [],
            })

    hmd_files = [path for path in room_files if path.suffix.upper() == ".HMD"]
    geometry_hmd_paths = set()
    geometry_models_by_path = {}

    # Parse every HMD in this room. Any HMD with supported primitive groups is
    # exported as a mesh; image-only HMDs contribute their image primitives.
    for path in hmd_files:
        if path not in file_data:
            hmd_inventory.append({
                "file": path.relative_to(input_root).as_posix(),
                "role": "read_error",
            })
            continue
        raw = file_data[path]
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
            geometry_hmd_paths.add(path)
            geometry_models_by_path[path] = model
            hmd_inventory.append({
                "file": path.relative_to(input_root).as_posix(),
                "role": "geometry_hmd",
                "vertices": len(model.vertices),
                "primitive_groups": len(model.groups),
                "polygons": sum(group.count for group in model.groups),
                "embedded_images": len(model.images),
            })
        else:
            hmd_inventory.append({
                "file": path.relative_to(input_root).as_posix(),
                "role": "image_or_resource_hmd",
                "embedded_images": 0,
                "geometry_parse_error": parse_error,
            })

    # Scan the bytes of EVERY file in the room directory, including HMD,
    # BIN, DAT, TIM, extensionless and nested files. For geometry HMDs, their
    # parsed model already owns their HMD image entries, so avoid duplicate
    # HMD-image catalog entries but still look for standalone TIM blocks.
    for path in room_files:
        if path in unreadable_files:
            continue
        raw = file_data[path]
        owner = source_key(path, input_root)
        is_geometry_hmd = path in geometry_hmd_paths
        sources, record = resource_sources_from_bytes(
            path, input_root, raw,
            allow_hmd_images=not is_geometry_hmd,
        )
        if is_geometry_hmd:
            geometry_model = geometry_models_by_path[path]
            record["hmd_images"] = len(geometry_model.images)
            if geometry_model.images:
                record["recognized_as"].append("HMD embedded images")
            record["recognized_as"].append("HMD geometry")
            record["image_count"] += len(geometry_model.images)
            record["status"] = (
                "geometry_hmd_with_embedded_images_and_tim"
                if geometry_model.images and record["tim_images"] else
                "geometry_hmd_with_embedded_images"
                if geometry_model.images else
                "geometry_hmd_with_additional_tim"
                if record["tim_images"] else
                "geometry_hmd"
            )
        room_resource_inventory.append(record)
        local_texture_sources.extend(sources)

        if path.suffix.upper() == ".HMD" and path not in geometry_hmd_paths:
            for hmd_record in hmd_inventory:
                if hmd_record["file"] == path.relative_to(input_root).as_posix():
                    hmd_record["embedded_images"] = record["hmd_images"]
                    if record["hmd_images"]:
                        hmd_record["role"] = "image_only_hmd"
                    elif record["tim_images"]:
                        hmd_record["role"] = "tim_texture_hmd"
                    else:
                        hmd_record["role"] = "not_exported"
                    break

        # Avoid a second copy of the image primitives already attached to a
        # parsed geometry HMD. Its model.images are already in the shared catalog.
        if is_geometry_hmd and sources:
            local_texture_sources[:] = [
                source for source in local_texture_sources
                if source.filename not in (owner + "__HMD_IMAGES",)
            ]

    if not mesh_models:
        raise ValueError(
            f"{stage}/{room}: no HMD containing supported room geometry was found; "
            f"inspect pc_hmd_inventory in the room report"
        )

    unresolved = shared.resolve_room_textures(mesh_models, local_texture_sources)
    all_texture_sources = local_texture_sources
    used_owners = {
        polygon.material_owner
        for model in mesh_models
        for _group, polygons in model.polygons_by_group
        for polygon in polygons
        if polygon.material_index is not None
    }

    # Use the shared OBJ/MTL writer. It emits only image entries and palette
    # rows referenced by polygons in this room.
    manifest = shared.export_room(
        room, stage, mesh_models, output_root,
        rotation_x, face_direction, all_texture_sources,
    )

    room_output = output_root / f"STAGE{stage}" / room
    archived_source_files = archive_room_files(
        input_root, room_dir, room_output, room_files, file_data
    )

    # Usage is metadata, not a filter for preservation: even unrecognized or
    # currently unused room files remain available for later format analysis.
    for record in room_resource_inventory:
        relative = record["file"]
        path = input_root / Path(relative)
        owner_prefix = source_key(path, input_root)
        record["used_by_room"] = (
            owner_prefix in used_owners or
            any(owner.startswith(owner_prefix + "__") for owner in used_owners)
        )
        archived = next(
            (item for item in archived_source_files if item["file"] == relative),
            None,
        )
        if archived:
            record["copied_to"] = archived["copied_to"]

    manifest.update({
        "source_version": "PC loose files",
        "source_root": str(input_root.resolve()),
        "source_stage_directory": stage_dir.relative_to(input_root).as_posix(),
        "source_room_directory": room_dir.relative_to(input_root).as_posix(),
        "source_file_count": len(room_files),
        "source_files_archived": archived_source_files,
        "source_files_archived_count": len(archived_source_files),
        "source_files_scanned": [
            {
                "file": record["file"],
                "size_bytes": record.get("size_bytes", 0),
                "status": record["status"],
                "tim_images": record.get("tim_images", 0),
                "hmd_images": record.get("hmd_images", 0),
                "recognized_as": record.get("recognized_as", []),
                "used_by_room": record.get("used_by_room", False),
                "copied_to": record.get("copied_to"),
                **({"error": record["error"]} if "error" in record else {}),
            }
            for record in room_resource_inventory
        ],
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
        f"{len(room_files)} files scanned, "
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
