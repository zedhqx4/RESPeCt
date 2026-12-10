#!/usr/bin/env python3
"""Regression tests for independent door entities, synchronized tracks and UVs."""
from __future__ import annotations
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import build_door_glbs as builder  # noqa: E402


def read_glb(path):
    raw = path.read_bytes()
    magic, version, total = struct.unpack_from("<4sII", raw, 0)
    if magic != b"glTF" or version != 2 or total != len(raw):
        raise AssertionError("invalid GLB header")
    size, kind = struct.unpack_from("<I4s", raw, 12)
    if kind != b"JSON":
        raise AssertionError("missing JSON chunk")
    doc = json.loads(raw[20:20+size].decode("utf-8").rstrip(" \t\r\n\0"))
    bin_size, bin_kind = struct.unpack_from("<I4s", raw, 20+size)
    if bin_kind != b"BIN\0":
        raise AssertionError("missing BIN chunk")
    return doc, raw[28+size:28+size+bin_size]


def track(index, node):
    return {"track_index":index,"coordinate_node_word_offset":node,"coordinate_node_index":node,
            "speed_raw":16,"stop_reason":"end-marker","key_count":2,
            "keys":[
                {"runtime_frame_start_at_speed":0,"duration_frames_at_speed":1,
                 "translation_raw":[0,0,0],"rotation_raw":[0,0,0],"handler":0},
                {"runtime_frame_start_at_speed":1,"duration_frames_at_speed":1,
                 "translation_raw":[100,0,0],"rotation_raw":[0,0,256],"handler":0}]}


def coordinate(node):
    return {"node_word_offset":node,"coordinate_list_index":4,"parent_node_word_offset":None,
            "animated_by_tracks":[node-1],"initial_transform_raw":{
                "matrix_rotation_3x3_s16":[4096,0,0,0,4096,0,0,0,4096],
                "translation_s32":[0,0,0],"rotation_s16":[0,0,0]}}


