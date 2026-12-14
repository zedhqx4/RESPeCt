#!/usr/bin/env python3
"""PC room exporter: no-atlas UV repeat, flat textures, exact-welded room mesh.

This companion retains the accepted no-atlas/flat-texture pipeline, but creates
one OBJ object for the complete room. Source positions are welded only when
their original signed integer XYZ triples are exactly equal. UVs and RGB colors
remain polygon-corner data; different corner attributes never split a position.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
from pathlib import Path
from typing import Optional

import export_pc_stage_rooms_v3_no_atlas as no_atlas
import export_pc_stage_rooms_v3_no_atlas_flat_textures as flat
import export_pc_stage_rooms_v3_no_atlas_flat_vertex_data as vertex_data
import pc_stage_shared as shared


ROOM_COLOR_LAYOUTS = vertex_data.ROOM_COLOR_LAYOUTS


def parse_polygons_with_corner_data(
    data: bytes,
    groups: list[shared.PrimitiveGroup],
    sections: list[list[int]],
    primitive_specs: Optional[dict[int, dict]] = None,
):
    """Parse the established geometry and attach verified primitive RGB data."""
    original_parse = ORIGINAL_PARSE_POLYGONS
    polygons_by_group, vertices = original_parse(
        data, groups, sections, primitive_specs
    )

    for group, polygons in polygons_by_group:
        raw_type = group.raw_type & 0xFFFF
        layout = ROOM_COLOR_LAYOUTS.get(raw_type)
        for polygon_index, polygon in enumerate(polygons):
            record_offset = group.start + polygon_index * group.stride
            record = data[record_offset:record_offset + group.stride]
            polygon.source_record_offset = record_offset
            polygon.source_record_hex = record.hex()
            polygon.source_primitive_type = raw_type
            polygon.vertex_colors_rgb = None
            polygon.vertex_color_mode = None
            polygon.vertex_color_decode_status = "raw_only_unrecognized_primitive_layout"
            polygon.color_packets = []

            if layout is None:
                continue
            expected_kind = layout["kind"]
            if group.kind != expected_kind:
                polygon.vertex_color_decode_status = (
                    f"raw_type_kind_mismatch_expected_{expected_kind}_got_{group.kind}"
                )
                continue
            expected_corners = 3 if expected_kind.endswith("3") else 4
            if len(polygon.vertex_indices) != expected_corners:
                polygon.vertex_color_decode_status = "corner_count_mismatch"
                continue

            packets = []
            colors = []
            for offset in layout["offsets"]:
                packet = record[offset:offset + 4]
                if len(packet) != 4:
                    packets = []
                    colors = []
                    break
                rgb = tuple(packet[:3])
                colors.append(rgb)
                packets.append({
                    "record_offset": record_offset + offset,
                    "rgb_u8": list(rgb),
                    "control_byte": packet[3],
                    "raw_hex": packet.hex(),
                })

            if not packets:
                polygon.vertex_color_decode_status = "truncated_color_packet"
                continue

            if layout["mode"] == "flat":
                corner_colors = [list(colors[0]) for _ in polygon.vertex_indices]
            elif len(colors) == expected_corners:
                corner_colors = [list(color) for color in colors]
            else:
                polygon.vertex_color_decode_status = "gouraud_color_count_mismatch"
                continue

            polygon.vertex_colors_rgb = corner_colors
            polygon.vertex_color_mode = layout["mode"]
            polygon.vertex_color_decode_status = "decoded_from_hmd_primitive_rgb_packets"
            polygon.color_packets = packets

    return polygons_by_group, vertices


def source_vertex_table(models: list[shared.HmdModel]) -> tuple[list[dict], list[int]]:
    """Return source vertex records and per-model global source-index bases."""
    records = []
    model_bases = []
    base = 0
    for model_index, model in enumerate(models):
        model_bases.append(base)
        if not model.sections or len(model.sections[0]) < 2:
            raise ValueError(f"{model.filename}: missing vertex pointer")
        vertex_base = int(model.sections[0][1])
        for local_index, position in enumerate(model.vertices):
            record_offset = vertex_base + local_index * 8
            raw_record = model.raw[record_offset:record_offset + 8]
            if len(raw_record) != 8:
                raise ValueError(
                    f"{model.filename}: truncated source vertex record {local_index}"
                )
            records.append({
                "global_source_vertex_index": base + local_index,
                "model_index": model_index,
                "model": model.filename,
                "source_vertex_index": local_index,
                "position_i16": [int(value) for value in position],
                "record_offset": record_offset,
                "record_hex": raw_record.hex(),
                "trailing_u16_raw": struct.unpack_from("<H", raw_record, 6)[0],
            })
        base += len(model.vertices)
    return records, model_bases


def build_face_sequence(
    models: list[shared.HmdModel],
    face_direction: str,
) -> list[dict]:
    """Mirror the baseline OBJ face/material/triangulation order exactly."""
    inward = face_direction == "inward"
    _source_records, model_bases = source_vertex_table(models)
    sequence = no_atlas.build_polygon_export_sequence(models)
    faces = []
    for item in sequence:
        model_index = item["model"]
        group_index = item["group"]
        polygon_index = item["polygon"]
        model = models[model_index]
        group, polygons = model.polygons_by_group[group_index]
        polygon = polygons[polygon_index]
        triangles = (
            shared.quad_triangles(polygon, inward)
            if len(polygon.vertex_indices) == 4
            else [shared.triangle_face(polygon, inward)]
        )
        if len(triangles) != item["face_count"]:
            raise RuntimeError("HMD polygon triangulation differs from baseline OBJ writer")
        for vertex_indices, corner_indices in triangles:
            faces.append({
                "model_index": model_index,
                "group_index": group_index,
                "polygon_index": polygon_index,
                "model": model,
                "group": group,
                "polygon": polygon,
                "source_vertex_indices_global": tuple(
                    model_bases[model_index] + int(index)
                    for index in vertex_indices
                ),
                "source_corner_indices": tuple(int(index) for index in corner_indices),
                "smooth": group.kind.upper().startswith("G"),
            })
    return faces


def build_unified_mesh_obj(
    source_obj: Path,
    output_obj: Path,
    models: list[shared.HmdModel],
    room: str,
    rotation_x: int = 180,
    face_direction: str = "inward",
) -> dict:
    """Write one room object with exact-coordinate vertex welding.

    The weld key is the original integer XYZ tuple. No tolerance, epsilon,
    rounded transformed coordinate or color/UV/normal value participates.
    Texture UVs and vertex colors stay attached to face corners.
    """
    source_records, _model_bases = source_vertex_table(models)
    faces = build_face_sequence(models, face_direction)

    # Exact equality only, in the source coordinate domain.
    welded_map: dict[tuple[int, int, int], int] = {}
    source_to_welded: list[int] = []
    welded_vertices: list[dict] = []
    for source in source_records:
        key = tuple(source["position_i16"])
        welded_index = welded_map.get(key)
        if welded_index is None:
            welded_index = len(welded_vertices)
            welded_map[key] = welded_index
            welded_vertices.append({
                "welded_vertex_index": welded_index,
                "position_i16": list(key),
                "position_exported": list(
                    vertex_data.transform_position(key, rotation_x)
                ),
                "source_vertices": [],
            })
        source_to_welded.append(welded_index)
        welded_vertices[welded_index]["source_vertices"].append({
            "model_index": source["model_index"],
            "model": source["model"],
            "source_vertex_index": source["source_vertex_index"],
            "global_source_vertex_index": source["global_source_vertex_index"],
            "record_offset": source["record_offset"],
            "record_hex": source["record_hex"],
            "trailing_u16_raw": source["trailing_u16_raw"],
        })

    # Read the baseline OBJ only for its material directives and ordered vt
    # records. Its split v/o/g layout is not copied to the unified result.
    lines = source_obj.read_text(encoding="utf-8").splitlines()
    source_obj_vertices = [
        line.strip() for line in lines if line.strip().startswith("v ")
    ]
    if len(source_obj_vertices) != len(source_records):
        raise ValueError(
            f"Baseline OBJ has {len(source_obj_vertices)} positions but HMD models provide "
            f"{len(source_records)} source vertices"
        )
    for source_record, obj_vertex_line in zip(source_records, source_obj_vertices):
        x, y, z = vertex_data.transform_position(
            tuple(source_record["position_i16"]), rotation_x
        )
        expected_line = f"v {x:.6f} {y:.6f} {z:.6f}"
        if obj_vertex_line != expected_line:
            raise ValueError(
                "Baseline OBJ/HMD source position mismatch for "
                f"{source_record['model']} vertex {source_record['source_vertex_index']}: "
                f"OBJ={obj_vertex_line!r}, expected={expected_line!r}"
            )

    first_object_line = next(
        (index for index, line in enumerate(lines) if line.lstrip().startswith("o ")),
        None,
    )
    if first_object_line is None:
        raise ValueError("Baseline OBJ has no object section to unify")

    header = []
    for line in lines[:first_object_line]:
        if line.lstrip().startswith(("v ", "vt ", "vn ", "o ", "g ")):
            continue
        header.append(line)

    out_lines = list(header)
    out_lines.extend([
        f"o Room_{room.upper()}_Unified",
        "# Exact source-position equality weld only; no distance threshold.",
    ])
    for welded in welded_vertices:
        x, y, z = welded["position_exported"]
        out_lines.append(f"v {x:.6f} {y:.6f} {z:.6f}")

    face_sidecar = []
    face_cursor = 0
    current_material = None
    current_smoothing = None
    vt_count = 0

    for line in lines[first_object_line + 1:]:
        stripped = line.strip()
        if not stripped:
            out_lines.append(line)
            continue
        if stripped.startswith(("o ", "g ", "v ", "vn ")):
            continue
        if stripped.startswith("vt "):
            vt_count += 1
            out_lines.append(line)
            continue
        if stripped.startswith("usemtl "):
            current_material = stripped[7:].strip()
            out_lines.append(line)
            continue
        if not stripped.startswith("f "):
            out_lines.append(line)
            continue

        if face_cursor >= len(faces):
            raise ValueError("Baseline OBJ has more faces than the HMD polygon sequence")
        face = faces[face_cursor]
        face_cursor += 1
        expected_indices = face["source_vertex_indices_global"]
        source_tokens = stripped.split()[1:]
        if len(source_tokens) != len(expected_indices):
            raise ValueError(
                f"Baseline OBJ face {face_cursor} has {len(source_tokens)} corners; "
                f"expected {len(expected_indices)}"
            )

        smoothing = "1" if face["smooth"] else "off"
        if smoothing != current_smoothing:
            out_lines.append(f"s {smoothing}")
            current_smoothing = smoothing

        unified_tokens = []
        face_corners = []
        polygon = face["polygon"]
        for token, source_index, corner_index in zip(
            source_tokens, expected_indices, face["source_corner_indices"]
        ):
            parts = token.split("/")
            try:
                obj_source_index = int(parts[0])
            except (ValueError, IndexError) as exc:
                raise ValueError(
                    f"Invalid OBJ position reference on face {face_cursor}: {token}"
                ) from exc
            if obj_source_index <= 0:
                raise ValueError("Only positive OBJ position indices are supported")
            if obj_source_index - 1 != source_index:
                raise ValueError(
                    f"Face/HMD index mismatch at output face {face_cursor}: "
                    f"OBJ={obj_source_index - 1}, HMD={source_index}"
                )

            uv_index = None
            if len(parts) >= 2 and parts[1]:
                uv_index = int(parts[1])
                if uv_index <= 0 or uv_index > vt_count:
                    raise ValueError(
                        f"UV index {uv_index} is not available at face {face_cursor}"
                    )
            elif getattr(polygon, "textured", True) and polygon.uvs:
                # Textured unresolved polygons should already have received
                # repeat-capable vt entries from the no-atlas UV preservation
                # pass. A textured face missing them indicates a broken mapping.
                raise ValueError(
                    f"Textured room face has no UV index at face {face_cursor}: {token}"
                )

            welded_index = source_to_welded[source_index]
            if uv_index is None:
                # Explicitly non-textured geometry has no vt index by design.
                unified_tokens.append(str(welded_index + 1))
            else:
                unified_tokens.append(f"{welded_index + 1}/{uv_index}")

            rgb = vertex_data.color_for_corner(polygon, corner_index)
            raw_uv = (
                list(polygon.uvs[corner_index])
                if corner_index is not None and corner_index < len(polygon.uvs) else None
            )
            normalized_uv = (
                list(polygon.normalized_uvs[corner_index])
                if corner_index is not None and corner_index < len(polygon.normalized_uvs) else None
            )
            source_record = source_records[source_index]
            face_corners.append({
                "corner_index_in_source_primitive": corner_index,
                "source_vertex_index": source_record["source_vertex_index"],
                "global_source_vertex_index": source_index,
                "welded_vertex_index": welded_index,
                "obj_vertex_index": welded_index + 1,
                "obj_uv_index": uv_index,
                "uv_source_known": uv_index is not None,
                "position_i16": source_record["position_i16"],
                "uv_raw_u8": raw_uv,
                "uv_normalized": normalized_uv,
                "color_rgb_u8": list(rgb) if rgb is not None else None,
                "color_source_known": rgb is not None,
            })

        out_lines.append("f " + " ".join(unified_tokens))
        face_sidecar.append({
            "face_index": face_cursor - 1,
            "source_model_index": face["model_index"],
            "source_model": face["model"].filename,
            "source_group_index": face["group_index"],
            "source_group_kind": face["group"].kind,
            "source_primitive_type_u16": face["group"].raw_type & 0xFFFF,
            "source_polygon_index": face["polygon_index"],
            "source_record_offset": getattr(
                polygon, "source_record_offset", None
            ),
            "source_material": current_material,
            "smooth_shading": bool(face["smooth"]),
            "corner_attributes_domain": "CORNER",
            "corners": face_corners,
        })

    if face_cursor != len(faces):
        raise ValueError(
            f"Baseline OBJ contains {face_cursor} faces; HMD sequence expects {len(faces)}"
        )

    output_obj.parent.mkdir(parents=True, exist_ok=True)
    output_obj.write_text("\n".join(out_lines) + "\n", encoding="utf-8")

    duplicate_source_records = len(source_records) - len(welded_vertices)
    duplicate_position_groups = [
        {
            "welded_vertex_index": item["welded_vertex_index"],
            "source_vertex_count": len(item["source_vertices"]),
            "position_i16": item["position_i16"],
            "source_vertices": item["source_vertices"],
        }
        for item in welded_vertices if len(item["source_vertices"]) > 1
    ]
    return {
        "file": output_obj.name,
        "source_obj": source_obj.name,
        "object_name": f"Room_{room.upper()}_Unified",
        "mesh_count": 1,
        "source_vertex_records": len(source_records),
        "welded_vertex_count": len(welded_vertices),
        "exact_duplicate_source_vertex_records_merged": duplicate_source_records,
        "exact_duplicate_position_groups": len(duplicate_position_groups),
        "vertices_welded_by_exact_position_only": True,
        "position_weld_key": "original signed integer (X,Y,Z) tuple equality",
        "weld_tolerance": 0,
        "near_or_approximate_positions_merged": False,
        "faces": len(face_sidecar),
        "uvs_remain_per_corner": True,
        "vertex_colors_remain_per_corner": True,
        "normals": (
            "Not assigned from the raw normal-pointer block: count/byte-size "
            "coincidence is not sufficient to prove polygon correspondence. "
            "Blender recalculates geometric normals on the exact-welded mesh."
        ),
        "welded_vertices": welded_vertices,
        "exact_duplicate_position_groups_detail": duplicate_position_groups,
        "face_corner_attributes": face_sidecar,
    }


def make_safe_geometry_attribute_report(
    models: list[shared.HmdModel],
    room_root: Path,
    room: str,
    rotation_x: int,
    face_direction: str,
) -> dict:
    """Reuse raw attribute inventory, but explicitly leave normal data unassigned."""
    report = vertex_data.build_geometry_attributes(
        models, room_root, room, rotation_x, face_direction
    )
    for model_record in report["models"]:
        normal_data = model_record["normal_data_window"]
        normal_data["status"] = "raw_preserved_unclassified_not_assigned"
        normal_data["decoded_record_count"] = 0
        normal_data["interpretation"] = (
            "The bounded bytes at the HMD normal pointer are retained verbatim. "
            "An 8-byte stride, matching count, or plausible numeric range alone "
            "does not prove record-to-polygon correspondence; no normals are "
            "assigned to the output mesh from this window."
        )
        normal_data["records_or_candidates"] = []
        for group in model_record["groups"]:
            for polygon in group["polygons"]:
                polygon["normal_data"] = {
                    "status": "raw_preserved_unclassified_not_assigned",
                    "record_index": None,
                    "record_offset": None,
                    "xyz_i16": None,
                    "xyz_normalized_q12": None,
                    "trailing_u16_raw": None,
                }
    report["normal_policy"] = (
        "Raw normal-pointer bytes are saved, but not interpreted or assigned "
        "until their actual index/correspondence structure is confirmed."
    )
    return report


def export_pc_room_unified(
    input_root: Path,
    stage_dir: Path,
    room_dir: Path,
    output_root: Path,
    rotation_x: int = 180,
    face_direction: str = "inward",
) -> dict:
    """Run the accepted pipeline and add one exact-welded room OBJ."""
    global ORIGINAL_PARSE_POLYGONS
    ORIGINAL_PARSE_POLYGONS = shared.parse_polygons
    original_export_room = shared.export_room
    captured: dict = {}

    def capture_export_room(room, stage, models, target_root,
                            rotation=180, direction="inward", texture_sources=None):
        manifest = original_export_room(
            room, stage, models, target_root, rotation, direction, texture_sources
        )
        captured["models"] = models
        return manifest

    try:
        shared.parse_polygons = parse_polygons_with_corner_data
        shared.export_room = capture_export_room
        manifest = flat.export_pc_room_no_atlas_flat(
            input_root, stage_dir, room_dir, output_root,
            rotation_x=rotation_x, face_direction=face_direction,
        )
    finally:
        shared.parse_polygons = ORIGINAL_PARSE_POLYGONS
        shared.export_room = original_export_room

    models = captured.get("models")
    if models is None:
        raise RuntimeError(
            f"{stage_dir.name}/{room_dir.name}: baseline no-atlas exporter did not reach room writer"
        )

    room = room_dir.name.upper()
    stage = stage_dir.name.upper()
    room_root = output_root / stage / room
    source_obj = room_root / manifest["files"]["textured_obj"]
    unified_path = source_obj.with_name(f"Room_{room}_unified.obj")
    unified_report = build_unified_mesh_obj(
        source_obj, unified_path, models, room,
        rotation_x=rotation_x, face_direction=face_direction,
    )

    corner_attributes_path = room_root / "geometry" / f"Room_{room}_corner_attributes.json"
    corner_attributes_path.write_text(
        json.dumps({
            "schema_version": 1,
            "domain": "CORNER",
            "coordinate_weld": {
                "mode": "exact",
                "key": "original signed integer (X,Y,Z) tuple",
                "tolerance": 0,
                "near_positions_are_not_merged": True,
            },
            "unified_obj": f"geometry/{unified_path.name}",
            "object_count": 1,
            "mesh_count": 1,
            "source_vertex_records": unified_report["source_vertex_records"],
            "welded_vertex_count": unified_report["welded_vertex_count"],
            "exact_duplicate_source_vertex_records_merged": (
                unified_report["exact_duplicate_source_vertex_records_merged"]
            ),
            "welded_vertices": unified_report["welded_vertices"],
            "exact_duplicate_position_groups": (
                unified_report["exact_duplicate_position_groups_detail"]
            ),
            "faces": unified_report["face_corner_attributes"],
        }, indent=2), encoding="utf-8"
    )

    geometry_attributes = make_safe_geometry_attribute_report(
        models, room_root, room, rotation_x, face_direction
    )
    geometry_attributes_path = (
        room_root / "geometry" / f"Room_{room}_geometry_attributes.json"
    )
    geometry_attributes_path.write_text(
        json.dumps(geometry_attributes, indent=2), encoding="utf-8"
    )

    manifest["unified_mesh"] = {
        **{key: value for key, value in unified_report.items()
           if key not in ("welded_vertices", "exact_duplicate_position_groups_detail",
                          "face_corner_attributes")},
        "corner_attributes_file": f"geometry/{corner_attributes_path.name}",
        "geometry_attributes_file": f"geometry/{geometry_attributes_path.name}",
        "lightmap_uv": (
            "Optional; generated later by the Blender preparation script with --lightmap."
        ),
    }
    manifest.setdefault("files", {})["unified_obj"] = (
        f"geometry/{unified_path.name}"
    )
    manifest["files"]["corner_attributes"] = (
        f"geometry/{corner_attributes_path.name}"
    )
    manifest["files"]["geometry_attributes"] = (
        f"geometry/{geometry_attributes_path.name}"
    )
    (room_root / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )

    print(
        f"[NO-ATLAS-UNIFIED-OK] {stage}/{room}: "
        f"{unified_report['source_vertex_records']} source vertices -> "
        f"{unified_report['welded_vertex_count']} exact-welded positions; "
        f"{unified_report['faces']} triangles; one room mesh"
    )
    return manifest


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage_root", type=Path, help="PC loose asset root")
    parser.add_argument("--stage", help="Optional stage code, e.g. 0A")
    parser.add_argument("--room", help="Optional room code, e.g. 0A00")
    parser.add_argument(
        "--output", type=Path,
        default=Path("stage_export_pc_no_atlas_flat_unified_mesh"),
        help="New output directory; does not overwrite earlier exports",
    )
    parser.add_argument("--rotation-x", type=int, default=180)
    parser.add_argument(
        "--face-direction", choices=("inward", "outward"), default="inward"
    )
    args = parser.parse_args(argv)

    try:
        root = args.stage_root.resolve()
        rooms = no_atlas.v2.discover_pc_rooms(root, args.stage, args.room)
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
            "source_vertex_records": 0,
            "welded_vertex_count": 0,
            "exact_duplicate_source_vertex_records_merged": 0,
            "triangles": 0,
        }
        for stage_dir, room_dir in rooms:
            room_key = f"{stage_dir.name}/{room_dir.name.upper()}"
            try:
                manifest = export_pc_room_unified(
                    root, stage_dir, room_dir, args.output,
                    args.rotation_x, args.face_direction,
                )
                exported += 1
                info = manifest["unified_mesh"]
                for key in totals:
                    totals[key] += info[key]
                totals["triangles"] += info["faces"]
            except (OSError, ValueError, struct.error, KeyError, RuntimeError) as exc:
                failures.append({"room": room_key, "error": str(exc)})
                print(f"[NO-ATLAS-UNIFIED-ERROR] {room_key}: {exc}", file=sys.stderr)

        report = {
            "method": "no-atlas UV-repeat + flat sequential textures + one exact-welded room mesh",
            "rooms_discovered": len(rooms),
            "rooms_exported": exported,
            "room_failures": failures,
            "totals": totals,
            "weld_policy": (
                "exact equality of original signed integer X/Y/Z only; no epsilon, "
                "distance threshold, rounding, UV or color comparisons"
            ),
            "corner_attribute_policy": (
                "UV and RGB color remain per polygon corner; they never split "
                "an exactly coincident position"
            ),
            "normal_policy": (
                "recalculate geometric normals after exact welding; keep the "
                "unclassified source normal pointer data raw-only"
            ),
        }
        (args.output / "pc_stage_no_atlas_flat_unified_report.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        print(
            f"[NO-ATLAS-UNIFIED] Exported {exported}/{len(rooms)} rooms; "
            f"{totals['source_vertex_records']} source vertices -> "
            f"{totals['welded_vertex_count']} exact-welded positions"
        )
        return 0 if exported == len(rooms) and not failures else 2
    except (OSError, ValueError, struct.error, KeyError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
