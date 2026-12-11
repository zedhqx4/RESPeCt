# RESPeCt GLB -> FBX skeletal door exporter
# Blender 2.79 / Python 3.5 compatible.
#
# Usage:
#   blender.exe --background --python convert_door_glb_to_fbx_blender279.py -- input.glb output_folder
#   blender.exe --background --python convert_door_glb_to_fbx_blender279.py -- glb_folder output_folder
#
# This consumes the already-built animated GLB. It does not read/rebuild OBJ,
# animation.json, or DOORANM.BIN. Every GLB node becomes a bone so the original
# rigid-part hierarchy and all synchronized node animation survive as a
# Skeletal Mesh + one baked OpenDoor take.

import bpy
import json
import math
import os
import struct
import sys
from mathutils import Matrix, Vector


FPS = 30
BONE_LENGTH = 0.05

# The socket basis is derived from the imported camera at runtime.
# UE CameraComponent local axes are +X forward / +Z up. The source GLB
# camera axes are -Z forward / +Y up. Never copy a preselected Euler or
# quaternion: construct a proper orthonormal frame from the actual camera.


def log(message):
    print("[RESPeCt FBX] " + str(message))


def camera_socket_world_matrix(camera_obj):
    """Build the socket world frame from the camera's evaluated world axes."""
    camera_world = camera_obj.matrix_world.copy()
    camera_basis = camera_world.to_3x3()

    forward = camera_basis * Vector((0.0, 0.0, -1.0))
    up = camera_basis * Vector((0.0, 1.0, 0.0))
    if forward.length < 1e-8 or up.length < 1e-8:
        raise RuntimeError("GameCamera has a degenerate forward/up basis")

    forward.normalize()
    up.normalize()
    up = up - forward * up.dot(forward)
    if up.length < 1e-8:
        raise RuntimeError("GameCamera forward and up axes are parallel")
    up.normalize()

    # UE's component frame is X-forward, Z-up; its Y axis is Z cross X.
    right = up.cross(forward)
    if right.length < 1e-8:
        raise RuntimeError("Could not derive CameraComponentSocket right axis")
    right.normalize()
    up = forward.cross(right)
    up.normalize()

    # Matrix constructor takes rows; transpose the three world-space columns.
    basis = Matrix((forward, right, up)).transposed()
    result = basis.to_4x4()
    result.translation = camera_world.to_translation()
    return result


def validate_camera_socket_axes(camera_matrix, socket_matrix, label):
    """Fail export unless socket X/Z exactly follow camera forward/up."""
    camera_basis = camera_matrix.to_3x3()
    socket_basis = socket_matrix.to_3x3()

    expected_forward = camera_basis * Vector((0.0, 0.0, -1.0))
    expected_up = camera_basis * Vector((0.0, 1.0, 0.0))
    actual_forward = socket_basis * Vector((1.0, 0.0, 0.0))
    actual_right = socket_basis * Vector((0.0, 1.0, 0.0))
    actual_up = socket_basis * Vector((0.0, 0.0, 1.0))

    vectors = (expected_forward, expected_up, actual_forward,
               actual_right, actual_up)
    if any(vector.length < 1e-8 for vector in vectors):
        raise RuntimeError("Degenerate camera/socket axis during " + label)
    for vector in vectors:
        vector.normalize()

    expected_right = expected_up.cross(expected_forward)
    expected_right.normalize()
    expected_up = expected_forward.cross(expected_right)
    expected_up.normalize()

    forward_dot = actual_forward.dot(expected_forward)
    right_dot = actual_right.dot(expected_right)
    up_dot = actual_up.dot(expected_up)
    if min(forward_dot, right_dot, up_dot) < 0.99999:
        raise RuntimeError(
            "CameraComponentSocket orientation mismatch during %s: "
            "forward=%.8f right=%.8f up=%.8f" %
            (label, forward_dot, right_dot, up_dot)
        )

    translation_error = (
        socket_matrix.to_translation() - camera_matrix.to_translation()
    ).length
    if translation_error > 1e-5:
        raise RuntimeError(
            "CameraComponentSocket is displaced from GameCamera during %s: %.8f" %
            (label, translation_error)
        )



