"""glTF scene assembly and animation sampling for door HMD entities."""
import json
import math
import re
import struct
from pathlib import Path
from door_glb_core import UNIT, FPS, Buffer, initial_quat, key_quat, read_obj, read_mtl, mesh_primitives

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



def _mat4_from_trs(node):
    t = node.get('translation', [0.0, 0.0, 0.0])
    q = node.get('rotation', [0.0, 0.0, 0.0, 1.0])
    x, y, z, w = q
    return [
        [1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w), t[0]],
        [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w), t[1]],
        [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y), t[2]],
        [0.0, 0.0, 0.0, 1.0],
    ]


def _mat4_mul(a, b):
    return [[sum(a[r][k] * b[k][col] for k in range(4))
             for col in range(4)] for r in range(4)]


def _inverse_rigid(m):
    # Coordinate hierarchy has rigid transforms (rotation + translation only).
    out = [[m[c][r] if r < 3 and c < 3 else 0.0
            for c in range(4)] for r in range(4)]
    out[3] = [0.0, 0.0, 0.0, 1.0]
    for r in range(3):
        out[r][3] = -sum(out[r][k] * m[k][3] for k in range(3))
    return out


def _gltf_mat4_column_major(m):
    return [m[r][c] for c in range(4) for r in range(4)]


