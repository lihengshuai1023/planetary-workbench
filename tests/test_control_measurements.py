"""Measurement identity, holdout isolation and direct versus transitive support."""
from copy import deepcopy
import subprocess
import unittest
from pathlib import Path

from planetary_workbench import control_measurements as cm
from planetary_workbench.control_network import network_data, frozen_pair
from planetary_workbench.dependencies import child_environment
from planetary_workbench.domain import ValidationError
from test_control_graph import scene
from test_control_match import PREFIX, BUILD
import test_control_network as existing


def draft(track):
    return dict(track_id=track["track_id"], purpose=track["purpose"], locked=track["locked"],
                new=not track["origin"] and not track["measures"], links=deepcopy(track["links"]),
                measures=[{k:m[k] for k in ("index",*cm.MUTABLE)} for m in track["measures"]])


def row(i,x,y):
    return dict(index=i,sample=x,line=y,active=True,locked=False,sigma_x=1,sigma_y=1,rho=0.)


def network(n=3, chain=False):
    raw = scene(n)
    raw["identity"]="scene_feature"
    for i,img in enumerate(raw["images"]):
        img.update(id=str(i), sha256=str(i)*64)
    if chain:
        raw["pairs"][1]["matches"] = []
    state = dict(id="f"*32, task_id="task", revision=2, options={})
    data = network_data(state, raw, {"min_pair":4})
    data["version"]="1"*32
    return state,raw,data