def validate_socket_basis(socket_matrix, label):
    """Validate a calibrated UE camera frame without forcing it to match GameCamera."""
    basis = socket_matrix.to_3x3()
    axes = [
        basis * Vector((1.0, 0.0, 0.0)),
        basis * Vector((0.0, 1.0, 0.0)),
        basis * Vector((0.0, 0.0, 1.0)),
    ]
    if any(axis.length < 1e-8 for axis in axes):
        raise RuntimeError("CameraComponentSocket has a degenerate axis during " + label)
    for axis in axes:
        axis.normalize()
    dots = (
        abs(axes[0].dot(axes[1])),
        abs(axes[0].dot(axes[2])),
        abs(axes[1].dot(axes[2])),
    )
    determinant = basis.determinant()
    if max(dots) > 1e-4 or determinant < 0.999 or determinant > 1.001:
        raise RuntimeError(
            "CameraComponentSocket is not a right-handed orthonormal frame "
            "during %s: orthogonality=%r determinant=%.8f" %
            (label, dots, determinant)
        )


def validate_socket_matches_camera_position(camera_matrix, socket_matrix, label):
    error = (
        socket_matrix.to_translation() - camera_matrix.to_translation()
    ).length
    if error > 1e-4:
        raise RuntimeError(
            "CameraComponentSocket position differs from GameCamera during %s: %.8f" %
            (label, error)
        )


def validate_socket_pose_matches_source(arm_obj, socket_pose, socket_obj, label):
    pose_world = arm_obj.matrix_world * socket_pose.matrix
    source_world = socket_obj.matrix_world
    error = max(
        abs(pose_world[row][column] - source_world[row][column])
        for row in range(4) for column in range(4)
    )
    if error > 1e-4:
        raise RuntimeError(
            "CameraComponentSocket bone diverges from imported GLB node during %s: %.8f" %
            (label, error)
        )


def matrix3_rows(matrix):
    basis = matrix.to_3x3()
    return [[float(basis[row][column]) for column in range(3)]
            for row in range(3)]


def read_glb_document(path):
    raw = open(path, "rb").read()
    if len(raw) < 20:
        raise RuntimeError("GLB is too short: " + path)
    magic, version, total = struct.unpack_from("<4sII", raw, 0)
    if magic != b"glTF" or version != 2 or total != len(raw):
        raise RuntimeError("Invalid GLB 2.0 header: " + path)
    offset = 12
    while offset < len(raw):
        size, kind = struct.unpack_from("<I4s", raw, offset)
        offset += 8
        chunk = raw[offset:offset + size]
        offset += size
        if kind == b"JSON":
            return json.loads(chunk.decode("utf-8").rstrip(" \t\r\n\0"))
    raise RuntimeError("GLB has no JSON chunk: " + path)


def ensure_gltf_importer():
    if hasattr(bpy.ops.import_scene, "gltf"):
        return
    try:
        import addon_utils
        addon_utils.enable("io_scene_gltf2", default_set=True)
    except Exception as exc:
        raise RuntimeError(
            "Could not enable the Blender 2.79 Khronos glTF importer: " + str(exc)
        )
    if not hasattr(bpy.ops.import_scene, "gltf"):
        raise RuntimeError(
            "Install/enable the Khronos glTF-Blender-IO 2.79 add-on first."
        )


def clear_scene():
    active = bpy.context.object
    if active is not None and active.mode != "OBJECT":
        try:
            bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:
            pass
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    for action in list(bpy.data.actions):
        if action.users == 0:
            bpy.data.actions.remove(action)


