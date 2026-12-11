#!/usr/bin/env python3
"""Build one independent glTF 2.0 GLB door entity for each DOOR_XX HMD export.

Tracks belonging to one HMD (leaf, handle, camera and other rigid parts) are
synchronized in that entity's single OpenDoor clip. Different HMD entries are
never combined, even when they reuse the same BIN geometry or textures.
"""
import argparse
import json
import math
import re
import shutil
import struct
from pathlib import Path

UNIT = 0.001
FPS = 30.0


def quat_from_matrix(m):
    t = m[0][0] + m[1][1] + m[2][2]
    if t > 0:
        q = math.sqrt(t + 1.0) * 2.0
        x, y, z, w = ((m[2][1]-m[1][2])/q, (m[0][2]-m[2][0])/q,
                      (m[1][0]-m[0][1])/q, 0.25*q)
    elif m[0][0] > m[1][1] and m[0][0] > m[2][2]:
        q = math.sqrt(max(0.0, 1+m[0][0]-m[1][1]-m[2][2]))*2
        x, y, z, w = (0.25*q, (m[0][1]+m[1][0])/q,
                      (m[0][2]+m[2][0])/q, (m[2][1]-m[1][2])/q)
    elif m[1][1] > m[2][2]:
        q = math.sqrt(max(0.0, 1+m[1][1]-m[0][0]-m[2][2]))*2
        x, y, z, w = ((m[0][1]+m[1][0])/q, 0.25*q,
                      (m[1][2]+m[2][1])/q, (m[0][2]-m[2][0])/q)
    else:
        q = math.sqrt(max(0.0, 1+m[2][2]-m[0][0]-m[1][1]))*2
        x, y, z, w = ((m[0][2]+m[2][0])/q, (m[1][2]+m[2][1])/q,
                      0.25*q, (m[1][0]-m[0][1])/q)
    n = math.sqrt(x*x+y*y+z*z+w*w)
    return [x/n, y/n, z/n, w/n] if n else [0,0,0,1]


def basis_quat(m):
    s = (1,-1,-1)
    return quat_from_matrix([[m[i][j]*s[i]*s[j] for j in range(3)] for i in range(3)])


def initial_quat(raw):
    return basis_quat([[float(raw[r*3+c])/4096.0 for c in range(3)] for r in range(3)])


def key_quat(rot):
    x,y,z = [float(v)*2*math.pi/4096 for v in rot]
    sx,cx,sy,cy,sz,cz = math.sin(x),math.cos(x),math.sin(y),math.cos(y),math.sin(z),math.cos(z)
    m = [[cz*cy,-sz*cy,sy],
         [sz*cx+cz*sy*sx,cz*cx-sz*sy*sx,-cy*sx],
         [sz*sx-cz*sy*cx,cz*sx+sz*sy*cx,cy*cx]]
    return basis_quat(m)


def obj_v_to_gltf(v):
    """OBJ V is bottom-origin; glTF T is top-origin: convert exactly once."""
    return 1.0 - float(v)


class Buffer:
    def __init__(self):
        self.data, self.views, self.accessors = bytearray(), [], []

    def view(self, payload, target=None):
        while len(self.data)%4: self.data.append(0)
        off=len(self.data); self.data.extend(payload)
        v={"buffer":0,"byteOffset":off,"byteLength":len(payload)}
        if target is not None: v["target"]=target
        self.views.append(v); return len(self.views)-1

    def acc(self, vals, typ, ctype=5126, target=None, bounds=False):
        n={"SCALAR":1,"VEC2":2,"VEC3":3,"VEC4":4}[typ]
        rows=[list(v) if isinstance(v,(tuple,list)) else [v] for v in vals]
        if any(len(r)!=n for r in rows): raise ValueError("Invalid accessor row width")
        flat=[x for r in rows for x in r]
        code={5126:"f",5123:"H",5125:"I"}[ctype]
        payload=struct.pack("<"+code*len(flat),*[float(x) if ctype==5126 else int(x) for x in flat])
        vi=self.view(payload,target)
        a={"bufferView":vi,"byteOffset":0,"componentType":ctype,"count":len(rows),"type":typ}
        if bounds and rows:
            a["min"]=[min(float(r[i]) for r in rows) for i in range(n)]
            a["max"]=[max(float(r[i]) for r in rows) for i in range(n)]
        self.accessors.append(a); return len(self.accessors)-1


