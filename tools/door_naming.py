"""Human-readable names for RESPeCt door scene nodes and rigid parts.

Names describe a part's structural role. Raw HMD word offsets and block IDs
remain in glTF extras/manifest data for lossless source traceability.
"""
from __future__ import annotations

import math
from typing import Any


def make_part_stats_from_polygons(polygons_by_group: list[Any],
                                  vertices: list[tuple[float, float, float]]) -> list[dict[str, Any]]:
    """Build per-model-block triangle and bounds statistics from decoded HMD polygons."""
    by_block: dict[int, dict[str, Any]] = {}
    for group, polygons in polygons_by_group:
        block_index = getattr(group, "block_index", None)
        if block_index is None:
            continue
        item = by_block.setdefault(int(block_index), {
            "block_index": int(block_index), "triangle_count": 0, "vertex_indices": set()
        })
        for polygon in polygons:
            indices = list(getattr(polygon, "vertex_indices", ()))
            if len(indices) < 3:
                continue
            item["triangle_count"] += len(indices) - 2
            item["vertex_indices"].update(int(index) for index in indices)

    results = []
    for block_index, item in sorted(by_block.items()):
        used = sorted(item.pop("vertex_indices"))
        points = [vertices[index] for index in used if 0 <= index < len(vertices)]
        item["bounds_min"] = [min(p[i] for p in points) for i in range(3)] if points else [0.0] * 3
        item["bounds_max"] = [max(p[i] for p in points) for i in range(3)] if points else [0.0] * 3
        item["diagonal"] = math.sqrt(sum(
            (item["bounds_max"][i] - item["bounds_min"][i]) ** 2 for i in range(3)
        ))
        results.append(item)
    return results


def make_part_stats_from_obj_objects(parsed_parts: list[tuple[int, int, dict[str, Any]]],
                                     vertices: list[tuple[float, float, float]]) -> list[dict[str, Any]]:
    """Build equivalent statistics from the triangulated OBJ objects."""
    by_block: dict[int, dict[str, Any]] = {}
    for block_index, node_offset, obj in parsed_parts:
        item = by_block.setdefault(int(block_index), {
            "block_index": int(block_index), "coordinate_node_word_offset": int(node_offset),
            "triangle_count": 0, "vertex_indices": set()
        })
        for faces in obj.get("faces", {}).values():
            for face in faces:
                item["triangle_count"] += max(0, len(face) - 2)
                item["vertex_indices"].update(int(vertex[0]) for vertex in face)
    results = []
    for block_index, item in sorted(by_block.items()):
        used = sorted(item.pop("vertex_indices"))
        points = [vertices[index] for index in used if 0 <= index < len(vertices)]
        item["bounds_min"] = [min(p[i] for p in points) for i in range(3)] if points else [0.0] * 3
        item["bounds_max"] = [max(p[i] for p in points) for i in range(3)] if points else [0.0] * 3
        item["diagonal"] = math.sqrt(sum(
            (item["bounds_max"][i] - item["bounds_min"][i]) ** 2 for i in range(3)
        ))
        results.append(item)
    return results


def assign_part_roles(parts: list[dict[str, Any]]) -> dict[int, str]:
    """Name the dominant surface DoorPanel; name clearly small add-ons DoorAccessory.

    Similar-sized panels stay separate as DoorPanel_02, DoorPanel_03, etc.
    A secondary item is called an accessory only when both its bounding
    diagonal and its triangle count are substantially smaller than the main
    part. This avoids assuming every secondary part is a handle.
    """
    usable = [p for p in parts if int(p.get("triangle_count", 0)) > 0]
    if not usable:
        return {}
    ordered = sorted(
        usable,
        key=lambda p: (-float(p.get("diagonal", 0.0)),
                       -int(p.get("triangle_count", 0)), int(p["block_index"]))
    )
    main = ordered[0]
    main_size = max(float(main.get("diagonal", 0.0)), 1e-9)
    main_triangles = max(int(main.get("triangle_count", 0)), 1)
    roles: dict[int, str] = {int(main["block_index"]): "DoorPanel"}
    panel_index = 2
    accessory_index = 1
    for part in ordered[1:]:
        block_index = int(part["block_index"])
        size_ratio = float(part.get("diagonal", 0.0)) / main_size
        triangle_ratio = int(part.get("triangle_count", 0)) / main_triangles
        if size_ratio <= 0.35 and triangle_ratio <= 0.65:
            role = "DoorAccessory" if accessory_index == 1 else f"DoorAccessory_{accessory_index:02d}"
            accessory_index += 1
        else:
            role = f"DoorPanel_{panel_index:02d}"
            panel_index += 1
        roles[block_index] = role
    return roles