def object_depth(obj):
    depth = 0
    parent = obj.parent
    visited = set()
    while parent is not None:
        key = parent.as_pointer()
        if key in visited:
            raise RuntimeError("Cycle in imported GLB object hierarchy at " + obj.name)
        visited.add(key)
        depth += 1
        parent = parent.parent
    return depth


def unique_bone_name(name, used):
    base = name.strip() or "DoorNode"
    value = base
    suffix = 2
    while value in used:
        value = "%s_%02d" % (base, suffix)
        suffix += 1
    used.add(value)
    return value


def find_camera_object(objects):
    cameras = [obj for obj in objects if obj.type == "CAMERA"]
    if len(cameras) != 1:
        raise RuntimeError(
            "Expected exactly one imported GLB camera object; found %d" % len(cameras)
        )
    camera = cameras[0]
    if camera.name != "GameCamera":
        raise RuntimeError("Imported camera is not GameCamera: " + camera.name)
    if camera.parent is None or camera.parent.name != "CameraRig":
        raise RuntimeError(
            "GameCamera must be parented to the source camera coordinate bone "
            "'CameraRig'; got parent %r" %
            (camera.parent.name if camera.parent else None)
        )
    return camera


def find_camera_socket_object(objects, camera_obj):
    sockets = [obj for obj in objects if obj.name == "CameraComponentSocket"]
    if len(sockets) != 1:
        raise RuntimeError(
            "Expected exactly one GLB CameraComponentSocket node; found %d" %
            len(sockets)
        )
    socket = sockets[0]
    root = camera_obj
    while root.parent is not None:
        root = root.parent
    if root.name != "DoorAssetRoot":
        raise RuntimeError("The imported GLB root must be DoorAssetRoot")
    if socket.parent != root:
        raise RuntimeError(
            "CameraComponentSocket must be a direct child of DoorAssetRoot; "
            "the socket carries its own per-door world-space animation"
        )
    # Identity relative rotation in Unreal must preserve the real FIX view.
    # Reject centroid-aimed or otherwise rotated sockets before building FBX.
    validate_camera_socket_axes(
        camera_obj.matrix_world, socket.matrix_world, "imported GLB rest pose"
    )
    validate_socket_basis(socket.matrix_world, "imported GLB rest pose")
    validate_socket_matches_camera_position(
        camera_obj.matrix_world, socket.matrix_world, "imported GLB rest pose"
    )
    if socket.parent == camera_obj:
        raise RuntimeError(
            "CameraComponentSocket must not inherit its transform through GameCamera"
        )
    return socket


def build_armature(scene, nodes, camera_obj, socket_obj, door_id):
    arm_data = bpy.data.armatures.new(door_id + "_Skeleton")
    arm_obj = bpy.data.objects.new(door_id + "_Armature", arm_data)
    scene.objects.link(arm_obj)
    arm_obj.matrix_world = Matrix.Identity(4)

    ordered = sorted(nodes, key=lambda obj: (object_depth(obj), obj.name))
    bone_names = {}
    used_names = set()

    bpy.context.scene.objects.active = arm_obj
    arm_obj.select = True
    bpy.ops.object.mode_set(mode="EDIT")

    edit_bones = {}
    for source in ordered:
        name = unique_bone_name(source.name, used_names)
        bone_names[source.name] = name
        bone = arm_data.edit_bones.new(name)
        bone.matrix = source.matrix_world.copy()
        bone.length = BONE_LENGTH
        bone.use_deform = True
        edit_bones[source.name] = bone

    for source in ordered:
        parent = source.parent
        if parent is not None and parent.name in edit_bones:
            edit_bones[source.name].parent = edit_bones[parent.name]
            edit_bones[source.name].use_connect = False

    camera_bone_name = bone_names[camera_obj.name]
    socket_bone_name = bone_names[socket_obj.name]
    socket_parent_bone_name = bone_names[socket_obj.parent.name]
    if edit_bones[socket_obj.name].parent != edit_bones[socket_obj.parent.name]:
        raise RuntimeError(
            "CameraComponentSocket bone parent does not match its GLB root-space parent"
        )
    if socket_parent_bone_name == camera_bone_name:
        raise RuntimeError(
            "CameraComponentSocket must not inherit its transform through the GameCamera bone"
        )
    edit_bones[socket_obj.name].use_deform = False

    bpy.ops.object.mode_set(mode="OBJECT")
    arm_obj.select = False
    scene.update()
    return arm_obj, bone_names, camera_bone_name, socket_bone_name, socket_parent_bone_name, ordered


