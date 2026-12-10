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
    p.add_argument("--no-reference-door-00", action="store_true", help=argparse.SUPPRESS)  # legacy no-op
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
        "qa_policy": "Every GLB must contain a single centimeter-space skeletal mesh with bind-correct inverse matrices, rigid per-block weights, exactly one OpenDoor clip, and no point-cloud fallback.",
        "animation_policy": "One independent GLB entity per DOOR_XX HMD entry. All its component tracks are synchronized in one OpenDoor clip; separate HMD entries are never merged.",
        "uv_policy": "Convert OBJ V to texture T once using T=1-V.",
        "unit_policy": "Coordinates are exported in centimeters; set Unreal glTF MeshScaleRatio to 1.0 (not 100).",
        "camera_policy": "DOOR_00 exports FIXCameraAnchor_Node_61 as a neutral animated bone. Attach a regular UCameraComponent with relative yaw 270 degrees and scale 1; no glTF camera or Sequencer is required.",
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
            # Always build the skeletal variant. The checked-in DOOR_00
            # scene is a legacy Empty-based reference and must not bypass skinning.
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
                "skin_count": validation["skin_count"],
                "skin_bind_max_matrix_error": validation["skin_bind_max_matrix_error"],
                "joint_count": validation["joint_count"],
                "skinned_mesh_node_count": validation["skinned_mesh_node_count"],
                "unit_system": validation.get("unit_system"),
                "ue_mesh_scale_ratio": validation.get("ue_mesh_scale_ratio"),
                "camera_rig": validation.get("camera_rig"),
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