def _track_motion(track: dict[str, Any] | None) -> tuple[bool, bool]:
    if not track:
        return False, False
    keys = track.get("keys") or []
    if len(keys) < 2:
        return False, False
    first_translation = tuple(keys[0].get("translation_raw", (0, 0, 0)))
    first_rotation = tuple(keys[0].get("rotation_raw", (0, 0, 0)))
    translated = any(tuple(k.get("translation_raw", (0, 0, 0))) != first_translation
                     for k in keys[1:])
    rotated = any(tuple(k.get("rotation_raw", (0, 0, 0))) != first_rotation
                  for k in keys[1:])
    return translated, rotated


def build_coordinate_node_names(coordinates: dict[int, dict[str, Any]],
                                part_roles_by_node: dict[int, str],
                                camera_node_offset: int,
                                tracks: list[dict[str, Any]]) -> dict[int, str]:
    """Assign readable rig names without exposing raw node offsets in labels."""
    tracks_by_node = {
        int(t.get("coordinate_node_word_offset",
                  t.get("coordinate_node_index", -1))): t
        for t in tracks
    }
    parent_by_node = {
        int(offset): (int(node["parent_node_word_offset"])
                      if node.get("parent_node_word_offset") is not None else None)
        for offset, node in coordinates.items()
    }

    def ancestors(offset: int) -> set[int]:
        result: set[int] = set()
        visited: set[int] = set()
        current = int(offset)
        while current in parent_by_node and current not in visited:
            visited.add(current)
            result.add(current)
            parent = parent_by_node[current]
            if parent is None:
                break
            current = parent
        return result

    geometry_ancestors: set[int] = set()
    for offset in part_roles_by_node:
        geometry_ancestors.update(ancestors(offset))
    camera_chain = ancestors(camera_node_offset)

    names: dict[int, str] = {}
    used_names: set[str] = set()

    def unique(base: str) -> str:
        if base not in used_names:
            used_names.add(base)
            return base
        suffix = 2
        while f"{base}_{suffix:02d}" in used_names:
            suffix += 1
        value = f"{base}_{suffix:02d}"
        used_names.add(value)
        return value

    for offset in sorted(coordinates):
        node = coordinates[offset]
        parent = parent_by_node.get(offset)
        track = tracks_by_node.get(offset)
        translated, rotated = _track_motion(track)

        if offset == camera_node_offset:
            base = "CameraRig"
        elif offset in part_roles_by_node:
            base = part_roles_by_node[offset]
        elif offset in camera_chain:
            base = "CameraMotionRoot" if track else "CameraRigTransform"
        elif offset in geometry_ancestors:
            if track and rotated and not translated:
                base = "DoorPivot"
            elif track and translated and not rotated:
                base = "DoorSlide"
            elif track and (translated or rotated):
                base = "DoorMotionRoot"
            elif parent is None:
                base = "DoorAssemblyRoot"
            else:
                base = "DoorRigTransform"
        elif track:
            base = "DoorAuxiliaryMotion"
        elif parent is None:
            base = "DoorAssemblyRoot"
        else:
            base = "DoorRigTransform"

        names[int(offset)] = unique(base)
    return names