def make_skinned_meshes(scene, nodes, arm_obj, bone_names):
    output_meshes = []
    armature_inverse = arm_obj.matrix_world.inverted()
    for source in nodes:
        if source.type != "MESH" or source.data is None:
            continue
        source_world = source.matrix_world.copy()
        mesh = source.data.copy()
        mesh.transform(armature_inverse * source_world)
        mesh.update()

        mesh_obj = bpy.data.objects.new(source.name, mesh)
        scene.objects.link(mesh_obj)
        mesh_obj.parent = arm_obj
        mesh_obj.matrix_parent_inverse = Matrix.Identity(4)
        mesh_obj.matrix_world = Matrix.Identity(4)

        group = mesh_obj.vertex_groups.new(name=bone_names[source.name])
        indices = [vertex.index for vertex in mesh.vertices]
        if indices:
            group.add(indices, 1.0, "REPLACE")

        modifier = mesh_obj.modifiers.new("DoorArmature", "ARMATURE")
        modifier.object = arm_obj
        modifier.use_vertex_groups = True
        modifier.use_bone_envelopes = False
        output_meshes.append(mesh_obj)

    if not output_meshes:
        raise RuntimeError("GLB has no mesh objects to bind to the skeleton")
    return output_meshes


def join_skinned_meshes(scene, output_meshes, door_id):
    # UE should receive one Skeletal Mesh asset. Joining retains each component's
    # separate vertex group, so rigid pieces still follow their own bone.
    for obj in scene.objects:
        obj.select = False
    for obj in output_meshes:
        obj.select = True
    scene.objects.active = output_meshes[0]
    if len(output_meshes) > 1:
        bpy.ops.object.join()
    joined = scene.objects.active
    joined.name = door_id + "_SkeletalMesh"
    joined.data.name = door_id + "_SkeletalMesh"
    return [joined]


def validate_built_rig(arm_obj, output_meshes, source_nodes, bone_names,
                       camera_bone_name, socket_name, socket_parent_bone_name,
                       action, frame_range):
    if len(output_meshes) != 1:
        raise RuntimeError("Expected one combined Skeletal Mesh object")
    mesh_obj = output_meshes[0]
    bones = arm_obj.data.bones
    if bones.get(camera_bone_name) is None:
        raise RuntimeError("GameCamera bone is missing from the armature")
    socket_bone = bones.get(socket_name)
    if socket_bone is None or socket_bone.parent is None:
        raise RuntimeError("CameraComponentSocket is missing or has no parent")
    if socket_bone.parent.name != socket_parent_bone_name:
        raise RuntimeError(
            "CameraComponentSocket is not parented to its independent root-space bone"
        )
    if socket_bone.parent.name == camera_bone_name:
        raise RuntimeError("CameraComponentSocket still inherits through GameCamera")

    camera_bone = bones.get(camera_bone_name)
    validate_socket_basis(socket_bone.matrix_local, "armature rest pose")
    if socket_bone.parent is None or socket_bone.parent.name != socket_parent_bone_name:
        raise RuntimeError("CameraComponentSocket rest-pose parent mismatch")
    if camera_bone.parent is None or "CameraRig" not in camera_bone.parent.name:
        raise RuntimeError("GameCamera bone is not parented to CameraRig")

    armature_modifiers = [
        modifier for modifier in mesh_obj.modifiers
        if modifier.type == "ARMATURE" and modifier.object == arm_obj
    ]
    if not armature_modifiers:
        raise RuntimeError("Combined Skeletal Mesh has no modifier for this armature")

    vertex_groups = {group.name: group for group in mesh_obj.vertex_groups}
    for source in source_nodes:
        if source.type != "MESH":
            continue
        bone_name = bone_names[source.name]
        group = vertex_groups.get(bone_name)
        if group is None:
            raise RuntimeError("Rigid mesh has no vertex group for bone " + bone_name)
        assigned = sum(
            1 for vertex in mesh_obj.data.vertices
            if any(item.group == group.index and item.weight > 0.0
                   for item in vertex.groups)
        )
        if assigned <= 0:
            raise RuntimeError("Rigid mesh bone group has no weighted vertices: " + bone_name)

    if frame_range is not None:
        if action is None or action.name != "OpenDoor" or len(action.fcurves) == 0:
            raise RuntimeError("Imported GLB animation was not baked into OpenDoor")
    elif action is not None:
        raise RuntimeError("Unexpected OpenDoor action without a source frame range")

    log("Rig QA passed: %d bones, 1 skeletal mesh, %d rigid source parts." %
        (len(bones), len(output_meshes), sum(
            1 for source in source_nodes if source.type == "MESH"
        )))


