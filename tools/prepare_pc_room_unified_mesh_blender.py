#!/usr/bin/env python3
"""Prepare the exact-welded PC room OBJ in Blender and apply corner attributes.

Run with:
  blender --background --python tools/prepare_pc_room_unified_mesh_blender.py -- \
    --obj path/to/Room_0006_unified.obj \
    --attributes path/to/Room_0006_corner_attributes.json \
    --output path/to/Room_0006.blend [--lightmap]

The unified OBJ already contains one object and exact-welded positions. This
script never runs Merge by Distance. UVs stay on loops, and source RGB is added
as a CORNER color attribute (or legacy vertex-color layer on old Blender).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def arguments_after_separator(argv):
    if "--" in argv:
        return argv[argv.index("--") + 1:]
    return argv[1:]


def set_active(obj):
    import bpy
    if hasattr(bpy.context, "view_layer"):
        bpy.context.view_layer.objects.active = obj
    else:
        bpy.context.scene.objects.active = obj


def set_selected(obj, selected):
    if hasattr(obj, "select_set"):
        obj.select_set(selected)
    else:
        obj.select = selected


def import_single_obj(path: Path):
    import bpy

    before = {obj.name for obj in bpy.data.objects}
    if hasattr(bpy.ops.wm, "obj_import"):
        operator = bpy.ops.wm.obj_import
        props = operator.get_rna_type().properties
        kwargs = {"filepath": str(path)}
        if "forward_axis" in props:
            kwargs["forward_axis"] = "NEGATIVE_Z"
        if "up_axis" in props:
            kwargs["up_axis"] = "Y"
        if "use_split_objects" in props:
            kwargs["use_split_objects"] = False
        if "use_split_groups" in props:
            kwargs["use_split_groups"] = False
        operator(**kwargs)
    elif hasattr(bpy.ops, "import_scene") and hasattr(bpy.ops.import_scene, "obj"):
        bpy.ops.import_scene.obj(
            filepath=str(path),
            axis_forward="-Z",
            axis_up="Y",
            use_split_objects=False,
            use_split_groups=False,
        )
    else:
        raise RuntimeError("This Blender installation has no Wavefront OBJ importer")

    imported = [obj for obj in bpy.data.objects if obj.name not in before]
    mesh_objects = [obj for obj in imported if obj.type == "MESH"]
    if len(mesh_objects) != 1:
        raise RuntimeError(
            "Unified OBJ must import as exactly one mesh object; "
            f"Blender created {len(mesh_objects)} mesh object(s)"
        )
    return mesh_objects[0]


def add_corner_colors(mesh, faces):
    """Apply RGB values in output OBJ face/loop order; unknown colors get alpha 0."""
    if len(mesh.polygons) != len(faces):
        raise RuntimeError(
            f"Imported polygon count {len(mesh.polygons)} does not match "
            f"corner sidecar face count {len(faces)}"
        )

    if hasattr(mesh, "color_attributes"):
        layer = mesh.color_attributes.get("SourceColor")
        if layer is None:
            layer = mesh.color_attributes.new(
                name="SourceColor", type="FLOAT_COLOR", domain="CORNER"
            )
    elif hasattr(mesh, "vertex_colors"):
        layer = mesh.vertex_colors.get("SourceColor")
        if layer is None:
            layer = mesh.vertex_colors.new(name="SourceColor")
    else:
        raise RuntimeError("This Blender version has no mesh corner color layer API")

    for polygon, face in zip(mesh.polygons, faces):
        corners = face["corners"]
        if polygon.loop_total != len(corners):
            raise RuntimeError(
                f"Face {face['face_index']} has {polygon.loop_total} loops; "
                f"sidecar has {len(corners)} corners"
            )
        polygon.use_smooth = bool(face.get("smooth_shading", False))
        loop_start = polygon.loop_start
        for local_corner, corner in enumerate(corners):
            rgb = corner.get("color_rgb_u8")
            if rgb is None or not corner.get("color_source_known", False):
                rgba = (1.0, 1.0, 1.0, 0.0)
            else:
                rgba = (
                    float(rgb[0]) / 255.0,
                    float(rgb[1]) / 255.0,
                    float(rgb[2]) / 255.0,
                    1.0,
                )
            layer.data[loop_start + local_corner].color = rgba

    return {
        "layer": "SourceColor",
        "domain": "CORNER" if hasattr(mesh, "color_attributes") else "legacy_loop_color",
        "corner_count": sum(len(face["corners"]) for face in faces),
        "unknown_color_corners_alpha_zero": True,
    }


def generate_optional_lightmap_uv(obj, layer_name: str, margin: float):
    """Generate a second UV layer with Blender's Smart UV Project, only on request."""
    import bpy

    mesh = obj.data
    if mesh.uv_layers.get(layer_name) is not None:
        raise RuntimeError(f"UV layer {layer_name!r} already exists")

    layer = mesh.uv_layers.new(name=layer_name)
    mesh.uv_layers.active_index = len(mesh.uv_layers) - 1

    set_selected(obj, True)
    set_active(obj)
    if bpy.context.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")

    try:
        operator = bpy.ops.uv.smart_project
        props = operator.get_rna_type().properties
        kwargs = {}
        if "island_margin" in props:
            kwargs["island_margin"] = margin
        if "angle_limit" in props:
            kwargs["angle_limit"] = 66.0
        operator(**kwargs)
    except Exception as exc:
        bpy.ops.object.mode_set(mode="OBJECT")
        mesh.uv_layers.remove(layer)
        raise RuntimeError(f"Lightmap UV generation failed: {exc}") from exc

    bpy.ops.object.mode_set(mode="OBJECT")
    return {
        "layer": layer_name,
        "generator": "Blender Smart UV Project",
        "island_margin": margin,
        "baked_image_created": False,
    }