def read_obj(path):
    verts, uvs, objects = [], [], []
    obj, mat = None, None
    pending_part_metadata = {}
    for raw in path.read_text(encoding="utf-8",errors="replace").splitlines():
        p=raw.strip().split()
        if not p:
            continue
        if p[0] == "#" and len(p) >= 2 and p[1] == "RESPeCtPart":
            pending_part_metadata = {}
            for token in p[2:]:
                if "=" in token:
                    key, value = token.split("=", 1)
                    pending_part_metadata[key] = value
            continue
        if p[0].startswith("#"):
            continue
        if p[0]=="v" and len(p)>=4: verts.append(tuple(map(float,p[1:4])))
        elif p[0]=="vt" and len(p)>=3: uvs.append((float(p[1]),float(p[2])))
        elif p[0]=="o":
            obj={"name":" ".join(p[1:]) or "Object","faces":{}}
            if pending_part_metadata:
                try:
                    obj["source_block_index"] = int(pending_part_metadata.get("block", "-1"))
                    obj["source_coordinate_node_word_offset"] = int(
                        pending_part_metadata.get("coordinate", "-1")
                    )
                except ValueError as exc:
                    raise ValueError("Invalid RESPeCtPart OBJ metadata") from exc
                obj["source_display_name"] = pending_part_metadata.get("role", obj["name"])
            objects.append(obj)
            pending_part_metadata = {}
            mat=None
        elif p[0]=="usemtl": mat=" ".join(p[1:])
        elif p[0]=="f":
            if obj is None: obj={"name":"Object","faces":{}}; objects.append(obj)
            face=[]
            for token in p[1:]:
                f=token.split("/"); vi=int(f[0]); ti=int(f[1]) if len(f)>1 and f[1] else None
                face.append((vi-1 if vi>0 else len(verts)+vi,
                             ti-1 if ti and ti>0 else (len(uvs)+ti if ti else None)))
            if len(face)>=3: obj["faces"].setdefault(mat,[]).append(face)
    return verts,uvs,[o for o in objects if o["faces"]]


def read_mtl(path):
    mats, current = {}, None
    if path.is_file():
        for raw in path.read_text(encoding="utf-8",errors="replace").splitlines():
            p=raw.strip().split()
            if not p: continue
            if p[0]=="newmtl": current=" ".join(p[1:]); mats[current]={}
            elif current and p[0]=="map_Kd" and len(p)>1: mats[current]["texture"]=(path.parent/p[-1]).resolve()
    return mats


def png_alpha(path):
    h=path.read_bytes()[:26]
    return len(h)>=26 and h[:8]==b"\x89PNG\r\n\x1a\n" and h[25] in (4,6)


def mesh_primitives(obj, verts, uvs, materials, buf, doc, image_cache, tex_cache, mat_cache):
    out=[]
    for name,faces in obj["faces"].items():
        tex=materials.get(name,{}).get("texture") if name else None
        material=0
        if tex and tex.is_file():
            key=str(tex)
            if key not in image_cache:
                iv=buf.view(tex.read_bytes()); image_cache[key]=len(doc["images"])
                doc["images"].append({"name":tex.stem,"bufferView":iv,"mimeType":"image/png"})
            image=image_cache[key]
            if image not in tex_cache:
                tex_cache[image]=len(doc["textures"]); doc["textures"].append({"sampler":0,"source":image})
            if name not in mat_cache:
                m={"name":name,"pbrMetallicRoughness":{"baseColorFactor":[1,1,1,1],"baseColorTexture":{"index":tex_cache[image]},"metallicFactor":0,"roughnessFactor":1},"doubleSided":True}
                if png_alpha(tex): m["alphaMode"]="BLEND"
                doc["materials"].append(m); mat_cache[name]=len(doc["materials"])-1
            material=mat_cache[name]
        vmap,pos,norms,uvout,indices={},{},[],[],[]
        pos=[]
        for face in faces:
            tris=[face] if len(face)==3 else [[face[0],face[i],face[i+1]] for i in range(1,len(face)-1)]
            for tri in tris:
                ids=[]; pts=[]
                for vi,ti in tri:
                    if not 0<=vi<len(verts): raise ValueError("OBJ vertex index out of range")
                    if ti is not None and not 0<=ti<len(uvs): raise ValueError("OBJ UV index out of range")
                    key=(vi,ti)
                    if key not in vmap:
                        vmap[key]=len(pos); pos.append(tuple(x*UNIT for x in verts[vi]))
                        uvout.append((0,0) if ti is None else (uvs[ti][0],obj_v_to_gltf(uvs[ti][1])))
                        norms.append([0.0,0.0,0.0])
                    idx=vmap[key]; ids.append(idx); pts.append(pos[idx])
                a,b,c=pts; ab=[b[i]-a[i] for i in range(3)]; ac=[c[i]-a[i] for i in range(3)]
                n=[ab[1]*ac[2]-ab[2]*ac[1],ab[2]*ac[0]-ab[0]*ac[2],ab[0]*ac[1]-ab[1]*ac[0]]
                for idx in ids:
                    for k in range(3): norms[idx][k]+=n[k]
                indices.extend(ids)
        if not indices: continue
        normals=[]
        for n in norms:
            ln=math.sqrt(sum(x*x for x in n)); normals.append(tuple(x/ln for x in n) if ln>1e-12 else (0,0,1))
        pa=buf.acc(pos,"VEC3",target=34962,bounds=True); na=buf.acc(normals,"VEC3",target=34962)
        ua=buf.acc(uvout,"VEC2",target=34962); it=5123 if len(pos)<=65535 else 5125
        ia=buf.acc(indices,"SCALAR",it,34963)
        out.append({"attributes":{"POSITION":pa,"NORMAL":na,"TEXCOORD_0":ua},"indices":ia,"material":material,"mode":4})
    return out