def animation_frame_range(nodes):
    minimum = None
    maximum = None
    for obj in nodes:
        animation_data = obj.animation_data
        if animation_data is None or animation_data.action is None:
            continue
        for curve in animation_data.action.fcurves:
            for point in curve.keyframe_points:
                frame = float(point.co.x)
                minimum = frame if minimum is None else min(minimum, frame)
                maximum = frame if maximum is None else max(maximum, frame)
    if maximum is None:
        return None
    return int(math.floor(minimum)), int(math.ceil(maximum))


def bake_scene_animation(scene, arm_obj, nodes, bone_names, camera_obj,
                         socket_obj, socket_name, frame_range):
    if frame_range is None:
        log("GLB has no imported transform keys; exporting a static skeletal asset.")
        return None

    start, end = frame_range
    if end < start:
        raise RuntimeError("Invalid imported GLB animation frame range")
    scene.frame_start = start
    scene.frame_end = end
    scene.render.fps = FPS
    scene.render.fps_base = 1.0

    action = bpy.data.actions.new("OpenDoor")
    arm_obj.animation_data_create()
    arm_obj.animation_data.action = action
    for pose_bone in arm_obj.pose.bones:
        pose_bone.rotation_mode = "QUATERNION"

    ordered = sorted(nodes, key=lambda obj: (object_depth(obj), obj.name))
    socket_pose = arm_obj.pose.bones[socket_name]

    for frame in range(start, end + 1):
        scene.frame_set(frame)
        scene.update()

        for source in ordered:
            pose_bone = arm_obj.pose.bones[bone_names[source.name]]
            pose_bone.matrix = source.matrix_world.copy()

        # The GLB socket is a separate root-level bone. Its per-door keys were
        # baked from the evaluated camera world matrix, so it does not depend on
        # UE/FBX composing a camera-bone child transform correctly.
        scene.update()
        # The socket is not merely required to be a valid orthogonal frame:
        # it must point exactly where the evaluated source GameCamera points.
        validate_camera_socket_axes(
            camera_obj.matrix_world, socket_obj.matrix_world,
            "source animation frame %d" % frame
        )
        validate_socket_basis(
            socket_obj.matrix_world,
            "source animation frame %d" % frame
        )
        validate_socket_matches_camera_position(
            camera_obj.matrix_world, socket_obj.matrix_world,
            "source animation frame %d" % frame
        )
        validate_socket_pose_matches_source(
            arm_obj, socket_pose, socket_obj,
            "skeletal animation frame %d" % frame
        )

        for pose_bone in arm_obj.pose.bones:
            pose_bone.keyframe_insert(
                data_path="location", frame=frame, group=pose_bone.name
            )
            pose_bone.keyframe_insert(
                data_path="rotation_quaternion", frame=frame, group=pose_bone.name
            )
            pose_bone.keyframe_insert(
                data_path="scale", frame=frame, group=pose_bone.name
            )

    for curve in action.fcurves:
        for point in curve.keyframe_points:
            point.interpolation = "LINEAR"
        curve.update()

    log("Baked OpenDoor: frames %d-%d at %d FPS." % (start, end, FPS))
    return action


