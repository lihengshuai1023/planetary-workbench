"""Only measured connections count, and adding candidates needs explicit approval."""
from copy import deepcopy
from itertools import combinations
from unittest import TestCase
from unittest.mock import patch

from planetary_workbench import control_edges,control_reinforce as extra,control_network,control_ground
from planetary_workbench.auditstate import atomic_json,fingerprint
from planetary_workbench.domain import ValidationError
import test_control_network as base


def fixture(n=6,links=((0,1),(1,2),(3,4),(4,5)),failed=()):
    evidence={(a,b):dict(samples=100,interior=30,texture=0,nearby=0) for a,b in combinations(range(n),2)}
    for pair in [(0,2),(2,3),(3,5),(0,4)]:
        if pair in evidence:
            evidence[pair].update(texture=20,nearby=22)
    sources=["nac" if i<3 else "shadowcam" for i in range(n)]
    schedule=control_edges.schedule(n,dict(mode="manual",links=list(map(list,links))),{},
                                    support=evidence,sensors=sources)
    opts=control_ground.options(dict(maximum=300))
    schedule["guided"]=dict(support={"cross":0},options=deepcopy(opts))
    plan=dict(id="a"*32,images=[dict(id=i) for i in range(n)],schedule=schedule,guided=dict(options=opts))
    net=dict(version="b"*32,pairs=[dict(left=a,right=b,matches=[],kept=0 if (a,b) in failed else 20) for a,b in links])
    return plan,net