class DoorGlbBuilderTests(unittest.TestCase):
    def test_obj_v_is_converted_once_to_gltf_top_origin(self):
        self.assertEqual(builder.obj_v_to_gltf(0.0),1.0)
        self.assertEqual(builder.obj_v_to_gltf(1.0),0.0)
        self.assertAlmostEqual(builder.obj_v_to_gltf(0.2),0.8)

    def test_mesh_texcoords_apply_v_conversion(self):
        buf=builder.Buffer(); doc={"images":[],"textures":[],"materials":[]}
        obj={"name":"UVTest","faces":{None:[[(0,0),(1,1),(2,2)]]}}
        prim=builder.mesh_primitives(obj,[(0,0,0),(1,0,0),(0,1,0)],
            [(0.1,0.2),(0.5,0.4),(0.9,0.8)],{},buf,doc,{}, {}, {})
        ua=buf.accessors[prim[0]["attributes"]["TEXCOORD_0"]]
        view=buf.views[ua["bufferView"]]; off=view["byteOffset"]
        got=[struct.unpack_from("<2f",buf.data,off+i*8) for i in range(ua["count"])]
        for a,b in zip(got,[(0.1,0.8),(0.5,0.6),(0.9,0.2)]):
            self.assertAlmostEqual(a[0],b[0],places=6); self.assertAlmostEqual(a[1],b[1],places=6)

    def test_untextured_faces_without_uvs_are_emitted_as_surface_triangles(self):
        buf=builder.Buffer()
        doc={"images":[],"textures":[],"materials":[]}
        obj={"name":"Untextured","faces":{"DOOR_Untextured":[[(0,None),(1,None),(2,None)]]}}
        primitives=builder.mesh_primitives(
            obj,[(0,0,0),(1,0,0),(0,1,0)],[],{},buf,doc,{}, {}, {}
        )
        self.assertEqual(len(primitives),1)
        self.assertEqual(primitives[0]["mode"],4)
        index_accessor=buf.accessors[primitives[0]["indices"]]
        self.assertEqual(index_accessor["count"],3)
        uv_accessor=buf.accessors[primitives[0]["attributes"]["TEXCOORD_0"]]
        self.assertEqual(uv_accessor["count"],3)

    def test_multiple_rigid_part_tracks_stay_in_one_entity_open_clip(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/"DOOR_19"; geo=root/"geometry"; geo.mkdir(parents=True)
            (geo/"DOOR_19_textured.obj").write_text(
                "mtllib DOOR_19.mtl\nv 0 0 0\nv 1 0 0\nv 0 1 0\nv 2 0 0\nv 3 0 0\nv 2 1 0\n"
                "vt 0 0\nvt 1 0\nvt 0 1\no DOOR_19_Block_01_Node_1\nf 1/1 2/2 3/3\n"
                "o DOOR_19_Block_02_Node_21\nf 4/1 5/2 6/3\n",encoding="utf-8")
            (geo/"DOOR_19.mtl").write_text("",encoding="utf-8")
            manifest={"geometry":{"model_blocks":[
                {"block_index":1,"coordinate_node_word_offset":1},
                {"block_index":2,"coordinate_node_word_offset":21}]}}
            anim={"track_count":2,"coordinate_nodes":[coordinate(1),coordinate(21)],
                  "tracks":[track(0,1),track(1,21)]}
            (root/"manifest.json").write_text(json.dumps(manifest),encoding="utf-8")
            (root/"animation.json").write_text(json.dumps(anim),encoding="utf-8")
            out=Path(td)/"DOOR_19.glb"; result=builder.build_one(root,out); doc,_=read_glb(out)
            self.assertEqual(result["animation_count"],1)
            self.assertEqual(result["track_count"],2)
            self.assertEqual(result["channel_count"],4)
            self.assertEqual(len(doc["animations"]),1)
            self.assertEqual(doc["animations"][0]["name"],"OpenDoor")
            self.assertEqual(len(doc["animations"][0]["channels"]),4)
            self.assertEqual(len(doc.get("skins", [])), 1)
            skin = doc["skins"][0]
            self.assertEqual(len(skin["joints"]), 3)
            self.assertEqual(skin["skeleton"], 0)
            self.assertIn(0, skin["joints"])
            self.assertEqual(skin["inverseBindMatrices"] >= 0, True)
            ibm = doc["accessors"][skin["inverseBindMatrices"]]
            self.assertEqual(ibm["type"], "MAT4")
            self.assertEqual(ibm["count"], 3)
            skinned_nodes = [n for n in doc["nodes"] if "mesh" in n]
            self.assertEqual(len(skinned_nodes), 1)
            self.assertEqual(len(doc["meshes"]), 1)
            self.assertEqual(len(doc["meshes"][0]["primitives"]), 2)
            self.assertTrue(all(n.get("skin") == 0 for n in skinned_nodes))
            for node in skinned_nodes:
                for primitive in doc["meshes"][node["mesh"]]["primitives"]:
                    self.assertIn("JOINTS_0", primitive["attributes"])
                    self.assertIn("WEIGHTS_0", primitive["attributes"])

    def test_vertices_and_binds_are_exported_in_centimeter_root_space(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/'DOOR_19'; geo=root/'geometry'; geo.mkdir(parents=True)
            (geo/'DOOR_19_textured.obj').write_text(
                'v 10 0 0\\nv 20 0 0\\nv 10 10 0\\nvt 0 0\\nvt 1 0\\nvt 0 1\\n'
                'o DOOR_19_Block_01_Node_1\\nf 1/1 2/2 3/3\\n', encoding='utf-8')
            (geo/'DOOR_19.mtl').write_text('', encoding='utf-8')
            coord=coordinate(1)
            coord['initial_transform_raw']['translation_s32']=[100,200,0]
            tr=track(0,1)
            tr['keys'][0]['translation_raw']=[100,200,0]
            tr['keys'][1]['translation_raw']=[200,200,0]
            manifest={'geometry':{'expected_triangles_from_primitives':1,
                'model_blocks':[{'block_index':1,'coordinate_node_word_offset':1}]}}
            anim={'track_count':1,'coordinate_nodes':[coord],'tracks':[tr]}
            (root/'manifest.json').write_text(json.dumps(manifest),encoding='utf-8')
            (root/'animation.json').write_text(json.dumps(anim),encoding='utf-8')
            out=Path(td)/'DOOR_19.glb'; builder.build_one(root,out); doc,binary=read_glb(out)
            self.assertEqual(doc['extras']['unitSystem'],'centimeters')
            self.assertEqual(doc['extras']['ueMeshScaleRatio'],1.0)
            node=next(n for n in doc['nodes'] if n.get('name')=='Coordinate_Node_1')
            self.assertEqual(node['translation'],[10.0,-20.0,0.0])
            prim=doc['meshes'][0]['primitives'][0]
            pos_acc=doc['accessors'][prim['attributes']['POSITION']]
            pos_view=doc['bufferViews'][pos_acc['bufferView']]
            pos_off=pos_view.get('byteOffset',0)+pos_acc.get('byteOffset',0)
            first=struct.unpack_from('<3f',binary,pos_off)
            self.assertAlmostEqual(first[0],11.0,places=5)
            self.assertAlmostEqual(first[1],-20.0,places=5)
            skin=doc['skins'][0]
            ibm_acc=doc['accessors'][skin['inverseBindMatrices']]
            ibm_view=doc['bufferViews'][ibm_acc['bufferView']]
            ibm_off=ibm_view.get('byteOffset',0)+ibm_acc.get('byteOffset',0)
            # Column-major inverse bind for the translated joint has -10,+20 cm.
            ibm=struct.unpack_from('<16f',binary,ibm_off+64)
            self.assertAlmostEqual(ibm[12],-10.0,places=5)
            self.assertAlmostEqual(ibm[13],20.0,places=5)

    def test_door00_camera_is_a_neutral_bone_anchor_for_regular_camera_component(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/'DOOR_00'; geo=root/'geometry'; geo.mkdir(parents=True)
            (geo/'DOOR_00_textured.obj').write_text(
                'v 0 0 0\\nv 10 0 0\\nv 0 10 0\\nvt 0 0\\nvt 1 0\\nvt 0 1\\n'
                'o DOOR_00_Block_01_Node_1\\nf 1/1 2/2 3/3\\n',encoding='utf-8')
            (geo/'DOOR_00.mtl').write_text('',encoding='utf-8')
            camera=coordinate(61)
            manifest={'geometry':{'expected_triangles_from_primitives':1,
                'model_blocks':[{'block_index':1,'coordinate_node_word_offset':1}]}}
            anim={'track_count':2,'coordinate_nodes':[coordinate(1),camera],
                  'tracks':[track(0,1),track(1,61)]}
            (root/'manifest.json').write_text(json.dumps(manifest),encoding='utf-8')
            (root/'animation.json').write_text(json.dumps(anim),encoding='utf-8')
            out=Path(td)/'DOOR_00.glb'; builder.build_one(root,out); doc,_=read_glb(out)
            anchor=next(n for n in doc['nodes'] if n.get('name')=='FIXCameraAnchor_Node_61')
            self.assertEqual(anchor.get('rotation',[0,0,0,1]),[0.0,0.0,0.0,1.0])
            self.assertFalse(doc.get('cameras'))
            self.assertEqual(doc['extras']['cameraRig']['cameraComponent'],'UCameraComponent')
            self.assertEqual(doc['extras']['cameraRig']['relativeRotationUnrealDegrees'],[0.0,0.0,270.0])
            self.assertEqual(doc['extras']['cameraRig']['relativeScale'],[1.0,1.0,1.0])

    def test_geometry_only_obj_is_supported_without_fake_textures(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/"DOOR_3A"; geo=root/"geometry"; geo.mkdir(parents=True)
            (geo/"DOOR_3A_geometry.obj").write_text(
                "v 0 0 0\nv 1 0 0\nv 0 1 0\no DOOR_3A_Block_01_Node_1\nf 1 2 3\n",encoding="utf-8")
            manifest={"geometry":{"model_blocks":[{"block_index":1,"coordinate_node_word_offset":1}]}}
            anim={"track_count":1,"coordinate_nodes":[coordinate(1)],"tracks":[track(0,1)]}
            (root/"manifest.json").write_text(json.dumps(manifest),encoding="utf-8")
            (root/"animation.json").write_text(json.dumps(anim),encoding="utf-8")
            out=Path(td)/"DOOR_3A.glb"; result=builder.build_one(root,out); doc,_=read_glb(out)
            self.assertTrue(out.is_file()); self.assertEqual(result["image_count"],0)
            self.assertEqual(result["texture_mode"],"geometry_only")
            self.assertEqual(len(doc["images"]),0)

    def test_distinct_hmd_entries_with_shared_bin_remain_independent_entities(self):
        with tempfile.TemporaryDirectory() as td:
            exp=Path(td)/"export"; dest=Path(td)/"built"
            for door in ("00","01"):
                root=exp/f"DOOR_{door}"; geo=root/"geometry"; geo.mkdir(parents=True)
                (geo/f"DOOR_{door}_textured.obj").write_text(
                    "v 0 0 0\nv 1 0 0\nv 0 1 0\nvt 0 0\nvt 1 0\nvt 0 1\n"
                    f"o DOOR_{door}_Block_01_Node_1\nf 1/1 2/2 3/3\n",encoding="utf-8")
                (geo/f"DOOR_{door}.mtl").write_text("",encoding="utf-8")
                mf={"segments":{"HMD":{"crc32":"HMD"+door},"BIN":{"crc32":"SAME_BIN"}},
                    "geometry":{"triangles_exported":1,"expected_triangles_from_primitives":1,
                                "geometry_obj_faces":1,
                                "model_blocks":[{"block_index":1,"coordinate_node_word_offset":1}]}}
                an={"track_count":1,"coordinate_nodes":[coordinate(1)],"tracks":[track(0,1)]}
                (root/"manifest.json").write_text(json.dumps(mf),encoding="utf-8")
                (root/"animation.json").write_text(json.dumps(an),encoding="utf-8")
            argv=["build_door_glbs.py",str(exp),"--output-root",str(dest),"--no-reference-door-00"]
            with mock.patch.object(sys,"argv",argv): self.assertEqual(builder.main(),0)
            outputs=[dest/f"DOOR_{d}"/"scene"/f"DOOR_{d}.glb" for d in ("00","01")]
            self.assertTrue(all(p.is_file() for p in outputs))
            docs=[read_glb(p)[0] for p in outputs]
            self.assertEqual([d["extras"]["doorId"] for d in docs],["00","01"])
            self.assertEqual([d["extras"]["sourceBinCrc32"] for d in docs],["SAME_BIN","SAME_BIN"])
            for d in docs:
                self.assertTrue(d["extras"]["assetEntity"]["independentHmdEntity"])
                self.assertEqual(len(d["animations"]),1)
                self.assertEqual(d["animations"][0]["name"],"OpenDoor")


if __name__=="__main__": unittest.main(verbosity=2)