def camera_metadata(document, camera_obj, socket_obj, camera_bone_name, socket_name):
    nodes = document.get("nodes", [])
    camera_index = None
    for index, node in enumerate(nodes):
        if node.get("name") == "GameCamera":
            camera_index = index
            break
    if camera_index is None:
        raise RuntimeError("GLB JSON has no GameCamera node")
    camera_node = nodes[camera_index]
    extras = camera_node.get("extras", {})
    socket_nodes = [
        node for node in nodes
        if node.get("name") == "CameraComponentSocket"
    ]
    if len(socket_nodes) != 1:
        raise RuntimeError(
            "GLB JSON must contain exactly one CameraComponentSocket node"
        )
    socket_extras = socket_nodes[0].get("extras", {})
    parent_index = None
    for index, node in enumerate(nodes):
        if camera_index in node.get("children", []):
            parent_index = index
            break
    parent_name = nodes[parent_index].get("name") if parent_index is not None else None
    return {
        "camera_object": camera_obj.name,
        "camera_bone": camera_bone_name,
        "camera_parent_bone": parent_name,
        "camera_component_socket_bone": socket_name,
        "camera_component_socket_parent_bone": socket_obj.parent.name,
        "camera_component_socket_space": "DoorAssetRoot; independent per-door calibrated transform",
        "camera_component_socket_metadata": dict(socket_extras),
        "camera_component_socket_calibration_applied": bool(
            socket_extras.get("manualCalibrationApplied", False)
        ),
        "camera_component_socket_calibration_degrees": socket_extras.get(
            "calibrationAngleDegrees"
        ),
        "camera_component_socket_target_world": socket_extras.get(
            "calibrationTargetWorld"
        ),
        "camera_component_socket_parent_bone": socket_obj.parent.name,
        "camera_component_socket_local_rotation_required": [0.0, 0.0, 0.0],
        "ps1_coordinate_node_word_offset": extras.get("ps1CoordinateNodeWordOffset"),
        "animation_track_index": extras.get("animationTrackIndex"),
        "forward_gltf": extras.get("actualForwardGLTF", [0.0, 0.0, -1.0]),
        "up_gltf": extras.get("actualUpGLTF", [0.0, 1.0, 0.0]),
        "socket_basis_in_camera_local_space": matrix3_rows(
            camera_obj.matrix_world.inverted() * socket_obj.matrix_world
        ),
        "socket_basis_source": (
            "per-door calibrated CameraComponentSocket GLB node; use the "
            "imported bone transform as-is and attach CameraComponent with "
            "identity relative rotation"
        ),
        "socket_axis_mapping": {
            "unreal_camera_forward_plus_x": "GLB camera forward",
            "unreal_camera_up_plus_z": "GLB camera up",
            "unreal_camera_right_plus_y": "negative GLB camera right"
        },
        "attach_camera_component_with_identity_relative_transform": True,
        "fixed_yaw_correction": False
    }


