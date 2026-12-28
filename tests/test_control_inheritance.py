"""Small frozen control-network branches, without a camera backend."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from planetary_workbench import control_ground as ground, control_inheritance as carry
from planetary_workbench import control_measurements as cm, control_network as cn
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ValidationError
from test_control_measurements import draft, row
from test_control_reinforce import fixture


def point(a,b,x,y,role="fit"):
    return dict(a=[x,y],b=[x+2,y],native=[[x+i,y+i,0,0] for i in (a,b)],
                window=0,method="phase",purpose=role)


def match(points):
    return dict(points=points,rejected={},proposed={})


class Inheritance(TestCase):
    def setUp(self):
        self.plan,_=fixture(4,links=((0,1),))
        p=self.plan
        p.update(task_id="task",filters={"min_pair":3},revision=1,options={})
        for i,img in enumerate(p["images"]):
            img.update(name=str(i),width=500,height=500,sha256=str(i)*64)
        p["guided"].update(run_sha256="source",previous=None,terrain=dict(sha256="d"),ortho=[],algorithm="x")
        p["guided"]["options"]["minimum"]=p["schedule"]["guided"]["options"]["minimum"]=3
        self.samples=[(20,20),(280,30),(50,290),(270,310)]
        samples=[point(0,1,*xy) for xy in self.samples]+[point(0,1,99,99,"check")]
        raw=dict(images=deepcopy(p["images"]),pairs=[],schedule=deepcopy(p["schedule"]))
        ground._records(raw,p["guided"],{(0,1):match(samples)},p["id"])
        net=cn.network_data(p,raw,p["filters"])
        net.update(version="b"*32)
        self.initial=deepcopy(net)
        self.code="G01_02_0001"
        item=draft(cm.record(net,self.code))
        item["measures"][0].update(sample=25.,locked=True)
        item["measures"][1]["active"]=False
        self.edit=cm.revise(net,item)
        self.edit.update(version="c"*32)
        manual=draft(cm.record(self.edit,None))
        manual.update(measures=[row(0,19,15),row(1,89,42)],links=[[0,1]],purpose="tune")
        self.base=cm.revise(self.edit,manual)
        self.base.update(version="d"*32)
        self.manual=manual["track_id"]

    def test_retain_ids_locks_disabled_holdouts_and_fresh_points(self):
        old=deepcopy(self.base["overrides"])
        raw=dict(images=self.plan["images"],pairs=[],schedule=deepcopy(self.plan["schedule"]))
        raw["schedule"]["supplement"]={}
        fresh=[point(0,2,*xy) for xy in self.samples+[(25,20),(99,99),(19,15),(99.01,99.1)]]
        ground._records(raw,self.plan["guided"],{(0,2):match(fresh)},"new",inherited=deepcopy(old))
        child=cn.network_data(dict(self.plan,id="new"),raw,self.plan["filters"])
        for code in (self.code,self.manual,"G01_02_0005"):
            self.assertEqual(child["overrides"][code],old[code])
        self.assertEqual(child["overrides"][self.code]["status"],"inactive")
        self.assertEqual(child["overrides"][self.manual]["status"],"tune")
        code="G01_02_0002"
        self.assertEqual(child["overrides"][code]["measures"][:2],old[code]["measures"])
        self.assertEqual(len(child["overrides"][code]["measures"]),3)
        self.assertEqual(carry.review(child,0)["total"],5)
        item=draft(cm.record(child,code))
        item["locked"]=True
        edited=cm.revise(child,item)
        self.assertEqual(carry.review(edited,0),carry.review(child,0))
        self.assertTrue(carry.protected(edited["overrides"][code]))
        self.assertFalse(carry.protected(child["overrides"][code]))
        self.assertEqual([r["reason"] for r in child["supplement_conflicts"]],
                         ["reviewed","track_conflict","holdout_conflict","holdout_conflict","reserved_pixel"])
        with self.assertRaises(ValidationError):
            carry.review(child,1)
        self.assertNotIn("supplement_conflicts",cn.page(child))
        self.assertEqual(old,self.base["overrides"])

    def test_existing_code_never_reassigned_when_densifying(self):
        raw=dict(images=self.plan["images"],pairs=[],schedule=deepcopy(self.plan["schedule"]))
        raw["schedule"]["supplement"]={}
        points=[point(0,1,x+3,y+6) for x,y in self.samples]
        result=ground._records(raw,self.plan["guided"],{(0,1):match(points)},"other",
                               inherited=deepcopy(self.base["overrides"]))
        self.assertEqual(result[self.code],self.base["overrides"][self.code])
        self.assertEqual(len(result),len(self.base["overrides"])+len(points))
        broken=deepcopy(self.base)
        broken["overrides"][self.code]["measures"][0]["scene_id"]="wrong"
        with self.assertRaises(ValidationError):
            carry.describe(broken)

    def test_supplement_preview_and_parent_digest(self):
        with TemporaryDirectory() as td:
            p=self.plan
            parent=Path(td)/"control"/"task"/p["id"]
            parent.mkdir(parents=True)
            atomic_json(parent/"plan.json",p)
            versions=[]
            for net in (self.base,self.edit,self.initial):
                directory=parent/"versions"/net["version"]
                directory.mkdir(parents=True)
                versions.append(dict(id=net["version"],sha256=cn.write_network(directory/"network.json",net)))
            atomic_json(parent/"state.json",dict(id=p["id"],task_id="task",versions=versions,
                        status="succeeded",plan_sha256=fingerprint(p)))
            service=object.__new__(cn.ControlNetworks)
            service.service=None
            def call(**options):
                return service.supplement("task",p["id"],dict(version=self.base["version"],**options))
            with patch.object(service,"_folder",return_value=parent),patch.object(cn,"_stale",return_value=False),\
                 patch("planetary_workbench.control_reinforce.validate_source"),\
                 patch.object(service,"_launch",side_effect=lambda task,plan:plan):
                info=call()["inherit"]
                self.assertEqual((info["locked"],info["inactive"],info["protected"]),(1,1,2))
                links=[[0,2]]
                token=call(links=links)["reviewed"]
                branch=call(links=links,reviewed=token)
            child=parent.parent/("e"*32)
            result=carry.reopen(child,branch,p["images"])
            self.assertEqual(result,self.base["overrides"])
            child.mkdir()
            live=deepcopy(branch)
            live["id"]=child.name
            for img in live["images"]:
                img["path"]=img["name"]
            live["guided"].update(camera=live["images"],runtime={})
            raw=dict(images=[{} for _ in live["images"]],pairs=[])
            incoming=match([point(0,2,*xy) for xy in self.samples])
            with patch.object(ground.native,"Runtime"),patch.object(ground,"check_source"),\
                 patch.object(ground,"digest",return_value="d"),patch.object(ground,"signature",return_value="x"),\
                 patch.object(ground,"_points"),\
                 patch.object(ground,"_match_pairs",return_value=({(0,2):incoming},[],[])) as pairs:
                self.assertEqual(ground.solve(child,live,child,raw,[],lambda:None,lambda *a:None),[])
            self.assertEqual(pairs.call_args.args[5],[(0,2)])
            childnet=cn.network_data(live,raw,live["filters"])
            self.assertEqual(childnet["overrides"][self.code],self.base["overrides"][self.code])
            self.assertEqual(carry.review(childnet,0)["total"],1)
            with self.assertRaises(ValidationError):
                carry.reopen(child,branch,p["images"][::-1])
            branch["schedule"]["supplement"]["sha256"]="0"*64
            with self.assertRaises(ValidationError):
                carry.reopen(child,branch,p["images"])