class Measures(unittest.TestCase):
    def test_pair_has_one_route_but_a_holdout_is_a_separate_question(self):
        state,raw,_ = network(2)
        for image in raw["images"]:
            image["features"] = 64
        matches = raw["pairs"][0]["matches"] = []
        for i in range(64):
            x,y = i%8*50+2,i//8*50+2
            matches.append([i,i,x,y,x,y,.45,.4])
        net = network_data(state,raw,{})
        net["version"] = "1"*32
        self.assertEqual(net["support"]["weak_edges"],[[0,1]])
        self.assertEqual(net["summary"]["warnings"],["未留出终检点，不能仅凭拟合偏差判断两景的相对精度"])
        edit = draft(cm.record(net,net["points"][0]["id"]))
        tuned = cm.revise(net,dict(edit,purpose="tune"))
        self.assertEqual(tuned["summary"]["warnings"],net["summary"]["warnings"])
        held = cm.revise(net,dict(edit,purpose="check"))
        self.assertEqual(held["summary"]["warnings"],[])
        self.assertEqual(held["summary"]["points"],63)
        self.assertEqual(held["support"]["weak_edges"],[[0,1]])
        # Terrain-assisted networks already report whether each link has test points.
        net["schedule"] = {"guided":{"options":{"minimum":4}}}
        guided = cm.revise(net,dict(edit,purpose="tune"))
        self.assertEqual(guided["support"]["without_checks"],[[0,1]])
        self.assertEqual(len(guided["summary"]["warnings"]),1)
        self.assertIn("终检留出点",guided["summary"]["warnings"][0])
        for row in matches:
            row[5] = 2+row[0]//8
        uneven = network_data(state,raw,{})
        warnings = [w for w in uneven["summary"]["warnings"] if "20%" in w]
        self.assertEqual(warnings,["1.cub 的同名点集中在不足 20% 的网格中"])

    def test_pair_messages_group_only_shared_causes_and_preserve_multi_image_bridges(self):
        state,raw,net = network(2)
        self.assertEqual(sum("20%" in w for w in net["summary"]["warnings"]),1)
        empty = network_data(state,raw,{"min_pair":12})
        self.assertFalse(empty["summary"]["connected"])
        self.assertEqual(empty["summary"]["components"],[[0],[1]])
        self.assertEqual(len(empty["summary"]["warnings"]),1)
        self.assertIn("未保留同名点",empty["summary"]["warnings"][0])
        item = draft(cm.record(empty,None))
        item.update(measures=[row(0,70,70),row(1,71,70)],links=[[0,1]])
        one = cm.revise(empty,item)
        self.assertEqual(one["support"]["single_tracks"],[item["track_id"]])
        self.assertEqual(one["support"]["below_minimum"],[[0,1]])
        self.assertIn("低于自动匹配点数门槛","".join(one["summary"]["warnings"]))
        self.assertIn("唯一连接","".join(one["summary"]["warnings"]))
        _,_,chain = network(3,chain=True)
        self.assertIn("2 条连接缺少绕行路径，建议补选桥接影像",chain["summary"]["warnings"])
        self.assertEqual(chain["support"]["articulations"],[1])

    def test_move_preserves_identity_recomputes_error_and_holds_out_after_rescreen(self):
        state,raw,base = network()
        before = deepcopy(base)
        code = base["points"][0]["id"]
        auto = cm.record(base,code)
        edit = draft(auto)
        edit["measures"][0]["line"] += 1.25
        moved = cm.revise(base,edit)
        revised = cm.record(moved,code)
        self.assertEqual(auto["measures"][0]["measure_id"], revised["measures"][0]["measure_id"])
        self.assertEqual(revised["measures"][0]["initial"][1],10)
        self.assertEqual(moved["pairs"][0]["matches"][-1][4:7],[None,1.25,code])
        self.assertEqual(moved["summary"]["kept"],18)
        self.assertEqual(before,base)
        moved["version"]="2"*32
        held = cm.revise(moved, dict(draft(revised),purpose="check"))
        self.assertEqual(held["summary"]["kept"],15)
        held["version"]="3"*32
        for limits in (base["filters"],dict(base["filters"],ratio=.85)):
            regrade=network_data(state,raw,limits,held)
            self.assertEqual(regrade["summary"]["reviewed"],{"check":1})
            self.assertEqual(regrade["summary"]["points"],5)
            self.assertFalse(any(p["id"]==code for p in regrade["points"]))
            self.assertNotIn(auto["measures"][0]["initial"],[m[:2] for m in regrade["pairs"][0]["matches"] if m[6]])
        self.assertEqual(cm.revise(held,edit)["summary"]["kept"],18)

    def test_unobserved_link_is_not_invented_when_cut_measure_disabled(self):
        _,_,base=network(chain=True)
        code = base["points"][1]["id"]
        item=draft(cm.record(base,code))
        item["measures"][1]["active"]=False
        split=cm.revise(base,item)
        self.assertEqual(split["summary"]["reviewed"],{"split":1})
        self.assertEqual(split["pairs"][1]["kept"],0)
        item["links"].append([0,2])
        restored=cm.revise(base,item)
        self.assertEqual(restored["pairs"][1]["kept"],1)
        self.assertEqual(restored["support"]["below_minimum"],[[0,2]])
        item["measures"][0]["active"]=False
        held=cm.revise(base,item)
        self.assertEqual(held["summary"]["reviewed"],{"inactive":1})
        self.assertEqual(held["pairs"][0]["kept"],5)

    def test_manual_no_model_and_one_landmark_triangular_support(self):
        state,raw,_=network()
        for p in raw["pairs"]:
            p.update(matches=[],matrix=None)
        base=network_data(state,raw,{},None)
        item=draft(cm.record(base,None))
        item.update(measures=[row(i,70+i,70) for i in range(3)], links=[[0,1],[0,2],[1,2]])
        new=cm.revise(base,item)
        self.assertEqual(new["summary"]["modeled"],0)
        self.assertEqual(new["summary"]["kept"],3)
        self.assertIsNone(new["summary"]["rms_px"])
        self.assertEqual(new["support"]["single_tracks"],[item["track_id"]])
        self.assertEqual(new["support"]["weak_edges"],[])
        self.assertEqual(new["support"]["repeated_tracks"],1)
        self.assertEqual(new["frames"][0]["coordinates"],"unverified_raster")
        with self.assertRaises(ValidationError):
            cm.revise(new,item)
        item["new"]=False
        item["locked"]=True
        locked=cm.revise(new,item)
        with self.assertRaisesRegex(ValidationError,"解锁"):
            cm.revise(locked,dict(item,locked=False,purpose="check"))

    def test_validation_locked_edits_duplicates_nonfinite_and_collision(self):
        _,_,base=network()
        code=base["points"][0]["id"]
        original=draft(cm.record(base,code))
        for change in ({"index":1},{"index":True},{"sigma_y":0},{"active":1},{"rho":1},
                       {"line":float("nan")},{"sample":400},{"initial":[1,2]},
                       {"sample":base["points"][2]["measures"][0][1]}):
            bad=deepcopy(original)
            bad["measures"][0].update(change)
            with self.subTest(change=change),self.assertRaises(ValidationError):
                cm.revise(base,bad)
        original["measures"][0]["locked"]=True
        locked=cm.revise(base,original)
        original["measures"][0].update(locked=False,active=False)
        with self.assertRaisesRegex(ValidationError,"解锁"):
            cm.revise(locked,original)
        original["measures"][0]["active"]=True
        unlocked=cm.revise(locked,original)
        self.assertFalse(cm.record(unlocked,code)["measures"][0]["locked"])


