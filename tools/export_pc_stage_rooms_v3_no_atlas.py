#!/usr/bin/env python3
"""Experimental PC room exporter: V2 parsing/output, loose textures only.

This method intentionally creates no reconstructed VRAM atlases. It resolves
individual HMD/TIM images using CLUT and pixel-depth compatibility, but never
rejects a candidate because polygon UVs fall outside that image's rectangle or
its normalized 0..1 tile. Such UVs are written unbounded for repeat addressing.
"""
from __future__ import annotations

import argparse
import json
import sys
import struct
from collections import OrderedDict
from pathlib import Path
from typing import Optional

import export_pc_stage_rooms_v2 as v2
import pc_stage_shared as shared
from pc_vram_recovery_v3 import preserve_unresolved_uvs_in_obj


NO_ATLAS_DECISIONS: list[dict] = []


def polygon_texture_candidates_no_atlas(
    polygon, images: list[tuple[str, shared.ImageEntry]]
) -> list[dict]:
    """Return every CLUT/BPP-compatible loose image, without UV-bound rejection.

    UV position inside an image is used only as a preference score. It is never
    a validity condition: if every UV lies outside the image, the candidates
    are still returned and their normalized coordinates may exceed 0..1.
    """
    clut_x, clut_y = shared.decode_clut_xy(polygon.clut)
    page_x, page_y, depth = shared.decode_tpage(polygon.tpage)
    pixels_per_word = {0: 4, 1: 2, 2: 1}.get(depth)
    palette_width = {0: 16, 1: 256}.get(depth)
    if pixels_per_word is None:
        raise ValueError(
            f"Unsupported PS1 texture depth {depth} (TPAGE=0x{polygon.tpage:04X})"
        )

    candidates = []
    for order, (owner, entry) in enumerate(images):
        if palette_width is None:
            if entry.has_clut:
                continue
            palette_row = 0
        else:
            if (
                not entry.has_clut
                or int(entry.clut_w) != palette_width
                or int(entry.clut_x) != clut_x
                or not (int(entry.clut_y) <= clut_y < int(entry.clut_y) + int(entry.clut_h))
            ):
                continue
            palette_row = clut_y - int(entry.clut_y)

        normalized_uvs = []
        in_image_corners = 0
        for u, v in polygon.uvs:
            # The absolute page texel address is converted to this source
            # image's local coordinate. Do not clamp, modulo, or reject here:
            # the OBJ must retain the out-of-tile value for repeat sampling.
            word_x = page_x + (int(u) // pixels_per_word)
            local_x = (
                (word_x - int(entry.x)) * pixels_per_word
                + (int(u) % pixels_per_word)
            )
            local_y = page_y + int(v) - int(entry.y)
            if 0 <= local_x < int(entry.width) and 0 <= local_y < int(entry.h):
                in_image_corners += 1
            normalized_uvs.append((
                local_x / float(entry.width),
                1.0 - local_y / float(entry.h),
            ))

        candidates.append({
            "owner": owner,
            "image_index": int(entry.index),
            "palette_row": int(palette_row),
            "normalized_uvs": tuple(normalized_uvs),
            "entry": entry,
            "in_image_corners": in_image_corners,
            "source_order": order,
        })
    return candidates


def resolve_polygon_texture_no_atlas(
    polygon, images: list[tuple[str, shared.ImageEntry]]
) -> tuple[str, int, int, tuple[tuple[float, float], ...]]:
    """Choose a compatible image without rejecting out-of-range/repeating UVs."""
    candidates = polygon_texture_candidates_no_atlas(polygon, images)
    if not candidates:
        clut_x, clut_y = shared.decode_clut_xy(polygon.clut)
        raise ValueError(
            f"No individual image has compatible CLUT ({clut_x},{clut_y}) "
            f"and pixel depth for TPAGE=0x{polygon.tpage:04X}"
        )

    # Prefer the image containing the greatest number of original UV corners.
    # This is a ranking only: zero-corner coverage is still accepted. Stable
    # source order breaks ties, so the result is deterministic.
    chosen = max(
        candidates,
        key=lambda item: (item["in_image_corners"], -item["source_order"]),
    )
    return (
        chosen["owner"],
        chosen["image_index"],
        chosen["palette_row"],
        chosen["normalized_uvs"],
    )


def resolve_room_textures_no_atlas(
    models: list[shared.HmdModel],
    texture_sources: Optional[list[shared.TextureSource]] = None,
    fallback_texture_sources: Optional[list[shared.TextureSource]] = None,
) -> list[dict]:
    """V2 source-scope priority with no UV-rectangle rejection or atlas tier."""
    texture_sources = texture_sources or []
    fallback_texture_sources = fallback_texture_sources or []
    room_tim_catalog = [
        (source.filename, image)
        for source in texture_sources
        if source.kind.upper() == "TIM"
        for image in source.images
    ]
    room_hmd_catalog = [
        (source.filename, image)
        for source in texture_sources
        if source.kind.upper() != "TIM"
        for image in source.images
    ]
    fallback_catalog = [
        (source.filename, image)
        for source in fallback_texture_sources
        for image in source.images
    ]

    unresolved = []
    for model in models:
        catalogs = (
            ("model_hmd", [(model.filename, image) for image in model.images]),
            ("room_tim", room_tim_catalog),
            ("room_hmd_sidecar", room_hmd_catalog),
            ("fallback", fallback_catalog),
        )
        for group_index, (group, polygons) in enumerate(model.polygons_by_group):
            for polygon_index, polygon in enumerate(polygons):
                polygon.material_owner = None
                polygon.material_index = None
                polygon.palette_row = 0
                polygon.normalized_uvs = ()
                polygon.texture_resolution_error = None
                polygon.texture_resolution_scope = None

                if not getattr(polygon, "textured", True):
                    continue

                chosen = None
                chosen_scope = None
                candidate_count = 0
                for scope, catalog in catalogs:
                    if not catalog:
                        continue
                    candidates = polygon_texture_candidates_no_atlas(polygon, catalog)
                    if candidates:
                        candidate_count = len(candidates)
                        chosen = max(
                            candidates,
                            key=lambda item: (
                                item["in_image_corners"], -item["source_order"]
                            ),
                        )
                        chosen_scope = scope
                        break

                if chosen is None:
                    clut_x, clut_y = shared.decode_clut_xy(polygon.clut)
                    page_x, page_y, depth = shared.decode_tpage(polygon.tpage)
                    error = (
                        f"No individual image has compatible CLUT ({clut_x},{clut_y}) "
                        f"and pixel depth for TPAGE=0x{polygon.tpage:04X}"
                    )
                    polygon.texture_resolution_error = error
                    unresolved.append({
                        "model": model.filename,
                        "group_index": group_index,
                        "group_kind": group.kind,
                        "polygon_index": polygon_index,
                        "clut_raw": f"0x{polygon.clut:04X}",
                        "tpage_raw": f"0x{polygon.tpage:04X}",
                        "tpage_decoded": {
                            "page_x": page_x, "page_y": page_y, "depth": depth
                        },
                        "raw_uvs": [list(uv) for uv in polygon.uvs],
                        "reason": error,
                    })
                    NO_ATLAS_DECISIONS.append({
                        "model": model.filename,
                        "group_index": group_index,
                        "group_kind": group.kind,
                        "polygon_index": polygon_index,
                        "status": "no_clut_depth_compatible_loose_image",
                        "candidate_count": 0,
                        "raw_uvs": [list(uv) for uv in polygon.uvs],
                    })
                    continue

                polygon.material_owner = chosen["owner"]
                polygon.material_index = chosen["image_index"]
                polygon.palette_row = chosen["palette_row"]
                polygon.normalized_uvs = chosen["normalized_uvs"]
                polygon.texture_resolution_scope = chosen_scope
                polygon.texture_resolution_error = None

                outside = [
                    [index, list(uv)]
                    for index, uv in enumerate(chosen["normalized_uvs"])
                    if not (0.0 <= uv[0] <= 1.0 and 0.0 <= uv[1] <= 1.0)
                ]
                NO_ATLAS_DECISIONS.append({
                    "model": model.filename,
                    "group_index": group_index,
                    "group_kind": group.kind,
                    "polygon_index": polygon_index,
                    "status": "loose_image_selected",
                    "resolution_scope": chosen_scope,
                    "selected_owner": chosen["owner"],
                    "selected_image_index": chosen["image_index"],
                    "palette_row": chosen["palette_row"],
                    "candidate_count": candidate_count,
                    "uv_corners_inside_image": chosen["in_image_corners"],
                    "raw_uvs": [list(uv) for uv in polygon.uvs],
                    "normalized_uvs": [list(uv) for uv in chosen["normalized_uvs"]],
                    "normalized_uvs_outside_0_1": outside,
                    "uv_bounds_were_used_to_reject": False,
                })

    return unresolved


def no_atlas_reconstruction(models: list[shared.HmdModel]) -> tuple[list, dict]:
    """V2 hook replacement: intentionally return no VRAM pages or atlas textures."""
    textured = sum(
        1
        for model in models
        for _group, polygons in model.polygons_by_group
        for polygon in polygons
        if getattr(polygon, "textured", True)
    )
    return [], {
        "mode": "disabled_no_atlas_experiment",
        "hmd_memory_banks_are_independent": True,
        "summary": {
            "polygon_status_counts": {"not_attempted_atlas": textured},
            "virtual_texture_count": 0,
            "geometry_hmd_count": len(models),
            "resolved_polygons": 0,
            "unresolved_polygons": 0,
        },
        "models": [],
        "polygons": [],
        "note": "No VRAM atlas reconstruction is performed by this exporter.",
    }


def build_polygon_export_sequence(models: list[shared.HmdModel]) -> list[dict]:
    """Mirror V2's material grouping order so unresolved UVs can be retained."""
    sequence = []
    for model_index, model in enumerate(models):
        for group_index, (group, polygons) in enumerate(model.polygons_by_group):
            by_material: OrderedDict[tuple, list[int]] = OrderedDict()
            for polygon_index, polygon in enumerate(polygons):
                owner = polygon.material_owner or model.filename
                image_index = (
                    polygon.material_index
                    if polygon.material_index is not None else -1
                )
                textured = getattr(polygon, "textured", True)
                if image_index >= 0:
                    key = (owner, image_index, polygon.palette_row, 0, 0, True)
                elif textured:
                    key = (owner, -1, polygon.palette_row, polygon.clut, polygon.tpage, True)
                else:
                    key = (owner, -1, 0, 0, 0, False)
                by_material.setdefault(key, []).append(polygon_index)

            for polygon_indices in by_material.values():
                for polygon_index in polygon_indices:
                    polygon = polygons[polygon_index]
                    sequence.append({
                        "model": model_index,
                        "group": group_index,
                        "polygon": polygon_index,
                        "face_count": 2 if len(polygon.vertex_indices) == 4 else 1,
                    })
    return sequence


def export_pc_room_no_atlas(
    input_root: Path,
    stage_dir: Path,
    room_dir: Path,
    output_root: Path,
    rotation_x: int = 180,
    face_direction: str = "inward",
) -> dict:
    """Run the V2 room pipeline with only the resolver and atlas hook substituted."""
    global NO_ATLAS_DECISIONS
    NO_ATLAS_DECISIONS = []

    originals = {
        "resolve_polygon_texture": shared.resolve_polygon_texture,
        "resolve_room_textures": shared.resolve_room_textures,
        "reconstruct_hmd_vram_pages": v2.reconstruct_hmd_vram_pages,
        "export_room": shared.export_room,
    }
    captured = {}

    def capture_export_room(room, stage, models, target_root,
                            rotation=180, direction="inward", texture_sources=None):
        manifest = originals["export_room"](
            room, stage, models, target_root, rotation, direction, texture_sources
        )
        captured["models"] = models
        captured["texture_sources"] = list(texture_sources or [])
        return manifest

    try:
        shared.resolve_polygon_texture = resolve_polygon_texture_no_atlas
        shared.resolve_room_textures = resolve_room_textures_no_atlas
        v2.reconstruct_hmd_vram_pages = no_atlas_reconstruction
        shared.export_room = capture_export_room
        manifest = v2.export_pc_room(
            input_root, stage_dir, room_dir, output_root,
            rotation_x=rotation_x, face_direction=face_direction,
        )
    finally:
        shared.resolve_polygon_texture = originals["resolve_polygon_texture"]
        shared.resolve_room_textures = originals["resolve_room_textures"]
        v2.reconstruct_hmd_vram_pages = originals["reconstruct_hmd_vram_pages"]
        shared.export_room = originals["export_room"]

    models = captured.get("models")
    if models is None:
        raise RuntimeError(
            f"{stage_dir.name}/{room_dir.name}: V2 did not reach its room writer"
        )

    room = room_dir.name.upper()
    stage = stage_dir.name.removeprefix("STAGE").upper()
    room_output = output_root / f"STAGE{stage}" / room
    sequence = build_polygon_export_sequence(models)
    unresolved_uvs = preserve_unresolved_uvs_in_obj(
        room_output / manifest["files"]["textured_obj"],
        models,
        sequence,
        face_direction,
    )

    resolved = sum(
        1 for item in NO_ATLAS_DECISIONS
        if item["status"] == "loose_image_selected"
    )
    unresolved = sum(
        1 for item in NO_ATLAS_DECISIONS
        if item["status"] == "no_clut_depth_compatible_loose_image"
    )
    manifest["exporter_version"] = "2-no-atlas-experiment"
    manifest["textures"]["match_policy"] = (
        "CLUT/BPP-compatible loose image; no rejection based on UV bounds; "
        "normalized UVs remain unbounded for repeat"
    )
    manifest["texture_resolution_audit"]["policy"] = (
        "no-atlas loose-image resolver: UV/image bounds are a ranking hint only, "
        "never a rejection condition"
    )
    manifest["no_atlas_experiment"] = {
        "method": "V2 parser, inventory, archive and OBJ/MTL/PNG writer",
        "atlas_creation": "disabled",
        "texture_acceptance": (
            "do not reject CLUT/BPP-compatible loose images because UVs fall "
            "outside the image rectangle or normalized 0..1 range"
        ),
        "candidate_selection": (
            "preserve V2 source-scope priority; within a scope prefer the image "
            "covering the most UV corners, but accept candidates with zero coverage; "
            "stable source order breaks ties"
        ),
        "loose_texture_assignments": resolved,
        "polygons_without_clut_depth_compatible_image": unresolved,
        "unresolved_uvs": unresolved_uvs,
        "uv_repeat_policy": "write unbounded normalized UVs; do not clamp to 0..1",
        "texture_decisions_file": "NO_ATLAS_TEXTURE_DECISIONS.json",
    }
    manifest["texture_resolution_audit"]["vram_reconstruction"] = {
        **no_atlas_reconstruction(models)[1],
        "note": "No atlas creation. Geometry-HMD and external TIM/HMD images remain individual entries.",
    }
    (room_output / "NO_ATLAS_TEXTURE_DECISIONS.json").write_text(
        json.dumps(NO_ATLAS_DECISIONS, indent=2), encoding="utf-8"
    )
    (room_output / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )

    audit_path = room_output / "texture_resolution_audit.json"
    if audit_path.is_file():
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        audit["no_atlas_experiment"] = manifest["no_atlas_experiment"]
        audit["vram_reconstruction"] = manifest["texture_resolution_audit"]["vram_reconstruction"]
        audit_path.write_text(json.dumps(audit, indent=2), encoding="utf-8")

    return manifest


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage_root", type=Path, help="PC loose asset root")
    parser.add_argument("--stage", help="Optional stage code, e.g. 0A")
    parser.add_argument("--room", help="Optional room code, e.g. 0A00")
    parser.add_argument(
        "--output", type=Path, default=Path("stage_export_pc_no_atlas"),
        help="New output directory; V2-style room structure is preserved",
    )
    parser.add_argument("--rotation-x", type=int, default=180)
    parser.add_argument("--face-direction", choices=("inward", "outward"), default="inward")
    args = parser.parse_args(argv)

    try:
        root = args.stage_root.resolve()
        rooms = v2.discover_pc_rooms(root, args.stage, args.room)
        args.output.mkdir(parents=True, exist_ok=True)
        existing = [
            args.output / stage_dir.name / room_dir.name.upper()
            for stage_dir, room_dir in rooms
            if (args.output / stage_dir.name / room_dir.name.upper()).exists()
            and any((args.output / stage_dir.name / room_dir.name.upper()).iterdir())
        ]
        if existing:
            raise ValueError(
                "Refusing to overwrite existing room output. Choose a fresh --output: "
                + ", ".join(map(str, existing[:8]))
            )

        exported = 0
        failures = []
        totals = {
            "resolved_loose_image_polygons": 0,
            "unresolved_no_compatible_clut_depth": 0,
            "unresolved_uv_corners_preserved": 0,
            "atlas_pages_created": 0,
        }
        for stage_dir, room_dir in rooms:
            room_key = f"{stage_dir.name}/{room_dir.name.upper()}"
            try:
                manifest = export_pc_room_no_atlas(
                    root, stage_dir, room_dir, args.output,
                    args.rotation_x, args.face_direction,
                )
                exported += 1
                info = manifest["no_atlas_experiment"]
                totals["resolved_loose_image_polygons"] += info["loose_texture_assignments"]
                totals["unresolved_no_compatible_clut_depth"] += info[
                    "polygons_without_clut_depth_compatible_image"
                ]
                totals["unresolved_uv_corners_preserved"] += info["unresolved_uvs"][
                    "unresolved_uv_corners"
                ]
                print(
                    f"[NO-ATLAS-OK] {room_key}: "
                    f"{info['loose_texture_assignments']} loose-image polygons, "
                    f"{info['polygons_without_clut_depth_compatible_image']} without "
                    f"CLUT/BPP-compatible image"
                )
            except (OSError, ValueError, struct.error, KeyError, RuntimeError) as exc:
                failures.append({"room": room_key, "error": str(exc)})
                print(f"[NO-ATLAS-ERROR] {room_key}: {exc}", file=sys.stderr)

        report = {
            "method": "V2-compatible loose-image-only experiment",
            "rooms_discovered": len(rooms),
            "rooms_exported": exported,
            "room_failures": failures,
            "totals": totals,
            "uv_policy": (
                "UV coordinates outside a candidate image or normalized 0..1 are "
                "not a rejection condition; they are emitted unbounded for repeat."
            ),
            "atlas_policy": "no atlases are created",
        }
        (args.output / "pc_stage_no_atlas_report.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        print(
            f"[NO-ATLAS] Exported {exported}/{len(rooms)} rooms; "
            f"{totals['resolved_loose_image_polygons']} loose-image polygons; "
            f"{totals['unresolved_no_compatible_clut_depth']} without a compatible source"
        )
        return 0 if exported == len(rooms) and not failures else 2
    except (OSError, ValueError, struct.error, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