class Proposals(TestCase):
    def test_bridge_and_redundancy_use_actual_matches(self):
        plan,net=fixture()
        frozen=deepcopy(plan)
        data=extra.assess(plan,net)
        self.assertEqual(data["current"]["count"],2)
        self.assertEqual(len(data["current"]["weak_edges"]),4)
        self.assertTrue(all(r["texture"] for r in data["candidates"] if r["suggested"]))
        self.assertFalse(any(r["suggested"] for r in data["candidates"] if not r["nearby"]))
        self.assertEqual(plan,frozen)
        result=extra.extend(plan,net,"sha",data["suggested"])
        self.assertEqual(result["possible"]["count"],1)
        self.assertFalse(result["possible"]["weak_edges"])
        self.assertFalse(result["possible"]["articulations"])
        self.assertEqual(result["previous"],4)
        self.assertEqual(result["parent"],plan["resume_from"])
        self.assertEqual(result["count"],len(control_edges.planned(plan["schedule"])))
        self.assertEqual(plan["schedule"]["guided"]["support"]["cross"],2)
        self.assertTrue(result["reuse_possible"])
        # The original includes the unverified trial in its schedule only.
        plan,net=fixture(failed=[(1,2)])
        data=extra.assess(plan,net)
        self.assertEqual(data["current"]["count"],3)
        self.assertNotIn([1,2],data["suggested"])
        self.assertNotIn([1,2],[[q["left"],q["right"]] for q in data["candidates"]])
        for bad in ([],[[0,1]],[[1,2]],[[6,2]],[[2,2]],[[True,2]],"0,2"):
            with self.assertRaises(ValidationError):
                extra.extend(deepcopy(plan),net,"sha",bad)
        result=extra.extend(plan,net,"sha",[[5,1],[1,5]])
        self.assertEqual(result["links"],[[1,5]])

    def test_densification_retries_failed_links_without_changing_spacing_or_quota(self):
        plan,net=fixture(3,links=[(0,1),(1,2),(0,2)],failed=[(0,2)])
        self.assertFalse(extra.assess(plan,net)["revisit"])
        for g in (plan["guided"],plan["schedule"]["guided"]):
            g["options"].update(methods=["gradient"],gradient_search=30)
        before=deepcopy(plan)
        data=extra.assess(plan,net)
        self.assertFalse(data["candidates"])
        self.assertEqual(len(data["revisit"]),1)
        self.assertTrue(data["revisit"][0]["priority"])
        self.assertEqual(plan,before)
        for bad in ([[0,1]], [[]], [[1,2]], [[2,2]], [], [[2,False]]):
            with self.assertRaises(ValidationError):
                extra.extend(deepcopy(plan),net,"sha",[],densify=bad)
        info=extra.extend(plan,net,"sha",[],densify=[[2,0]])
        self.assertEqual(info["links"],[])
        self.assertEqual(info["densify"],[[0,2]])
        self.assertEqual(info["previous"],info["count"])
        self.assertEqual(info["previous_max"],info["maximum"])
        self.assertEqual(plan["guided"]["options"],before["guided"]["options"])
        self.assertEqual(plan["guided"]["revisit_algorithm"],control_ground.digest(control_ground.REVISIT))
        self.assertEqual(info["possible"]["weak_edges"],[])
        self.assertEqual(len(info["current"]["weak_edges"]),2)
        self.assertEqual(extra.assess(plan,net)["revisit"],[])
        with self.assertRaises(ValidationError):
            extra.extend(plan,net,"sha",[],densify=[[0,2]])

    def test_reserve_batches_are_disjoint_and_only_use_real_prior_links(self):
        plan,net=fixture(n=9,links=((0,1),(1,2),(2,0),(3,4),(4,5),(5,3),(6,7),(7,8),(8,6)))
        for p in plan["schedule"]["pairs"]:
            if p["left"]//3 != p["right"]//3:
                p.update(nearby=16,common_texture=10)
        data=extra.assess(plan,net)
        self.assertEqual(data["current"]["count"],3)
        self.assertEqual(len(data["backups"]),4)
        self.assertEqual(data["reuse_capacity"],25000//300-len(net["pairs"]))
        seen=set()
        for i,batch in enumerate([data["suggested"],*data["backups"]]):
            self.assertTrue(batch)
            self.assertFalse(seen.intersection(map(tuple,batch)))
            seen.update(map(tuple,batch))
            self.assertEqual(extra.extend(deepcopy(plan),net,"sha",batch)["possible"]["count"],1)
            marked=[[c["left"],c["right"]] for c in data["candidates"]
                    if (c["backup"]==i if i else c["suggested"])]
            self.assertCountEqual(marked,batch)
        with patch.object(control_edges,"MAX_EDGES",len(net["pairs"])+4):
            limited=extra.assess(plan,net)
            self.assertEqual(len(limited["suggested"])+sum(map(len,limited["backups"])),4)
            self.assertEqual(limited["reuse_capacity"],4)

    def test_reduction_propagates_and_explicit_crater_tables_limit_candidates(self):
        links=list(combinations(range(16),2))[:83]
        plan,net=fixture(16,links)
        summary=extra.extend(plan,net,"sha",[[15,14]])
        self.assertFalse(summary["reuse_possible"])
        limit=25000//84
        self.assertEqual(plan["guided"]["options"]["maximum"],limit)
        self.assertEqual(plan["schedule"]["guided"]["options"]["maximum"],limit)
        self.assertEqual(plan["schedule"]["max_matches"],limit)
        plan,net=fixture()
        plan["guided"]["options"]["methods"]=[]
        plan["guided"]["catalogues"]=dict(rows={"0":{},"2":{}})
        self.assertEqual(extra.assess(plan,net)["suggested"],[[0,2]])
        with self.assertRaises(ValidationError):
            extra.extend(plan,net,"sha",[[3,5]])


class Branch(TestCase):
    setUp=base.NetworkServiceTests.setUp

    def test_task_version_and_confirmed_preview_are_bound(self):
        plan,net=fixture()
        tid=self.tid
        run=self.db/"control"/tid/plan["id"]
        plan.update(task_id=tid)
        net.update(run_id=run.name,task_id=tid,images=plan["images"])
        version=net["version"]
        folder=run/"versions"/version
        folder.mkdir(parents=True)
        sha=control_network.write_network(folder/"network.json",net)
        state=dict(id=run.name,task_id=tid,status="succeeded",plan_sha256=fingerprint(plan),
                   versions=[dict(id=version,sha256=sha)])
        atomic_json(run/"plan.json",plan)
        atomic_json(run/"state.json",state)
        files={p:p.read_bytes() for p in run.rglob("*.json")}
        def act(**kw):
            return self.net.supplement(tid,run.name,dict(version=version,**kw))
        with (patch.object(extra,"validate_source"),patch.object(control_network,"_stale",return_value=False) as stale,
              patch.object(self.net,"_launch",side_effect=lambda tid,p:p) as submit):
            links=act()["suggested"]
            token=act(links=links)["reviewed"]
            for kw in (dict(links=links,reviewed="bad"),dict(reviewed=token),dict(links=[[0,2]],reviewed=token)):
                with self.assertRaises(ValidationError):
                    act(**kw)
            submit.assert_not_called()
            branch=act(links=links,reviewed=token)
            self.assertEqual(branch["schedule"]["supplement"]["sha256"],sha)
            self.assertEqual(branch["resume_from"],run.name)
            self.assertEqual(files,{p:p.read_bytes() for p in run.rglob("*.json")})
            stale.return_value=True
            with self.assertRaises(ValidationError):
                act(links=links,reviewed=token)
            stale.return_value=False
            state["versions"].append({"id":"e"*32})
            atomic_json(run/"state.json",state)
            with self.assertRaisesRegex(ValidationError,"初始"):
                act(links=links,reviewed=token)
            submit.assert_called_once()

