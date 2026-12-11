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

def validate_axes(camera_world,socket_world):
    """Compare UE socket axes directly with the evaluated glTF camera frame."""
    f=normalize(transform_dir(camera_world,[0,0,-1]))
    u=normalize(transform_dir(camera_world,[0,1,0]))
    r=normalize(cross(u,f)); u=normalize(cross(f,r))
    sf=normalize([socket_world[i][0] for i in range(3)])
    sr=normalize([socket_world[i][1] for i in range(3)])
    su=normalize([socket_world[i][2] for i in range(3)])
    dots=[sum(a*b for a,b in zip(sf,f)),
          sum(a*b for a,b in zip(sr,r)),
          sum(a*b for a,b in zip(su,u))]
    err=math.sqrt(sum((socket_world[i][3]-camera_world[i][3])**2
                      for i in range(3)))
    return dots,err

def parents_for(doc):
    parents={}
    for i,n in enumerate(doc.get('nodes',[])):
        for c in n.get('children',[]):
            if c in parents: raise ValueError('node has multiple parents')
            parents[c]=i
    return parents

def camera_hierarchy_sample_times(camera_parent,parents,channels,camera_track_static):
    """Return key times from the camera coordinate and all animated ancestors.

    A zero-key camera node may still inherit motion from an animated ancestor.
    In that case the camera itself is static, but the root-space UE socket must
    still be animated to follow the evaluated world transform.
    """
    chain=[]
    current=camera_parent
    seen=set()
    while current is not None:
        if current in seen:
            raise ValueError('cycle in camera coordinate chain')
        seen.add(current)
        chain.append(current)
        current=parents.get(current)

    camera_translation=channels.get((camera_parent,'translation'))
    camera_rotation=channels.get((camera_parent,'rotation'))
    if camera_track_static:
        if camera_translation is not None or camera_rotation is not None:
            raise ValueError('CSV marks a static camera track but camera-coordinate channels exist')
    else:
        if camera_translation is None or camera_rotation is None:
            raise ValueError('animated camera track lacks translation or rotation channels')
        if camera_translation['times'] != camera_rotation['times']:
            raise ValueError('camera-coordinate translation/rotation timelines differ')

    sample_times=set()
    for node_index in chain:
        present=[channels.get((node_index,path))
                 for path in ('translation','rotation','scale')]
        present=[channel for channel in present if channel is not None]
        if not present:
            continue
        reference=present[0]['times']
        if any(channel['times'] != reference for channel in present[1:]):
            raise ValueError('camera ancestor transform channels use different timelines')
        sample_times.update(float(t) for t in reference)

    return sorted(sample_times) if sample_times else [0.0]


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
    # Sample the complete camera hierarchy. A zero-key camera node may
    # still inherit motion from an animated ancestor.
    camera_track_static = int(expected_key_count) == 0
    times=camera_hierarchy_sample_times(
        camera_parent,parents,channels,camera_track_static
    )
    if not camera_track_static and len(times)<2:
        raise ValueError(door+': animated camera hierarchy has fewer than two samples')
    socket_static = len(times) == 1
    root_idx=0
    if nodes[root_idx].get('name') != 'DoorAssetRoot':
        nodes[root_idx]['name']='DoorAssetRoot'
    # The source socket may already be root-level (world-space package) or
    # still be a child of GameCamera (legacy package). Normalize to asset root.
    old_socket_parent=parents.get(socket_idx)
    if old_socket_parent is None: raise ValueError(door+': source socket has no parent')
    nodes[old_socket_parent]['children']=[c for c in nodes[old_socket_parent].get('children',[]) if c!=socket_idx]
    # Remove stale socket channels before rebuilding the source-camera animation.
    anim['channels']=[ch for ch in anim.get('channels',[]) if ch.get('target',{}).get('node')!=socket_idx]
    nodes[root_idx].setdefault('children',[])
    if socket_idx not in nodes[root_idx]['children']: nodes[root_idx]['children'].append(socket_idx)
    parents[socket_idx]=root_idx

    # Never aim the socket at the mesh centroid or apply a guessed correction.
    # The source FIX Camera already defines the view direction. Convert only
    # the camera's evaluated glTF axes to UE's X-forward/Z-up component basis.
    trans_values=[]; rot_values=[]; per_frame=[]; previous_quat=None
    for t in times:
        cache={}
        cam_world=world_matrix(camera_idx,float(t),doc,parents,channels,cache)
        root_world=world_matrix(root_idx,float(t),doc,parents,channels,{})
        # All current door roots are identity; retain mathematically correct root-relative transform.
        if any(abs(root_world[i][j]-(1.0 if i==j else 0.0))>1e-6 for i in range(4) for j in range(4)):
            raise ValueError(door+': asset root is not identity; refusing non-inverted world socket')
        sock_world=socket_matrix_from_camera(cam_world)
        dots,position_error=validate_axes(cam_world,sock_world)
        if min(dots)<0.99999 or position_error>1e-5:
            raise ValueError(
                '%s t=%.6f socket does not preserve GameCamera axes: '
                'dots=%r position_error=%.8f' %
                (door,float(t),dots,position_error)
            )
        tr=transform_pos(sock_world)
        rot=quat_from_mat([[sock_world[i][j] for j in range(3)]
                           for i in range(3)])
        if previous_quat is not None and sum(
                a*b for a,b in zip(rot,previous_quat))<0:
            rot=[-x for x in rot]
        previous_quat=rot
        trans_values.append(tr); rot_values.append(rot)
        per_frame.append({
            'time':float(t),
            'forward_alignment_dot':dots[0],
            'right_alignment_dot':dots[1],
            'up_alignment_dot':dots[2],
            'position_error':position_error,
        })
    # Set rest pose to the true evaluated animation pose at t=0, not the stale node transform.
    nodes[socket_idx]['translation']=trans_values[0]
    nodes[socket_idx]['rotation']=rot_values[0]
    nodes[socket_idx]['scale']=[1.0,1.0,1.0]
    nodes[socket_idx]['extras']={
        'socketRole':'CameraComponentSocket',
        'socketSpace':'DoorAssetRoot',
        'socketTransformSource':'evaluated GameCamera world transform with glTF-to-UE axis mapping',
        'socketAxes':'UE +X = GameCamera glTF -Z forward; UE +Z = GameCamera glTF +Y up; UE +Y = UE +Z cross UE +X',
        'sourceCameraCoordinateWordOffset':expected_offset,
        'sourceCameraAnimationTrackIndex':expected_track,
        'worldSpaceAnimationBaked':not socket_static,
        'sampleCount':len(times),
        'cameraRelativeRotationRequired':[0.0,0.0,0.0],
        'sourceCameraAxesPreserved':True,
        'centroidTargetingUsed':False,
        'manualCalibrationApplied':False,
        'calibrationStatus':'source_camera_axes_preserved',
        'centroidTargetingUsed':False,
        'fixedCommonQuaternionUsed':False,
    }
    # Reuse the exact source camera timeline for animated cameras. Static cameras
    # retain the per-door rest transform and intentionally receive no fake animation.
    if not socket_static:
        # The union timeline may include animated camera ancestors even when
        # the camera coordinate itself has zero keys. Store that exact timeline
        # for the root-space socket rather than borrowing one track's sampler.
        time_accessor=add_accessor(doc,binary,times,'SCALAR')
        out_t=add_accessor(doc,binary,trans_values,'VEC3')
        out_r=add_accessor(doc,binary,rot_values,'VEC4')
        samp=anim.setdefault('samplers',[])
        st=len(samp); samp.append({'input':time_accessor,'output':out_t,'interpolation':'LINEAR'})
        anim.setdefault('channels',[]).append({'sampler':st,'target':{'node':socket_idx,'path':'translation'}})
        sr=len(samp); samp.append({'input':time_accessor,'output':out_r,'interpolation':'LINEAR'})
        anim.setdefault('channels',[]).append({'sampler':sr,'target':{'node':socket_idx,'path':'rotation'}})
    anim.setdefault('extras',{})['cameraSocketWorldBake']={
        'node':'CameraComponentSocket',
        'parent':'DoorAssetRoot',
        'sampleCount':len(times),
        'sourceCameraNode':'GameCamera',
        'sourceCameraCoordinateNodeWordOffset':expected_offset,
        'sourceCameraTrackIndex':expected_track,
        'sampling':'static rest pose' if socket_static else 'all camera-hierarchy source key times',
        'axisConstruction':'X=GameCamera local -Z forward; Z=GameCamera local +Y up; Y=Z cross X',
        'sourceCameraAxesPreserved':True,
        'centroidTargetingUsed':False,
        'independentOfGameCameraBoneParenting':True,
        'cameraTrackStatic':camera_track_static,'socketStatic':socket_static,
        'unrealCameraRelativeRotation':[0.0,0.0,0.0],
    }
    doc.setdefault('buffers',[{}])[0]['byteLength']=len(binary)
    out=write_chunks(chunks,doc,binary)
    # Re-evaluate the written GLB and compare all three socket axes and
    # translation against GameCamera at every source camera sample.
    c2,b2=unpack_glb(out)[1:]
    channels2=build_animation_channels(c2,b2,c2['animations'][0])
    par2=parents_for(c2); postwrite=[]
    for t in times:
        wc=world_matrix(camera_idx,float(t),c2,par2,channels2,{})
        ws=world_matrix(socket_idx,float(t),c2,par2,channels2,{})
        dots,position_error=validate_axes(wc,ws)
        postwrite.append({
            'time':float(t),
            'forward_alignment_dot':dots[0],
            'right_alignment_dot':dots[1],
            'up_alignment_dot':dots[2],
            'position_error':position_error,
        })
        if min(dots)<0.99999 or position_error>1e-4:
            raise ValueError(
                '%s post-write socket/GameCamera mismatch at t=%.6f: '
                'dots=%r position_error=%.8f' %
                (door,float(t),dots,position_error)
            )
    return out,{
        'door':door,
        'camera_node_index':camera_idx,
        'camera_coordinate_node_index':camera_parent,
        'camera_coordinate_word_offset':expected_offset,
        'camera_animation_track_index':expected_track,
        'camera_track_static':camera_track_static,'socket_static':socket_static,
        'socket_node_index':socket_idx,
        'socket_parent':'DoorAssetRoot',
        'sample_count':len(times),
        'initial_translation':trans_values[0],
        'initial_rotation_xyzw':rot_values[0],
        'source_camera_axes_preserved':True,
        'centroid_targeting_used':False,
        'postwrite_samples_validated':len(postwrite),
        'postwrite_errors':0,
        'minimum_axis_alignment_dot':min(
            min(p['forward_alignment_dot'],p['right_alignment_dot'],
                p['up_alignment_dot']) for p in postwrite
        ),
        'maximum_position_error':max(p['position_error'] for p in postwrite),
    }


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--input',required=True); ap.add_argument('--camera-map',required=True)
    ap.add_argument('--output',required=True); ap.add_argument('--audit',required=True)
    a=ap.parse_args(); rows={r['Name']:r for r in csv.DictReader(open(a.camera_map,encoding='utf-8-sig'))}
    src=Path(a.input); out=Path(a.output); audit={'source':src.name,'output':out.name,'mode':'source FIX Camera axes preserved in per-door root-space socket animation','doors':[],'errors':[]}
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
    processed_doors={d['door'] for d in audit['doors']}
    audit['door_entities_processed']=len(processed_doors)
    audit['missing_door_ids']=sorted(set(rows)-processed_doors)
    by_door={}
    for item in audit['doors']:
        by_door.setdefault(item['door'],[]).append(item['file'])
    audit['duplicate_door_glbs']={
        door:files for door,files in by_door.items()
        if len(files)>1 and not (
            door=='DOOR_00' and len(files)==2 and
            sum('SKELETAL_CAMERA' in name for name in files)==1
        )
    }
    audit['errors_count']=len(audit['errors'])
    audit['output_bytes']=out.stat().st_size
    audit['output_sha256']=hashlib.sha256(out.read_bytes()).hexdigest()
    audit['sample_count_total']=sum(d['sample_count'] for d in audit['doors'])
    audit['static_socket_doors']=[d['door'] for d in audit['doors'] if d.get('socket_static')]
    audit['static_camera_track_doors']=[d['door'] for d in audit['doors'] if d.get('camera_track_static')]
    audit['animated_socket_doors']=[d['door'] for d in audit['doors'] if not d.get('socket_static')]
    audit['validation']={'every_socket_is_root_level':all(d['socket_parent']=='DoorAssetRoot' for d in audit['doors']),
                         'every_socket_axis_matches_source_GameCamera_at_every_sample':all(d['postwrite_errors']==0 and d['minimum_axis_alignment_dot']>=0.99999 and d['maximum_position_error']<=1e-4 for d in audit['doors']),
                         'centroid_targeting_used':False,
                         'per_door_camera_orientation_preserved':True,
                         'unreal_camera_relative_rotation':[0.0,0.0,0.0],
                         'no_fixed_common_socket_quaternion':True}
    Path(a.audit).write_text(json.dumps(audit,indent=2),encoding='utf-8')
    print(json.dumps({'output':str(out),'glbs_processed':audit['glbs_processed'],'errors':audit['errors'],'sample_count_total':audit['sample_count_total'],'sha256':audit['output_sha256'],'audit':str(a.audit)},indent=2))
    if (audit['errors_count'] or audit['missing_door_ids'] or
            audit['duplicate_door_glbs'] or audit['door_entities_processed']!=len(rows) or
            audit['glbs_processed'] not in (len(rows),len(rows)+1)):
        raise SystemExit(2)
if __name__=='__main__': main()