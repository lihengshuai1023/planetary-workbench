"""Small, offline review cases. All immutable versions live in a temporary task."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from planetary_workbench import control_impact, control_network, control_support as support
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ValidationError
from planetary_workbench.joint_adjustment import JointAdjustment
from test_control_measurements import network, draft, cm
from test_control_support import show, cameras, measurement, encoded


class Review(TestCase):
    def test_complete_order_filters_and_cross_page_boundary(self):
        net = network()[2]
        samples = {(f"Px{i:03}", i%2): (i%3 == 0, (float(i),0.)) for i in range(181)}
        solved = dict(residuals=samples,groups=[])
        orders = []
        for offset in range(0,181,support.REVIEW_PAGE):
            page = support.review_residuals(net, solved, offset=offset)
            self.assertEqual((page["total"],page["rejected"],page["retained"]), (181,61,120))
            orders += [(not r["rejected"],-r["length"]) for r in page["rows"]]
        self.assertEqual(len(set(orders)),181)
        self.assertEqual(orders,sorted(orders))
        report = support.review_residuals(net, solved, 0, state="retained", query=" pX1 ", minimum=163.)
        self.assertEqual([r["length"] for r in report["rows"]],[178,176,172,170,166,164])
        for bad in [dict(state="check"),dict(minimum=-1),dict(minimum=True),dict(minimum=float("nan")),
                    dict(offset=1),dict(query=2),dict(query="x"*129)]:
            with self.subTest(bad),self.assertRaises(ValidationError):
                support.review_residuals(net,solved,**bad)

    def test_reject_held_role_even_if_old_version_kept_point(self):
        net = network()[2]
        net["overrides"] = {net["points"][0]["id"]:dict(status="check",purpose="check")}
        with self.assertRaises(ValidationError):
            support.residuals(net,cameras(net),encoded([measurement(net,0,1)]),1)

    def example(self):
        net = network()[2]
        for point,(x,y) in zip(net["points"],[(5,5),(360,5),(360,360),(5,360),(8,7),(7,8)]):
            point["measures"] = [[0,x,y],[1,x+3,y-1],[2,x+4,y+7]]
        net["schedule"] = dict(pairs=[
            dict(left=0,right=1,overlap=90,common_samples=900,common_texture=None),
            dict(left=0,right=2,overlap=40,common_samples=1,common_texture=8)])
        return net

    def test_evidence_and_estimated_window_uses_direct_fit_pair_only(self):
        net = self.example()
        before = deepcopy(net)
        result = show(net,divisions=8)
        v = result["suggestions"][0]
        self.assertEqual((v["peer"],v["evidence"],v["common_texture"]),(2,"bracketed",8))
        self.assertAlmostEqual(v["peer_center"][0],(v["cell"]%8+.5)*50-.5+4)
        self.assertAlmostEqual(v["peer_center"][1],(v["cell"]//8+.5)*50-.5+7)
        self.assertEqual(before, net)
        # No voting with the total sample count, which includes held windows.
        net["schedule"]["pairs"][0]["common_samples"] = 0
        self.assertEqual(show(net,divisions=8)["suggestions"],result["suggestions"])
        self.assertEqual(show(net,peer=1)["suggestions"][0]["peer"],1)
        solved = dict(groups=[dict(ids=[0,1,2],anchor=0)],
                      residuals={(p["id"],i): (i==2,(1,1)) for p in net["points"] for i in range(3)})
        self.assertTrue(all(c["peer"]==1 for c in show(net,solved=solved)["suggestions"]))
        for p in net["pairs"]:
            p["matches"]=[]
        unknown = show(net)
        self.assertTrue(all(c["evidence"]=="unknown" for c in unknown["suggestions"]))
        self.assertFalse(unknown["can_probe"])

    def test_valid_negative_measurements_zero_and_unavailable_centres_not_confused(self):
        net = self.example()
        report = show(net)
        first = report["suggestions"][0]["cell"]
        def windows(run, prefix, images, requests, side):
            self.assertLessEqual(len(requests),10)
            self.assertEqual(side,65)
            return [dict(width=65,height=65,raw=None if i==0 else -1 if i%2 else 0,valid_pixels=4200)
                    for i in range(len(requests))]
        with patch.object(control_network,"_windows",side_effect=windows) as read:
            support._verify_windows(Mock(),None,net,report)
            self.assertTrue(report["suggestions"][0]["centres_valid"])
            self.assertEqual(report["suggestions"][-1]["cell"],first)
            self.assertFalse(report["suggestions"][-1]["centres_valid"])
            net["schedule"]["guided"] = dict(support=True)
            with self.assertRaises(ValidationError):
                support._verify_windows(Mock(),None,net,show(net))
            read.assert_called_once()


class ExcludedLookup(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state, self.raw, self.parent = network()
        self.task, self.run = self.state["task_id"], self.state["id"]
        self.folder = Path(tmp.name)/"control"/self.task/self.run
        (self.folder/"source").mkdir(parents=True)
        self.state.update(status="succeeded", versions=[])
        self.nets = control_network.ControlNetworks(SimpleNamespace(
            store=SimpleNamespace(data_dir=Path(tmp.name),get_task=Mock())))
        self.stale = patch.object(control_network,"_stale",return_value=False)
        self.stale.start()
        self.addCleanup(self.stale.stop)

    def branch(self, large=False):
        if large:
            # Force the normal edge-shard and review pagination paths.
            self.raw["pairs"][0]["matches"] += [[0,0,2,10,2,10,.99,4]]*24000
            self.parent = control_network.network_data(self.state,self.raw,{"min_pair":4})
        self.state["raw_sha256"] = control_network.write_network(self.folder/"source"/"matches.json",self.raw)
        control_network.save_version(self.folder,self.state,self.parent)
        self.code = self.parent["pairs"][0]["matches"][1][6]
        return self.nets.filter(self.task,self.run,dict(base_version=self.parent["version"],excluded=[self.code],save=True))

    def test_saved_and_historical_aliases_do_not_reactivate_or_modify_points(self):
        saved = self.branch()
        expected = {str(n):self.code for n in (2,8,14)}
        self.assertEqual(saved["excluded_labels"],expected)
        files = {f:f.read_bytes() for f in self.folder.rglob("*.json")}
        args = self.task,self.run,dict(version=saved["version"])
        loaded = self.nets.review(*args)
        self.assertEqual(loaded["excluded_labels"],expected)
        self.assertNotIn(self.code,[p["id"] for p in loaded["points"]])
        for pair in loaded["pairs"]:
            self.assertEqual(pair["matches"][1][6:],[None,"手动排除"])
        self.assertNotIn("excluded_labels",self.nets.detail(self.task,self.run,saved["version"]))
        self.assertNotIn(b"excluded_labels",self.nets.export(self.task,self.run,saved["version"],"export.json")[0])
        self.assertEqual(files,{f:f.read_bytes() for f in self.folder.rglob("*.json")})
        # Losing the parent must not prevent review or cause a positional guess.
        (self.folder/"versions"/self.parent["version"]/"network.json").write_text("{}")
        self.assertNotIn("excluded_labels",self.nets.review(*args))

    def test_large_pair_search_keeps_global_candidate_number_and_page_scope(self):
        saved = self.branch(large=True)
        def search(text, state="rejected", pair=1):
            return self.nets.review(self.task,self.run,dict(version=saved["version"],
                                    window=dict(pair=pair,text=text,state=state)))
        for text in (self.code.lower(),"候选 24008"):
            page = search(text)
            self.assertEqual(page["window"]["total"],1)
            self.assertEqual(page["excluded_labels"],{"24008":self.code})
            self.assertEqual(page["pairs"][1]["matches"][0][6:],[None,"手动排除",24008])
            self.assertEqual(page["points"],[])
        with patch.object(control_network,"_version",wraps=control_network._version) as read:
            self.assertEqual(search(self.code,"kept")["window"]["total"],0)
            self.assertEqual(read.call_count,1)  # Kept-only pages need no parent reads.
        self.assertEqual(search(self.code,pair=None)["window"]["total"],3)

    def test_ambiguous_rejected_rows_or_changed_sources_are_not_identified(self):
        net = self.branch()
        net.pop("excluded_labels")
        def labels(parent):
            return control_network._excluded_labels(net,self.folder,parent).get("excluded_labels",{})
        parent = deepcopy(self.parent)
        parent["images"].reverse()
        self.assertFalse(labels(parent))
        parent = deepcopy(self.parent)
        parent["run_id"] = "a"*32
        self.assertFalse(labels(parent))
        parent = deepcopy(self.parent)
        parent["pairs"][0]["matches"][1][0] += .0001
        parent["pairs"][1]["matches"].append(parent["pairs"][1]["matches"][1])
        net["pairs"][2]["matches"].append(net["pairs"][2]["matches"][1])
        self.assertFalse(labels(parent))


class Impact(TestCase):
    def test_lock_only_or_held_edit_not_a_fit_change(self):
        net = network()[2]
        edit = draft(cm.record(net,net["points"][0]["id"]))
        locked = cm.revise(net,dict(edit,locked=True))
        same = control_impact.changes(net,locked)
        self.assertEqual(same,dict(direct=[],fit_tracks=0,held_tracks=0,pairs=[]))
        held = cm.revise(net,dict(edit,purpose="check"))
        self.assertEqual(control_impact.changes(net,held)["direct"], [0,1,2])
        other = cm.revise(held,dict(edit,purpose="tune"))
        result = control_impact.changes(held,other)
        self.assertEqual((result["direct"],result["held_tracks"]),([],1))
        edit["measures"][2]["sigma_x"] = 2.0
        weights = control_impact.changes(net,cm.revise(net,edit))
        self.assertEqual((weights["direct"],weights["pairs"]),([2],[]))

    def test_frozen_parent_camera_groups_direct_pair_and_only_hash_bound_descendants(self):
        _,_,net = network()
        edit = draft(cm.record(net,net["points"][0]["id"]))
        edit["measures"][0]["sample"] += .125
        new = cm.revise(net,edit)
        new["version"] = "2"*32
        tid,rid = net["task_id"],net["run_id"]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root/"control"/tid/rid
            owner = SimpleNamespace(_folder=lambda task,ident:run)
            owner.service = SimpleNamespace(store=SimpleNamespace(data_dir=root), control=owner)
            owner.service.adjustments = JointAdjustment(owner.service)
            versions = []
            for n in (net,new):
                dest = run/"versions"/n["version"]
                dest.mkdir(parents=True)
                sha = control_network.write_network(dest/"network.json",n)
                versions.append(dict(id=n["version"],sha256=sha))
            atomic_json(run/"state.json",dict(id=rid,task_id=tid,status="succeeded",versions=versions))
            digest = versions[0]["sha256"]
            camera = dict(id="a"*32,run_id=rid,version=net["version"],network_sha256=digest,task_id=tid)
            solution = dict(camera,groups=[dict(ids=[0,1],anchor=0),dict(ids=[2],anchor=2)])
            work = run/"solutions"/camera["id"]
            work.mkdir(parents=True)
            token = fingerprint(solution)
            atomic_json(work/"state.json",dict(camera,created_at="date",status="succeeded",solution_sha256=token))
            atomic_json(work/"solution.json",solution)
            ref = dict(run_id=rid,version=net["version"],id=camera["id"],solution_sha256=token)
            def production(code,**info):
                directory = root/"production"/tid/(code*32)
                directory.mkdir(parents=True)
                snap = dict(task_id=tid,revision=2,steps=[],title="合成",**info)
                state = dict(id=directory.name,task_id=tid,revision=2,count=0,completed=[],hash=fingerprint(snap),status="succeeded")
                atomic_json(directory/"snapshot.json",snap)
                atomic_json(directory/"state.json",state)
                return dict(id=state["id"],hash=state["hash"])
            components = dict(binding=ref,indices=[1],network_sha256=digest)
            updated = [dict(image_id="2",index=2),dict(image_id="1",index=1)]
            a = production("a",camera_solution=dict(updated=updated,components=[components]))
            b = production("b",additional_parents=[a])
            production("c",upstream=b)
            production("d",upstream=dict(a,hash="0"*64))
            production("e",camera_solution=dict(updated=updated,components=[dict(components,indices=[0])]))
            production("f",camera_solution=dict(updated=updated,components=[
                dict(components,binding=dict(ref,version=new["version"]))]))
            pair = dict(run_id=rid,version=net["version"],sha256=digest)
            production("3",control_network=dict(pair,images=net["images"][:2]))
            production("4",control_network=dict(pair,images=net["images"][1:]))
            production("5",camera_solution=dict(binding=ref,updated=updated,network_sha256="x"*64))
            files = {f:f.read_bytes() for f in root.rglob("*.json")}
            result = support.inspect(owner,tid,rid,dict(view="impact",base_version=new["version"]))
            self.assertEqual(result["direct"],[0])
            self.assertEqual(result["solutions"][0]["indices"],[0,1])
            self.assertEqual({r["id"][0]:r["kind"] for r in result["runs"]},
                             {"3":"pair","a":"camera","b":"derived","c":"derived"})
            self.assertEqual(len(result["issues"]),2)
            self.assertEqual(files,{f:f.read_bytes() for f in root.rglob("*.json")})
            with self.assertRaises(ValidationError):
                support.inspect(owner,tid,rid,dict(view="impact",base_version=new["version"],path="elsewhere"))
