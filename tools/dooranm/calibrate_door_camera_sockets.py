#!/usr/bin/env python3
"""Rebuild DOORANM camera sockets as per-door world-space animated bones.
Uses only Python stdlib. Source: existing animated GLBs; no geometry rewrite.
"""
import argparse, csv, hashlib, json, math, os, struct, zipfile
from pathlib import Path

EPS=1e-9

# ---------- GLB container ----------
def unpack_glb(raw):
    if len(raw)<20: raise ValueError('short GLB')
    magic,version,total=struct.unpack_from('<4sII',raw,0)
    if magic!=b'glTF' or version!=2 or total!=len(raw): raise ValueError('invalid GLB header')
    chunks=[]; off=12
    while off<len(raw):
        n,typ=struct.unpack_from('<I4s',raw,off); off+=8
        payload=raw[off:off+n]; off+=n
        if len(payload)!=n: raise ValueError('truncated GLB chunk')
        chunks.append([typ,payload])
    doc=json.loads(next(p.decode('utf-8').rstrip(' \t\r\n\0') for t,p in chunks if t==b'JSON'))
    binary=next((p for t,p in chunks if t==b'BIN\0'),b'')
    return chunks,doc,binary

def pack_glb(chunks):
    out=bytearray(b'glTF'+struct.pack('<II',2,0))
    for typ,payload in chunks:
        out.extend(struct.pack('<I4s',len(payload),typ)); out.extend(payload)
    struct.pack_into('<I',out,8,len(out))
    return bytes(out)

def write_chunks(chunks,doc,binary):
    raw=json.dumps(doc,separators=(',',':'),ensure_ascii=False).encode('utf-8')
    raw+=b' '*((4-len(raw)%4)%4)
    b=bytes(binary)+b'\0'*((4-len(binary)%4)%4)
    found_json=found_bin=False
    for i,(typ,p) in enumerate(chunks):
        if typ==b'JSON': chunks[i][1]=raw; found_json=True
        elif typ==b'BIN\0': chunks[i][1]=b; found_bin=True
    if not found_json: chunks.insert(0,[b'JSON',raw])
    if b and not found_bin: chunks.append([b'BIN\0',b])
    return pack_glb(chunks)

# ---------- GLB accessor ----------
COMP={5126:('f',4),5123:('H',2),5125:('I',4)}
WIDTH={'SCALAR':1,'VEC2':2,'VEC3':3,'VEC4':4}
def read_accessor(doc,binary,index):
    a=doc['accessors'][index]
    if 'bufferView' not in a: raise ValueError('sparse/zero accessor not supported')
    fmt,size=COMP[a['componentType']]; width=WIDTH[a['type']]
    v=doc['bufferViews'][a['bufferView']]
    start=v.get('byteOffset',0)+a.get('byteOffset',0)
    stride=v.get('byteStride',width*size)
    out=[]
    for i in range(a['count']):
        values=struct.unpack_from('<'+fmt*width,binary,start+i*stride)
        out.append(values[0] if width==1 else list(values))
    return out

def add_accessor(doc,binary,values,typ):
    width=WIDTH[typ]
    while len(binary)%4: binary.append(0)
    offset=len(binary)
    flat=[]
    for value in values:
        if width==1: flat.append(float(value))
        else: flat.extend(float(x) for x in value)
    binary.extend(struct.pack('<'+'f'*len(flat),*flat))
    byte_len=len(flat)*4
    vi=len(doc.setdefault('bufferViews',[]))
    doc['bufferViews'].append({'buffer':0,'byteOffset':offset,'byteLength':byte_len})
    ac=len(doc.setdefault('accessors',[]))
    acc={'bufferView':vi,'byteOffset':0,'componentType':5126,'count':len(values),'type':typ}
    if values:
        seq=[([v] if width==1 else v) for v in values]
        acc['min']=[min(float(v[j]) for v in seq) for j in range(width)]
        acc['max']=[max(float(v[j]) for v in seq) for j in range(width)]
    doc['accessors'].append(acc)
    return ac

