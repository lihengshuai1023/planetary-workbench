"""Offline retries on tiny saved terrain-guided networks. No camera subprocess."""
from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from planetary_workbench import control_ground as ground, control_inheritance as carry
from planetary_workbench import control_measurements as cm, control_network as cn
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ValidationError
import test_control_inheritance as inheritance
from test_control_inheritance import match, point
from test_control_measurements import draft, row
from test_control_reference import ground as control


class SelectedRetry(TestCase):
    def setUp(self):
        sample=inheritance.Inheritance()
        sample.setUp()
        self.sample=sample
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.service=object.__new__(cn.ControlNetworks)
        self.service.root=self.root
        self.service.service=SimpleNamespace(environment=lambda:dict(selected_prefix=sys.prefix))
        self.service.store=SimpleNamespace(get_task=lambda task:None)
        for mock in (patch.object(cn,"_stale",return_value=False),
                     patch("planetary_workbench.control_reinforce.validate_source"),
                     patch.object(self.service,"_launch",side_effect=lambda task,plan:plan)):
            mock.start()
            self.addCleanup(mock.stop)
        p=self.plan=sample.plan
        p["prefix"]=sys.prefix
        p["guided"].update(camera=p["images"],runtime={})
        for img in p["images"]:
            img["path"]=img["name"]
        self.parent=sample.base
        for schedule in (p["schedule"],self.parent["schedule"]):
            for edge in schedule["pairs"]:
                if edge["left"]==0 and edge["right"] in (2,3):
                    edge.update(planned=True,reason="manual")
                    if schedule is self.parent["schedule"]:
                        edge.update(failure="offline")
            schedule["count"]=3
        self.binding=self.save(p,self.parent)

    def save(self,plan,net,*,legacy=False):
        directory=self.root/"control"/"task"/plan["id"]
        directory.mkdir(parents=True,exist_ok=True)
        atomic_json(directory/"plan.json",plan)
        target=directory/"versions"/net["version"]
        target.mkdir(parents=True)
        sha=cn.write_network(target/"network.json",net)
        failed=[] if legacy else carry.failures(net["schedule"])
        state=dict(id=plan["id"],task_id="task",versions=[dict(id=net["version"],sha256=sha)],
                   status="succeeded",plan_sha256=fingerprint(plan),failed_pairs=failed,
                   resumable=bool(failed))
        atomic_json(directory/"state.json",state)
        return dict(version=net["version"],sha256=sha)

    def branch(self,plan,ident,links,failed=()):
        run=self.root/"control"/"task"/ident
        run.mkdir()
        plan["id"]=ident
        live=deepcopy(plan)
        raw=dict(images=[{} for _ in plan["images"]],pairs=[])
        incoming={pair:match([])|dict(failure="offline") if pair in failed
                  else match([point(*pair,x+5,y+7) for x,y in self.sample.samples]) for pair in links}
        result=(incoming,[],list(map(list,failed)))
        with patch.object(ground.native,"Runtime"),patch.object(ground,"check_source"),\
             patch.object(ground,"digest",return_value="d"),patch.object(ground,"signature",return_value="x"),\
             patch.object(ground,"_points"),patch.object(ground,"_match_pairs",return_value=result) as pairs:
            remaining=ground.solve(run,live,run,raw,[],lambda:None,lambda *a:None)
        self.assertEqual(pairs.call_args.args[5],links)
        net=cn.network_data(live,raw,live["filters"])
        net["version"]="1"*32
        return net,remaining

    def test_supplement_keeps_old_failures_then_retry_selected_edits_only(self):
        def supplement(**opts):
            return self.service.supplement("task",self.plan["id"],dict(
                version=self.parent["version"],links=[[2,3]],**opts))
        plan=supplement(reviewed=supplement()["reviewed"])
        net,remaining=self.branch(plan,"b"*32,[(2,3)])
        self.assertEqual(remaining,[[0,2],[0,3]])
        # An operator adds an external control on the newly created branch.
        change=draft(cm.record(net,None))
        change.update(measures=[row(1,17,55)],ground=control(),locked=True)
        selected=cm.revise(net,change)
        selected["version"]="2"*32
        # Old releases could report no failures in state despite the frozen schedule.
        binding=self.save(plan,selected,legacy=True)
        retry=self.service.retry("task",plan["id"],binding)
        settings=retry["schedule"]["supplement"]
        self.assertEqual((settings["parent"],settings["version"],settings["sha256"]),
                         (plan["id"],selected["version"],binding["sha256"]))
        result,remaining=self.branch(retry,"c"*32,[(0,2),(0,3)],failed=[(0,3)])
        self.assertEqual(remaining,[[0,3]])
        for code in (self.sample.code,self.sample.manual,change["track_id"]):
            self.assertEqual(result["overrides"][code],selected["overrides"][code])
        binding=self.save(retry,result)
        final=self.service.retry("task",retry["id"],binding)
        done,remaining=self.branch(final,"d"*32,[(0,3)])
        self.assertFalse(remaining)
        self.assertEqual(done["overrides"][change["track_id"]]["ground"],control())
        with self.assertRaisesRegex(ValidationError,"没有待重试"):
            self.service.retry("task",final["id"],self.save(final,done))

    def test_unbound_or_changed_version_and_extended_retry_are_rejected(self):
        for body in ({},None,dict(self.binding,sha256="f"*64),dict(self.binding,version="0"*32),
                     dict(self.binding,links=[[0,1]])):
            with self.assertRaises(ValidationError):
                self.service.retry("task",self.plan["id"],body)
        plan=self.service.retry("task",self.plan["id"],self.binding)
        plan["schedule"]["supplement"]["retry"].append([0,1])
        with self.assertRaisesRegex(ValidationError,"重试范围"):
            carry.reopen(self.root/"control"/"task"/("f"*32),plan,plan["images"])

    def test_ordinary_edited_version_cannot_silently_fall_back_to_old_plan(self):
        plan=dict(self.plan,id="f"*32)
        del plan["guided"]
        net=dict(self.parent,run_id=plan["id"])
        binding=self.save(plan,net)
        with self.assertRaisesRegex(ValidationError,"普通构网"):
            self.service.retry("task",plan["id"],binding)

    def test_interrupted_retry_restores_the_exact_parent_without_a_new_version(self):
        plan=self.service.retry("task",self.plan["id"],self.binding)
        plan["id"]="9"*32
        directory=self.root/"control"/"task"/plan["id"]
        directory.mkdir()
        atomic_json(directory/"plan.json",plan)
        atomic_json(directory/"state.json",dict(id=plan["id"],task_id="task",versions=[],
                    status="interrupted",plan_sha256=fingerprint(plan),resumable=True))
        for body in ([],[{}]):
            resumed=self.service.retry("task",plan["id"],*body)
            self.assertEqual(resumed["resume_from"],plan["id"])
            self.assertEqual(resumed["schedule"]["supplement"],plan["schedule"]["supplement"])
