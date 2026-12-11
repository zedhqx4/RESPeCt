#!/usr/bin/env python3
"""Build independent glTF 2.0 scenes for RESpeCt door HMD entries."""
import argparse
import json
from pathlib import Path

from door_glb_scene import build_one
import validate_door_glb
from door_glb_core import Buffer, obj_v_to_gltf, mesh_primitives


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("export_root", type=Path)
    p.add_argument("--output-root", type=Path)
    p.add_argument("--door", action="append", default=[])
    p.add_argument("--report", type=Path)
    a = p.parse_args()
    root = a.export_root.resolve()
    out = (a.output_root or a.export_root).resolve()
    if not root.is_dir():
        p.error(f"Missing export directory: {root}")
    ids = ([x.upper().removeprefix("0X").zfill(2) for x in a.door]
           if a.door else sorted(x.name[5:] for x in root.glob("DOOR_*") if x.is_dir()))
    report = {
        "doors_requested": len(ids), "doors_built": 0, "errors": [], "doors": [],
        "qa_policy": "Every GLB must contain surface triangles matching the manifest, one OpenDoor clip, one GameCamera under CameraRig, semantic names for all rig/geometry nodes, source HMD IDs retained in extras, no non-triangle primitives, and no vertex-cloud fallback.",
        "animation_policy": "One independent GLB entity per DOOR_XX HMD entry. All its component tracks are synchronized in one OpenDoor clip; separate HMD entries are never merged.",
        "uv_policy": "Convert OBJ V to glTF T once using T=1-V.",
    }
    for door in ids:
        folder = root / f"DOOR_{door}"
        dst = out / f"DOOR_{door}" / "scene" / f"DOOR_{door}.glb"
        if dst.exists():
            dst.unlink()
        try:
            manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
            geometry = manifest.get("geometry", {})
            unsupported = [item for item in geometry.get("unsupported_groups", [])
                           if int(item.get("count", 0)) > 0]
            for block in geometry.get("model_blocks", []):
                unsupported.extend(item for item in block.get("unsupported_groups", [])
                                   if int(item.get("count", 0)) > 0)
            if unsupported:
                raise ValueError(f"undecoded drawable primitive descriptors remain: {unsupported}")
            expected_triangles = int(geometry.get(
                "expected_triangles_from_primitives", geometry.get("triangles_exported", 0)
            ))
            if expected_triangles <= 0:
                raise ValueError("manifest reports zero expected surface triangles")
            result = build_one(folder, dst)
            raw = dst.read_bytes()
            gltf, binary = validate_door_glb.parse_glb(dst)
            validation = validate_door_glb.validate(
                gltf, binary, raw, expected_triangle_count=expected_triangles
            )
            result["validation"] = {
                "status": "passed",
                "triangle_count": validation["triangle_count_total"],
                "expected_triangle_count": expected_triangles,
                "animation_count": validation["animation_count"],
                "animation_channel_count": validation["animation_channel_count"],
                "camera_count": validation["camera_count"],
                "camera_node_name": validation["camera_node_name"],
                "camera_parent_coordinate_node": validation["camera_parent_coordinate_node"],
                "camera_parent_coordinate_word_offset": validation["camera_parent_coordinate_word_offset"],
                "camera_forward_alignment_dot": validation["camera_forward_alignment_dot"],
                "camera_up_alignment_dot": validation["camera_up_alignment_dot"],
                "camera_track_index": validation["camera_track_index"],
                "named_coordinate_nodes": validation["named_coordinate_nodes"],
                "semantic_node_names": validation["semantic_node_names"],
                "point_cloud_fallback": False,
                "sha256": validation["sha256"],
            }
            report["doors"].append(result)
            report["doors_built"] += 1
            print(f"DOOR_{door}: OK")
        except Exception as e:
            if dst.exists():
                dst.unlink()
            report["errors"].append({"door_id": door, "error": str(e)})
            print(f"DOOR_{door}: ERROR: {e}")
    rp = a.report or out / "GLB_BUILD_REPORT.json"
    rp.parent.mkdir(parents=True, exist_ok=True)
    rp.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Built {report['doors_built']}/{len(ids)}; report: {rp}")
    return 0 if not report["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())