def export_one(glb_path, output_root):
    document = read_glb_document(glb_path)
    door_id = os.path.splitext(os.path.basename(glb_path))[0]
    parent_name = os.path.basename(os.path.dirname(os.path.dirname(glb_path)))
    if parent_name.startswith("DOOR_"):
        door_id = parent_name
    elif not door_id.startswith("DOOR_"):
        door_id = "DOOR_" + door_id

    clear_scene()
    scene = bpy.context.scene
    scene.render.fps = FPS
    scene.render.fps_base = 1.0
    scene.frame_start = 0
    scene.frame_end = 1
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1.0

    ensure_gltf_importer()
    log("Importing existing animated GLB: " + glb_path)
    bpy.ops.import_scene.gltf(filepath=glb_path)
    # The armature rest pose must come from the exact GLB initial state.
    scene.frame_set(0)
    scene.update()

    imported = list(bpy.context.scene.objects)
    if not imported:
        raise RuntimeError("glTF importer created no scene objects")
    camera_obj = find_camera_object(imported)
    socket_obj = find_camera_socket_object(imported, camera_obj)

    # Only objects belonging to the GLB scene are present after clear_scene().
    # GameCamera and CameraComponentSocket are imported GLB nodes and become
    # bones; no synthetic socket bone or post-import quaternion is introduced.
    nodes = imported
    for obj in nodes:
        if obj.type == "MESH" and obj.data is None:
            raise RuntimeError("Mesh object has no mesh datablock: " + obj.name)

    glb_animations = document.get("animations", [])
    if len(glb_animations) > 1:
        raise RuntimeError("Expected one OpenDoor clip per HMD GLB; found %d" %
                           len(glb_animations))
    if glb_animations and glb_animations[0].get("name") != "OpenDoor":
        raise RuntimeError("GLB animation is not named OpenDoor")
    if glb_animations and not glb_animations[0].get("channels"):
        raise RuntimeError("GLB OpenDoor clip contains no animation channels")

    frame_range = animation_frame_range(nodes)
    if glb_animations and glb_animations[0].get("channels") and frame_range is None:
        raise RuntimeError(
            "GLB contains OpenDoor channels, but Blender imported no object actions; "
            "refusing to export a static FBX without animation."
        )
    arm_obj, bone_names, camera_bone_name, socket_name, socket_parent_bone_name, ordered = build_armature(
        scene, nodes, camera_obj, socket_obj, door_id
    )
    source_mesh_count = sum(1 for obj in nodes if obj.type == "MESH")
    output_meshes = make_skinned_meshes(scene, nodes, arm_obj, bone_names)
    output_meshes = join_skinned_meshes(scene, output_meshes, door_id)
    action = bake_scene_animation(
        scene, arm_obj, nodes, bone_names, camera_obj, socket_obj,
        socket_name, frame_range
    )
    validate_built_rig(
        arm_obj, output_meshes, nodes, bone_names,
        camera_bone_name, socket_name, socket_parent_bone_name, action, frame_range
    )

    # Capture camera names/IDs before deleting the imported source objects.
    metadata = camera_metadata(
        document, camera_obj, socket_obj, camera_bone_name, socket_name
    )
    metadata["skeleton_bone_count"] = len(arm_obj.data.bones)
    metadata["skeleton_bones"] = [bone.name for bone in arm_obj.data.bones]
    metadata["rigid_part_nodes"] = [
        {"mesh_node": obj.name, "bone": bone_names[obj.name]}
        for obj in nodes if obj.type == "MESH"
    ]

    # Keep source actions alive until baking is complete, then remove their
    # source objects so the FBX contains only one armature and its skinned mesh.
    for source in nodes:
        bpy.data.objects.remove(source, do_unlink=True)
    scene.update()

    output_dir = os.path.join(output_root, door_id)
    if not os.path.isdir(output_dir):
        os.makedirs(output_dir)
    fbx_path = os.path.join(output_dir, door_id + ".fbx")

    for obj in scene.objects:
        obj.select = False
    arm_obj.select = True
    for mesh_obj in output_meshes:
        mesh_obj.select = True
    scene.objects.active = arm_obj

    export_result = bpy.ops.export_scene.fbx(
        filepath=fbx_path,
        check_existing=False,
        use_selection=True,
        global_scale=1.0,
        apply_unit_scale=True,
        axis_forward="-Z",
        axis_up="Y",
        object_types={"ARMATURE", "MESH"},
        use_mesh_modifiers=True,
        mesh_smooth_type="FACE",
        use_armature_deform_only=False,
        add_leaf_bones=False,
        primary_bone_axis="Y",
        secondary_bone_axis="X",
        use_custom_props=True,
        bake_anim=(action is not None),
        bake_anim_use_all_bones=True,
        bake_anim_use_nla_strips=False,
        bake_anim_use_all_actions=False,
        bake_anim_force_startend_keying=True,
        bake_anim_step=1.0,
        bake_anim_simplify_factor=0.0,
        path_mode="COPY",
        embed_textures=True
    )
    if "FINISHED" not in export_result:
        raise RuntimeError("Blender FBX exporter did not finish: %r" % (export_result,))
    if not os.path.isfile(fbx_path) or os.path.getsize(fbx_path) < 128:
        raise RuntimeError("FBX exporter returned without creating a valid-sized file")

    metadata["source_glb"] = os.path.abspath(glb_path)
    metadata["fbx"] = os.path.abspath(fbx_path)
    metadata["animation"] = "OpenDoor" if action is not None else None
    metadata["rigid_source_mesh_count"] = source_mesh_count
    metadata["skeletal_mesh_object_count"] = len(output_meshes)
    metadata["fps"] = FPS
    metadata["frame_range"] = list(frame_range) if frame_range is not None else None
    metadata_path = os.path.join(output_dir, door_id + ".camera_socket.json")
    with open(metadata_path, "w") as handle:
        json.dump(metadata, handle, indent=2, sort_keys=True)

    log("%s exported: %s" % (door_id, fbx_path))
    log("Bones: %d; skinned mesh objects: %d; camera socket bone: %s" %
        (len(arm_obj.data.bones), len(output_meshes), socket_name))
    return fbx_path


