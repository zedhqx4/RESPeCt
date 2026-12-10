#!/usr/bin/env python3
"""Validate the structure and references of a RESpeCt door GLB file.

Uses only the Python standard library; this is a structural check, not a
replacement for the Khronos glTF Validator or an import/playback test.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import struct
from pathlib import Path
from typing import Any


def fail(message: str) -> None:
    raise ValueError(message)


def parse_glb(path: Path) -> tuple[dict[str, Any], bytes]:
    raw = path.read_bytes()
    if len(raw) < 20:
        fail("File is too short to be a GLB")
    magic, version, total_length = struct.unpack_from("<4sII", raw, 0)
    if magic != b"glTF":
        fail("Missing GLB magic")
    if version != 2:
        fail("Only GLB version 2 is supported")
    if total_length != len(raw):
        fail("GLB header length does not match file size")

    offset = 12
    chunks: list[tuple[bytes, bytes]] = []
    while offset < len(raw):
        if offset + 8 > len(raw):
            fail("Truncated GLB chunk header")
        chunk_length, chunk_type = struct.unpack_from("<I4s", raw, offset)
        offset += 8
        end = offset + chunk_length
        if end > len(raw):
            fail("GLB chunk extends past end of file")
        chunks.append((chunk_type, raw[offset:end]))
        offset = end
    if not chunks or chunks[0][0] != b"JSON":
        fail("The first GLB chunk must be JSON")
    try:
        document = json.loads(chunks[0][1].decode("utf-8").rstrip(" \t\r\n\0"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        fail("Invalid GLB JSON chunk: " + str(exc))
    binary = b""
    if len(chunks) > 1:
        if chunks[1][0] != b"BIN\0":
            fail("The second GLB chunk is not BIN")
        binary = chunks[1][1]
    if len(chunks) > 2:
        fail("This validator expects one JSON chunk and at most one BIN chunk")
    return document, binary


def require_index(value: Any, items: list[Any], what: str) -> Any:
    if not isinstance(value, int) or value < 0 or value >= len(items):
        fail(f"Invalid {what} index: {value!r}")
    return items[value]


def validate(document: dict[str, Any], binary: bytes, raw: bytes,
             expected_triangle_count: int | None = None) -> dict[str, Any]:
    if document.get("asset", {}).get("version") != "2.0":
        fail("glTF asset.version must be 2.0")
    buffers = document.get("buffers", [])
    if buffers:
        if len(buffers) != 1:
            fail("GLB must use exactly one buffer")
        if "uri" in buffers[0]:
            fail("GLB buffer must be embedded, not external")
        if buffers[0].get("byteLength", 0) > len(binary):
            fail("Declared glTF buffer is longer than the BIN chunk")

    buffer_views = document.get("bufferViews", [])
    for i, view in enumerate(buffer_views):
        if view.get("buffer", 0) != 0:
            fail(f"bufferView {i} references a non-existent buffer")
        start = view.get("byteOffset", 0)
        length = view.get("byteLength", -1)
        if not isinstance(start, int) or not isinstance(length, int) or start < 0 or length < 0:
            fail(f"bufferView {i} has invalid offset/length")
        if start + length > len(binary):
            fail(f"bufferView {i} exceeds the BIN chunk")

    accessors = document.get("accessors", [])
    for i, accessor in enumerate(accessors):
        if "bufferView" in accessor:
            view = require_index(accessor["bufferView"], buffer_views, f"accessor {i} bufferView")
            component_sizes = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
            type_components = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4,
                               "MAT2": 4, "MAT3": 9, "MAT4": 16}
            component_size = component_sizes.get(accessor.get("componentType"))
            components = type_components.get(accessor.get("type"))
            count = accessor.get("count")
            if component_size is None or components is None or not isinstance(count, int) or count < 0:
                fail(f"accessor {i} has an invalid component type, shape, or count")
            offset = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
            needed = count * component_size * components
            if offset < view.get("byteOffset", 0) or offset + needed > view.get("byteOffset", 0) + view["byteLength"]:
                fail(f"accessor {i} exceeds its bufferView")

    meshes = document.get("meshes", [])
    total_triangles = 0
    mesh_summary = []
    for mesh_index, mesh in enumerate(meshes):
        triangle_count = 0
        vertex_count = 0
        for primitive in mesh.get("primitives", []):
            attrs = primitive.get("attributes", {})
            if "POSITION" not in attrs:
                fail(f"Mesh {mesh_index} primitive has no POSITION attribute")
            pos = require_index(attrs["POSITION"], accessors, "POSITION accessor")
            vertex_count += pos.get("count", 0)
            if "indices" in primitive:
                idx = require_index(primitive["indices"], accessors, "index accessor")
                index_count = idx.get("count", 0)
            else:
                index_count = pos.get("count", 0)
            mode = primitive.get("mode", 4)
            if mode != 4:
                fail(f"Mesh {mesh_index} contains non-triangle primitive mode {mode}; point clouds/lines are not valid door geometry")
            if index_count % 3:
                fail(f"Mesh {mesh_index} has an index count not divisible by three")
            triangle_count += index_count // 3
        total_triangles += triangle_count
        mesh_summary.append({"mesh_index": mesh_index, "name": mesh.get("name"),
                             "vertices": vertex_count, "triangles": triangle_count})

    if not meshes or total_triangles <= 0:
        fail("Door GLB contains no triangle surface geometry")
    if expected_triangle_count is not None and total_triangles != expected_triangle_count:
        fail(f"Door GLB contains {total_triangles} triangles; expected {expected_triangle_count}")

    nodes = document.get("nodes", [])
    parents: dict[int, int] = {}
    for node_index, node in enumerate(nodes):
        for child in node.get("children", []):
            if not isinstance(child, int) or child < 0 or child >= len(nodes):
                fail(f"Node {node_index} has an invalid child index")
            if child in parents:
                fail(f"Node {child} has more than one parent")
            parents[child] = node_index
        if "mesh" in node:
            require_index(node["mesh"], meshes, f"node {node_index} mesh")
        if "camera" in node:
            require_index(node["camera"], document.get("cameras", []), f"node {node_index} camera")

    # Check the node graph is acyclic.
    visiting: set[int] = set()
    visited: set[int] = set()
    def visit(node_index: int) -> None:
        if node_index in visiting:
            fail(f"Cycle in node hierarchy at node {node_index}")
        if node_index in visited:
            return
        visiting.add(node_index)
        for child in nodes[node_index].get("children", []):
            visit(child)
        visiting.remove(node_index)
        visited.add(node_index)
    for node_index in range(len(nodes)):
        visit(node_index)

    for scene in document.get("scenes", []):
        for node_index in scene.get("nodes", []):
            require_index(node_index, nodes, "scene node")

    for image_index, image in enumerate(document.get("images", [])):
        if "bufferView" in image:
            require_index(image["bufferView"], buffer_views, f"image {image_index} bufferView")

    skins = document.get("skins", [])
    if not skins:
        fail("Door GLB has no skin; skeletal import requires a glTF skin")
    for skin_index, skin in enumerate(skins):
        joints = skin.get("joints", [])
        if not joints or len(set(joints)) != len(joints):
            fail(f"Skin {skin_index} has no joints or duplicate joints")
        for joint in joints:
            require_index(joint, nodes, f"skin {skin_index} joint")
        if "inverseBindMatrices" not in skin:
            fail(f"Skin {skin_index} has no inverseBindMatrices")
        ibm = require_index(skin["inverseBindMatrices"], accessors, "inverseBindMatrices")
        if ibm.get("type") != "MAT4" or ibm.get("componentType") != 5126 or ibm.get("count") != len(joints):
            fail(f"Skin {skin_index} inverseBindMatrices count/type mismatch")
    def _mat4_mul(a, b):
        return [[sum(a[r][k] * b[k][c] for k in range(4))
                 for c in range(4)] for r in range(4)]

    def _node_local_matrix(node):
        if "matrix" in node:
            values = node["matrix"]
            if len(values) != 16:
                fail("Node matrix must contain 16 values")
            return [[float(values[c * 4 + r]) for c in range(4)]
                    for r in range(4)]
        t = node.get("translation", [0.0, 0.0, 0.0])
        q = node.get("rotation", [0.0, 0.0, 0.0, 1.0])
        scale = node.get("scale", [1.0, 1.0, 1.0])
        x, y, z, w = [float(value) for value in q]
        rotation = [
            [1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
            [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
            [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)],
        ]
        return [
            [rotation[row][col] * float(scale[col]) for col in range(3)] + [float(t[row])]
            for row in range(3)
        ] + [[0.0, 0.0, 0.0, 1.0]]

    global_cache = {}
    def _node_global_matrix(node_index):
        if node_index in global_cache:
            return global_cache[node_index]
        local = _node_local_matrix(nodes[node_index])
        parent = parents.get(node_index)
        result = (_mat4_mul(_node_global_matrix(parent), local)
                  if parent is not None else local)
        global_cache[node_index] = result
        return result

    skin_bind_max_matrix_error = 0.0
    skinned_mesh_nodes = 0
    for node_index, node in enumerate(nodes):
        if "mesh" not in node:
            continue
        if "skin" not in node:
            fail(f"Mesh node {node_index} is not attached to a skin")
        skin = require_index(node["skin"], skins, f"node {node_index} skin")
        joints = skin["joints"]
        mesh_global = _node_global_matrix(node_index)
        ibm_accessor = require_index(skin["inverseBindMatrices"], accessors, "inverseBindMatrices")
        ibm_view = require_index(ibm_accessor.get("bufferView"), buffer_views, "inverseBindMatrices bufferView")
        ibm_base = ibm_view.get("byteOffset", 0) + ibm_accessor.get("byteOffset", 0)
        ibm_stride = ibm_view.get("byteStride", 64)
        for joint_slot, joint_node in enumerate(joints):
            packed = struct.unpack_from("<16f", binary, ibm_base + joint_slot * ibm_stride)
            inverse_bind = [[packed[col * 4 + row] for col in range(4)] for row in range(4)]
            reconstructed_mesh = _mat4_mul(_node_global_matrix(joint_node), inverse_bind)
            for row in range(4):
                for col in range(4):
                    skin_bind_max_matrix_error = max(
                        skin_bind_max_matrix_error,
                        abs(reconstructed_mesh[row][col] - mesh_global[row][col])
                    )
        if skin_bind_max_matrix_error > 1e-3:
            fail(f"Skin bind matrices do not preserve the bind pose (max matrix error {skin_bind_max_matrix_error:.6g})")
        skinned_mesh_nodes += 1
        mesh = require_index(node["mesh"], meshes, f"node {node_index} mesh")
        for primitive in mesh.get("primitives", []):
            attrs = primitive.get("attributes", {})
            if "JOINTS_0" not in attrs or "WEIGHTS_0" not in attrs:
                fail(f"Mesh node {node_index} primitive lacks JOINTS_0/WEIGHTS_0")
            ja = require_index(attrs["JOINTS_0"], accessors, "JOINTS_0")
            wa = require_index(attrs["WEIGHTS_0"], accessors, "WEIGHTS_0")
            pos = require_index(attrs.get("POSITION"), accessors, "POSITION")
            if ja.get("type") != "VEC4" or ja.get("componentType") != 5123 or ja.get("count") != wa.get("count") or ja.get("count") != pos.get("count") or wa.get("type") != "VEC4" or wa.get("componentType") != 5126:
                fail(f"Mesh node {node_index} has incompatible joint/weight accessors")
            jview = require_index(ja.get("bufferView"), buffer_views, "JOINTS_0 bufferView")
            wview = require_index(wa.get("bufferView"), buffer_views, "WEIGHTS_0 bufferView")
            jstart = jview.get("byteOffset", 0) + ja.get("byteOffset", 0)
            wstart = wview.get("byteOffset", 0) + wa.get("byteOffset", 0)
            for vertex in range(ja["count"]):
                joint_row = struct.unpack_from("<4H", binary, jstart + vertex * 8)
                weight_row = struct.unpack_from("<4f", binary, wstart + vertex * 16)
                if any(j >= len(joints) for j in joint_row):
                    fail(f"Mesh node {node_index} has a joint index outside its skin")
                if any(weight < -1e-6 for weight in weight_row) or abs(sum(weight_row) - 1.0) > 1e-4:
                    fail(f"Mesh node {node_index} has invalid weights (negative or not normalized)")
    if skinned_mesh_nodes == 0:
        fail("Door GLB has no skinned mesh nodes")

    animations = document.get("animations", [])
    if len(animations) != 1 or animations[0].get("name") != "OpenDoor":
        fail("Door GLB must contain exactly one OpenDoor animation entity")
    if not animations[0].get("channels"):
        fail("OpenDoor animation has no channels")
    channel_summary = []
    for animation_index, animation in enumerate(animations):
        samplers = animation.get("samplers", [])
        for channel in animation.get("channels", []):
            sampler = require_index(channel.get("sampler"), samplers, "animation sampler")
            target = channel.get("target", {})
            node_index = target.get("node")
            require_index(node_index, nodes, "animation target node")
            if target.get("path") not in ("translation", "rotation", "scale", "weights"):
                fail(f"Animation {animation_index} has an unsupported target path")
            input_accessor = require_index(sampler.get("input"), accessors, "animation input accessor")
            require_index(sampler.get("output"), accessors, "animation output accessor")
            interpolation = sampler.get("interpolation", "LINEAR")
            if interpolation not in ("LINEAR", "STEP", "CUBICSPLINE"):
                fail(f"Animation {animation_index} has an invalid interpolation")
            channel_summary.append({
                "animation_index": animation_index,
                "node": nodes[node_index].get("name", str(node_index)),
                "path": target["path"],
                "interpolation": interpolation,
                "samples": input_accessor.get("count"),
            })

    cameras = document.get("cameras", [])
    camera_summary = []
    for camera_index, camera in enumerate(cameras):
        if camera.get("type") == "perspective":
            perspective = camera.get("perspective", {})
            yfov = perspective.get("yfov")
            aspect = perspective.get("aspectRatio")
            if not isinstance(yfov, (int, float)) or not (0 < yfov < math.pi):
                fail(f"Perspective camera {camera_index} has an invalid yfov")
            if aspect is not None and (not isinstance(aspect, (int, float)) or aspect <= 0):
                fail(f"Perspective camera {camera_index} has an invalid aspectRatio")
            extras = camera.get("extras", {})
            camera_summary.append({
                "name": camera.get("name"),
                "yfov_degrees": math.degrees(yfov),
                "aspect_ratio": aspect,
                "projection_distance_ps1": extras.get("projectionDistancePS1"),
                "source_viewport": extras.get("sourceViewport"),
                "horizontal_fov_degrees": extras.get("horizontalFovDegrees"),
            })

    images = document.get("images", [])
    embedded_images = sum(1 for image in images if "bufferView" in image)
    camera_nodes = [i for i, node in enumerate(nodes) if "camera" in node]
    camera_is_child_of_empty = False
    if len(camera_nodes) == 1:
        camera_node_index = camera_nodes[0]
        parent_index = parents.get(camera_node_index)
        if parent_index is not None:
            parent_node = nodes[parent_index]
            camera_is_child_of_empty = (
                "mesh" not in parent_node and "camera" not in parent_node
                and "skin" not in parent_node
            )

    extras = document.get('extras', {})
    unit_system = extras.get('unitSystem')
    ue_mesh_scale_ratio = extras.get('ueMeshScaleRatio')
    camera_rig = extras.get('cameraRig')
    if unit_system == 'centimeters' and ue_mesh_scale_ratio != 1.0:
        fail('Centimeter GLB must declare Unreal MeshScaleRatio=1.0')
    if camera_rig:
        if document.get('cameras'):
            fail('Procedural camera-rig GLB must use a bone anchor, not a glTF camera object')
        anchor_name = camera_rig.get('anchorBone')
        anchor_index = next((i for i, n in enumerate(nodes) if n.get('name') == anchor_name), None)
        if anchor_index is None:
            fail('Camera rig anchor bone is missing from the node hierarchy')
        if not any(anchor_index in skin.get('joints', []) for skin in skins):
            fail('Camera rig anchor is not a joint in the skeletal mesh')
    return {
        "unit_system": unit_system,
        "ue_mesh_scale_ratio": ue_mesh_scale_ratio,
        "camera_rig": camera_rig,
        "glb_header_valid": True,
        "gltf_version": document["asset"]["version"],
        "glb_bytes": len(raw),
        "mesh_count": len(meshes),
        "mesh_summary": mesh_summary,
        "triangle_count_total": total_triangles,
        "image_count": len(images),
        "embedded_image_count": embedded_images,
        "camera_count": len(cameras),
        "camera_summary": camera_summary,
        "camera_is_child_of_empty": camera_is_child_of_empty,
        "scene_node_count": len(nodes),
        "skin_count": len(skins),
        "joint_count": sum(len(skin.get("joints", [])) for skin in skins),
        "skinned_mesh_node_count": skinned_mesh_nodes,
        "skin_bind_max_matrix_error": skin_bind_max_matrix_error,
        "animation_count": len(animations),
        "animation_channel_count": len(channel_summary),
        "animation_samples_per_channel": sorted({c["samples"] for c in channel_summary}),
        "channels": channel_summary,
        "hierarchy_parent_indices": {str(k): v for k, v in sorted(parents.items())},
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("glb", type=Path, help="GLB file to validate")
    parser.add_argument("--output", type=Path, help="Optional JSON report path")
    parser.add_argument("--expected-triangles", type=int,
                        help="Expected surface triangle total from the door manifest")
    args = parser.parse_args()
    try:
        raw = args.glb.read_bytes()
        document, binary = parse_glb(args.glb)
        report = validate(document, binary, raw, args.expected_triangles)
        rendered = json.dumps(report, indent=2)
        print(rendered)
        if args.output:
            args.output.write_text(rendered + "\n", encoding="utf-8")
        return 0
    except (OSError, ValueError, struct.error) as exc:
        print("ERROR: " + str(exc))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