def _coordinate_global_matrices(coords, nodeidx, doc):
    cache = {}
    def global_for(offset):
        if offset in cache:
            return cache[offset]
        node = coords[offset]
        local = _mat4_from_trs(doc['nodes'][nodeidx[offset]])
        parent = node.get('parent_node_word_offset')
        result = (_mat4_mul(global_for(int(parent)), local)
                  if parent is not None and int(parent) in coords else local)
        cache[offset] = result
        return result
    return {offset: global_for(offset) for offset in coords}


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
    doc = {'asset': {'version': '2.0', 'generator': 'RESPeCt door GLB builder'}, 'scene': 0, 'scenes': [{'name': f'DOOR_{door}', 'nodes': [0]}], 'nodes': [{'name': f'DOOR_{door}_Root', 'children': []}], 'meshes': [], 'materials': [{'name': 'UntexturedFallback', 'pbrMetallicRoughness': {'baseColorFactor': [0.72, 0.72, 0.72, 1], 'metallicFactor': 0, 'roughnessFactor': 1}, 'doubleSided': True}], 'textures': [], 'images': [], 'samplers': [{'magFilter': 9729, 'minFilter': 9987, 'wrapS': 10497, 'wrapT': 10497}], 'animations': [], 'cameras': [], 'extras': {'doorId': door, 'assetEntity': {'id': f'DOOR_{door}', 'kind': 'door', 'sourceHmdEntry': door, 'independentHmdEntity': True}, 'sourceHmdCrc32': manifest.get('segments', {}).get('HMD', {}).get('crc32'), 'sourceBinCrc32': manifest.get('segments', {}).get('BIN', {}).get('crc32'), 'coordinateBasis': 'S=diag(1,-1,-1)', 'uvConversion': 'glTF T=1-OBJ V; applied once', 'sourceUpdateRateHz': FPS, 'animationSemantics': 'One independent door entity per HMD entry; all tracks belonging to this HMD are synchronized in its single OpenDoor clip. Other HMD entries are separate entities, even when BIN geometry/textures are shared.'}}
    doc['extras'].update({
        'unitSystem': 'centimeters',
        'sourceUnitsToCentimeters': UNIT,
        'unitScaleToMeters': 0.01,
        'ueMeshScaleRatio': 1.0,
        'unitPolicy': 'All mesh positions, bind transforms, node translations and animation translations are centimeters. Import in Unreal with MeshScaleRatio=1.0; do not apply x100 again.',
    })
    coords = {int(n['node_word_offset']): n for n in anim.get('coordinate_nodes', [])}
    blocks = manifest.get('geometry', {}).get('model_blocks', [])
    block_nodes = {int(b['block_index']): b.get('coordinate_node_word_offset') for b in blocks if b.get('coordinate_node_word_offset') is not None}
    parsed = []
    for o in objects:
        m = re.search('_Block_(\\d+)(?:_Node_(\\d+))?', o['name'])
        if m:
            bi = int(m.group(1))
            no = int(m.group(2)) if m.group(2) else int(block_nodes.get(bi, 1 + (bi - 1) * 20))
            parsed.append((bi, no, o))
    for _, no, _ in parsed:
        if no not in coords:
            coords[no] = {'node_word_offset': no, 'parent_node_word_offset': None, 'initial_transform_raw': {'matrix_rotation_3x3_s16': [4096, 0, 0, 0, 4096, 0, 0, 0, 4096], 'translation_s32': [0, 0, 0]}, 'placeholder_parent': True}
    for n in list(coords.values()):
        p = n.get('parent_node_word_offset')
        if p is not None and int(p) not in coords:
            coords[int(p)] = {'node_word_offset': int(p), 'parent_node_word_offset': None, 'initial_transform_raw': {'matrix_rotation_3x3_s16': [4096, 0, 0, 0, 4096, 0, 0, 0, 4096], 'translation_s32': [0, 0, 0]}, 'placeholder_parent': True}
    nodeidx = {}
    for off, n in sorted(coords.items()):
        raw = n.get('initial_transform_raw', {})
        tr = raw.get('translation_s32', [0, 0, 0])
        rot = raw.get('matrix_rotation_3x3_s16', [4096, 0, 0, 0, 4096, 0, 0, 0, 4096])
        nodeidx[off] = len(doc['nodes'])
        node_name = (f'FIXCameraAnchor_Node_{off}' if door == '00' and off == 61
                     else f'Coordinate_Node_{off}')
        node_extras = {'ps1CoordinateNodeWordOffset': off,
                       'ps1ParentNodeWordOffset': n.get('parent_node_word_offset'),
                       'animatedByTracks': n.get('animated_by_tracks', [])}
        if door == '00' and off == 61:
            node_extras.update({
                'runtimeRole': 'Attach a regular Unreal UCameraComponent to this bone/socket.',
                'cameraRelativeRotationUnrealDegrees': [0.0, 0.0, 270.0],
                'cameraRelativeScale': [1.0, 1.0, 1.0],
                'unrealBoneNameHint': 'B_DOOR_00_Skeleton_4_FIXCameraAnchor_Node_61',
            })
        doc['nodes'].append({'name': node_name,
                             'translation': [tr[0] * UNIT, -tr[1] * UNIT, -tr[2] * UNIT],
                             'rotation': initial_quat(rot), 'extras': node_extras})
    roots = []
    for off, n in sorted(coords.items()):
        p = n.get('parent_node_word_offset')
        if p is not None and int(p) in nodeidx:
            doc['nodes'][nodeidx[int(p)]].setdefault('children', []).append(nodeidx[off])
        else:
            roots.append(nodeidx[off])
    doc['nodes'][0]['children'].extend(roots)
    buf = Buffer()
    # A glTF skin is the portable representation Unreal can recognize as a
    # skeletal asset: coordinate nodes become joints, rigid model blocks are
    # weighted 100% to their owning joint. Vertices are baked to armature-root
    # space and inverse bind matrices restore each joint's original bind pose.
    joint_offsets = sorted(coords)
    # One common root keeps independent coordinate branches in one skeleton.
    joint_nodes = [0] + [nodeidx[off] for off in joint_offsets]
    joint_index = {off: i + 1 for i, off in enumerate(joint_offsets)}
    coordinate_globals = _coordinate_global_matrices(coords, nodeidx, doc)
    root_identity = [[1.0, 0.0, 0.0, 0.0],
                     [0.0, 1.0, 0.0, 0.0],
                     [0.0, 0.0, 1.0, 0.0],
                     [0.0, 0.0, 0.0, 1.0]]
    joint_globals = [root_identity] + [coordinate_globals[off] for off in joint_offsets]
    inverse_bind = [_gltf_mat4_column_major(_inverse_rigid(matrix))
                    for matrix in joint_globals]
    ibm_accessor = buf.acc(inverse_bind, 'MAT4')
    doc['skins'] = [{'name': f'DOOR_{door}_Skeleton',
                     'skeleton': 0,
                     'inverseBindMatrices': ibm_accessor,
                     'joints': joint_nodes}]
    imagecache = {}
    texcache = {}
    matcache = {}
    built = set()
    combined_primitives = []
    primitive_sources = []
    for bi, no, o in parsed:
        if no not in joint_index:
            raise ValueError(f"DOOR_{door}: model block {bi} has no coordinate joint for node offset {no}")
        # OBJ vertices are local to their owning coordinate node. Bake them
        # into the common armature-root mesh space; inverse-bind matrices then
        # reconstruct the original rigid hierarchy at the bind pose.
        prim = mesh_primitives(o, verts, uvs, materials, buf, doc, imagecache,
                               texcache, matcache, vertex_transform=coordinate_globals[no])
        if not prim:
            continue
        ji = joint_index[no]
        for primitive in prim:
            vertex_count = buf.accessors[primitive['attributes']['POSITION']]['count']
            primitive['attributes']['JOINTS_0'] = buf.acc(
                [[ji, 0, 0, 0] for _ in range(vertex_count)], 'VEC4',
                ctype=5123, target=34962)
            primitive['attributes']['WEIGHTS_0'] = buf.acc(
                [[1.0, 0.0, 0.0, 0.0] for _ in range(vertex_count)], 'VEC4',
                target=34962)
            primitive['extras'] = {
                'sourceModelBlock': bi,
                'sourceCoordinateNodeWordOffset': no,
            }
        combined_primitives.extend(prim)
        primitive_sources.append({
            'blockIndex': bi,
            'coordinateNodeWordOffset': no,
            'primitiveCount': len(prim),
        })
        built.add(bi)
    if not combined_primitives:
        raise ValueError(f"DOOR_{door}: no skinned surface primitives were created")
    doc['meshes'].append({
        'name': f'DOOR_{door}_SkeletalMesh',
        'primitives': combined_primitives,
        'extras': {'sourceModelBlocks': primitive_sources},
    })
    mesh_node = len(doc['nodes'])
    doc['nodes'].append({
        'name': f'DOOR_{door}_SkinnedMesh',
        'mesh': len(doc['meshes']) - 1,
        'skin': 0,
    })
    doc['nodes'][0].setdefault('children', []).append(mesh_node)
    # No point-cloud fallback: unsupported drawable descriptors stop the export
    # in the preflight above. Every model block must arrive as surface geometry.
    samplers = []
    channels = []
    trackmeta = []
    for track in anim.get('tracks', []):
        off = int(track.get('coordinate_node_word_offset', track.get('coordinate_node_index', 0)))
        if off not in nodeidx:
            continue
        sampled = sample_track(track)
        if sampled is None:
            continue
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
        trackmeta.append({'trackIndex': track.get('track_index'), 'coordinateNodeWordOffset': off, 'sampleCount': len(frames), 'looping': loop})
    if not channels or not trackmeta:
        raise ValueError(f"DOOR_{door}: no animated coordinate tracks were exported")
    doc['animations'].append({'name': 'OpenDoor', 'samplers': samplers, 'channels': channels, 'extras': {'tracks': trackmeta, 'note': 'Single opening clip for this HMD entity; all component tracks stay synchronized.'}})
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
    if door == '00' and 61 in coords:
        doc['extras']['cameraRig'] = {
            'mode': 'animated bone anchor + regular Unreal CameraComponent',
            'anchorBone': 'FIXCameraAnchor_Node_61',
            'unrealBoneNameHint': 'B_DOOR_00_Skeleton_4_FIXCameraAnchor_Node_61',
            'cameraComponent': 'UCameraComponent',
            'relativeRotationUnrealDegrees': [0.0, 0.0, 270.0],
            'relativeScale': [1.0, 1.0, 1.0],
            'sequencerRequired': False,
            'cinematicCameraRequired': False,
        }
    doc['extras']['unitSystem'] = 'centimeters'
    doc['extras']['ueMeshScaleRatio'] = 1.0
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
    return {'door_id': door, 'path': str(outpath), 'bytes': len(raw), 'mesh_count': len(doc['meshes']), 'skinned_mesh_node_count': 1, 'primitive_section_count': len(combined_primitives), 'node_count': len(doc['nodes']), 'animation_count': len(doc['animations']), 'track_count': len(trackmeta), 'channel_count': len(channels), 'image_count': len(doc['images']), 'texture_mode': 'textured' if obj == tobj else 'geometry_only', 'source_obj_triangles': source_obj_triangles, 'glb_triangles': actual_triangles, 'expected_triangles': expected_triangles, 'point_cloud_fallback': False}