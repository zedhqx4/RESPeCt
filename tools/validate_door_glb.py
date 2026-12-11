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
import re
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
    if not nodes or nodes[0].get("name") != "DoorAssetRoot":
        fail("Scene root must use the readable name DoorAssetRoot")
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
            znear = perspective.get("znear")
            if not isinstance(znear, (int, float)) or znear <= 0:
                fail(f"Perspective camera {camera_index} has an invalid znear")
            zfar = perspective.get("zfar")
            if zfar is not None and (
                not isinstance(zfar, (int, float)) or zfar <= znear
            ):
                fail(f"Perspective camera {camera_index} has an invalid zfar")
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
    if len(cameras) != 1:
        fail(f"Door GLB must contain exactly one FIX camera; found {len(cameras)}")
    if len(camera_nodes) != 1:
        fail(f"Door GLB must contain exactly one camera node; found {len(camera_nodes)}")
    camera_node_index = camera_nodes[0]
    camera_node = nodes[camera_node_index]
    if camera_node.get("name") != "GameCamera":
        fail("The FIX camera node must be named GameCamera")
    camera_extras = camera_node.get("extras", {})
    if camera_extras.get("fixCameraDriverType") != "0x07020100":
        fail("GameCamera is missing the 0x07020100 FIX Camera driver metadata")
    camera_coordinate_offset = camera_extras.get("ps1CoordinateNodeWordOffset")
    if not isinstance(camera_coordinate_offset, int):
        fail("GameCamera is missing its HMD coordinate-node word offset")
    camera_parent_index = parents.get(camera_node_index)
    if camera_parent_index is None:
        fail("GameCamera must be parented to its animated FIX Camera coordinate node")
    camera_parent = nodes[camera_parent_index]
    if camera_parent.get("name") != "CameraRig":
        fail("GameCamera must be attached to the descriptively named CameraRig node")
    if camera_parent.get("extras", {}).get("ps1CoordinateNodeWordOffset") != camera_coordinate_offset:
        fail("GameCamera parent coordinate metadata does not match its HMD node offset")
    if camera_parent.get("extras", {}).get("semanticRole") != "CameraRig":
        fail("CameraRig is missing its semantic role metadata")
    camera_track_index = camera_extras.get("animationTrackIndex")
    animated_tracks = camera_parent.get("extras", {}).get("animatedByTracks", [])
    if not isinstance(camera_track_index, int) or camera_track_index not in animated_tracks:
        fail("GameCamera parent is not animated by its recorded FIX Camera track")

    socket_nodes = [
        i for i, node in enumerate(nodes)
        if node.get("name") == "CameraComponentSocket"
    ]
    if len(socket_nodes) != 1:
        fail(
            "Door GLB must contain exactly one CameraComponentSocket; "
            f"found {len(socket_nodes)}"
        )
    socket_node_index = socket_nodes[0]
    socket_node = nodes[socket_node_index]
    if parents.get(socket_node_index) != 0 or nodes[0].get("name") != "DoorAssetRoot":
        fail("CameraComponentSocket must be a direct child of DoorAssetRoot")
    socket_extras = socket_node.get("extras", {})
    if socket_extras.get("socketSpace") != "DoorAssetRoot":
        fail("CameraComponentSocket is missing its DoorAssetRoot space metadata")
    if socket_extras.get("sourceCameraCoordinateNodeWordOffset") != camera_coordinate_offset:
        fail("CameraComponentSocket refers to a different HMD camera coordinate")
    if socket_extras.get("sourceCameraAnimationTrackIndex") != camera_track_index:
        fail("CameraComponentSocket refers to a different camera animation track")
    socket_channels = [
        channel for channel in animations[0].get("channels", [])
        if channel.get("target", {}).get("node") == socket_node_index
    ]
    socket_paths = [channel.get("target", {}).get("path") for channel in socket_channels]
    socket_animated = bool(socket_extras.get("worldSpaceAnimationBaked"))
    if socket_animated:
        if sorted(socket_paths) != ["rotation", "translation"]:
            fail(
                "Animated CameraComponentSocket must have exactly one translation "
                "and one rotation channel"
            )
        socket_input_counts = []
        for channel in socket_channels:
            sampler = animations[0]["samplers"][channel["sampler"]]
            input_accessor = require_index(
                sampler.get("input"), accessors, "CameraComponentSocket input accessor"
            )
            socket_input_counts.append(input_accessor.get("count"))
        if len(set(socket_input_counts)) != 1 or socket_input_counts[0] < 2:
            fail("CameraComponentSocket animation channels have inconsistent sample counts")
    elif socket_channels:
        fail("Static CameraComponentSocket must not have synthetic animation channels")

    camera_translation = camera_node.get("translation", [0.0, 0.0, 0.0])
    if not isinstance(camera_translation, list) or len(camera_translation) != 3:
        fail("GameCamera has an invalid local translation")
    if any(abs(float(value)) > 1e-9 for value in camera_translation):
        fail("Validated DOORANM FIX camera child must have zero local translation")

    expected_forward = camera_extras.get("expectedForwardGLTF")
    if not isinstance(expected_forward, list) or len(expected_forward) != 3:
        fail("GameCamera is missing its expected FIX-camera forward vector")
    q = camera_node.get("rotation", [0.0, 0.0, 0.0, 1.0])
    if not isinstance(q, list) or len(q) != 4:
        fail("GameCamera has an invalid quaternion")
    q_length = math.sqrt(sum(float(value) ** 2 for value in q))
    if q_length <= 1e-12:
        fail("GameCamera has a zero-length quaternion")
    x, y, z, w = [float(value) / q_length for value in q]
    if max(abs(x), abs(y), abs(z)) > 1e-9 or abs(abs(w) - 1.0) > 1e-9:
        fail("Validated DOORANM FIX camera child must have identity local rotation")
    # glTF cameras look along local -Z. Rotate that axis by the node quaternion.
    actual_forward = (
        -2.0 * (x * z + w * y),
        -2.0 * (y * z - w * x),
        -(1.0 - 2.0 * (x * x + y * y)),
    )
    expected_length = math.sqrt(sum(float(value) ** 2 for value in expected_forward))
    if expected_length <= 1e-12:
        fail("GameCamera expected forward vector is zero length")
    expected_forward = tuple(float(value) / expected_length for value in expected_forward)
    forward_dot = sum(actual_forward[i] * expected_forward[i] for i in range(3))
    if forward_dot < 0.99999:
        fail(f"GameCamera faces away from its FIX LookAt point (dot={forward_dot:.8f})")
    expected_up = camera_extras.get("actualUpGLTF")
    if not isinstance(expected_up, list) or len(expected_up) != 3:
        fail("GameCamera is missing its camera-up vector")
    actual_up = (
        2.0 * (x * y - z * w),
        1.0 - 2.0 * (x * x + z * z),
        2.0 * (y * z + x * w),
    )
    expected_up_length = math.sqrt(sum(float(value) ** 2 for value in expected_up))
    if expected_up_length <= 1e-12:
        fail("GameCamera expected up vector is zero length")
    expected_up = tuple(float(value) / expected_up_length for value in expected_up)
    up_dot = sum(actual_up[i] * expected_up[i] for i in range(3))
    if up_dot < 0.99999:
        fail(f"GameCamera roll/up axis does not match its FIX camera frame (dot={up_dot:.8f})")

    # Display names are intentionally semantic; source offsets remain in extras.
    for node_index, node in enumerate(nodes):
        name = node.get("name")
        if not isinstance(name, str) or not name.strip():
            fail(f"Scene node {node_index} has no readable name")
        if re.match(r"^(Coordinate_Node_|ModelBlock_)", name):
            fail(f"Scene node {node_index} still has a raw generated name: {name}")
        if re.search(r"_Node_\d+$", name):
            fail(f"Scene node {node_index} exposes a raw coordinate ID in its name: {name}")
        if (name != "GameCamera"
                and "ps1CoordinateNodeWordOffset" in node.get("extras", {})):
            if node.get("extras", {}).get("semanticRole") != name:
                fail(f"Scene node {node_index} has no matching semanticRole metadata")
    for mesh_index, mesh in enumerate(meshes):
        name = mesh.get("name")
        if not isinstance(name, str) or not name.strip() or name.startswith("ModelBlock_"):
            fail(f"Mesh {mesh_index} does not have a readable semantic name")

    camera_is_child_of_empty = (
        "mesh" not in camera_parent and "camera" not in camera_parent
        and "skin" not in camera_parent
    )

    return {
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
        "camera_node_name": camera_node.get("name"),
        "camera_parent_coordinate_node": camera_parent.get("name"),
        "camera_parent_coordinate_word_offset": camera_coordinate_offset,
        "named_coordinate_nodes": sum(
            1 for node in nodes
            if "ps1CoordinateNodeWordOffset" in node.get("extras", {})
        ),
        "semantic_node_names": [node.get("name") for node in nodes],
        "camera_forward_alignment_dot": forward_dot,
        "camera_up_alignment_dot": up_dot,
        "camera_track_index": camera_track_index,
        "camera_socket_node_name": socket_node.get("name"),
        "camera_socket_parent_node": nodes[parents[socket_node_index]].get("name"),
        "camera_socket_animated": socket_animated,
        "camera_socket_channel_count": len(socket_channels),
        "camera_socket_sample_count": (
            socket_input_counts[0] if socket_animated else 1
        ),
        "scene_node_count": len(nodes),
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
