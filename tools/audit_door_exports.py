#!/usr/bin/env python3
"""Audit the completeness of every door export before GLB generation."""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import export_stage_rooms as stage  # noqa: E402


def obj_face_counts(path: Path):
    total = 0
    by_block = Counter()
    current_block = None
    pending_block = None
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if line.startswith("# RESPeCtPart"):
            # Current exports keep source IDs in a metadata comment so the
            # visible Blender object name can stay semantic (DoorPanel, etc.).
            metadata = {}
            for token in line.split()[2:]:
                if "=" in token:
                    key, value = token.split("=", 1)
                    metadata[key] = value
            try:
                pending_block = int(metadata["block"])
            except (KeyError, ValueError) as exc:
                raise ValueError(f"Invalid RESPeCtPart metadata in {path}: {line}") from exc
        elif line.startswith("o "):
            if pending_block is not None:
                current_block = pending_block
            else:
                # Compatibility with exports produced before semantic naming.
                match = re.search(r"_Block_(\d+)_Node_", line)
                current_block = int(match.group(1)) if match else None
            pending_block = None
        elif line.startswith("f "):
            total += 1
            if current_block is not None:
                by_block[current_block] += 1
    return total, by_block


def audit(root: Path):
    errors = []
    warnings = []
    records = []
    manifests = sorted(root.glob("DOOR_*/manifest.json"))
    summary_path = root / "summary.json"
    if not summary_path.is_file():
        errors.append("summary.json is missing")
        summary = {}
    else:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        if summary.get("doors_exported") != len(manifests):
            errors.append(
                f"summary says {summary.get('doors_exported')} exports; "
                f"found {len(manifests)} manifests"
            )
        if summary.get("errors"):
            errors.append(f"export summary contains {len(summary['errors'])} extraction errors")

    for manifest_path in manifests:
        door_dir = manifest_path.parent
        door_id = door_dir.name[5:]
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        geometry = manifest.get("geometry", {})
        door_errors = []
        polygon_count = int(geometry.get("polygons", 0))
        expected_triangles = int(geometry.get(
            "expected_triangles_from_primitives", geometry.get("triangles_exported", 0)
        ))
        emitted_triangles = int(geometry.get("triangles_exported", 0))

        unsupported = [
            u for u in geometry.get("unsupported_groups", [])
            if int(u.get("count", 0)) > 0
        ]
        if unsupported:
            door_errors.append(f"{len(unsupported)} unsupported drawable primitive descriptor(s)")
        if not polygon_count:
            door_errors.append("zero decoded polygons")
        if expected_triangles <= 0:
            door_errors.append("zero expected surface triangles")
        if emitted_triangles != expected_triangles:
            door_errors.append(
                f"manifest triangle count {emitted_triangles} != expected {expected_triangles}"
            )
        if int(geometry.get("geometry_obj_faces", -1)) != expected_triangles:
            door_errors.append(
                f"manifest OBJ face count {geometry.get('geometry_obj_faces')} "
                f"!= expected {expected_triangles}"
            )

        expected_block_faces = {}
        for block in geometry.get("model_blocks", []):
            bi = int(block["block_index"])
            block_unsupported = [
                u for u in block.get("unsupported_groups", [])
                if int(u.get("count", 0)) > 0
            ]
            if block_unsupported:
                door_errors.append(
                    f"block {bi}: {len(block_unsupported)} unsupported drawable descriptor(s)"
                )
            expected = 0
            for group in block.get("groups", []):
                raw_type = int(group["raw_type"], 16) & 0xFFFF
                spec = stage.PRIMITIVES.get(raw_type)
                if spec is None:
                    door_errors.append(f"block {bi}: unknown primitive type {group['raw_type']}")
                    continue
                expected += int(group["count"]) * (
                    2 if len(spec["index_offsets"]) == 4 else 1
                )
            expected_block_faces[bi] = expected

        geometry_obj = door_dir / "geometry" / f"DOOR_{door_id}_geometry.obj"
        if not geometry_obj.is_file():
            door_errors.append("geometry-only OBJ is missing")
            actual_faces, block_faces = 0, Counter()
        else:
            actual_faces, block_faces = obj_face_counts(geometry_obj)
            if actual_faces != expected_triangles:
                door_errors.append(
                    f"geometry-only OBJ has {actual_faces} faces; expected {expected_triangles}"
                )
            for bi, expected in expected_block_faces.items():
                actual = block_faces.get(bi, 0)
                if actual != expected:
                    door_errors.append(
                        f"block {bi} has {actual} OBJ faces; expected {expected}"
                    )

        unresolved = int(geometry.get("unresolved_texture_polygons", 0))
        untextured = int(geometry.get("untextured_polygons", 0))
        textured_obj = door_dir / "geometry" / f"DOOR_{door_id}_textured.obj"
        if unresolved:
            if textured_obj.exists():
                door_errors.append("textured OBJ exists despite unresolved texture mappings")
            warnings.append(
                f"DOOR_{door_id}: {unresolved} polygon(s) use geometry-only fallback "
                "because their TIM/CLUT/UV association is unresolved"
            )
        elif not textured_obj.is_file():
            door_errors.append("textured/material OBJ is missing despite complete texture resolution")
        else:
            textured_faces, _ = obj_face_counts(textured_obj)
            if textured_faces != expected_triangles:
                door_errors.append(
                    f"textured OBJ has {textured_faces} faces; expected {expected_triangles}"
                )

        record = {
            "door_id": door_id,
            "vertices": geometry.get("vertices", 0),
            "polygons": polygon_count,
            "untextured_polygons": untextured,
            "expected_triangles": expected_triangles,
            "geometry_obj_faces": actual_faces,
            "unsupported_descriptors": len(unsupported),
            "unresolved_texture_polygons": unresolved,
            "status": "FAIL" if door_errors else "PASS",
            "errors": door_errors,
        }
        records.append(record)
        errors.extend([f"DOOR_{door_id}: {message}" for message in door_errors])

    result = {
        "doors_found": len(manifests),
        "doors_passed": sum(1 for r in records if r["status"] == "PASS"),
        "doors_failed": sum(1 for r in records if r["status"] == "FAIL"),
        "total_polygons": sum(int(r["polygons"]) for r in records),
        "total_triangles": sum(int(r["expected_triangles"]) for r in records),
        "warnings": warnings,
        "errors": errors,
        "doors": records,
    }
    (root / "EXPORT_AUDIT.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export_root", type=Path)
    args = parser.parse_args()
    result = audit(args.export_root)
    print(
        f"Door geometry audit: {result['doors_passed']}/{result['doors_found']} PASS; "
        f"{result['doors_failed']} FAIL"
    )
    print(
        f"Surfaces: {result['total_polygons']} polygons / "
        f"{result['total_triangles']} triangles"
    )
    for item in result["errors"]:
        print("ERROR:", item, file=sys.stderr)
    for item in result["warnings"]:
        print("WARNING:", item)
    return 0 if not result["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