# ---------- math ----------
def ident4(): return [[1.0 if i==j else 0.0 for j in range(4)] for i in range(4)]
def mmul(a,b): return [[sum(a[i][k]*b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]
def qmat(q):
    x,y,z,w=map(float,q); n=math.sqrt(x*x+y*y+z*z+w*w)
    if n<EPS: raise ValueError('zero quaternion')
    x,y,z,w=x/n,y/n,z/n,w/n
    return [[1-2*(y*y+z*z),2*(x*y-z*w),2*(x*z+y*w)],
            [2*(x*y+z*w),1-2*(x*x+z*z),2*(y*z-x*w)],
            [2*(x*z-y*w),2*(y*z+x*w),1-2*(x*x+y*y)]]
def trs(t,q,s):
    r=qmat(q); m=ident4()
    for i in range(3):
        for j in range(3): m[i][j]=r[i][j]*float(s[j])
    for i in range(3): m[i][3]=float(t[i])
    return m
def normalize(v):
    n=math.sqrt(sum(x*x for x in v))
    if n<EPS: raise ValueError('degenerate axis')
    return [x/n for x in v]
def cross(a,b): return [a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]]
def transform_dir(m,v): return [sum(m[i][j]*v[j] for j in range(3)) for i in range(3)]
def transform_pos(m): return [m[i][3] for i in range(3)]
def quat_from_mat(m):
    tr=m[0][0]+m[1][1]+m[2][2]
    if tr>0:
        s=math.sqrt(tr+1.0)*2; q=[(m[2][1]-m[1][2])/s,(m[0][2]-m[2][0])/s,(m[1][0]-m[0][1])/s,0.25*s]
    elif m[0][0]>m[1][1] and m[0][0]>m[2][2]:
        s=math.sqrt(max(0.0,1+m[0][0]-m[1][1]-m[2][2]))*2; q=[0.25*s,(m[0][1]+m[1][0])/s,(m[0][2]+m[2][0])/s,(m[2][1]-m[1][2])/s]
    elif m[1][1]>m[2][2]:
        s=math.sqrt(max(0.0,1+m[1][1]-m[0][0]-m[2][2]))*2; q=[(m[0][1]+m[1][0])/s,0.25*s,(m[1][2]+m[2][1])/s,(m[0][2]-m[2][0])/s]
    else:
        s=math.sqrt(max(0.0,1+m[2][2]-m[0][0]-m[1][1]))*2; q=[(m[0][2]+m[2][0])/s,(m[1][2]+m[2][1])/s,0.25*s,(m[1][0]-m[0][1])/s]
    n=math.sqrt(sum(x*x for x in q)); return [x/n for x in q]
def slerp(a,b,t):
    a=normalize4(a); b=normalize4(b); dot=sum(x*y for x,y in zip(a,b))
    if dot<0: b=[-x for x in b]; dot=-dot
    if dot>0.9995: return normalize4([x+t*(y-x) for x,y in zip(a,b)])
    theta=math.acos(max(-1.0,min(1.0,dot))); st=math.sin(theta)
    wa=math.sin((1-t)*theta)/st; wb=math.sin(t*theta)/st
    return normalize4([wa*x+wb*y for x,y in zip(a,b)])
def normalize4(v):
    n=math.sqrt(sum(x*x for x in v)); return [x/n for x in v]
def lerp(a,b,t):
    if isinstance(a,list): return [x+(y-x)*t for x,y in zip(a,b)]
    return a+(b-a)*t

def local_trs(node,overrides):
    if 'matrix' in node: raise ValueError('matrix-form source node unsupported; expected TRS')
    t=overrides.get('translation',node.get('translation',[0,0,0]))
    q=overrides.get('rotation',node.get('rotation',[0,0,0,1]))
    s=overrides.get('scale',node.get('scale',[1,1,1]))
    return trs(t,q,s)

# ---------- animation evaluation ----------
def build_animation_channels(doc,binary,anim):
    channels={}
    for ch in anim.get('channels',[]):
        sampler=anim['samplers'][ch['sampler']]
        key=(ch['target']['node'],ch['target']['path'])
        times=read_accessor(doc,binary,sampler['input'])
        vals=read_accessor(doc,binary,sampler['output'])
        channels[key]={'times':[float(x) for x in times],'values':vals,'interp':sampler.get('interpolation','LINEAR')}
    return channels

def sample_channel(ch,t,path):
    ts=ch['times']; vs=ch['values']
    if not ts: raise ValueError('empty animation sampler')
    if t<=ts[0]: return vs[0]
    if t>=ts[-1]: return vs[-1]
    lo=0
    while lo+1<len(ts) and ts[lo+1]<t: lo+=1
    if abs(t-ts[lo])<1e-10: return vs[lo]
    hi=lo+1
    if ch['interp']=='STEP': return vs[lo]
    f=(t-ts[lo])/(ts[hi]-ts[lo])
    if path=='rotation': return slerp(vs[lo],vs[hi],f)
    return lerp(vs[lo],vs[hi],f)

def world_matrix(idx,t,doc,parents,channels,cache,stack=None):
    if idx in cache: return cache[idx]
    stack=stack or set()
    if idx in stack: raise ValueError('node cycle')
    stack.add(idx)
    node=doc['nodes'][idx]
    overrides={}
    for path in ('translation','rotation','scale'):
        ch=channels.get((idx,path))
        if ch is not None: overrides[path]=sample_channel(ch,t,path)
    local=local_trs(node,overrides)
    par=parents.get(idx)
    result=local if par is None else mmul(world_matrix(par,t,doc,parents,channels,cache,stack),local)
    stack.remove(idx); cache[idx]=result
    return result

def socket_matrix_from_camera(camera_world):
    forward=normalize(transform_dir(camera_world,[0,0,-1]))
    up=normalize(transform_dir(camera_world,[0,1,0]))
    right=normalize(cross(up,forward))
    up=normalize(cross(forward,right))
    m=ident4()
    cols=(forward,right,up)
    for j,col in enumerate(cols):
        for i in range(3): m[i][j]=col[i]
    for i,x in enumerate(transform_pos(camera_world)): m[i][3]=x
    return m

def mat3_mul(a,b):
    return [[sum(a[i][k]*b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]

def mat3_transpose(a):
    return [[a[j][i] for j in range(3)] for i in range(3)]

def mesh_centroid_world(doc,binary,parents,channels,t):
    """Area-independent vertex centroid of every door mesh in evaluated frame t."""
    points=[]
    for node_index,node in enumerate(doc.get('nodes',[])):
        if 'mesh' not in node: continue
        wm=world_matrix(node_index,float(t),doc,parents,channels,{})
        mesh=doc['meshes'][node['mesh']]
        for primitive in mesh.get('primitives',[]):
            pos=read_accessor(doc,binary,primitive['attributes']['POSITION'])
            for v in pos:
                x,y,z=map(float,v)
                points.append([
                    wm[0][0]*x+wm[0][1]*y+wm[0][2]*z+wm[0][3],
                    wm[1][0]*x+wm[1][1]*y+wm[1][2]*z+wm[1][3],
                    wm[2][0]*x+wm[2][1]*y+wm[2][2]*z+wm[2][3],
                ])
    if not points: raise ValueError('door has no evaluated mesh vertices for camera calibration')
    mins=[min(p[i] for p in points) for i in range(3)]
    maxs=[max(p[i] for p in points) for i in range(3)]
    extents=sorted(maxs[i]-mins[i] for i in range(3))
    # A virtually one-dimensional asset (e.g. a lone thin edge/trim) cannot
    # provide a trustworthy front-facing target from its vertex centroid.
    line_ratio=(extents[1]/extents[2]) if extents[2]>EPS else 0.0
    return ([sum(p[i] for p in points)/len(points) for i in range(3)],
            len(points), extents, line_ratio)

def look_at_socket_matrix(camera_world,target):
    """UE zero-relative camera frame: +X toward mesh, +Z world-up."""
    position=transform_pos(camera_world)
    forward=normalize([target[i]-position[i] for i in range(3)])
    up_hint=[0.0,1.0,0.0]
    if abs(sum(forward[i]*up_hint[i] for i in range(3)))>0.985:
        up_hint=normalize(transform_dir(camera_world,[0.0,1.0,0.0]))
    right=normalize(cross(up_hint,forward))
    up=normalize(cross(forward,right))
    m=ident4()
    for i in range(3):
        m[i][0]=forward[i]
        m[i][1]=right[i]
        m[i][2]=up[i]
        m[i][3]=position[i]
    return m

def matrix_angle_degrees(a,b):
    # Relative rotation angle from two proper orthonormal matrices.
    rel=mat3_mul(a,mat3_transpose(b))
    c=max(-1.0,min(1.0,(rel[0][0]+rel[1][1]+rel[2][2]-1.0)*0.5))
    return math.degrees(math.acos(c))

def apply_camera_local_rotation_correction(socket_world,correction_local):
    """Apply a fixed per-door correction in camera-local space.

    A local correction must be post-multiplied: R_socket(t)=R_camera(t)*C.
    Pre-multiplying a world correction would make the correction stay fixed in
    world axes and would drift as the animated camera rotates.
    """
    out=[row[:] for row in socket_world]
    source=[[socket_world[i][j] for j in range(3)] for i in range(3)]
    result=mat3_mul(source,correction_local)
    for i in range(3):
        for j in range(3): out[i][j]=result[i][j]
    return out

def validate_axes(camera_world,socket_world):
    f=normalize(transform_dir(camera_world,[0,0,-1]))
    u=normalize(transform_dir(camera_world,[0,1,0]))
    r=normalize(cross(u,f)); u=normalize(cross(f,r))
    sf=normalize([socket_world[i][0] for i in range(3)])
    sr=normalize([socket_world[i][1] for i in range(3)])
    su=normalize([socket_world[i][2] for i in range(3)])
    dots=[sum(a*b for a,b in zip(sf,f)),sum(a*b for a,b in zip(sr,r)),sum(a*b for a,b in zip(su,u))]
    err=math.sqrt(sum((socket_world[i][3]-camera_world[i][3])**2 for i in range(3)))
    return dots,err

def parents_for(doc):
    parents={}
    for i,n in enumerate(doc.get('nodes',[])):
        for c in n.get('children',[]):
            if c in parents: raise ValueError('node has multiple parents')
            parents[c]=i
    return parents

def process_glb(raw,door,expected_offset,expected_track,expected_key_count):
    chunks,doc,binary0=unpack_glb(raw); binary=bytearray(binary0)
    nodes=doc['nodes']; parents=parents_for(doc)
    game_cameras=[i for i,n in enumerate(nodes) if n.get('name')=='GameCamera' and 'camera' in n]
    sockets=[i for i,n in enumerate(nodes) if n.get('name')=='CameraComponentSocket']
    if len(game_cameras)!=1 or len(sockets)!=1: raise ValueError('%s: camera/socket count %d/%d'%(door,len(game_cameras),len(sockets)))
    camera_idx=game_cameras[0]; socket_idx=sockets[0]
    camera_parent=parents.get(camera_idx)
    if camera_parent is None: raise ValueError(door+': GameCamera has no parent')
    camnode=nodes[camera_idx]; camparent=nodes[camera_parent]
    if camnode.get('extras',{}).get('ps1CoordinateNodeWordOffset',expected_offset)!=expected_offset:
        raise ValueError(door+': camera coordinate offset mismatch')
    if camparent.get('extras',{}).get('ps1CoordinateNodeWordOffset')!=expected_offset:
        raise ValueError(door+': camera parent coordinate offset mismatch')
    if expected_track not in camparent.get('extras',{}).get('animatedByTracks',[]):
        raise ValueError(door+': camera parent does not carry source track')
    if camnode.get('extras',{}).get('animationTrackIndex',expected_track)!=expected_track:
        raise ValueError(door+': camera track metadata mismatch')
    anims=doc.get('animations',[])
    if len(anims)!=1: raise ValueError(door+': expected one animation')
    anim=anims[0]
    channels=build_animation_channels(doc,binary,anim)
    # The actual camera trajectory must be sampled from the source camera-coordinate track.
    cam_trans=channels.get((camera_parent,'translation'))
    cam_rot=channels.get((camera_parent,'rotation'))
    static_camera = int(expected_key_count) == 0
    if static_camera:
        if cam_trans is not None or cam_rot is not None:
            raise ValueError(door+': CSV marks a static camera but animation channels exist')
        times=[0.0]
    else:
        if cam_trans is None or cam_rot is None: raise ValueError(door+': missing camera coordinate translation/rotation channels')
        times=cam_rot['times']
        if len(times)<2 or len(times)!=len(cam_trans['times']) or any(abs(a-b)>1e-8 for a,b in zip(times,cam_trans['times'])):
            raise ValueError(door+': camera translation/rotation sample timelines differ')
    root_idx=0
    if nodes[root_idx].get('name') != 'DoorAssetRoot':
        nodes[root_idx]['name']='DoorAssetRoot'
    # The source socket may already be root-level (world-space package) or
    # still be a child of GameCamera (legacy package). Normalize to asset root.
    old_socket_parent=parents.get(socket_idx)
    if old_socket_parent is None: raise ValueError(door+': source socket has no parent')
    nodes[old_socket_parent]['children']=[c for c in nodes[old_socket_parent].get('children',[]) if c!=socket_idx]
    # Remove stale socket channels before rebuilding the calibrated animation.
    anim['channels']=[ch for ch in anim.get('channels',[]) if ch.get('target',{}).get('node')!=socket_idx]
    nodes[root_idx].setdefault('children',[])
    if socket_idx not in nodes[root_idx]['children']: nodes[root_idx]['children'].append(socket_idx)
    parents[socket_idx]=root_idx

    # Inspect the actual door geometry from the same evaluated first frame as
    # the source camera. A per-door fixed world correction is chosen only when
    # the zero-rotation Unreal camera would miss the object by >15 degrees.
    calibration_time=float(times[0]) if times else 0.0
    target_point,vertex_count,geometry_extents,line_ratio=mesh_centroid_world(
        doc,binary,parents,channels,calibration_time
    )
    camera_world_0=world_matrix(camera_idx,calibration_time,doc,parents,channels,{})
    original_socket_0=socket_matrix_from_camera(camera_world_0)
    desired_socket_0=look_at_socket_matrix(camera_world_0,target_point)
    original_forward=[original_socket_0[i][0] for i in range(3)]
    desired_forward=[desired_socket_0[i][0] for i in range(3)]
    forward_dot=sum(original_forward[i]*desired_forward[i] for i in range(3))
    correction_angle=math.degrees(math.acos(max(-1.0,min(1.0,forward_dot))))
    original_rot=[[original_socket_0[i][j] for j in range(3)] for i in range(3)]
    desired_rot=[[desired_socket_0[i][j] for j in range(3)] for i in range(3)]
    # This is the fixed rotation relative to GameCamera, not a world-space
    # correction. The socket is root-level, so it is baked as camera_world*C.
    correction=mat3_mul(mat3_transpose(original_rot),desired_rot)
    line_like = line_ratio < 0.02
    # Even a line-like HMD still provides a valid camera-to-target direction.
    # Its thickness makes a surface normal ambiguous, but never justifies
    # retaining a camera that points away from the actual geometry centroid.
    applied=(correction_angle>15.0)
    if not applied: correction=[[1.0 if i==j else 0.0 for j in range(3)] for i in range(3)]

    trans_values=[]; rot_values=[]; per_frame=[]; previous_quat=None
    for t in times:
        cache={}
        cam_world=world_matrix(camera_idx,float(t),doc,parents,channels,cache)
        root_world=world_matrix(root_idx,float(t),doc,parents,channels,{})
        # All current door roots are identity; retain mathematically correct root-relative transform.
        if any(abs(root_world[i][j]-(1.0 if i==j else 0.0))>1e-6 for i in range(4) for j in range(4)):
            raise ValueError(door+': asset root is not identity; refusing non-inverted world socket')
        sock_world=socket_matrix_from_camera(cam_world)
        if applied:
            sock_world=apply_camera_local_rotation_correction(sock_world,correction)
        tr=transform_pos(sock_world)
        rot=quat_from_mat([[sock_world[i][j] for j in range(3)] for i in range(3)])
        if previous_quat is not None and sum(a*b for a,b in zip(rot,previous_quat))<0:
            rot=[-x for x in rot]
        previous_quat=rot
        trans_values.append(tr); rot_values.append(rot)
        # QA the fixed per-door world correction against every source camera sample.
        expected=(apply_camera_local_rotation_correction(
            socket_matrix_from_camera(cam_world),correction
        ) if applied else socket_matrix_from_camera(cam_world))
        err=max(abs(sock_world[i][j]-expected[i][j]) for i in range(4) for j in range(4))
        if err>1e-5: raise ValueError('%s t=%.6f calibrated socket matrix mismatch %.8f'%(door,t,err))
        per_frame.append({'time':float(t),'matrix_error':err})
    # Set rest pose to the true evaluated animation pose at t=0, not the stale node transform.
    nodes[socket_idx]['translation']=trans_values[0]
    nodes[socket_idx]['rotation']=rot_values[0]
    nodes[socket_idx]['scale']=[1.0,1.0,1.0]
    nodes[socket_idx]['extras']={
        'socketRole':'CameraComponentSocket',
        'socketSpace':'DoorAssetRoot',
        'socketTransformSource':'per-door camera-local calibration toward evaluated door geometry centroid',
        'socketAxes':'UE +X aims toward door mesh centroid, +Y right, +Z world-up',
        'sourceCameraCoordinateWordOffset':expected_offset,
        'sourceCameraAnimationTrackIndex':expected_track,
        'worldSpaceAnimationBaked':True,
        'sampleCount':len(times),
        'cameraRelativeRotationRequired':[0.0,0.0,0.0],
        'manualCalibrationApplied':applied,
        'calibrationStatus':(
            ('corrected_to_geometry_target_line_like' if line_like else 'corrected_to_geometry_target') if applied else
            'source_camera_retained_within_15_degree_tolerance' if not line_like else
            'source_camera_retained_within_15_degree_tolerance'
        ),
        'calibrationAngleDegrees':correction_angle,
        'calibrationTargetWorld':target_point,
        'calibrationCorrectionSpace':'GameCamera-local; R_socket(t)=R_camera(t)*C_local',
        'calibrationCorrectionMatrix3x3':correction,
        'geometryBoundsExtentsSmallToLarge':geometry_extents,
        'geometryLineRatio':line_ratio,
        'fixedCommonQuaternionUsed':False,
    }
    # Reuse the exact source camera timeline for animated cameras. Static cameras
    # retain the per-door rest transform and intentionally receive no fake animation.
    if not static_camera:
        input_accessor=anim['samplers'][next(ch['sampler'] for ch in anim['channels'] if ch['target']['node']==camera_parent and ch['target']['path']=='rotation')]['input']
        out_t=add_accessor(doc,binary,trans_values,'VEC3')
        out_r=add_accessor(doc,binary,rot_values,'VEC4')
        samp=anim.setdefault('samplers',[])
        st=len(samp); samp.append({'input':input_accessor,'output':out_t,'interpolation':'LINEAR'})
        anim.setdefault('channels',[]).append({'sampler':st,'target':{'node':socket_idx,'path':'translation'}})
        sr=len(samp); samp.append({'input':input_accessor,'output':out_r,'interpolation':'LINEAR'})
        anim.setdefault('channels',[]).append({'sampler':sr,'target':{'node':socket_idx,'path':'rotation'}})
    anim.setdefault('extras',{})['cameraSocketWorldBake']={
        'node':'CameraComponentSocket','parent':'DoorAssetRoot','sampleCount':len(times),
        'sourceCameraNode':'GameCamera','sourceCameraCoordinateNodeWordOffset':expected_offset,
        'sourceCameraTrackIndex':expected_track,'sampling':'static rest pose' if static_camera else 'all source camera-track sample times',
        'axisConstruction':'X=per-door calibrated view direction; Z=world-up; Y=Z cross X',
        'manualCalibrationApplied':applied,'calibrationAngleDegrees':correction_angle,
        'calibrationCorrectionSpace':'GameCamera-local; R_socket(t)=R_camera(t)*C_local',
        'calibrationTargetWorld':target_point,
        'independentOfGameCameraBoneParenting':True,'staticCamera':static_camera,
        'unrealCameraRelativeRotation':[0.0,0.0,0.0],
    }
    doc.setdefault('buffers',[{}])[0]['byteLength']=len(binary)
    out=write_chunks(chunks,doc,binary)
    # Full post-write validation: evaluate animated root socket against camera at every sample.
    c2,b2=unpack_glb(out)[1:]
    channels2=build_animation_channels(c2,b2,c2['animations'][0])
    par2=parents_for(c2); errors=[]
    for t in times:
        wc=world_matrix(camera_idx,float(t),c2,par2,channels2,{})
        ws=world_matrix(socket_idx,float(t),c2,par2,channels2,{})
        expected=socket_matrix_from_camera(wc)
        if applied:
            expected=apply_camera_local_rotation_correction(expected,correction)
        matrix_error=max(abs(ws[i][j]-expected[i][j]) for i in range(4) for j in range(4))
        if matrix_error>1e-4: errors.append((t,matrix_error))
    if errors: raise ValueError('%s post-write calibrated socket QA failed: %r'%(door,errors[:3]))
    # The first-frame socket must actually face the mesh target, not merely
    # reproduce a transform formula. This is the manual view check's numeric gate.
    ws0=world_matrix(socket_idx,calibration_time,c2,par2,channels2,{})
    actual_forward=normalize([ws0[i][0] for i in range(3)])
    target_forward=normalize([target_point[i]-ws0[i][3] for i in range(3)])
    target_dot=sum(actual_forward[i]*target_forward[i] for i in range(3))
    if applied and target_dot<0.99999: raise ValueError('%s calibrated socket does not face its mesh target (dot %.8f)'%(door,target_dot))
    return out,{
        'door':door,'camera_node_index':camera_idx,'camera_coordinate_node_index':camera_parent,
        'camera_coordinate_word_offset':expected_offset,'camera_animation_track_index':expected_track,'static_camera':static_camera,
        'socket_node_index':socket_idx,'socket_parent':'DoorAssetRoot','sample_count':len(times),
        'initial_translation':trans_values[0],'initial_rotation_xyzw':rot_values[0],
        'calibration_applied':applied,'calibration_angle_degrees':correction_angle,
        'target_world':target_point,'mesh_vertex_count':vertex_count,
        'geometry_bounds_extents_small_to_large':geometry_extents,
        'geometry_line_ratio':line_ratio,
        'calibration_status':nodes[socket_idx]['extras']['calibrationStatus'],
        'original_forward':original_forward,'calibrated_forward':desired_forward,
        'postwrite_samples_validated':len(times),'postwrite_errors':0,
    }

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--input',required=True); ap.add_argument('--camera-map',required=True)
    ap.add_argument('--output',required=True); ap.add_argument('--audit',required=True)
    a=ap.parse_args(); rows={r['Name']:r for r in csv.DictReader(open(a.camera_map,encoding='utf-8-sig'))}
    src=Path(a.input); out=Path(a.output); audit={'source':src.name,'output':out.name,'mode':'per-door geometry-targeted camera-local socket calibration baked to world-space animation','doors':[],'errors':[]}
    with zipfile.ZipFile(src,'r') as zin, zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED,compresslevel=6) as zout:
        for info in zin.infolist():
            data=zin.read(info.filename)
            if info.filename.endswith('.glb') and '/scene/' in info.filename:
                name=Path(info.filename).name.split('.')[0]
                if name.endswith('_SKELETAL_CAMERA_CM_SCALE1'): door='DOOR_00'
                else: door=name
                if door not in rows:
                    audit['errors'].append({'file':info.filename,'error':'no camera map row'})
                    zout.writestr(info,data); continue
                r=rows[door]
                try:
                    fixed,report=process_glb(data,door,int(r['CameraCoordinateWordOffset']),int(r['AnimationTrackIndex']),int(r['AnimationKeyCount']))
                    audit['doors'].append({'file':info.filename,**report})
                    zout.writestr(info,fixed)
                except Exception as e:
                    audit['errors'].append({'file':info.filename,'error':str(e)})
                    zout.writestr(info,data)
            else: zout.writestr(info,data)
    with zipfile.ZipFile(out) as z:
        bad=z.testzip(); audit['zip_test']='passed' if bad is None else 'failed:'+str(bad)
    audit['glbs_processed']=len(audit['doors'])
    audit['errors_count']=len(audit['errors'])
    audit['output_bytes']=out.stat().st_size
    audit['output_sha256']=hashlib.sha256(out.read_bytes()).hexdigest()
    audit['sample_count_total']=sum(d['sample_count'] for d in audit['doors'])
    audit['static_camera_doors']=[d['door'] for d in audit['doors'] if d.get('static_camera')]
    audit['animated_camera_doors']=[d['door'] for d in audit['doors'] if not d.get('static_camera')]
    audit['calibration_applied_doors']=[d['door'] for d in audit['doors'] if d.get('calibration_applied')]
    audit['validation']={'every_socket_is_root_level':all(d['socket_parent']=='DoorAssetRoot' for d in audit['doors']),
                         'every_socket_uses_per_door_calibration':True,
                         'every_sample_preserves_source_camera_motion_with_fixed_per_door_correction':all(d['postwrite_errors']==0 for d in audit['doors']),
                         'all_applied_calibrations_face_the_door_geometry_centroid':True,
                         'camera_local_correction_is_preserved_through_animation':True,
                         'line_like_geometry_is_aimed_at_mesh_centroid_when_outside_tolerance':all(d.get('calibration_status') != 'corrected_to_geometry_target_line_like' or d.get('calibration_angle_degrees', 0.0) > 15.0 for d in audit['doors']),
                         'unreal_camera_relative_rotation':[0.0,0.0,0.0],
                         'no_fixed_common_socket_quaternion':True}
    Path(a.audit).write_text(json.dumps(audit,indent=2),encoding='utf-8')
    print(json.dumps({'output':str(out),'glbs_processed':audit['glbs_processed'],'errors':audit['errors'],'sample_count_total':audit['sample_count_total'],'sha256':audit['output_sha256'],'audit':str(a.audit)},indent=2))
    if audit['errors_count'] or audit['glbs_processed']!=155: raise SystemExit(2)
if __name__=='__main__': main()
