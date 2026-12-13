#!/usr/bin/env python3
"""V3 PC room exporter with one lazy shared VRAM pool per STAGExx.

Geometry is exported room by room. Texture metadata is indexed across the whole
game once, while image payloads and PNGs are materialized only for resources
that actually satisfy a polygon's original UV, TPAGE and CLUT requirements.
"""
from __future__ import annotations

import argparse
import json
import re
import struct
import sys
from pathlib import Path, PurePosixPath
from typing import Optional

import pc_stage_shared as shared
import pc_texture_pool_v3 as texture_pool_v3
import pc_atlas_reuse_v3 as atlas_reuse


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


def partition_stage_texture_resources(
    texture_pool: texture_pool_v3.GameTexturePool,
    stage_dir: Path,
) -> tuple[list[texture_pool_v3.TexturePoolResource], dict[str, list[texture_pool_v3.TexturePoolResource]]]:
    """Separate stage-wide banks from resources owned by individual rooms.

    The complete stage is indexed once, but a sequential export only makes a
    room's banks available to older pending rooms after that room completes
    successfully. Files directly under STAGExx (or under non-room subfolders)
    are treated as stage-wide banks and are available from the beginning.
    """
    stage_relative = stage_dir.resolve().relative_to(
        texture_pool.resource_root
    ).as_posix()
    stage_parts = PurePosixPath(stage_relative).parts
    stage_match = STAGE_RE.fullmatch(stage_dir.name)
    if not stage_match:
        raise ValueError(f"Invalid PC stage directory name: {stage_dir}")
    stage_code = stage_match.group(1).upper()

    stage_shared = []
    room_resources: dict[str, list[texture_pool_v3.TexturePoolResource]] = {}
    for resource in texture_pool.resources:
        resource_parts = PurePosixPath(
            resource.relative_path.replace("\\", "/")
        ).parts
        if resource_parts[:len(stage_parts)] != stage_parts:
            continue

        remainder = resource_parts[len(stage_parts):]
        if not remainder:
            continue

        possible_room = remainder[0].upper()
        if (
            ROOM_RE.fullmatch(possible_room) and
            possible_room[:2] == stage_code
        ):
            room_resources.setdefault(possible_room, []).append(resource)
        else:
            stage_shared.append(resource)

    return stage_shared, room_resources


def pending_texture_records(pool_audit: dict) -> list[dict]:
    """Return stable polygon identities and reasons for all unresolved lookups."""
    pending = []
    for result in pool_audit.get("polygons", []):
        if result.get("status") != "unresolved":
            continue
        pending.append({
            "model": result.get("model"),
            "group_index": result.get("group_index"),
            "group_kind": result.get("group_kind"),
            "polygon_index": result.get("polygon_index"),
            "reason": result.get("reason"),
            "clut_raw": result.get("clut_raw"),
            "tpage_raw": result.get("tpage_raw"),
            "raw_uvs": result.get("raw_uvs"),
        })
    return pending


