#!/usr/bin/env python3
"""Build independent glTF 2.0 scenes for RESpeCt door HMD entries."""
import argparse
import json
import shutil
from pathlib import Path

from door_glb_scene import build_one
from door_glb_core import Buffer, obj_v_to_gltf, mesh_primitives


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("export_root", type=Path)
    p.add_argument("--output-root", type=Path)
    p.add_argument("--door", action="append", default=[])
    p.add_argument("--no-reference-door-00", action="store_true")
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
        "animation_policy": "One independent GLB entity per DOOR_XX HMD entry. All its component tracks are synchronized in one OpenDoor clip; separate HMD entries are never merged.",
        "uv_policy": "Convert OBJ V to glTF T once using T=1-V.",
    }
    ref = Path(__file__).resolve().parent / "examples" / "doors" / "DOOR_00" / "DOOR_00.glb"
    for door in ids:
        folder = root / f"DOOR_{door}"
        dst = out / f"DOOR_{door}" / "scene" / f"DOOR_{door}.glb"
        if dst.exists():
            dst.unlink()
        try:
            if door == "00" and not a.no_reference_door_00 and ref.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ref, dst)
                result = {"door_id": door, "path": str(dst), "reference_scene": True,
                          "bytes": dst.stat().st_size}
            else:
                result = build_one(folder, dst)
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