@unittest.skipUnless(PREFIX,"需要 GDAL 和 OpenCV")
class RealEdits(unittest.TestCase):
    setUp=existing.NetworkServiceTests.setUp
    wait=existing.NetworkServiceTests.wait
    add=existing.NetworkServiceTests.add

    def test_actual_patch_nodata_preview_immutable_versions_and_reopen(self):
        self.s.dependencies.configure({"prefix":str(PREFIX),"isisdata":None})
        env=child_environment(PREFIX)
        env.update(HOME=str(self.root),TMPDIR=str(self.root),GDAL_PAM_ENABLED="NO")
        subprocess.run([str(Path(PREFIX)/"bin/python"),"-I","-B","-c",BUILD],
                       cwd=self.root,env=env,check=True,timeout=50)
        ids=self.add("原图.tif","dark.cub")
        rid=self.net.start(self.tid,{"ids":ids})["id"]
        args=self.tid,rid
        state=self.wait(rid)
        self.assertEqual(state["status"],"succeeded",state["message"])
        ver=state["versions"][0]["id"]
        body=dict(base_version=ver,index=0,sample=0,line=0,side=65)
        corner=self.net.patch(*args,body)
        self.assertEqual((corner["left"],corner["top"],corner["raw"],corner["valid_pixels"]),(0,0,None,20*65))
        other=self.net.patch(*args,dict(body,sample=511,line=383))
        self.assertEqual((other["left"],other["top"]),(447,319))
        self.assertIsNotNone(other["raw"])
        self.assertTrue(other["png"].startswith("iVBOR"))
        for change in (dict(path="/bad"),dict(side=512),dict(line=384),dict(sample=True),dict(index=-1)):
            with self.assertRaises(ValidationError):
                self.net.patch(*args,body|change)
        item=draft(self.net.inspect_point(*args,dict(base_version=ver,track_id=None)))
        item.update(links=[[0,1]],measures=[row(0,240,5),row(1,253,147)])
        req=dict(base_version=ver,draft=item,save=False)
        with self.assertRaisesRegex(ValidationError,"无效像元"):
            self.net.edit(*args,req)
        item["measures"][0]["line"]=140
        preview=self.net.edit(*args,req)
        self.assertEqual(len(self.net.history(self.tid)[0]["versions"]),1)
        with self.assertRaisesRegex(ValidationError,"预览"):
            self.net.edit(*args,dict(req,save=True,preview="invalid"))
        new=self.net.edit(*args,dict(req,save=True,preview=preview["preview"]))
        self.assertEqual(new["summary"],preview["summary"])
        binding=dict(run_id=rid,version=new["version"])
        before=frozen_pair(self.db,self.tid,dict(binding,version=ver),ids)
        after=frozen_pair(self.db,self.tid,binding,ids)
        self.assertEqual(after["matches"],before["matches"]+[[240,140,253,147]])
        state=self.net.history(self.tid)[0]
        sha=next(row["sha256"] for row in state["versions"] if row["id"]==new["version"])
        both=dict(version=new["version"],network_sha256=sha,track=item["track_id"],
                  edge=[0,1],purpose="fit",side=65)
        patches=self.net.paired_windows(*args,both)
        self.assertEqual([(p["x"],p["y"]) for p in patches["frames"]],[(240,140),(253,147)])
        self.assertEqual([p["patch"]["left"] for p in patches["frames"]],[208,221])
        self.assertTrue(all(p["unit"] is None for p in patches["frames"]))
        self.assertFalse(patches["ground_available"])
        for bad in (dict(purpose="check"),dict(version=ver),dict(edge=[0,0]),dict(side=16),
                    dict(network_sha256="0"*64),dict(edge=[False,1]),dict(path="/other"),
                    dict(space="ground"),dict(space="unknown"),dict(space="centered")):
            with self.subTest(bad),self.assertRaises(ValidationError):
                self.net.paired_windows(*args,dict(both,**bad))
        held=draft(self.net.inspect_point(*args,dict(base_version=new["version"],track_id=item["track_id"])))
        held["purpose"]="check"
        req=dict(base_version=new["version"],draft=held,save=False)
        preview=self.net.edit(*args,req)
        saved=self.net.edit(*args,dict(req,save=True,preview=preview["preview"]))
        self.assertEqual(frozen_pair(self.db,self.tid,dict(binding,version=saved["version"]),ids)["matches"],before["matches"])
        self.assertEqual(self.net.detail(*args,new["version"]),new)
        (self.root/"原图.tif").write_text("changed")
        with self.assertRaisesRegex(ValidationError,"已变化"):
            self.net.patch(*args,body)
        with self.assertRaisesRegex(ValidationError,"已变化"):
            self.net.paired_windows(*args,both)