def persist_backtracking_manifest(
    output_root: Path,
    manifest: dict,
    stage: str,
    room: str,
    attempts: int,
    max_retries: Optional[int],
    history: list[dict],
    stopped_reason: Optional[str] = None,
) -> None:
    """Persist retries without re-exporting room geometry or atlas PNGs."""
    pending = manifest.get("textures", {}).get("pending_polygons", [])
    manifest["texture_backtracking"] = {
        "policy": (
            "each room is exported once with V2; later rooms contribute only "
            "already-written V2 atlas PNGs for unresolved polygons"
        ),
        "retry_attempts": attempts,
        "retry_limit": None,
        "legacy_max_retries_argument_ignored": max_retries,
        "pending_polygon_count": len(pending),
        "stopped_reason": stopped_reason,
        "history": history,
    }
    room_output = output_root / stage / room
    (room_output / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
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


def build_global_texture_audit(
    models: list[shared.HmdModel],
    texture_sources: list[shared.TextureSource],
) -> dict:
    """Compare every textured polygon against every collected room image.

    This is an audit only. It deliberately does not assign polygon materials.
    A match from a sibling geometry HMD may be a coincidental VRAM/CLUT overlap,
    so those matches must never become automatic material bindings.
    """
    image_inventory = []
    source_inventory = []

    for model in models:
        source_inventory.append({
            "source": model.filename,
            "source_kind": "geometry_hmd",
            "image_count": len(model.images),
        })
        for image_entry in model.images:
            image_inventory.append((
                model.filename, "geometry_hmd", image_entry
            ))

    for source in texture_sources:
        source_kind = source.kind.upper()
        source_inventory.append({
            "source": source.filename,
            "source_kind": source.kind,
            "image_count": len(source.images),
        })
        for image_entry in source.images:
            image_inventory.append((
                source.filename, source_kind, image_entry
            ))

    polygon_reports = []
    status_counts = {}
    for model in models:
        for group_index, (group, polygons) in enumerate(model.polygons_by_group):
            for polygon_index, polygon in enumerate(polygons):
                if not getattr(polygon, "textured", True):
                    continue

                clut_x, clut_y = shared.decode_clut_xy(polygon.clut)
                page_x, page_y, depth = shared.decode_tpage(polygon.tpage)
                candidates = []
                candidate_errors = []

                for owner, source_kind, image_entry in image_inventory:
                    try:
                        _owner, image_index, palette_row, normalized_uvs = (
                            shared.resolve_polygon_texture(
                                polygon, [(owner, image_entry)]
                            )
                        )
                    except ValueError as exc:
                        message = str(exc)
                        if message.startswith("Unsupported PS1 texture depth"):
                            candidate_errors.append(message)
                        continue

                    if source_kind == "geometry_hmd":
                        source_role = (
                            "own_geometry_hmd"
                            if owner == model.filename else
                            "sibling_geometry_hmd"
                        )
                    elif source_kind == "TIM":
                        source_role = "room_tim"
                    else:
                        source_role = "room_hmd_sidecar"

                    candidates.append({
                        "source": owner,
                        "source_kind": source_kind,
                        "source_role": source_role,
                        "image_index": image_index,
                        "bpp": image_entry.bpp,
                        "image_rect": [
                            image_entry.x, image_entry.y,
                            image_entry.width, image_entry.h,
                        ],
                        "clut_rect": (
                            [
                                image_entry.clut_x, image_entry.clut_y,
                                image_entry.clut_w, image_entry.clut_h,
                            ]
                            if image_entry.has_clut else None
                        ),
                        "palette_row": palette_row,
                        "pixels_offset": image_entry.pixels_offset,
                        "clut_offset": (
                            image_entry.clut_offset
                            if image_entry.has_clut else None
                        ),
                        "normalized_uvs": [
                            list(uv) for uv in normalized_uvs
                        ],
                    })

                if len(candidates) > 1:
                    status = "ambiguous"
                elif not candidates:
                    status = "none"
                else:
                    status = "unique_" + candidates[0]["source_role"]

                status_counts[status] = status_counts.get(status, 0) + 1
                polygon_reports.append({
                    "model": model.filename,
                    "group_index": group_index,
                    "group_kind": group.kind,
                    "polygon_index": polygon_index,
                    "clut_raw": f"0x{polygon.clut:04X}",
                    "clut_xy": [clut_x, clut_y],
                    "tpage_raw": f"0x{polygon.tpage:04X}",
                    "tpage_decoded": {
                        "page_x": page_x,
                        "page_y": page_y,
                        "depth": depth,
                    },
                    "uvs": [list(uv) for uv in polygon.uvs],
                    "global_status": status,
                    "candidate_count": len(candidates),
                    "candidates": candidates,
                    "diagnostic_errors": sorted(set(candidate_errors)),
                })

    return {
        "schema_version": 1,
        "policy": {
            "mode": "diagnostic_only",
            "description": (
                "All collected room image entries are tested against every "
                "textured polygon. This does not change material assignments."
            ),
            "sibling_geometry_hmd_matches": (
                "reported_only_never_auto_assigned"
            ),
            "geometry_merge": (
                "HMD meshes remain separate OBJ objects; vertices are not welded"
            ),
        },
        "source_inventory": source_inventory,
        "summary": {
            "geometry_hmd_count": len(models),
            "image_source_count": len(source_inventory),
            "image_candidate_count": len(image_inventory),
            "textured_polygon_count": len(polygon_reports),
            "global_status_counts": status_counts,
        },
        "polygons": polygon_reports,
    }


def clear_local_texture_assignments(
    models: list[shared.HmdModel],
) -> None:
    """Match V2: keep the scoped lookup as an audit, then rebuild VRAM pages.

    The local resolver is useful as a diagnostic baseline, but V2 does not
    export its image-relative assignments. It clears them before the pool
    resolves every textured polygon into a full 256x256 VRAM page/CLUT atlas.
    """
    for model in models:
        for _group, polygons in model.polygons_by_group:
            for polygon in polygons:
                polygon.material_owner = None
                polygon.material_index = None
                polygon.palette_row = 0
                polygon.normalized_uvs = ()
                polygon.texture_resolution_error = None
                polygon.texture_resolution_scope = None


def attach_scoped_resolution_to_audit(
    audit: dict,
    models: list[shared.HmdModel],
) -> None:
    """Add the existing safe resolver's result for side-by-side comparison."""
    records = iter(audit["polygons"])
    scoped_resolved = 0
    scoped_unresolved = 0

    for model in models:
        for group_index, (group, polygons) in enumerate(model.polygons_by_group):
            for polygon_index, polygon in enumerate(polygons):
                if not getattr(polygon, "textured", True):
                    continue
                record = next(records)
                record["existing_scoped_resolution"] = {
                    "status": (
                        "resolved" if polygon.material_index is not None
                        else "unresolved"
                    ),
                    "scope": polygon.texture_resolution_scope,
                    "material_owner": polygon.material_owner,
                    "material_index": polygon.material_index,
                    "palette_row": polygon.palette_row,
                    "error": polygon.texture_resolution_error,
                }
                if polygon.material_index is None:
                    scoped_unresolved += 1
                else:
                    scoped_resolved += 1

    audit["summary"]["existing_scoped_resolved"] = scoped_resolved
    audit["summary"]["existing_scoped_unresolved"] = scoped_unresolved




def export_pc_room(
    input_root: Path,
    stage_dir: Path,
    room_dir: Path,
    output_root: Path,
    texture_pool: texture_pool_v3.GameTexturePool,
    rotation_x: int = 180,
    face_direction: str = "inward",
    runtime_state: Optional[dict] = None,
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

    # At this point every room HMD and every recognized room resource has
    # been collected. Audit the complete inventory before writing any OBJ.
    global_texture_audit = build_global_texture_audit(
        mesh_models, local_texture_sources
    )

    # Run the same local resolution order as V2 first:
    # model HMD -> room TIM -> room HMD sidecars.
    # Keep every successful local assignment intact. The stage-shared VRAM
    # pool is strictly a fallback for polygons that remain unresolved.
    legacy_unresolved = shared.resolve_room_textures(
        mesh_models, local_texture_sources
    )
    attach_scoped_resolution_to_audit(global_texture_audit, mesh_models)

    # Match V2 exactly: the local lookup is recorded for audit purposes,
    # then its image-relative assignments are cleared. Every textured polygon
    # must pass through the VRAM pool so it receives a 256x256 page/CLUT atlas.
    clear_local_texture_assignments(mesh_models)
    pool_session, pool_audit = texture_pool.resolve_models(mesh_models)
    audit_by_key = {
        (record["model"], record["group_index"], record["polygon_index"]): record
        for record in global_texture_audit["polygons"]
    }
    for result in pool_audit["polygons"]:
        key = (result["model"], result["group_index"], result["polygon_index"])
        if key in audit_by_key:
            audit_by_key[key]["stage_vram_fallback"] = result

    # V2 exports only the VRAM pages/CLUT atlases built by its pool.
    # Do not pass local image sources through as substitute materials.
    all_texture_sources = pool_session.texture_sources()
    unresolved = [
        polygon
        for model in mesh_models
        for _group, polygons in model.polygons_by_group
        for polygon in polygons
        if getattr(polygon, "textured", True) and
           polygon.texture_resolution_error is not None
    ]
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
        emit_polygon_markers=True,
    )

    room_output = output_root / f"STAGE{stage}" / room
    archived_source_files = archive_room_files(
        input_root, room_dir, room_output, room_files, file_data
    )

    # Usage is metadata, not a filter for preservation: even unrecognized or
    # currently unused room files remain available for later format analysis.
    selected_pool_resource_ids = set(pool_session.selected_resources)
    selected_pool_paths = {
        resource_id.rsplit("|", 1)[0]
        for resource_id in selected_pool_resource_ids
    }
    try:
        input_prefix_in_pool = input_root.resolve().relative_to(
            texture_pool.resource_root
        ).as_posix()
    except ValueError:
        input_prefix_in_pool = ""

    for record in room_resource_inventory:
        relative = record["file"]
        path = input_root / Path(relative)
        owner_prefix = source_key(path, input_root)
        pool_relative = (
            (Path(input_prefix_in_pool) / relative).as_posix()
            if input_prefix_in_pool else relative
        )
        record["used_by_room"] = (
            owner_prefix in used_owners or
            any(owner.startswith(owner_prefix + "__") for owner in used_owners) or
            ("PCVRAM__" + owner_prefix) in used_owners or
            pool_relative in selected_pool_paths
        )
        archived = next(
            (item for item in archived_source_files if item["file"] == relative),
            None,
        )
        if archived:
            record["copied_to"] = archived["copied_to"]

    manifest.update({
        "exporter_version": "3",
        "texture_resolution_audit": {
            "file": "texture_resolution_audit.json",
            "policy": global_texture_audit["policy"],
            "summary": global_texture_audit["summary"],
            "stage_shared_vram_pool": pool_audit["summary"],
        },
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
        "stage_texture_pool": texture_pool.summary(),
        "stage_texture_pool_usage": {
            "selected_resources": sorted(pool_session.selected_resources),
            "diagnostic_placeholder_count": pool_session.placeholder_count,
        },
        "pc_texture_sources_used": [
            {
                "source": source.filename,
                "kind": source.kind,
                "images_in_source": len(source.images),
            }
            for source in all_texture_sources
            if source.filename in used_owners
        ],
        "stage_pool_sources_used": [
            {
                "resource_id": resource.resource_id,
                "source": resource.relative_path,
                "kind": resource.kind,
                "image_records": len(resource.images),
                "size_bytes": resource.size_bytes,
            }
            for resource in texture_pool.resources
            if resource.resource_id in selected_pool_resource_ids
        ],
        "textures": {
            **manifest["textures"],
            "local_resolved_polygon_count": global_texture_audit["summary"]["existing_scoped_resolved"],
            "local_unresolved_polygon_count": len(legacy_unresolved),
            "v2_resolved_polygon_count": pool_audit["summary"]["resolved_polygons"],
            "unresolved_polygon_count": len(unresolved),
            "uv_preserved_polygon_count": pool_audit["summary"]["uv_preserved_polygons"],
            "diagnostic_placeholder_count": pool_session.placeholder_count,
            "pending_polygons": pending_texture_records(pool_audit),
        },
    })
    global_texture_audit["stage_shared_vram_pool"] = pool_audit
    # Stream JSON chunks instead of building a second, enormous string in
    # memory. The pool audit also caps per-polygon candidate samples.
    with (room_output / "texture_resolution_audit.json").open(
        "w", encoding="utf-8"
    ) as audit_file:
        encoder = json.JSONEncoder(indent=2)
        for chunk in encoder.iterencode(global_texture_audit):
            audit_file.write(chunk)
    (room_output / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )

    print(
        f"[PC-V3-OK] {stage}/{room}: {len(mesh_models)} geometry HMD(s), "
        f"{len(room_files)} files scanned, "
        f"{manifest['geometry']['vertices']} vertices, "
        f"{manifest['geometry']['output_triangles']} triangles, "
        f"{manifest['textures']['exported_texture_files']} referenced texture file(s), "
        f"{len(unresolved)} unresolved polygon texture(s), "
        f"{pool_session.placeholder_count} UV-preserving diagnostic placeholder(s)"
    )
    if runtime_state is not None:
        runtime_state.update({
            "models": mesh_models,
            "texture_pool": texture_pool,
            "pool_session": pool_session,
            "pool_audit": pool_audit,
            "room_output": room_output,
        })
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
    parser.add_argument("stage_root", type=Path, help="PC loose asset root")
    parser.add_argument("--stage", help="Optional stage code, e.g. 0D")
    parser.add_argument("--room", help="Optional room code, e.g. 0D00")
    parser.add_argument(
        "--output", type=Path, default=Path("stage_export_pc_v3"),
        help="Separate V3 output root",
    )
    parser.add_argument(
        "--resource-root", type=Path, default=None,
        help="Path root containing the stage tree (default: PCDELETE)",
    )
    parser.add_argument(
        "--max-retries", type=int, default=None,
        help="Deprecated compatibility argument; a pass runs after each room",
    )
    parser.add_argument("--rotation-x", type=int, default=180)
    parser.add_argument("--face-direction", choices=("inward", "outward"), default="inward")
    args = parser.parse_args(argv)

    try:
        root = args.stage_root.resolve()
        rooms = discover_pc_rooms(root, args.stage, args.room)
        resource_root = (
            args.resource_root.resolve()
            if args.resource_root is not None
            else (root.parent.parent if root.parent.name.upper() == "PSX_DATA" else root.parent)
        )
        args.output.mkdir(parents=True, exist_ok=True)

        # A prior room directory is immutable. This exporter does not silently
        # replace completed geometry, atlas PNGs, or partial output from a prior run.
        existing_outputs = [
            args.output / stage_dir.name / room_dir.name.upper()
            for stage_dir, room_dir in rooms
            if (args.output / stage_dir.name / room_dir.name.upper()).is_dir()
            and any((args.output / stage_dir.name / room_dir.name.upper()).iterdir())
        ]
        if existing_outputs:
            raise ValueError(
                "Refusing to rewrite existing V3 room output(s): "
                + ", ".join(str(path) for path in existing_outputs[:8])
                + ". Choose a new --output directory to start a fresh export."
            )

        rooms_by_stage: dict[Path, list[tuple[Path, Path]]] = {}
        for stage_dir, room_dir in rooms:
            rooms_by_stage.setdefault(stage_dir.resolve(), []).append((stage_dir, room_dir))

        stage_summaries = {}
        reports_by_room = {}
        failures = []
        pending_rooms: dict[str, dict] = {}
        atlas_contributions = []
        retry_events = []
        resolved_after_backtracking = []

        for stage_rooms in rooms_by_stage.values():
            stage_dir = stage_rooms[0][0]
            match = STAGE_RE.fullmatch(stage_dir.name)
            if match is None:
                raise ValueError(f"Invalid stage directory: {stage_dir}")
            stage_code = match.group(1).upper()

            print(f"[PC-V3] Indexing V2 texture resources for {stage_dir.name}...")
            indexed_pool = texture_pool_v3.GameTexturePool.build(
                resource_root, scan_root=stage_dir
            )
            indexed_summary = indexed_pool.summary()
            stage_shared, room_resources = partition_stage_texture_resources(
                indexed_pool, stage_dir
            )
            stage_summaries[stage_dir.name] = {
                "indexed_stage": indexed_summary,
                "stage_wide_resource_bank_count": len(stage_shared),
                "room_resource_bank_count": sum(len(v) for v in room_resources.values()),
                "room_resource_banks": {k: len(v) for k, v in sorted(room_resources.items())},
                "atlas_registry_file": f"{stage_dir.name}/atlas_registry.json",
            }

            registry: list[dict] = []
            stage_pending: dict[str, dict] = {}
            pass_count = 0
            atlas_count = 0
            closed_count = 0

            for _stage_dir, room_dir in stage_rooms:
                room = room_dir.name.upper()
                room_key = f"{stage_dir.name}/{room}"
                room_pool = texture_pool_v3.GameTexturePool.from_resources(
                    list(stage_shared) + list(room_resources.get(room, [])),
                    resource_root=resource_root,
                    scan_root=stage_dir,
                )
                runtime = {}
                try:
                    manifest = export_pc_room(
                        root, stage_dir, room_dir, args.output, room_pool,
                        args.rotation_x, args.face_direction, runtime_state=runtime,
                    )
                except (OSError, ValueError, struct.error, KeyError) as exc:
                    failures.append({"stage": stage_dir.name, "room": room, "error": str(exc)})
                    print(f"[PC-SKIP] {stage_dir.name}/{room}: {exc}", file=sys.stderr)
                    continue

                reports_by_room[room_key] = manifest
                pending = list(manifest.get("textures", {}).get("pending_polygons", []))
                history = [{
                    "event": "initial_v2_export",
                    "room_export_count": 1,
                    "pending_polygon_count": len(pending),
                    "resolved_polygon_count": manifest.get("textures", {}).get(
                        "v2_resolved_polygon_count", 0
                    ),
                }]
                state = {
                    "stage": stage_code,
                    "room": room,
                    "manifest": manifest,
                    "runtime": runtime,
                    "pending_polygons": pending,
                    "history": history,
                    "attempts": 0,
                    "stopped_reason": "all_texture_polygons_resolved" if not pending else None,
                    "recovered_polygons": [],
                    "copied_atlas_ids": [],
                    "atlas_reuse_events": [],
                }

                new_atlases = atlas_reuse.register_room_atlases(
                    runtime, stage_code, room, args.output, registry
                )
                atlas_count += len(new_atlases)
                atlas_contributions.append({
                    "stage": stage_dir.name,
                    "room": room,
                    "new_v2_atlas_png_count": len(new_atlases),
                    "stage_registry_count": len(registry),
                })
                registry_file = atlas_reuse.write_registry(
                    args.output, stage_code, registry
                )
                print(
                    f"[PC-V3-ATLAS] {stage_dir.name}/{room}: "
                    f"{len(new_atlases)} new atlas(es); {len(registry)} total"
                )

                # Only rooms containing unresolved polygons enter this ledger.
                if pending:
                    stage_pending[room_key] = state
                    pending_rooms[room_key] = state
                persist_backtracking_manifest(
                    args.output, manifest, stage_dir.name, room, 0, None,
                    history, state["stopped_reason"],
                )

                # Current and earlier pending rooms are checked against the
                # newly grown atlas registry. Completed rooms are removed forever.
                for pending_key in list(stage_pending):
                    item = stage_pending.get(pending_key)
                    if item is None:
                        continue
                    before = len(item["pending_polygons"])
                    item["attempts"] += 1
                    outcome = atlas_reuse.recover_pending_room(item, registry, args.output)
                    after = outcome["pending_after"]
                    pass_count += 1
                    item["history"].append({
                        "event": "reuse_existing_atlas_pngs",
                        "triggered_after_room": room_key,
                        "registry_file": registry_file.relative_to(args.output).as_posix(),
                        "registry_atlas_count": len(registry),
                        "pending_before": before,
                        "pending_after": after,
                        "polygons_resolved": max(0, before - after),
                        "candidate_clut_tests": outcome["candidate_clut_tests"],
                        "ambiguous_polygon_count": outcome["ambiguous_polygon_count"],
                        "new_png_copies": outcome["new_png_copies"],
                    })
                    item["stopped_reason"] = "all_texture_polygons_resolved" if after == 0 else None
                    persist_backtracking_manifest(
                        args.output, item["manifest"], stage_dir.name, item["room"],
                        item["attempts"], None, item["history"], item["stopped_reason"],
                    )
                    reports_by_room[pending_key] = item["manifest"]
                    retry_events.append({
                        "pending_room": pending_key,
                        "triggered_after_room": room_key,
                        "pending_before": before,
                        "pending_after": after,
                        "resolved": max(0, before - after),
                        "candidate_clut_tests": outcome["candidate_clut_tests"],
                        "new_png_copies": outcome["new_png_copies"],
                    })
                    if after == 0:
                        stage_pending.pop(pending_key, None)
                        pending_rooms.pop(pending_key, None)
                        closed_count += 1
                        resolved_after_backtracking.append(pending_key)
                        print(f"[PC-V3-CLOSED] {pending_key}: no pending texture polygons")
                    elif after < before:
                        print(f"[PC-V3-RECOVERED] {pending_key}: {before-after} resolved; {after} pending")

            for key, item in list(stage_pending.items()):
                item["stopped_reason"] = "no_more_new_room_atlases"
                persist_backtracking_manifest(
                    args.output, item["manifest"], stage_dir.name, item["room"],
                    item["attempts"], None, item["history"], item["stopped_reason"],
                )

            stage_summaries[stage_dir.name]["backtracking"] = {
                "room_export_count": len(stage_rooms) - sum(
                    1 for x in failures if x["stage"] == stage_dir.name
                ),
                "atlas_registry_count": len(registry),
                "new_atlas_png_count": atlas_count,
                "pending_room_count": len(stage_pending),
                "pending_polygon_count": sum(len(x["pending_polygons"]) for x in stage_pending.values()),
                "atlas_reuse_pass_count": pass_count,
                "rooms_closed_after_reuse": closed_count,
                "atlas_registry_file": f"{stage_dir.name}/atlas_registry.json",
            }
            del indexed_pool

        pending_report = [
            {
                "stage": f"STAGE{state['stage']}",
                "room": state["room"],
                "atlas_reuse_passes": state["attempts"],
                "pending_polygon_count": len(state["pending_polygons"]),
                "pending_polygons": state["pending_polygons"],
                "stopped_reason": state["stopped_reason"],
                "history": state["history"],
            }
            for _key, state in sorted(pending_rooms.items())
        ]
        report = {
            "source_version": "PC loose files",
            "source_root": str(root),
            "rooms_discovered": len(rooms),
            "rooms_exported": len(reports_by_room),
            "texture_pool_policy": (
                "one V2-complete-resource pool per room, containing stage-wide "
                "banks plus the room's own banks; no sibling room raw-resource merging"
            ),
            "atlas_reuse_policy": (
                "each room exported once; existing resolved V2 atlas PNGs are "
                "tested and copied for pending polygons only; no donor re-export"
            ),
            "texture_backtracking": {
                "mode": "write_once_v2_atlas_png_reuse",
                "resolved_after_backtracking_rooms": resolved_after_backtracking,
                "pending_rooms": pending_report,
                "retry_events": retry_events,
                "room_atlas_contributions": atlas_contributions,
            },
            "stage_texture_pools": stage_summaries,
            "failures": failures,
        }
        (args.output / "pc_stage_scan_report.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        print(f"[PC-V3] Exported {len(reports_by_room)}/{len(rooms)} room(s) to {args.output.resolve()}")
        if pending_report:
            total = sum(x["pending_polygon_count"] for x in pending_report)
            print(f"[PC-V3-PENDING] {total} pending polygon texture(s) remain.")
        if failures:
            print(f"[PC-WARN] {len(failures)} room(s) failed.", file=sys.stderr)
        return 0 if reports_by_room else 2
    except (OSError, ValueError, struct.error, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