def main(argv=None):
    import bpy

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--obj", required=True, type=Path)
    parser.add_argument("--attributes", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--lightmap", action="store_true")
    parser.add_argument("--lightmap-layer", default="LightmapUV")
    parser.add_argument("--lightmap-margin", type=float, default=0.02)
    args = parser.parse_args(arguments_after_separator(sys.argv) if argv is None else argv)

    if not args.obj.is_file():
        raise FileNotFoundError(args.obj)
    if not args.attributes.is_file():
        raise FileNotFoundError(args.attributes)

    with args.attributes.open("r", encoding="utf-8") as handle:
        sidecar = json.load(handle)

    if sidecar.get("domain") != "CORNER":
        raise ValueError("Corner sidecar must declare domain=CORNER")
    if not sidecar.get("coordinate_weld", {}).get("mode") == "exact":
        raise ValueError("Refusing a sidecar that does not declare exact position welding")

    obj = import_single_obj(args.obj)
    mesh = obj.data
    expected_vertices = int(sidecar["welded_vertex_count"])
    if len(mesh.vertices) != expected_vertices:
        raise RuntimeError(
            f"OBJ importer returned {len(mesh.vertices)} vertices; "
            f"sidecar declares {expected_vertices}. No distance-based welding is attempted."
        )

    color_result = add_corner_colors(mesh, sidecar["faces"])
    mesh.update(calc_edges=True)

    lightmap_result = None
    if args.lightmap:
        lightmap_result = generate_optional_lightmap_uv(
            obj, args.lightmap_layer, args.lightmap_margin
        )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(args.output))
    print(json.dumps({
        "blend": str(args.output),
        "object": obj.name,
        "mesh_vertices": len(mesh.vertices),
        "mesh_polygons": len(mesh.polygons),
        "mesh_loops": len(mesh.loops),
        "corner_colors": color_result,
        "lightmap_uv": lightmap_result,
        "exact_weld_performed_by_exporter": True,
        "merge_by_distance_used": False,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
