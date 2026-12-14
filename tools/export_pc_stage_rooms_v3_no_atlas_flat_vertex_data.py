#!/usr/bin/env python3
"""No-atlas, flat-texture PC stage exporter with HMD vertex-color metadata.

The accepted no-atlas UV-repeat and flat sequential texture exporters remain
unchanged. This companion adds a color-bearing OBJ, polygon normals when the
normal section validates against the primitive count, and a loss-preserving JSON
sidecar for primitive, vertex, texture, and raw source data.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
from pathlib import Path
from typing import Optional

import export_pc_stage_rooms_v3_no_atlas_flat_textures as flat
import export_pc_stage_rooms_v3_no_atlas as no_atlas
import pc_stage_shared as shared


# Verified room-stage HMD primitive records supported by the current parser.
# Each color packet is four bytes: RGB followed by a control/reserved byte.
# Flat primitives store one RGB value; Gouraud primitives store one per corner.
ROOM_COLOR_LAYOUTS = {
    0x49: {"mode": "flat", "offsets": (0,), "kind": "FT3"},
    0x4D: {"mode": "gouraud", "offsets": (0, 4, 8), "kind": "GT3"},
    0x51: {"mode": "flat", "offsets": (0,), "kind": "FT4"},
    0x55: {"mode": "gouraud", "offsets": (0, 4, 8, 12), "kind": "GT4"},
}


def inspect_normal_section(
    data: bytes,
    sections: list[list[int]],
    groups: list[shared.PrimitiveGroup],
) -> dict:
    """Validate the normal pointer window against one 8-byte record per polygon.

    In the examined PC room HMDs, the normal pointer follows the 8-byte vertex
    records, and the remaining window is exactly polygon_count * 8 bytes.
    The records decode as signed XYZ plus a retained U16 pad. A window with a
    different size or out-of-range XYZ is preserved raw-only, never guessed.
    """
    if not sections or len(sections[0]) < 3:
        return {
            "status": "missing_normal_pointer",
            "start": None, "end_exclusive": None, "raw": b"",
            "polygon_count": sum(group.count for group in groups),
            "records": [],
        }

    normal_base = int(sections[0][2])
    polygon_count = sum(group.count for group in groups)
    boundaries = [
        int(offset)
        for section in sections
        for offset in section
        if int(offset) > normal_base
    ]

    # HMD image payloads may follow the normal stream. Treat their first pixel
    # or CLUT byte as a hard boundary rather than swallowing texture data.
    for image in shared.parse_hmd_images(data):
        for key in ("pixels_offset", "clut_offset"):
            offset = int(getattr(image, key, 0) or 0)
            if offset > normal_base:
                boundaries.append(offset)

    end = min(boundaries) if boundaries else len(data)
    end = max(normal_base, min(end, len(data)))
    raw = data[normal_base:end]
    result = {
        "status": "normal_window_size_does_not_match_polygon_count",
        "start": normal_base,
        "end_exclusive": end,
        "raw": raw,
        "polygon_count": polygon_count,
        "records": [],
        "record_stride": 8,
    }

    expected_size = polygon_count * 8
    if len(raw) != expected_size:
        return result

    records = []
    valid_range = True
    for index in range(polygon_count):
        chunk = raw[index * 8:(index + 1) * 8]
        x, y, z, pad = struct.unpack("<4h", chunk)
        if any(value < -4096 or value > 4096 for value in (x, y, z)):
            valid_range = False
        records.append({
            "index": index,
            "xyz_i16": [x, y, z],
            "xyz_normalized_q12": [x / 4096.0, y / 4096.0, z / 4096.0],
            "trailing_u16_raw": pad & 0xFFFF,
            "record_hex": chunk.hex(),
            "record_offset": normal_base + index * 8,
        })

    if not valid_range:
        result["status"] = "normal_record_range_unverified"
        return result

    result["status"] = "decoded_per_polygon_svector"
    result["records"] = records
    return result


def parse_polygons_with_vertex_data(
    data: bytes,
    groups: list[shared.PrimitiveGroup],
    sections: list[list[int]],
    primitive_specs: Optional[dict[int, dict]] = None,
):
    """Delegate established geometry parsing, then decode known RGB packets."""
    polygons_by_group, vertices = ORIGINAL_PARSE_POLYGONS(
        data, groups, sections, primitive_specs
    )
    normal_info = inspect_normal_section(data, sections, groups)
    normal_record_index = 0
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
            polygon.normal_record_index = None
            polygon.normal_i16 = None
            polygon.normal_trailing_u16_raw = None
            polygon.normal_record_offset = None
            polygon.normal_decode_status = normal_info["status"]

            if normal_info["status"] == "decoded_per_polygon_svector":
                normal_record = normal_info["records"][normal_record_index]
                polygon.normal_record_index = normal_record_index
                polygon.normal_i16 = tuple(normal_record["xyz_i16"])
                polygon.normal_trailing_u16_raw = normal_record["trailing_u16_raw"]
                polygon.normal_record_offset = normal_record["record_offset"]
            normal_record_index += 1

            if layout is None:
                continue
            expected_kind = layout["kind"]
            if group.kind != expected_kind:
                polygon.vertex_color_decode_status = (
                    f"raw_type_kind_mismatch_expected_{expected_kind}_got_{group.kind}"
                )
                continue
            if len(polygon.vertex_indices) != (
                3 if expected_kind.endswith("3") else 4
            ):
                polygon.vertex_color_decode_status = "corner_count_mismatch"
                continue

            colors = []
            packets = []
            for offset in layout["offsets"]:
                packet = record[offset:offset + 4]
                if len(packet) != 4:
                    colors = []
                    packets = []
                    break
                rgb = tuple(packet[:3])
                colors.append(rgb)
                packets.append({
                    "record_offset": record_offset + offset,
                    "rgb_u8": list(rgb),
                    "control_byte": packet[3],
                    "raw_hex": packet.hex(),
                })

            if not colors:
                polygon.vertex_color_decode_status = "truncated_color_packet"
                continue

            if layout["mode"] == "flat":
                corner_colors = [list(colors[0]) for _ in polygon.vertex_indices]
            else:
                if len(colors) != len(polygon.vertex_indices):
                    polygon.vertex_color_decode_status = "gouraud_color_count_mismatch"
                    continue
                corner_colors = [list(color) for color in colors]

            polygon.vertex_colors_rgb = corner_colors
            polygon.vertex_color_mode = layout["mode"]
            polygon.vertex_color_decode_status = "decoded_from_hmd_primitive_rgb_packets"
            polygon.color_packets = packets

    return polygons_by_group, vertices


def color_for_corner(polygon, corner_index: int) -> tuple[int, int, int] | None:
    colors = getattr(polygon, "vertex_colors_rgb", None)
    if colors is None or corner_index >= len(colors):
        return None
    value = colors[corner_index]
    return int(value[0]), int(value[1]), int(value[2])


def expected_obj_faces(
    models: list[shared.HmdModel], face_direction: str
) -> list[dict]:
    """Mirror the no-atlas/V2 material-group and triangulation order."""
    inward = face_direction == "inward"
    sequence = no_atlas.build_polygon_export_sequence(models)
    model_vertex_bases = []
    vertex_base = 0
    for model in models:
        model_vertex_bases.append(vertex_base)
        vertex_base += len(model.vertices)
    result = []
    for item in sequence:
        model_index = item["model"]
        group_index = item["group"]
        polygon_index = item["polygon"]
        model = models[model_index]
        group, polygons = model.polygons_by_group[group_index]
        polygon = polygons[polygon_index]
        if len(polygon.vertex_indices) == 4:
            triangles = shared.quad_triangles(polygon, inward)
        else:
            triangles = [shared.triangle_face(polygon, inward)]
        if len(triangles) != item["face_count"]:
            raise RuntimeError("Polygon face count differs from no-atlas OBJ writer")
        for vertex_indices, corner_indices in triangles:
            result.append({
                "model": model_index,
                "group": group_index,
                "polygon": polygon_index,
                "polygon_obj": polygon,
                "vertex_indices": tuple(
                    model_vertex_bases[model_index] + index
                    for index in vertex_indices
                ),
                "corner_indices": corner_indices,
            })
    return result


def make_vertex_color_obj(
    source_obj: Path,
    destination_obj: Path,
    models: list[shared.HmdModel],
    face_direction: str = "inward",
    rotation_x: int = 180,
) -> dict:
    """Clone the textured OBJ with per-corner RGB and verified polygon normals.

    Positions are split at color seams. A verified per-polygon SVECTOR is
    emitted as an OBJ vn on each resulting triangle. Unknown source colors and
    normals remain explicitly counted; only the color fallback is neutral white.
    """
    lines = source_obj.read_text(encoding="utf-8").splitlines()
    source_vertices: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("v "):
            fields = stripped.split()
            if len(fields) < 4:
                raise ValueError(f"Malformed OBJ vertex line: {line}")
            source_vertices.append(" ".join(fields[1:4]))

    face_specs = expected_obj_faces(models, face_direction)
    out_lines = [
        "# RESPeCt PC stage export with HMD primitive vertex colors.",
        "# Vertex RGB is stored as normalized OBJ extension values in [0,1].",
        "# White is used only where the source primitive color layout is not decoded.",
    ]
    source_face_cursor = 0
    new_vertex_count = 0
    vertex_cache: dict[tuple[int, tuple[int, int, int], bool], int] = {}
    colored_corner_count = 0
    fallback_white_corner_count = 0
    faces_with_source_normal = 0
    faces_without_source_normal = 0
    normal_cache: dict[tuple[float, float, float], int] = {}

    def resolve_obj_index(raw_index: str, count: int, what: str) -> int:
        index = int(raw_index)
        resolved = index - 1 if index > 0 else count + index
        if resolved < 0 or resolved >= count:
            raise ValueError(f"OBJ {what} index {index} is out of range")
        return resolved

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("v "):
            # Rewritten per face corner below to preserve per-primitive colors.
            continue
        if not stripped.startswith("f "):
            out_lines.append(line)
            continue

        if source_face_cursor >= len(face_specs):
            raise ValueError("Source OBJ contains more faces than the HMD polygon sequence")
        face_spec = face_specs[source_face_cursor]
        source_face_cursor += 1
        polygon = face_spec["polygon_obj"]
        corner_indices = face_spec["corner_indices"]
        vertex_indices = face_spec["vertex_indices"]
        source_tokens = stripped.split()[1:]
        if len(source_tokens) != len(vertex_indices):
            raise ValueError(
                f"OBJ face {source_face_cursor} has {len(source_tokens)} corners; "
                f"expected {len(vertex_indices)}"
            )

        normal_i16 = getattr(polygon, "normal_i16", None)
        normal_index = None
        if normal_i16 is not None:
            nx, ny, nz = transform_position(
                tuple(int(value) for value in normal_i16), rotation_x
            )
            if face_direction == "outward":
                nx, ny, nz = -nx, -ny, -nz
            length = (nx * nx + ny * ny + nz * nz) ** 0.5
            if length > 0:
                normal_key = (
                    round(nx / length, 8),
                    round(ny / length, 8),
                    round(nz / length, 8),
                )
                normal_index = normal_cache.get(normal_key)
                if normal_index is None:
                    normal_index = len(normal_cache) + 1
                    normal_cache[normal_key] = normal_index
                    out_lines.append(
                        f"vn {normal_key[0]:.8f} {normal_key[1]:.8f} {normal_key[2]:.8f}"
                    )
                faces_with_source_normal += 1
            else:
                faces_without_source_normal += 1
        else:
            faces_without_source_normal += 1

        new_tokens = []
        for token, corner_index, expected_vertex_index in zip(
            source_tokens, corner_indices, vertex_indices
        ):
            parts = token.split("/")
            source_v_index = resolve_obj_index(
                parts[0], len(source_vertices), "vertex"
            )
            if source_v_index != expected_vertex_index:
                raise ValueError(
                    "OBJ face/HMD polygon order mismatch at face "
                    f"{source_face_cursor}: OBJ vertex {source_v_index}, "
                    f"HMD expects {expected_vertex_index}"
                )

            rgb = color_for_corner(polygon, corner_index)
            has_source_color = rgb is not None
            if rgb is None:
                rgb = (255, 255, 255)
                fallback_white_corner_count += 1
            else:
                colored_corner_count += 1

            cache_key = (source_v_index, rgb, has_source_color)
            new_index = vertex_cache.get(cache_key)
            if new_index is None:
                new_index = new_vertex_count + 1
                new_vertex_count += 1
                vertex_cache[cache_key] = new_index
                position = source_vertices[source_v_index]
                color = " ".join(f"{channel / 255.0:.8f}" for channel in rgb)
                out_lines.append(f"v {position} {color}")

            # Preserve the original vt reference and attach our verified
            # per-polygon vn. The current base OBJ does not emit vn indices.
            if normal_index is not None:
                texture_index = parts[1] if len(parts) > 1 else ""
                new_token = (
                    f"{new_index}/{texture_index}/{normal_index}"
                    if texture_index else f"{new_index}//{normal_index}"
                )
            else:
                new_parts = [str(new_index)] + parts[1:]
                new_token = "/".join(new_parts)
            new_tokens.append(new_token)
        out_lines.append("f " + " ".join(new_tokens))

    if source_face_cursor != len(face_specs):
        raise ValueError(
            f"Source OBJ contains {source_face_cursor} faces; "
            f"HMD polygon sequence expects {len(face_specs)}"
        )

    destination_obj.parent.mkdir(parents=True, exist_ok=True)
    destination_obj.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    return {
        "file": destination_obj.name,
        "source_obj": source_obj.name,
        "source_face_count": source_face_cursor,
        "output_position_vertex_count": new_vertex_count,
        "unique_position_color_pairs": len(vertex_cache),
        "corners_with_source_rgb": colored_corner_count,
        "corners_with_neutral_white_fallback": fallback_white_corner_count,
        "faces_with_verified_source_normal": faces_with_source_normal,
        "faces_without_verified_source_normal": faces_without_source_normal,
        "unique_obj_normals": len(normal_cache),
        "uv_face_indices_preserved": True,
        "source_obj_modified": False,
    }


def byte_ranges_not_claimed(
    stride: int, claimed_offsets: set[int]
) -> list[dict]:
    unknown = [offset for offset in range(stride) if offset not in claimed_offsets]
    ranges = []
    for offset in unknown:
        if not ranges or offset != ranges[-1]["offset"] + ranges[-1]["size"]:
            ranges.append({"offset": offset, "size": 1})
        else:
            ranges[-1]["size"] += 1
    return ranges


def primitive_known_byte_offsets(raw_type: int, spec: Optional[dict]) -> set[int]:
    if spec is None:
        return set()
    claimed: set[int] = set()
    layout = ROOM_COLOR_LAYOUTS.get(raw_type & 0xFFFF)
    if layout is not None:
        for offset in layout["offsets"]:
            claimed.update(range(offset, offset + 4))
    for offset in spec.get("uv_offsets", ()):
        claimed.update(range(offset, offset + 2))
    if "clut_offset" in spec:
        claimed.update(range(spec["clut_offset"], spec["clut_offset"] + 2))
    if "tpage_offset" in spec:
        claimed.update(range(spec["tpage_offset"], spec["tpage_offset"] + 2))
    for offset in spec.get("index_offsets", ()):
        claimed.update(range(offset, offset + 2))
    return claimed


def build_geometry_attributes(
    models: list[shared.HmdModel],
    room_root: Path,
    room: str,
    rotation_x: int,
    face_direction: str,
) -> dict:
    """Preserve parsed attributes and byte-exact source records for future RE."""
    model_records = []
    raw_section_dir = room_root / "geometry" / "attributes_raw"
    inward = face_direction == "inward"

    for model_index, model in enumerate(models):
        raw = model.raw
        section_offsets = sorted({
            int(offset)
            for section in model.sections
            for offset in section
        })
        if not model.sections or len(model.sections[0]) < 3:
            raise ValueError(f"{model.filename}: missing geometry pointers")
        primitive_base, vertex_base, normal_base = model.sections[0][:3]

        vertex_records = []
        for index, position in enumerate(model.vertices):
            offset = vertex_base + index * 8
            record = raw[offset:offset + 8]
            if len(record) != 8:
                raise ValueError(f"{model.filename}: truncated vertex record {index}")
            pad = struct.unpack_from("<H", record, 6)[0]
            vertex_records.append({
                "index": index,
                "position_i16": list(position),
                "position_exported": transform_position(position, rotation_x),
                "record_offset": offset,
                "record_hex": record.hex(),
                "trailing_u16_raw": pad,
            })

        normal_info = inspect_normal_section(raw, model.sections, model.groups)
        next_offsets = [
            offset for offset in section_offsets if offset > normal_base
        ]
        normal_window_end = normal_info["end_exclusive"]
        normal_window = normal_info["raw"]
        normal_raw_file = None
        candidate_vectors = []
        if normal_window:
            raw_section_dir.mkdir(parents=True, exist_ok=True)
            safe_stem = Path(model.filename).stem.replace("/", "_").replace("\\", "_")
            normal_raw_file = f"{model_index:02d}_{safe_stem}_normal_window.bin"
            (raw_section_dir / normal_raw_file).write_bytes(normal_window)
            if normal_info["status"] == "decoded_per_polygon_svector":
                candidate_vectors = normal_info["records"]
            elif len(normal_window) % 8 == 0:
                for vector_index in range(len(normal_window) // 8):
                    chunk = normal_window[vector_index * 8:(vector_index + 1) * 8]
                    x, y, z = struct.unpack_from("<3h", chunk, 0)
                    candidate_vectors.append({
                        "index": vector_index,
                        "xyz_i16_candidate": [x, y, z],
                        "trailing_u16_raw": struct.unpack_from("<H", chunk, 6)[0],
                        "record_hex": chunk.hex(),
                    })

        group_records = []
        for group_index, (group, polygons) in enumerate(model.polygons_by_group):
            raw_type = group.raw_type & 0xFFFF
            spec = shared.PRIMITIVES.get(raw_type)
            descriptor = raw[group.descriptor_offset:group.descriptor_offset + 12]
            polygon_records = []
            for polygon_index, polygon in enumerate(polygons):
                record_offset = group.start + polygon_index * group.stride
                record = raw[record_offset:record_offset + group.stride]
                layout = ROOM_COLOR_LAYOUTS.get(raw_type)
                palette_x, palette_y = (
                    shared.decode_clut_xy(polygon.clut)
                    if getattr(polygon, "textured", True) else (None, None)
                )
                page_x, page_y, depth = (
                    shared.decode_tpage(polygon.tpage)
                    if getattr(polygon, "textured", True) else (None, None, None)
                )
                polygon_records.append({
                    "polygon_index": polygon_index,
                    "record_offset": record_offset,
                    "record_size": group.stride,
                    "raw_record_hex": record.hex(),
                    "vertex_indices": list(polygon.vertex_indices),
                    "vertex_positions_i16": [
                        list(model.vertices[index])
                        for index in polygon.vertex_indices
                        if 0 <= index < len(model.vertices)
                    ],
                    "textured": bool(getattr(polygon, "textured", True)),
                    "uv_raw_u8": [list(pair) for pair in polygon.uvs],
                    "uv_normalized": (
                        [list(pair) for pair in polygon.normalized_uvs]
                        if polygon.normalized_uvs else None
                    ),
                    "clut_raw_u16": polygon.clut if getattr(polygon, "textured", True) else None,
                    "clut_xy": [palette_x, palette_y] if palette_x is not None else None,
                    "tpage_raw_u16": polygon.tpage if getattr(polygon, "textured", True) else None,
                    "tpage_decoded": (
                        {"page_x": page_x, "page_y": page_y, "depth_code": depth}
                        if page_x is not None else None
                    ),
                    "texture_assignment": {
                        "owner": polygon.material_owner,
                        "image_index": polygon.material_index,
                        "palette_row": polygon.palette_row,
                        "resolution_scope": polygon.texture_resolution_scope,
                        "resolution_error": polygon.texture_resolution_error,
                    },
                    "vertex_color_mode": getattr(polygon, "vertex_color_mode", None),
                    "vertex_colors_rgb_u8": getattr(polygon, "vertex_colors_rgb", None),
                    "vertex_color_decode_status": getattr(
                        polygon, "vertex_color_decode_status", "not_attempted"
                    ),
                    "color_packets": getattr(polygon, "color_packets", []),
                    "color_layout_offsets": (
                        list(layout["offsets"]) if layout is not None else None
                    ),
                    "normal_data": {
                        "status": getattr(polygon, "normal_decode_status", normal_info["status"]),
                        "record_index": getattr(polygon, "normal_record_index", None),
                        "record_offset": getattr(polygon, "normal_record_offset", None),
                        "xyz_i16": (
                            list(polygon.normal_i16)
                            if getattr(polygon, "normal_i16", None) is not None else None
                        ),
                        "xyz_normalized_q12": (
                            [value / 4096.0 for value in polygon.normal_i16]
                            if getattr(polygon, "normal_i16", None) is not None else None
                        ),
                        "trailing_u16_raw": getattr(
                            polygon, "normal_trailing_u16_raw", None
                        ),
                    },
                    "unparsed_record_ranges": [
                        {
                            "offset": item["offset"],
                            "size": item["size"],
                            "raw_hex": record[
                                item["offset"]:item["offset"] + item["size"]
                            ].hex(),
                        }
                        for item in byte_ranges_not_claimed(
                            group.stride,
                            primitive_known_byte_offsets(raw_type, spec),
                        )
                    ],
                })

            group_records.append({
                "group_index": group_index,
                "kind": group.kind,
                "raw_type_u32": group.raw_type,
                "raw_type_hex": f"0x{group.raw_type:08X}",
                "primitive_type_code_u16": raw_type,
                "count": group.count,
                "stride": group.stride,
                "descriptor_offset": group.descriptor_offset,
                "descriptor_raw_hex": descriptor.hex(),
                "record_start": group.start,
                "color_layout": layout,
                "polygons": polygon_records,
            })

        model_records.append({
            "model_index": model_index,
            "file": model.filename,
            "file_size": len(raw),
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "section_offsets": [list(section) for section in model.sections],
            "primary_geometry_offsets": {
                "primitive_base": primitive_base,
                "vertex_base": vertex_base,
                "normal_base": normal_base,
            },
            "vertices": {
                "count": len(vertex_records),
                "record_stride": 8,
                "records": vertex_records,
            },
            "normal_data_window": {
                "start": normal_base,
                "end_exclusive": normal_window_end,
                "size_bytes": len(normal_window),
                "next_pointer_boundary": (
                    min(next_offsets) if next_offsets else None
                ),
                "raw_file": (
                    f"attributes_raw/{normal_raw_file}" if normal_raw_file else None
                ),
                "status": normal_info["status"],
                "polygon_count": normal_info["polygon_count"],
                "record_stride": normal_info.get("record_stride"),
                "decoded_record_count": len(normal_info["records"]),
                "interpretation": (
                    "Decoded as one 8-byte signed XYZ + trailing U16 SVECTOR-like "
                    "normal per source polygon only when the bounded window is "
                    "exactly polygon_count * 8 bytes and XYZ values are within "
                    "the signed Q12 normal range. Otherwise the window remains "
                    "raw-only and possible 8-byte vectors are diagnostic candidates."
                ),
                "records_or_candidates": candidate_vectors,
            },
            "groups": group_records,
            "unsupported_groups": model.unsupported_groups,
        })

    return {
        "schema_version": 1,
        "source_format": "PC HMD (0x50) room geometry",
        "coordinate_transform": {
            "rotation_x_degrees": rotation_x,
            "face_direction": face_direction,
            "position_transform": "(x,y,z)->(x,-y,-z)" if rotation_x % 360 == 180 else None,
        },
        "color_decoding": {
            "color_storage": "4-byte packet: RGB8 plus retained fourth control/reserved byte",
            "flat_policy": "one RGB packet repeated for all polygon corners",
            "gouraud_policy": "one RGB packet per polygon corner",
            "decoded_primitive_types": {
                f"0x{key:04X}": value
                for key, value in ROOM_COLOR_LAYOUTS.items()
            },
            "other_primitive_types": (
                "raw records and unclaimed bytes are preserved; color offsets are "
                "not guessed for PC-specific layouts not included in the verified room table"
            ),
            "vertex_color_obj_fallback": "neutral white where no source RGB layout was decoded",
        },
        "models": model_records,
    }


def transform_position(
    position: tuple[int, int, int], rotation_x: int
) -> tuple[float, float, float]:
    x, y, z = position
    normalized = rotation_x % 360
    if normalized == 180:
        return float(x), float(-y), float(-z)
    if normalized == 0:
        return float(x), float(y), float(z)
    if normalized == 90:
        return float(x), float(-z), float(y)
    if normalized == 270:
        return float(x), float(z), float(-y)
    import math
    radians = math.radians(rotation_x)
    return (
        float(x),
        y * math.cos(radians) - z * math.sin(radians),
        y * math.sin(radians) + z * math.cos(radians),
    )


def export_pc_room_with_vertex_data(
    input_root: Path,
    stage_dir: Path,
    room_dir: Path,
    output_root: Path,
    rotation_x: int = 180,
    face_direction: str = "inward",
) -> dict:
    """Run the flat no-atlas exporter while temporarily enriching parsed HMDs."""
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
        shared.parse_polygons = parse_polygons_with_vertex_data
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
            f"{stage_dir.name}/{room_dir.name}: flat no-atlas exporter did not reach its room writer"
        )

    room = room_dir.name.upper()
    stage = stage_dir.name.upper()
    room_root = output_root / stage / room
    source_obj = room_root / manifest["files"]["textured_obj"]
    colored_obj_path = source_obj.with_name(
        source_obj.stem + "_vertex_color" + source_obj.suffix
    )
    color_obj_report = make_vertex_color_obj(
        source_obj, colored_obj_path, models, face_direction, rotation_x
    )
    attribute_report = build_geometry_attributes(
        models, room_root, room, rotation_x, face_direction
    )
    attributes_path = room_root / "geometry" / f"Room_{room}_geometry_attributes.json"
    attributes_path.write_text(
        json.dumps(attribute_report, indent=2), encoding="utf-8"
    )

    color_summary = {
        "decoded_polygons": sum(
            1 for model in models
            for _group, polygons in model.polygons_by_group
            for polygon in polygons
            if getattr(polygon, "vertex_color_decode_status", "").startswith("decoded_")
        ),
        "flat_polygons": sum(
            1 for model in models
            for _group, polygons in model.polygons_by_group
            for polygon in polygons
            if getattr(polygon, "vertex_color_mode", None) == "flat"
        ),
        "gouraud_polygons": sum(
            1 for model in models
            for _group, polygons in model.polygons_by_group
            for polygon in polygons
            if getattr(polygon, "vertex_color_mode", None) == "gouraud"
        ),
        "unrecognized_color_layout_polygons": sum(
            1 for model in models
            for _group, polygons in model.polygons_by_group
            for polygon in polygons
            if getattr(polygon, "vertex_color_decode_status", "") ==
               "raw_only_unrecognized_primitive_layout"
        ),
        "decoded_polygon_normals": sum(
            1 for model in models
            for _group, polygons in model.polygons_by_group
            for polygon in polygons
            if getattr(polygon, "normal_i16", None) is not None
        ),
        "unverified_normal_polygons": sum(
            1 for model in models
            for _group, polygons in model.polygons_by_group
            for polygon in polygons
            if getattr(polygon, "normal_i16", None) is None
        ),
    }
    manifest["vertex_color_export"] = {
        **color_obj_report,
        "decode_summary": color_summary,
        "rgb_source": "HMD primitive RGB packets",
        "obj_color_encoding": "Wavefront vertex extension: v x y z r g b, RGB normalized 0..1",
    }
    manifest["geometry_attributes"] = {
        "file": f"geometry/{attributes_path.name}",
        "schema_version": attribute_report["schema_version"],
        "normal_data_windows": [
            {
                "model": model["file"],
                "size_bytes": model["normal_data_window"]["size_bytes"],
                "raw_file": model["normal_data_window"]["raw_file"],
                "status": model["normal_data_window"]["status"],
                "polygon_count": model["normal_data_window"]["polygon_count"],
                "decoded_record_count": model["normal_data_window"]["decoded_record_count"],
                "interpretation": model["normal_data_window"]["interpretation"],
            }
            for model in attribute_report["models"]
        ],
        "retains": [
            "source HMD hash and pointer sections",
            "vertex positions and raw 8-byte vertex records",
            "raw normal-section data and decoded per-polygon normals when validated",
            "primitive group descriptors and raw primitive records",
            "per-corner RGB color and fourth color-packet control byte",
            "UV, CLUT, TPAGE, texture resolution and material assignment",
            "unparsed bytes inside every primitive record",
        ],
    }
    (room_root / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )

    audit_path = room_root / "texture_resolution_audit.json"
    if audit_path.is_file():
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        audit["vertex_color_export"] = manifest["vertex_color_export"]
        audit["geometry_attributes"] = manifest["geometry_attributes"]
        audit_path.write_text(json.dumps(audit, indent=2), encoding="utf-8")

    print(
        f"[NO-ATLAS-FLAT-VERTEX-DATA-OK] {stage}/{room}: "
        f"{color_summary['decoded_polygons']} polygons with decoded RGB; "
        f"{color_summary['gouraud_polygons']} Gouraud"
    )
    return manifest


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage_root", type=Path, help="PC loose asset root")
    parser.add_argument("--stage", help="Optional stage code, e.g. 0A")
    parser.add_argument("--room", help="Optional room code, e.g. 0A00")
    parser.add_argument(
        "--output", type=Path,
        default=Path("stage_export_pc_no_atlas_flat_vertex_data"),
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
            "exported_texture_files": 0,
            "decoded_color_polygons": 0,
            "flat_color_polygons": 0,
            "gouraud_color_polygons": 0,
            "decoded_polygon_normals": 0,
        }
        for stage_dir, room_dir in rooms:
            room_key = f"{stage_dir.name}/{room_dir.name.upper()}"
            try:
                manifest = export_pc_room_with_vertex_data(
                    root, stage_dir, room_dir, args.output,
                    args.rotation_x, args.face_direction,
                )
                exported += 1
                totals["exported_texture_files"] += manifest["textures"].get(
                    "exported_texture_files", 0
                )
                summary = manifest["vertex_color_export"]["decode_summary"]
                totals["decoded_color_polygons"] += summary["decoded_polygons"]
                totals["flat_color_polygons"] += summary["flat_polygons"]
                totals["gouraud_color_polygons"] += summary["gouraud_polygons"]
                totals["decoded_polygon_normals"] += summary["decoded_polygon_normals"]
            except (OSError, ValueError, struct.error, KeyError, RuntimeError) as exc:
                failures.append({"room": room_key, "error": str(exc)})
                print(f"[NO-ATLAS-FLAT-VERTEX-DATA-ERROR] {room_key}: {exc}", file=sys.stderr)

        report = {
            "method": "no-atlas UV-repeat + flat sequential textures + primitive color metadata",
            "rooms_discovered": len(rooms),
            "rooms_exported": exported,
            "room_failures": failures,
            "totals": totals,
            "color_decode_policy": (
                "Decode only the currently verified FT3/GT3/FT4/GT4 layouts. "
                "Retain raw primitive records and unparsed bytes for other layouts."
            ),
            "normal_policy": (
                "Decode one 8-byte signed XYZ plus trailing U16 normal per polygon "
                "only when the bounded normal window is exactly polygon_count * 8 "
                "bytes and every XYZ is in [-4096, 4096]; otherwise preserve raw-only."
            ),
        }
        (args.output / "pc_stage_no_atlas_flat_vertex_data_report.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        print(
            f"[NO-ATLAS-FLAT-VERTEX-DATA] Exported {exported}/{len(rooms)} rooms; "
            f"{totals['decoded_color_polygons']} RGB polygons; "
            f"{totals['gouraud_color_polygons']} Gouraud"
        )
        return 0 if exported == len(rooms) and not failures else 2
    except (OSError, ValueError, struct.error, KeyError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