def main():
    args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    if len(args) != 2:
        raise RuntimeError(
            "Usage: blender.exe --background --python %s -- <GLB file or folder> <output folder>"
            % os.path.basename(__file__)
        )
    source_path = os.path.abspath(os.path.expandvars(args[0]))
    output_root = os.path.abspath(os.path.expandvars(args[1]))
    if not os.path.exists(source_path):
        raise RuntimeError("Input GLB path does not exist: " + source_path)
    if not os.path.isdir(output_root):
        os.makedirs(output_root)

    if os.path.isfile(source_path):
        if not source_path.lower().endswith(".glb"):
            raise RuntimeError("Input file must be .glb: " + source_path)
        glb_files = [source_path]
    else:
        glb_files = []
        for root, dirs, files in os.walk(source_path):
            dirs.sort()
            for filename in sorted(files):
                if filename.lower().endswith(".glb"):
                    glb_files.append(os.path.join(root, filename))
    if not glb_files:
        raise RuntimeError("No GLB files found under: " + source_path)

    ensure_gltf_importer()
    results = []
    errors = []
    for glb_path in glb_files:
        try:
            results.append(export_one(glb_path, output_root))
        except Exception as exc:
            errors.append({"glb": glb_path, "error": str(exc)})
            log("ERROR %s: %s" % (glb_path, exc))
    report = {
        "glbs_requested": len(glb_files),
        "fbx_exported": len(results),
        "errors": errors,
        "fbx_files": results
    }
    report_path = os.path.join(output_root, "FBX_BUILD_REPORT.json")
    with open(report_path, "w") as handle:
        json.dump(report, handle, indent=2, sort_keys=True)
    log("Built %d/%d FBX files; report: %s" %
        (len(results), len(glb_files), report_path))
    if errors:
        raise RuntimeError("One or more GLB-to-FBX conversions failed; inspect report.")


main()
