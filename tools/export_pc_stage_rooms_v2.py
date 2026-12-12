#!/usr/bin/env python3
"""V2 exporter for Resident Evil Survivor PC loose stage-room HMD assets.

This is an independent copy of the stable PC exporter. It gathers all room
geometry and resource inventories before running a diagnostic room-wide texture
candidate audit. Cross-geometry-HMD matches are diagnostic only; the existing
source-scoped resolver remains responsible for production OBJ materials.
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
from dataclasses import dataclass
from typing import Optional

import pc_stage_shared as shared


STAGE_RE = re.compile(r"STAGE([0-9A-F]{2})", re.IGNORECASE)
ROOM_RE = re.compile(r"[0-9A-F]{4}", re.IGNORECASE)

# Confirmed shared texture dependency reported for the PC release.
# The donor room supplies texture uploads only; its geometry is never imported.
DEFAULT_SHARED_TEXTURE_ROOM_LINKS = {
    ("10", "1002"): ("1001",),
}


@dataclass
class TextureUploadSource:
    filename: str
    kind: str
    raw: bytes
    images: list[shared.ImageEntry]


def collect_room_texture_uploads(
    input_root: Path,
    stage_dir: Path,
    room_code: str,
) -> tuple[list[TextureUploadSource], list[dict]]:
    """Collect texture-only uploads from one explicitly linked donor room."""
    donor_dir = stage_dir / room_code
    if not donor_dir.is_dir():
        return [], [{
            "room": room_code,
            "status": "missing_room_directory",
            "sources": [],
        }]

    uploads: list[TextureUploadSource] = []
    inventory = []
    for path in room_candidates(donor_dir):
        try:
            raw = path.read_bytes()
        except OSError as exc:
            inventory.append({
                "file": path.relative_to(input_root).as_posix(),
                "status": "read_error",
                "error": str(exc),
                "image_count": 0,
            })
            continue

        owner = source_key(path, input_root)
        recognized = []
        image_count = 0

        if path.suffix.upper() == ".HMD":
            try:
                hmd_images = shared.parse_hmd_images(raw)
            except (ValueError, struct.error) as exc:
                hmd_images = []
                hmd_error = str(exc)
            else:
                hmd_error = None
            if hmd_images:
                uploads.append(TextureUploadSource(
                    owner + "__HMD_IMAGES", "HMD images", raw, hmd_images
                ))
                recognized.append("HMD images")
                image_count += len(hmd_images)

        try:
            tim_images = shared.parse_tim_container(raw, scan_fallback=True)
        except (ValueError, struct.error) as exc:
            tim_images = []
            tim_error = str(exc)
        else:
            tim_error = None
        if tim_images:
            uploads.append(TextureUploadSource(
                owner + "__TIM", "TIM", raw, tim_images
            ))
            recognized.append("TIM")
            image_count += len(tim_images)

        record = {
            "file": path.relative_to(input_root).as_posix(),
            "status": "recognized" if recognized else "no_supported_texture_data",
            "recognized_as": recognized,
            "image_count": image_count,
        }
        if hmd_error:
            record["hmd_parse_warning"] = hmd_error
        if tim_error:
            record["tim_parse_warning"] = tim_error
        inventory.append(record)

    return uploads, [{
        "room": room_code,
        "status": "scanned",
        "source_file_count": len(inventory),
        "image_upload_count": sum(len(source.images) for source in uploads),
        "sources": inventory,
    }]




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




def reconstruct_hmd_vram_pages(
    models: list[shared.HmdModel],
    shared_texture_uploads: Optional[list[TextureUploadSource]] = None,
) -> tuple[list[shared.TextureSource], dict]:
    """Build one independent PS1 VRAM image per geometry HMD.

    HMD image records are VRAM upload regions, not necessarily standalone
    textures. Reconstruct the 16-bit VRAM word plane first, then resolve each
    polygon's TPAGE/UV against that plane and its independent CLUT address.
    Geometry HMDs never share this memory bank.
    """
    shared_texture_uploads = shared_texture_uploads or []
    virtual_sources: list[shared.TextureSource] = []
    polygon_results = []
    model_reports = []
    status_counts: dict[str, int] = {}

    for model in models:
        # A PS1 VRAM word is 16 bits. Keep row storage byte-addressable so the
        # original little-endian payloads can be copied without color loss.
        vram = [bytearray(1024 * 2) for _ in range(512)]
        # 0=unwritten, 1=valid, 2=conflicting shared-room uploads.
        written = [bytearray(1024) for _ in range(512)]
        primary_written = [bytearray(1024) for _ in range(512)]
        overlap_word_writes = 0
        pixel_upload_count = 0
        clut_upload_count = 0
        shared_upload_count = 0
        shared_pixel_words_filled = 0
        shared_conflicting_words = 0
        shared_sources_used = set()

        def upload_block(
            upload_raw: bytes,
            x: int, y: int, width_words: int, height: int,
            data_offset: int, label: str,
            is_primary: bool,
            source_name: Optional[str] = None,
        ) -> None:
            nonlocal overlap_word_writes
            nonlocal shared_pixel_words_filled, shared_conflicting_words
            if (x < 0 or y < 0 or width_words <= 0 or height <= 0 or
                    x + width_words > 1024 or y + height > 512):
                raise ValueError(
                    f"{model.filename}: invalid {label} VRAM rectangle "
                    f"({x},{y},{width_words},{height})"
                )
            byte_count = width_words * height * 2
            end = data_offset + byte_count
            if data_offset < 0 or end > len(upload_raw):
                raise ValueError(
                    f"{model.filename}: truncated {label} payload "
                    f"at 0x{data_offset:X} ({byte_count} bytes)"
                )

            for row_index in range(height):
                dest_y = y + row_index
                dest_x = x
                row_size = width_words * 2
                src_start = data_offset + row_index * row_size
                dst_start = dest_x * 2

                if is_primary:
                    overlap_word_writes += sum(
                        1 for value in
                        written[dest_y][dest_x:dest_x + width_words]
                        if value != 0
                    )
                    vram[dest_y][dst_start:dst_start + row_size] = (
                        upload_raw[src_start:src_start + row_size]
                    )
                    written[dest_y][dest_x:dest_x + width_words] = (
                        b"\\x01" * width_words
                    )
                    primary_written[dest_y][dest_x:dest_x + width_words] = (
                        b"\\x01" * width_words
                    )
                    continue

                for word_index in range(width_words):
                    target_x = dest_x + word_index
                    source_at = src_start + word_index * 2
                    target_at = (target_x * 2)
                    state = written[dest_y][target_x]
                    if primary_written[dest_y][target_x]:
                        # A room's own HMD data always has priority.
                        continue
                    incoming = upload_raw[source_at:source_at + 2]
                    if state == 0:
                        vram[dest_y][target_at:target_at + 2] = incoming
                        written[dest_y][target_x] = 1
                        shared_pixel_words_filled += 1
                        if source_name:
                            shared_sources_used.add(source_name)
                    elif state == 1:
                        existing = vram[dest_y][target_at:target_at + 2]
                        if existing != incoming:
                            # Two linked donor resources disagree. Do not pick
                            # one arbitrarily; mark this word unavailable.
                            written[dest_y][target_x] = 2
                            shared_conflicting_words += 1
                    # state==2 is already contested; keep it unresolved.

        # Load the target HMD first. These uploads take precedence over donors.
        for image in model.images:
            upload_block(
                model.raw, image.x, image.y, image.w_words, image.h,
                image.pixels_offset, f"image {image.index} pixels",
                True,
            )
            pixel_upload_count += 1
            if image.has_clut:
                upload_block(
                    model.raw, image.clut_x, image.clut_y,
                    image.clut_w, image.clut_h,
                    image.clut_offset, f"image {image.index} CLUT",
                    True,
                )
                clut_upload_count += 1

        # Explicitly linked room resources fill holes only. They cannot
        # overwrite target-HMD words; donor conflicts remain unresolved.
        for donor in shared_texture_uploads:
            for image in donor.images:
                upload_block(
                    donor.raw, image.x, image.y, image.w_words, image.h,
                    image.pixels_offset,
                    f"{donor.filename} image {image.index} pixels",
                    False, donor.filename,
                )
                shared_upload_count += 1
                if image.has_clut:
                    upload_block(
                        donor.raw, image.clut_x, image.clut_y,
                        image.clut_w, image.clut_h,
                        image.clut_offset,
                        f"{donor.filename} image {image.index} CLUT",
                        False, donor.filename,
                    )
                    shared_upload_count += 1

        source_name = "PCVRAM__" + model.filename
        source_data = bytearray()
        virtual_entries: list[shared.ImageEntry] = []
        entry_by_key = {}
        model_polygon_results = []

        for group_index, (group, polygons) in enumerate(model.polygons_by_group):
            for polygon_index, polygon in enumerate(polygons):
                if not getattr(polygon, "textured", True):
                    continue

                clut_x, clut_y = shared.decode_clut_xy(polygon.clut)
                page_x, page_y, depth = shared.decode_tpage(polygon.tpage)
                ppw_by_depth = {0: 4, 1: 2, 2: 1}
                palette_width_by_depth = {0: 16, 1: 256}
                result = {
                    "model": model.filename,
                    "group_index": group_index,
                    "group_kind": group.kind,
                    "polygon_index": polygon_index,
                    "status": "unresolved",
                    "source_hmd": model.filename,
                    "clut": [clut_x, clut_y],
                    "tpage": {
                        "raw": f"0x{polygon.tpage:04X}",
                        "page_x": page_x,
                        "page_y": page_y,
                        "depth": depth,
                    },
                    "uvs": [list(uv) for uv in polygon.uvs],
                    "missing_pixel_words_in_uv_bounds": None,
                    "missing_palette_words": 0,
                    "reason": None,
                }

                if depth not in ppw_by_depth:
                    result["reason"] = f"unsupported_texture_depth_{depth}"
                elif page_x + 64 > 1024 or page_y + 256 > 512:
                    result["reason"] = "tpage_outside_vram"
                else:
                    pixels_per_word = ppw_by_depth[depth]
                    page_width = 64 * pixels_per_word
                    invalid_uvs = [
                        list(uv) for uv in polygon.uvs
                        if not (0 <= uv[0] < page_width and 0 <= uv[1] < 256)
                    ]
                    result["page"] = {
                        "x_words": page_x,
                        "y": page_y,
                        "width_texels": page_width,
                        "height_texels": 256,
                    }
                    if invalid_uvs:
                        result["reason"] = "uv_outside_tpage"
                        result["out_of_page_uvs"] = invalid_uvs
                    elif not polygon.uvs:
                        result["reason"] = "polygon_has_no_uvs"
                    else:
                        word_coords = [
                            (page_x + (u // pixels_per_word), page_y + v)
                            for u, v in polygon.uvs
                        ]
                        min_word_x = min(x for x, _y in word_coords)
                        max_word_x = max(x for x, _y in word_coords)
                        min_y = min(y for _x, y in word_coords)
                        max_y = max(y for _x, y in word_coords)

                        missing_bounds = 0
                        conflicting_bounds = 0
                        for y in range(min_y, max_y + 1):
                            values = written[y][min_word_x:max_word_x + 1]
                            missing_bounds += sum(1 for value in values if value == 0)
                            conflicting_bounds += sum(1 for value in values if value == 2)
                        result["missing_pixel_words_in_uv_bounds"] = missing_bounds
                        result["conflicting_pixel_words_in_uv_bounds"] = conflicting_bounds
                        palette_width = palette_width_by_depth.get(depth)
                        missing_palette = 0
                        if palette_width is not None:
                            if clut_x + palette_width > 1024 or clut_y >= 512:
                                missing_palette = palette_width
                            else:
                                palette_states = written[clut_y][clut_x:clut_x + palette_width]
                                missing_palette = sum(1 for value in palette_states if value == 0)
                                conflicting_palette = sum(1 for value in palette_states if value == 2)
                        else:
                            conflicting_palette = 0
                        result["missing_palette_words"] = missing_palette
                        result["conflicting_palette_words"] = conflicting_palette

                        if conflicting_bounds:
                            result["reason"] = "pixel_vram_has_conflicting_shared_uploads"
                        elif conflicting_palette:
                            result["reason"] = "clut_vram_has_conflicting_shared_uploads"
                        elif missing_bounds:
                            result["reason"] = "pixel_vram_has_unwritten_words_in_uv_bounds"
                        elif missing_palette:
                            result["reason"] = "clut_vram_has_unwritten_words"
                        else:
                            key = (page_x, page_y, depth, clut_x, clut_y)
                            entry = entry_by_key.get(key)
                            if entry is None:
                                pixels_offset = len(source_data)
                                for y in range(page_y, page_y + 256):
                                    start = page_x * 2
                                    end = (page_x + 64) * 2
                                    source_data.extend(vram[y][start:end])

                                if palette_width is not None:
                                    clut_offset = len(source_data)
                                    start = clut_x * 2
                                    end = (clut_x + palette_width) * 2
                                    source_data.extend(vram[clut_y][start:end])
                                    has_clut = True
                                    clut_w = palette_width
                                    clut_h = 1
                                else:
                                    clut_offset = 0
                                    has_clut = False
                                    clut_w = 0
                                    clut_h = 0

                                entry = shared.ImageEntry(
                                    len(virtual_entries),
                                    page_x, page_y, 64, 256,
                                    pixels_offset,
                                    clut_x if has_clut else 0,
                                    clut_y if has_clut else 0,
                                    clut_w, clut_h,
                                    clut_offset, has_clut, {0: 4, 1: 8, 2: 16}[depth],
                                )
                                virtual_entries.append(entry)
                                entry_by_key[key] = entry

                            polygon.material_owner = source_name
                            polygon.material_index = entry.index
                            polygon.palette_row = 0
                            polygon.normalized_uvs = tuple(
                                (u / page_width, 1.0 - (v / 256.0))
                                for u, v in polygon.uvs
                            )
                            polygon.texture_resolution_scope = "hmd_vram_page"
                            polygon.texture_resolution_error = None
                            result.update({
                                "status": "resolved",
                                "texture_source": source_name,
                                "texture_index": entry.index,
                                "normalized_uvs": [
                                    list(uv) for uv in polygon.normalized_uvs
                                ],
                                "reason": None,
                            })

                status_counts[result["status"]] = (
                    status_counts.get(result["status"], 0) + 1
                )
                polygon_results.append(result)
                model_polygon_results.append(result)

        if virtual_entries:
            virtual_sources.append(shared.TextureSource(
                source_name, "VRAM page", bytes(source_data), virtual_entries
            ))

        model_reports.append({
            "source_hmd": model.filename,
            "image_uploads": pixel_upload_count,
            "clut_uploads": clut_upload_count,
            "overlap_word_writes": overlap_word_writes,
            "shared_texture_upload_count": shared_upload_count,
            "shared_texture_sources_used": sorted(shared_sources_used),
            "shared_pixel_words_filled": shared_pixel_words_filled,
            "shared_conflicting_words": shared_conflicting_words,
            "virtual_texture_count": len(virtual_entries),
            "resolved_polygons": sum(
                1 for item in model_polygon_results
                if item["status"] == "resolved"
            ),
            "unresolved_polygons": sum(
                1 for item in model_polygon_results
                if item["status"] != "resolved"
            ),
        })

    return virtual_sources, {
        "mode": "per_geometry_hmd_vram_reconstruction",
        "hmd_memory_banks_are_independent": True,
        "shared_upload_policy": (
            "explicitly linked room resources fill unwritten words only; "
            "target-HMD data wins and conflicting donor words stay unresolved"
        ),
        "uv_policy": (
            "preserve page UVs; normalize only against the reconstructed "
            "TPAGE image, never against an individual source image block"
        ),
        "summary": {
            "polygon_status_counts": status_counts,
            "virtual_texture_count": sum(
                len(source.images) for source in virtual_sources
            ),
            "geometry_hmd_count": len(models),
            "resolved_polygons": status_counts.get("resolved", 0),
            "unresolved_polygons": status_counts.get("unresolved", 0),
            "shared_pixel_words_filled": sum(
                item["shared_pixel_words_filled"] for item in model_reports
            ),
            "shared_conflicting_words": sum(
                item["shared_conflicting_words"] for item in model_reports
            ),
        },
        "models": model_reports,
        "polygons": polygon_results,
    }

def export_pc_room(
    input_root: Path,
    stage_dir: Path,
    room_dir: Path,
    output_root: Path,
    rotation_x: int = 180,
    face_direction: str = "inward",
    shared_texture_uploads: Optional[list[TextureUploadSource]] = None,
    shared_texture_room_reports: Optional[list[dict]] = None,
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

    # Keep a record of the original per-image resolver for comparison, then
    # let the V2 per-HMD VRAM reconstruction provide primary texture bindings.
    legacy_unresolved = shared.resolve_room_textures(
        mesh_models, local_texture_sources
    )
    attach_scoped_resolution_to_audit(global_texture_audit, mesh_models)

    shared_texture_uploads = shared_texture_uploads or []
    shared_texture_room_reports = shared_texture_room_reports or []
    vram_texture_sources, vram_audit = reconstruct_hmd_vram_pages(
        mesh_models, shared_texture_uploads
    )
    audit_by_key = {
        (record["model"], record["group_index"], record["polygon_index"]): record
        for record in global_texture_audit["polygons"]
    }
    for result in vram_audit["polygons"]:
        key = (result["model"], result["group_index"], result["polygon_index"])
        if key in audit_by_key:
            audit_by_key[key]["vram_resolution"] = result

    all_texture_sources = local_texture_sources + vram_texture_sources
    unresolved = [
        polygon
        for model in mesh_models
        for _group, polygons in model.polygons_by_group
        for polygon in polygons
        if getattr(polygon, "textured", True) and polygon.material_index is None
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
            any(owner.startswith(owner_prefix + "__") for owner in used_owners) or
            ("PCVRAM__" + owner_prefix) in used_owners
        )
        archived = next(
            (item for item in archived_source_files if item["file"] == relative),
            None,
        )
        if archived:
            record["copied_to"] = archived["copied_to"]

    manifest.update({
        "exporter_version": "2",
        "texture_resolution_audit": {
            "file": "texture_resolution_audit.json",
            "policy": global_texture_audit["policy"],
            "summary": global_texture_audit["summary"],
            "vram_reconstruction": vram_audit["summary"],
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
        "shared_texture_rooms": shared_texture_room_reports,
        "shared_texture_upload_sources": [
            {
                "source": source.filename,
                "kind": source.kind,
                "images": len(source.images),
            }
            for source in shared_texture_uploads
        ],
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
            "legacy_scoped_unresolved_polygon_count": len(legacy_unresolved),
            "unresolved_polygon_count": len(unresolved),
        },
    })
    global_texture_audit["vram_reconstruction"] = vram_audit
    (room_output / "texture_resolution_audit.json").write_text(
        json.dumps(global_texture_audit, indent=2), encoding="utf-8"
    )
    (room_output / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )

    print(
        f"[PC-V2-OK] {stage}/{room}: {len(mesh_models)} geometry HMD(s), "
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
        "--output", type=Path, default=Path("stage_export_pc_v2"),
        help="Output root (default: ./stage_export_pc_v2; separate from V1 and PS1 output)",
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
                stage_code = STAGE_RE.fullmatch(stage_dir.name).group(1).upper()
                room_code = room_dir.name.upper()
                donor_room_codes = DEFAULT_SHARED_TEXTURE_ROOM_LINKS.get(
                    (stage_code, room_code), ()
                )
                donor_uploads = []
                donor_reports = []
                for donor_room_code in donor_room_codes:
                    room_uploads, room_report = collect_room_texture_uploads(
                        root, stage_dir, donor_room_code
                    )
                    donor_uploads.extend(room_uploads)
                    donor_reports.extend(room_report)

                reports.append(export_pc_room(
                    root, stage_dir, room_dir, args.output,
                    args.rotation_x, args.face_direction,
                    donor_uploads, donor_reports,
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
            "shared_texture_room_links": [
                {
                    "stage": stage_code,
                    "target_room": target_room,
                    "donor_rooms": list(donor_rooms),
                }
                for (stage_code, target_room), donor_rooms
                in DEFAULT_SHARED_TEXTURE_ROOM_LINKS.items()
            ],
            "failures": failures,
        }
        (args.output / "pc_stage_scan_report.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        print(
            f"[PC-V2] Exported {len(reports)}/{len(rooms)} room(s) to "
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
