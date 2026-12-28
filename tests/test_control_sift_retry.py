"""Ordinary SIFT retry with mocked feature checkpoints and no imaging process."""
from copy import deepcopy
from pathlib import Path
import hashlib
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from planetary_workbench import control_graph as graph, control_measurements as cm
from planetary_workbench import control_network as cn, control_sift_retry as retry, control_worker
from planetary_workbench.auditstate import atomic_json,fingerprint
from planetary_workbench.domain import ValidationError
from planetary_workbench.production import document
from test_control_graph import candidate,scene
from test_control_measurements import draft


def features(run):
    folder=run/"cache"
    folder.mkdir()
    for i in range(3):
        blob=f"cache_{i}".encode()
        (folder/f"image-{i}.npz").write_bytes(blob)
        (folder/f"image-{i}.commit").write_text(f"{i:064x} "+hashlib.sha256(blob).hexdigest())


class SiftRetry(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        service=self.service=object.__new__(cn.ControlNetworks)
        service.root=root
        service.service=SimpleNamespace(environment=lambda:dict(selected_prefix=sys.prefix))
        service.store=SimpleNamespace(get_task=lambda task:None)
        for mock in (patch.object(cn,"_stale",return_value=False),
                     patch.object(service,"_launch",side_effect=lambda task,plan:plan)):
            mock.start()
            self.addCleanup(mock.stop)
        raw=scene(3)
        for i,img in enumerate(raw["images"]):
            img.update(features=16,width=1000,id=str(i),sha256=str(i)*64)
        self.fresh=deepcopy(raw["pairs"][1])
        self.fresh["matches"].extend(candidate(i) for i in range(6,10))
        self.fresh["matches"].append([10,10,2.05,10,2.05,10,.5,0.])
        raw["pairs"][1].update(matches=[],matrix=None,failed=True)
        schedule=dict(pairs=[dict(left=a,right=b,planned=True) for a,b in [(0,1),(0,2),(1,2)]],
                      count=3,max_matches=1200)
        raw.update(identity="scene_feature",schedule=schedule)
        self.id="1"*32
        self.parent=root/"control"/"task"/self.id
        self.parent.mkdir(parents=True)
        features(self.parent)
        raw["feature_table"]=retry._features(self.parent,3)
        plan=dict(id=self.id,task_id="task",schedule=schedule,revision=1,prefix=sys.prefix,
                  images=raw["images"],options=graph.options({}),filters={"min_pair":4})
        base=cn.network_data(plan,raw,plan["filters"])
        base["version"]="2"*32
        self.excluded=base["points"][0]["id"]
        net=cn.network_data(plan,raw,base["filters"],base,[self.excluded])
        net["version"]="3"*32
        self.code=net["points"][0]["id"]
        change=draft(cm.record(net,self.code))
        change["measures"][0].update(locked=True,sample=change["measures"][0]["sample"]+2)
        change["measures"][2]["active"]=False
        self.net=cm.revise(net,change)
        self.net["version"]="4"*32
        atomic_json(self.parent/"plan.json",plan)
        self.bind=self.freeze(self.parent,plan,self.net,raw)

    def freeze(self,folder,plan,net,raw):
        (folder/"source").mkdir()
        target=folder/"versions"/net["version"]
        target.mkdir(parents=True)
        sha=cn.write_network(target/"network.json",net)
        atomic_json(folder/"state.json",dict(id=folder.name,task_id="task",status="succeeded",
                    options=plan["options"],revision=1,filters=plan["filters"],plan_sha256=fingerprint(plan),
                    versions=[dict(id=net["version"],sha256=sha)],failed_pairs=retry._failed(raw),
                    raw_sha256=cn.write_network(folder/"source"/"matches.json",raw)))
        return dict(version=net["version"],sha256=sha)

    def attempt(self):
        plan=self.service.retry("task",self.id,self.bind)
        plan["id"]="5"*32
        run=self.parent.parent/plan["id"]
        work=run/"work"
        work.mkdir(parents=True)
        features(run)
        atomic_json(work/"matches.json",dict(algorithm="test",images=plan["images"],pairs=[self.fresh],
                    reused=dict(images=3,pairs=0)))
        proc=MagicMock(returncode=0)
        proc.poll.return_value=0
        with patch.object(control_worker.subprocess,"Popen",return_value=proc):
            raw=control_worker._match(run,plan,dict(task_id="task"),work)
        self.assertEqual(document(work/"request.json")["edges"],[[0,2]])
        raw["identity"]="scene_feature"
        return run,plan,raw

    def test_only_failed_edge_with_exact_source_and_no_revival_on_rescreen(self):
        run,plan,raw=self.attempt()
        net=retry.merge(run,plan,raw,lambda:None)
        self.assertEqual(raw["schedule"]["sift_retry"]["isolated"],7)
        self.assertEqual(raw["reused"]["pairs"],2)
        self.assertEqual(len(raw["pairs"][1]["matches"]),4)
        self.assertEqual(net["summary"]["points"],len(self.net["points"])+4)
        net.update(version="6"*32,base_version=None)
        self.freeze(run,plan,net,raw)
        rescreen=self.service.filter("task",run.name,dict(filters={"min_pair":4,"ratio":.8},save=False))
        for data in (net,rescreen):
            self.assertEqual(data["overrides"],self.net["overrides"])
            self.assertEqual(data["excluded_measures"],self.net["excluded_measures"])
            self.assertNotIn(self.excluded,[p["id"] for p in data["points"]])

    def test_partial_feature_recalculation_or_mismatched_points_are_rejected(self):
        run,plan,raw=self.attempt()
        raw["reused"]["images"]=2
        with self.assertRaisesRegex(ValidationError,"特征断点"):
            retry.merge(run,plan,raw,lambda:None)
        raw["reused"]["images"]=3
        raw["pairs"][0]["matches"][0][2]+=.2
        with self.assertRaisesRegex(ValidationError,"同一特征"):
            retry.merge(run,plan,raw,lambda:None)

    def test_preserve_successful_edges_even_if_reviewed_points_make_up_the_minimum(self):
        other=next(p for p in self.net["points"] if p["id"]!=self.code)
        change=draft(cm.record(self.net,other["id"]))
        change["locked"]=True
        selected=cm.revise(self.net,change)
        selected["version"]="7"*32
        state=document(self.parent/"state.json")
        target=self.parent/"versions"/selected["version"]
        target.mkdir()
        sha=cn.write_network(target/"network.json",selected)
        state["versions"].insert(0,dict(id=selected["version"],sha256=sha))
        atomic_json(self.parent/"state.json",state)
        self.bind=dict(version=selected["version"],sha256=sha)
        run,plan,raw=self.attempt()
        merged=retry.merge(run,plan,raw,lambda:None)
        self.assertEqual(merged["overrides"],selected["overrides"])
        self.assertTrue(all(point in merged["points"] for point in selected["points"]))
        self.assertEqual(merged["pairs"][0]["kept"],selected["pairs"][0]["kept"])

    def test_missing_feature_commit_is_not_rebuilt_silently(self):
        (self.parent/"cache"/"image-1.commit").unlink()
        with self.assertRaisesRegex(ValidationError,"断点不完整"):
            self.service.retry("task",self.id,self.bind)
