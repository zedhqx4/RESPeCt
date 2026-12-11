"""glTF scene assembly and animation sampling for door HMD entities."""
import json
import math
import re
import struct
from pathlib import Path
from door_glb_core import UNIT, FPS, Buffer, initial_quat, key_quat, quat_from_matrix, read_obj, read_mtl, mesh_primitives
from door_fix_camera import fix_camera_local_pose
from door_naming import (
    assign_part_roles,
    build_coordinate_node_names,
    make_part_stats_from_obj_objects,
)


def _identity4():
    return [[1.0 if r == c else 0.0 for c in range(4)] for r in range(4)]


def _quat_matrix(q):
    x, y, z, w = [float(v) for v in q]
    n = math.sqrt(x*x + y*y + z*z + w*w)
    if n < 1e-12:
        raise ValueError("zero quaternion in camera ancestor")
    x, y, z, w = x/n, y/n, z/n, w/n
    return [
        [1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
        [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
        [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)],
    ]


def _trs_matrix(translation, rotation):
    result = _identity4()
    basis = _quat_matrix(rotation)
    for r in range(3):
        for c in range(3):
            result[r][c] = basis[r][c]
        result[r][3] = float(translation[r])
    return result


def _mul4(a, b):
    return [[sum(a[r][k] * b[k][c] for k in range(4))
             for c in range(4)] for r in range(4)]


def _normalize3(v):
    length = math.sqrt(sum(float(x) * float(x) for x in v))
    if length < 1e-10:
        raise ValueError("degenerate camera axis while building UE socket")
    return [float(x) / length for x in v]


def _cross3(a, b):
    return [
        a[1]*b[2] - a[2]*b[1],
        a[2]*b[0] - a[0]*b[2],
        a[0]*b[1] - a[1]*b[0],
    ]


def _camera_socket_world_samples(coords, camera_node_offset, sampled_tracks):
    """Evaluate the HMD camera coordinate hierarchy and make a UE-axis socket.

    Animated coordinate tracks replace that coordinate's local TRS at runtime;
    they are not multiplied by the coordinate record's static initial matrix.
    Static ancestors retain their initial coordinate matrix. The final socket
    is emitted in DoorAssetRoot space, so it is independent of parent-bone
    rotation composition in downstream FBX/Unreal importers.
    """
    chain = []
    offset = int(camera_node_offset)
    seen = set()
    while offset is not None:
        if offset in seen:
            raise ValueError("cycle in camera coordinate parent chain")
        if offset not in coords:
            raise ValueError("camera parent coordinate %d is missing" % offset)
        seen.add(offset)
        chain.append(offset)
        parent = coords[offset].get("parent_node_word_offset")
        offset = None if parent is None else int(parent)
    chain.reverse()

    maximum_frame = max(
        [sampled_tracks[offset][0][-1]
         for offset in chain
         if offset in sampled_tracks and sampled_tracks[offset][0]]
        or [0]
    )
    frames = list(range(int(maximum_frame) + 1))
    positions = []
    rotations = []

    for frame in frames:
        world = _identity4()
        for node_offset in chain:
            sampled = sampled_tracks.get(node_offset)
            if sampled is not None:
                sample_frames, translations, quaternions, _loop = sampled
                index = max(0, min(int(frame), len(sample_frames) - 1))
                translation = translations[index]
                rotation = quaternions[index]
            else:
                raw = coords[node_offset].get("initial_transform_raw", {})
                t = raw.get("translation_s32", [0, 0, 0])
                translation = (t[0] * UNIT, -t[1] * UNIT, -t[2] * UNIT)
                rotation = initial_quat(raw.get(
                    "matrix_rotation_3x3_s16",
                    [4096, 0, 0, 0, 4096, 0, 0, 0, 4096]
                ))
            world = _mul4(world, _trs_matrix(translation, rotation))

        # glTF camera: local -Z forward, +Y up.
        forward = _normalize3([
            -world[r][2] for r in range(3)
        ])
        up = _normalize3([
            world[r][1] for r in range(3)
        ])
        # UE CameraComponent: local +X forward, +Z up, +Y right.
        right = _normalize3(_cross3(up, forward))
        up = _normalize3(_cross3(forward, right))
        socket_basis = [
            [forward[r], right[r], up[r]] for r in range(3)
        ]
        positions.append([world[r][3] for r in range(3)])
        rotations.append(quat_from_matrix(socket_basis))

    return frames, positions, rotations


def _append_camera_component_socket(doc, buf, samplers, channels,
                                    coords, camera_node_offset,
                                    camera_track_index, sampled_tracks, door):
    frames, positions, rotations = _camera_socket_world_samples(
        coords, camera_node_offset, sampled_tracks
    )
    socket_index = len(doc["nodes"])
    doc["nodes"].append({
        "name": "CameraComponentSocket",
        "translation": positions[0],
        "rotation": rotations[0],
        "extras": {
            "semanticRole": "CameraComponentSocket",
            "socketSpace": "DoorAssetRoot",
            "sourceCameraCoordinateNodeWordOffset": int(camera_node_offset),
            "sourceCameraAnimationTrackIndex": int(camera_track_index),
            "worldSpaceAnimationBaked": len(frames) > 1,
            "sampleCount": len(frames),
            "axisRule": (
                "socket +X = evaluated GameCamera -Z forward; "
                "+Z = evaluated GameCamera +Y up; +Y = +Z cross +X"
            ),
            "sourceCameraAxesPreserved": True,
            "centroidTargetingUsed": False,
            "cameraRelativeRotationRequired": [0.0, 0.0, 0.0],
            "fixedCommonQuaternion": False,
        },
    })
    doc["nodes"][0].setdefault("children", []).append(socket_index)

    if len(frames) > 1:
        times = [float(frame) / FPS for frame in frames]
        time_accessor = buf.acc(times, "SCALAR", bounds=True)
        translation_accessor = buf.acc(positions, "VEC3")
        rotation_accessor = buf.acc(rotations, "VEC4")
        sampler_index = len(samplers)
        samplers.append({
            "input": time_accessor,
            "output": translation_accessor,
            "interpolation": "LINEAR",
        })
        channels.append({
            "sampler": sampler_index,
            "target": {"node": socket_index, "path": "translation"},
        })
        sampler_index = len(samplers)
        samplers.append({
            "input": time_accessor,
            "output": rotation_accessor,
            "interpolation": "LINEAR",
        })
        channels.append({
            "sampler": sampler_index,
            "target": {"node": socket_index, "path": "rotation"},
        })

    doc.setdefault("extras", {})["cameraComponentSocket"] = {
        "node": "CameraComponentSocket",
        "parent": "DoorAssetRoot",
        "sourceCameraCoordinateNodeWordOffset": int(camera_node_offset),
        "sourceCameraAnimationTrackIndex": int(camera_track_index),
        "sampleCount": len(frames),
        "worldSpaceAnimation": len(frames) > 1,
        "staticWhenCameraHierarchyHasNoAnimation": len(frames) == 1,
        "source": "evaluated HMD camera coordinate hierarchy per frame",
        "sourceCameraAxesPreserved": True,
        "centroidTargetingUsed": False,
        "cameraRelativeRotationRequired": [0.0, 0.0, 0.0],
    }
    return socket_index


def sample_track(track):
    keys = track.get('keys') or []
    if not keys:
        return None

    def at(frame, field):
        if frame <= float(keys[0]['runtime_frame_start_at_speed']):
            return [float(x) for x in keys[0][field]]
        for i in range(len(keys) - 1):
            a = float(keys[i]['runtime_frame_start_at_speed'])
            b = float(keys[i + 1]['runtime_frame_start_at_speed'])
            if frame <= b:
                if b <= a:
                    return [float(x) for x in keys[i + 1][field]]
                t = (frame - a) / (b - a)
                return [float(x) + (float(y) - float(x)) * t for x, y in zip(keys[i][field], keys[i + 1][field])]
        return [float(x) for x in keys[-1][field]]
    starts = [float(k['runtime_frame_start_at_speed']) for k in keys]
    looping = track.get('stop_reason') == 'loop'
    end = round(starts[-1]) if looping else max(round(sum((float(k.get('duration_frames_at_speed') or 0) for k in keys))), math.ceil(starts[-1]))
    end = max(1, int(end))
    frames = list(range(int(end) + 1))
    ts = []
    qs = []
    prev = None
    for f in frames:
        t = at(f, 'translation_raw')
        ts.append((t[0] * UNIT, -t[1] * UNIT, -t[2] * UNIT))
        q = key_quat(at(f, 'rotation_raw'))
        if prev is not None and sum((a * b for a, b in zip(q, prev))) < 0:
            q = [-x for x in q]
        qs.append(q)
        prev = q
    return (frames, ts, qs, looping)


def build_one(folder, outpath):
    door = folder.name[5:]
    manifest = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
    anim = json.loads((folder / 'animation.json').read_text(encoding='utf-8'))
    geometry_info = manifest.get('geometry', {})
    unsupported = [u for u in geometry_info.get('unsupported_groups', [])
                   if int(u.get('count', 0)) > 0]
    for block in geometry_info.get('model_blocks', []):
        unsupported.extend(u for u in block.get('unsupported_groups', [])
                           if int(u.get('count', 0)) > 0)
    if unsupported:
        raise ValueError(f"DOOR_{door}: undecoded drawable primitive descriptors remain: {unsupported}")
    expected_triangles = int(geometry_info.get(
        'expected_triangles_from_primitives', geometry_info.get('triangles_exported', 0)
    ))
    gd = folder / 'geometry'
    tobj = gd / f'DOOR_{door}_textured.obj'
    gobj = gd / f'DOOR_{door}_geometry.obj'
    obj = tobj if tobj.is_file() else gobj
    if not obj.is_file():
        raise FileNotFoundError(f'Missing textured or geometry-only OBJ: {gd}')
    verts, uvs, objects = read_obj(obj)
    materials = read_mtl(gd / f'DOOR_{door}.mtl') if obj == tobj else {}
    source_obj_triangles = sum(
        max(0, len(face) - 2)
        for item in objects for faces in item["faces"].values() for face in faces
    )
    if source_obj_triangles <= 0:
        raise ValueError(f"DOOR_{door}: OBJ contains vertices but no surface faces")
    if expected_triangles and source_obj_triangles != expected_triangles:
        raise ValueError(
            f"DOOR_{door}: OBJ has {source_obj_triangles} surface triangles; "
            f"manifest expects {expected_triangles}"
        )
    if not expected_triangles:
        expected_triangles = source_obj_triangles
    doc = {'asset': {'version': '2.0', 'generator': 'RESPeCt door GLB builder'}, 'scene': 0, 'scenes': [{'name': f'DOOR_{door}', 'nodes': [0]}], 'nodes': [{'name': 'DoorAssetRoot', 'children': []}], 'meshes': [], 'materials': [{'name': 'UntexturedFallback', 'pbrMetallicRoughness': {'baseColorFactor': [0.72, 0.72, 0.72, 1], 'metallicFactor': 0, 'roughnessFactor': 1}, 'doubleSided': True}], 'textures': [], 'images': [], 'samplers': [{'magFilter': 9729, 'minFilter': 9987, 'wrapS': 10497, 'wrapT': 10497}], 'animations': [], 'cameras': [], 'extras': {'doorId': door, 'assetEntity': {'id': f'DOOR_{door}', 'kind': 'door', 'sourceHmdEntry': door, 'independentHmdEntity': True}, 'sourceHmdCrc32': manifest.get('segments', {}).get('HMD', {}).get('crc32'), 'sourceBinCrc32': manifest.get('segments', {}).get('BIN', {}).get('crc32'), 'coordinateBasis': 'S=diag(1,-1,-1)', 'uvConversion': 'glTF T=1-OBJ V; applied once', 'sourceUpdateRateHz': FPS, 'animationSemantics': 'One independent door entity per HMD entry; all tracks belonging to this HMD are synchronized in its single OpenDoor clip. Other HMD entries are separate entities, even when BIN geometry/textures are shared.'}}
    coords = {int(n['node_word_offset']): n for n in anim.get('coordinate_nodes', [])}
    camera = anim.get('camera')
    if not isinstance(camera, dict) or not camera.get('present'):
        raise ValueError(
            f"DOOR_{door}: animation.json has no extracted FIX Camera metadata; "
            "rerun export_door_assets.py for this door"
        )
    camera_node_offset = int(camera["coordinate_node_word_offset"])
    if camera_node_offset not in coords:
        raise ValueError(
            f"DOOR_{door}: FIX Camera coordinate node {camera_node_offset} "
            "is missing from coordinate_nodes"
        )
    blocks = manifest.get('geometry', {}).get('model_blocks', [])
    block_nodes = {int(b['block_index']): b.get('coordinate_node_word_offset') for b in blocks if b.get('coordinate_node_word_offset') is not None}
    parsed = []
    for o in objects:
        if "source_block_index" in o:
            bi = int(o["source_block_index"])
            if bi < 0:
                continue
            source_node = int(o.get("source_coordinate_node_word_offset", -1))
            no = (source_node if source_node >= 0 else
                  int(block_nodes.get(bi, 1 + (bi - 1) * 20)))
            parsed.append((bi, no, o))
            continue
        # Backward compatibility for OBJ files generated before semantic names.
        m = re.search('_Block_(\\d+)(?:_Node_(\\d+))?', o['name'])
        if m:
            bi = int(m.group(1))
            no = int(m.group(2)) if m.group(2) else int(block_nodes.get(bi, 1 + (bi - 1) * 20))
            parsed.append((bi, no, o))
    part_stats = make_part_stats_from_obj_objects(parsed, verts)
    part_roles_by_block = assign_part_roles(part_stats)
    part_roles_by_node = {}
    for block_index, node_offset, _obj in parsed:
        role = part_roles_by_block.get(block_index, "DoorPart")
        if node_offset in part_roles_by_node and part_roles_by_node[node_offset] != role:
            part_roles_by_node[node_offset] = "DoorPartAssembly"
        else:
            part_roles_by_node[node_offset] = role
    for _, no, _ in parsed:
        if no not in coords:
            coords[no] = {'node_word_offset': no, 'parent_node_word_offset': None, 'initial_transform_raw': {'matrix_rotation_3x3_s16': [4096, 0, 0, 0, 4096, 0, 0, 0, 4096], 'translation_s32': [0, 0, 0]}, 'placeholder_parent': True}
    for n in list(coords.values()):
        p = n.get('parent_node_word_offset')
        if p is not None and int(p) not in coords:
            coords[int(p)] = {'node_word_offset': int(p), 'parent_node_word_offset': None, 'initial_transform_raw': {'matrix_rotation_3x3_s16': [4096, 0, 0, 0, 4096, 0, 0, 0, 4096], 'translation_s32': [0, 0, 0]}, 'placeholder_parent': True}
    node_names = build_coordinate_node_names(
        coords, part_roles_by_node, camera_node_offset, anim.get('tracks', [])
    )
    nodeidx = {}
    for off, n in sorted(coords.items()):
        raw = n.get('initial_transform_raw', {})
        tr = raw.get('translation_s32', [0, 0, 0])
        rot = raw.get('matrix_rotation_3x3_s16', [4096, 0, 0, 0, 4096, 0, 0, 0, 4096])
        node_name = node_names[off]
        nodeidx[off] = len(doc['nodes'])
        doc['nodes'].append({
            'name': node_name,
            'translation': [tr[0] * UNIT, -tr[1] * UNIT, -tr[2] * UNIT],
            'rotation': initial_quat(rot),
            'extras': {
                'semanticRole': node_name,
                'ps1CoordinateNodeWordOffset': off,
                'ps1ParentNodeWordOffset': n.get('parent_node_word_offset'),
                'animatedByTracks': n.get('animated_by_tracks', []),
            },
        })
    roots = []
    for off, n in sorted(coords.items()):
        p = n.get('parent_node_word_offset')
        if p is not None and int(p) in nodeidx:
            doc['nodes'][nodeidx[int(p)]].setdefault('children', []).append(nodeidx[off])
        else:
            roots.append(nodeidx[off])
    doc['nodes'][0]['children'].extend(roots)

    # The FIX camera is a real glTF camera child of its animated HMD
    # coordinate. For the validated 154-entry DOORANM profile, the source
    # driver's local view matrix is identity, so this child is identity too.
    # Its parent coordinate carries the door-specific pose and animation.
    camera_pose = fix_camera_local_pose(camera)
    projection = camera_pose["projection"]
    gltf_camera_index = len(doc["cameras"])
    doc["cameras"].append({
        "name": "GameCameraProjection",
        "type": "perspective",
        "perspective": {
            "aspectRatio": projection["aspect_ratio"],
            "yfov": projection["gltf_yfov_radians"],
            "znear": projection["gltf_znear_meters"],
        },
        "extras": {
            "projectionDistancePS1": projection["projection_distance_gte"],
            "sourceViewport": projection["viewport_pixels"],
            "horizontalFovDegrees": projection["horizontal_fov_degrees"],
            "verticalFovDegrees": projection["vertical_fov_degrees"],
            "cameraFlagRaw": int(camera.get("camera_flag", 0)),
            "znearIsExporterDefault": projection["znear_is_export_default"],
            "projectionSource": "HMD pointer-section camera parameters / GTE SetGeomScreen",
        },
    })
    game_camera_node = len(doc["nodes"])
    doc["nodes"].append({
        "name": "GameCamera",
        "camera": gltf_camera_index,
        "translation": camera_pose["translation_gltf_meters"],
        "rotation": camera_pose["rotation_gltf_xyzw"],
        "extras": {
            "fixCameraDriverType": camera["fix_camera_driver_type"],
            "projectionDriverType": camera["projection_driver_type"],
            "fixCameraDriverFoundInUnitChains": bool(
                camera.get("fix_camera_driver_found_in_unit_chains", False)
            ),
            "projectionDriverFoundInUnitChains": bool(
                camera.get("projection_driver_found_in_unit_chains", False)
            ),
            "driverUnitScanIsAdvisory": bool(
                camera.get("driver_unit_scan_is_advisory", False)
            ),
            "observedCategory7DriverTypes": camera.get("driver_unit_types", []),
            "ps1CoordinateNodeWordOffset": camera_node_offset,
            "animationTrackIndex": camera.get("animation_track_index"),
            "sourceViewRaw": camera_pose["source_view_raw"],
            "sourceLookAtRaw": camera_pose["source_lookat_raw"],
            "cameraTransformSource": camera_pose["transform_source"],
            "basisConversion": camera_pose["basis_conversion"],
            "expectedForwardGLTF": camera_pose["expected_forward_gltf"],
            "actualForwardGLTF": camera_pose["actual_forward_gltf"],
            "actualUpGLTF": camera_pose["actual_up_gltf"],
            "forwardAlignmentDot": camera_pose["forward_alignment_dot"],
            "ueCameraComponentAdapter": {
                "componentForwardAxis": "+X",
                "componentUpAxis": "+Z",
                "sourceForwardGLTF": camera_pose["actual_forward_gltf"],
                "sourceUpGLTF": camera_pose["actual_up_gltf"],
                "rotationRule": "Convert vectors through the same glTF-to-UE basis as the animated node, then build an UE rotation from Forward and Up (FRotationMatrix::MakeFromXZ).",
                "fixedYawCorrection": False,
            },
            "sourceCameraTransformSpace": camera.get("camera_transform_space"),
        },
    })
    doc["nodes"][nodeidx[camera_node_offset]].setdefault("children", []).append(game_camera_node)
    doc["extras"]["cameraRig"] = {
        "cameraNode": "GameCamera",
        "parentCoordinateNodeWordOffset": camera_node_offset,
        "animationTrackIndex": camera.get("animation_track_index"),
        "localTransformSource": camera_pose["transform_source"],
        "forwardGLTF": camera_pose["actual_forward_gltf"],
        "upGLTF": camera_pose["actual_up_gltf"],
        "ueCameraComponentAdapter": "derive from converted forward/up vectors; do not apply a fixed yaw",
        "forwardAlignmentDot": camera_pose["forward_alignment_dot"],
    }

    buf = Buffer()
    imagecache = {}
    texcache = {}
    matcache = {}
    built = set()
    for bi, no, o in parsed:
        prim = mesh_primitives(o, verts, uvs, materials, buf, doc, imagecache, texcache, matcache)
        if not prim:
            continue
        part_name = part_roles_by_block.get(bi, f"DoorPart_{bi:02d}")
        mi = len(doc['meshes'])
        doc['meshes'].append({'name': f'{part_name}_Geometry', 'primitives': prim})
        if no in nodeidx and 'mesh' not in doc['nodes'][nodeidx[no]]:
            doc['nodes'][nodeidx[no]]['mesh'] = mi
            doc['nodes'][nodeidx[no]]['extras']['geometryPartName'] = part_name
        else:
            ni = len(doc['nodes'])
            mesh_node_name = part_name
            existing_names = {item.get('name') for item in doc['nodes']}
            suffix = 2
            while mesh_node_name in existing_names:
                mesh_node_name = f'{part_name}_{suffix:02d}'
                suffix += 1
            doc['nodes'].append({
                'name': mesh_node_name,
                'mesh': mi,
                'extras': {
                    'semanticRole': part_name,
                    'sourceModelBlockIndex': bi,
                    'sourceCoordinateNodeWordOffset': no,
                },
            })
            doc['nodes'][nodeidx[no] if no in nodeidx else 0].setdefault('children', []).append(ni)
        built.add(bi)
    # No point-cloud fallback: unsupported drawable descriptors stop the export
    # in the preflight above. Every model block must arrive as surface geometry.
    samplers = []
    channels = []
    trackmeta = []
    camera_chain_offsets = set()
    chain_offset = camera_node_offset
    while chain_offset is not None:
        chain_offset = int(chain_offset)
        if chain_offset in camera_chain_offsets:
            raise ValueError(f"DOOR_{door}: cycle in camera coordinate hierarchy")
        if chain_offset not in coords:
            raise ValueError(f"DOOR_{door}: missing camera ancestor coordinate {chain_offset}")
        camera_chain_offsets.add(chain_offset)
        parent_offset = coords[chain_offset].get('parent_node_word_offset')
        chain_offset = None if parent_offset is None else int(parent_offset)
    sampled_tracks = {}
    for track in anim.get('tracks', []):
        off = int(track.get('coordinate_node_word_offset', track.get('coordinate_node_index', 0)))
        if off not in nodeidx:
            continue
        sampled = sample_track(track)
        if sampled is None:
            continue
        if off in camera_chain_offsets:
            if off in sampled_tracks:
                raise ValueError(
                    f"DOOR_{door}: multiple sampled tracks target camera ancestor {off}"
                )
            sampled_tracks[off] = sampled
        frames, ts, qs, loop = sampled
        times = [f / FPS for f in frames]
        ti = buf.acc(times, 'SCALAR', bounds=True)
        ta = buf.acc(ts, 'VEC3')
        qa = buf.acc(qs, 'VEC4')
        si = len(samplers)
        samplers.append({'input': ti, 'output': ta, 'interpolation': 'LINEAR'})
        channels.append({'sampler': si, 'target': {'node': nodeidx[off], 'path': 'translation'}})
        si = len(samplers)
        samplers.append({'input': ti, 'output': qa, 'interpolation': 'LINEAR'})
        channels.append({'sampler': si, 'target': {'node': nodeidx[off], 'path': 'rotation'}})
        trackmeta.append({
            'trackIndex': track.get('track_index'),
            'coordinateNodeWordOffset': off,
            'targetNodeName': node_names.get(off, 'DoorRigTransform'),
            'sampleCount': len(frames),
            'looping': loop,
        })
    if not channels or not trackmeta:
        raise ValueError(f"DOOR_{door}: no animated coordinate tracks were exported")
    camera_socket_index = _append_camera_component_socket(
        doc, buf, samplers, channels, coords, camera_node_offset,
        camera.get('animation_track_index'), sampled_tracks, door
    )
    if doc['nodes'][camera_socket_index].get('name') != 'CameraComponentSocket':
        raise ValueError(f"DOOR_{door}: failed to add the camera component socket")
    doc['animations'].append({
        'name': 'OpenDoor',
        'samplers': samplers,
        'channels': channels,
        'extras': {
            'tracks': trackmeta,
            'note': 'Single opening clip for this HMD entity; all component tracks stay synchronized.',
        },
    })
    doc['extras']['nodeNaming'] = {
        'policy': 'Semantic role names; raw HMD identifiers are retained in node extras.',
        'coordinateNodes': [
            {
                'name': node_names[offset],
                'sourceCoordinateNodeWordOffset': offset,
                'role': node_names[offset],
            }
            for offset in sorted(node_names)
        ],
        'geometryParts': [
            {
                'name': part_roles_by_block.get(block_index, f"DoorPart_{block_index:02d}"),
                'sourceModelBlockIndex': block_index,
                'sourceCoordinateNodeWordOffset': node_offset,
            }
            for block_index, node_offset, _obj in parsed
        ],
    }
    actual_triangles = sum(
        int(buf.accessors[primitive['indices']]['count']) // 3
        for mesh in doc['meshes'] for primitive in mesh['primitives']
        if primitive.get('mode', 4) == 4 and 'indices' in primitive
    )
    if not doc['meshes'] or actual_triangles <= 0:
        raise ValueError(f"DOOR_{door}: GLB has no triangle surface meshes")
    if actual_triangles != expected_triangles:
        raise ValueError(
            f"DOOR_{door}: GLB has {actual_triangles} triangles; "
            f"OBJ/manifest expect {expected_triangles}"
        )
    if any(primitive.get('mode', 4) != 4
           for mesh in doc['meshes'] for primitive in mesh['primitives']):
        raise ValueError(f"DOOR_{door}: GLB contains a non-triangle primitive")
    doc['extras']['geometryQA'] = {
        'objSurfaceTriangles': source_obj_triangles,
        'glbSurfaceTriangles': actual_triangles,
        'expectedSurfaceTriangles': expected_triangles,
        'pointCloudFallback': False,
    }
    doc['buffers'] = [{'byteLength': len(buf.data)}]
    doc['bufferViews'] = buf.views
    doc['accessors'] = buf.accessors
    js = json.dumps(doc, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    while len(js) % 4:
        js += b' '
    bd = bytes(buf.data)
    while len(bd) % 4:
        bd += b'\x00'
    total = 12 + 8 + len(js) + 8 + len(bd)
    raw = bytearray(struct.pack('<4sII', b'glTF', 2, total))
    raw.extend(struct.pack('<I4s', len(js), b'JSON'))
    raw.extend(js)
    raw.extend(struct.pack('<I4s', len(bd), b'BIN\x00'))
    raw.extend(bd)
    outpath.parent.mkdir(parents=True, exist_ok=True)
    outpath.write_bytes(raw)
    return {'door_id': door, 'path': str(outpath), 'bytes': len(raw), 'mesh_count': len(doc['meshes']), 'node_count': len(doc['nodes']), 'animation_count': len(doc['animations']), 'track_count': len(trackmeta), 'channel_count': len(channels), 'image_count': len(doc['images']), 'camera_count': len(doc['cameras']), 'camera_node': 'GameCamera', 'camera_parent_coordinate_name': node_names[camera_node_offset], 'camera_parent_coordinate_word_offset': camera_node_offset, 'camera_forward_alignment_dot': camera_pose['forward_alignment_dot'], 'semantic_coordinate_node_names': [node_names[offset] for offset in sorted(node_names)], 'semantic_geometry_part_names': sorted(set(part_roles_by_block.values())), 'texture_mode': 'textured' if obj == tobj else 'geometry_only', 'source_obj_triangles': source_obj_triangles, 'glb_triangles': actual_triangles, 'expected_triangles': expected_triangles, 'point_cloud_fallback': False}