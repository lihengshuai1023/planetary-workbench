"""Read-only replay requires the same exposures, terrain and a distinct tune group."""
from collections import Counter
import csv
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from planetary_workbench import joint_transfer as tr, joint_transfer_jobs as jobs
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench import joint_support


class ExposureProof(unittest.TestCase):
    def setUp(self):
        self.prior = {name:dict(index=i,signature=[name,"nac","I/F"],raw="raw"+name,
            method="scaled_cdr",sha256="cub"+name) for i,name in enumerate("AB")}
        self.current = {key:dict(data,index=1-data["index"]) for key,data in self.prior.items()}
        self.cameras = [dict(product_id=key,index=v["index"],sensor="nac",input_sha256=v["sha256"],
                        correction="embedded_jigsaw") for key,v in self.prior.items()]
        self.provenance = (Counter(["image-A","image-B","shape"]), "runtime")

    def compare(self):
        return tr.correspond((self.prior,*self.provenance),(self.current,*self.provenance),self.cameras)

    def test_readback_preserves_split_and_excludes_isolated_tracks(self):
        plan=dict(options={"mode":"sensor"},groups=[dict(ids=[0,1]),dict(ids=[2,3])],
                  cameras=[dict(index=i,group=i//2,correction="embedded_jigsaw") for i in range(4)],
                  excluded=[4],benchmark=[{},{}])
        summary,lookup=tr.components(plan,5)
        mapping=[dict(prior=i,target=j) for j,i in enumerate((3,1,2,0,4))]
        track=dict(sl={0:[],1:[],2:[],3:[]},edges=[(0,1),(0,2),(1,3)])
        isolated=dict(sl={0:[],2:[],4:[]},edges=[(0,2),(2,4)])
        kept=tr.independent_edges(dict(a=track,b=isolated),mapping,lookup,summary)
        self.assertEqual(kept,{"a":dict(track,edges=[(0,2),(1,3)])})
        self.assertEqual((summary["cross_edges"],summary["isolated_tracks"]),(1,1))
        with self.assertRaises(ValidationError):
            tr.independent_edges({"a":dict(track,edges=[(0,1)])},mapping,lookup,summary)
        plan["cameras"][1]["group"]=1
        with self.assertRaises(ValidationError):
            tr.components(plan,5)

    def test_verified_translation_is_applied_only_to_corrected_readback(self):
        from planetary_workbench.archive_files import attrs
        replay=tr.joint_replay
        with TemporaryDirectory() as work:
            path=Path(work)/"target.adjust"
            path.write_text("1 2 3\n1 0 0 0\n")
            data=dict(attrs=attrs(path.stat()),sha256=tr.digest(path),translation_m=[1,2,3])
            image=dict(product_id="product",sensor="nac",level="calibrated",instrument="nac_l",shape="s")
            record=dict(image,prior_pointing="x",updated_pointing="x",correction="asp_translation",
                        adjustment=data,adjust_path=str(path))
            calls=[]
            def query(p,pts,key,**opts):
                calls.append(opts)
                return [(2,3,1737400,0,0,1,2,3,4,0,0,0)]
            runtime=SimpleNamespace(work=work,query=query,config=dict(data="library"))
            tracks={"x":dict(sl={0:(2,3)},purpose="tune")}
            def project():
                return replay.reproject(runtime,tracks,[image],[record],{"path":None},1,lambda *args:None)
            with patch.object(replay,"check_source",return_value=path),patch.object(replay.camera_native,"camera",return_value=image), \
                    patch.object(replay.camera_native,"pointing_hash",return_value="x"), \
                    patch.object(replay.camera_native,"surface",return_value={"path":None}):
                before,after=project()
                self.assertEqual((len(before),len(after)),(1,1))
                self.assertEqual(calls,[dict(read_only=True),dict(read_only=True,translation=[1,2,3])])
                with self.assertRaises(ValidationError):
                    replay.correction(dict(record,updated_pointing="changed"))
                data["translation_m"]=[0,0,0]
                with self.assertRaises(ValidationError):
                    project()
                data["translation_m"]=[1,2,3]
                path.write_text("2 2 3\n1 0 0 0\n")
                with self.assertRaises(ValidationError):
                    project()
                self.assertEqual(len(calls),2)

    def test_reordered_inputs_changes_in_provenance_and_duplicates(self):
        self.assertEqual([(r["prior"],r["target"]) for r in self.compare()],[(1,0),(0,1)])
        saved = self.current["B"]
        for k in ("signature","raw","method"):
            self.current["B"]=dict(saved,**{k:"different"})
            with self.subTest(k),self.assertRaises(ValidationError):
                self.compare()
        self.current["B"]=saved
        with self.assertRaises(ValidationError):
            tr.correspond((self.prior,*self.provenance),
                          (self.current,Counter(["image-A","image-B","wrong-shape"]),"runtime"),self.cameras)
        self.cameras[0]["adjustment"]="also supplied"
        with self.assertRaises(ValidationError):
            self.compare()
        self.cameras[0].pop("adjustment")
        self.cameras.append(self.cameras[0])
        with self.assertRaises(ValidationError):
            self.compare()

    def test_extra_comparison_only_for_cdr_and_only_tail_history_ignored(self):
        self.current["B"]["sha256"]="second"
        self.assertTrue(self.compare()[0]["check_history"])
        self.cameras[1]["sensor"]="shadowcam"
        with self.assertRaisesRegex(ValidationError,"原像摘要不同"):
            self.compare()
        entries=[dict(path=["HISTORY"],key=k,value=v)
                 for k,v in (("NAME","IsisCube"),("STARTBYTE",21),("BYTES",4))]
        entries.extend(dict(path=["TABLE"],key=k,value=v) for i in range(4)
                       for k,v in (("STARTBYTE",5+4*i),("BYTES",4)))
        with TemporaryDirectory() as tmp,patch.object(tr.native,"parse_label",return_value=(entries,)):
            path=Path(tmp)/"camera.cub"
            def content(blob):
                path.write_bytes(blob)
                return tr.joint_replay.without_history(path)
            a=content(b"X"*20+b"aaaa")
            self.assertEqual(a,content(b"X"*20+b"bbbb"))
            self.assertNotEqual(a,content(b"X"*19+b"Ybbbb"))
            for blob in [b"X"*23,b"X"*25]:
                with self.assertRaisesRegex(ValidationError,"尾部"):
                    content(blob)
            entries[-1]["value"]=5
            with self.assertRaisesRegex(ValidationError,"历史边界"):
                content(b"X"*24)

    def test_reassignment_of_one_checked_or_fit_endpoint_withholds_whole_track(self):
        mapping=self.compare()
        first={"p":dict(purpose="check",sl={0:(4,5)}),"q":dict(purpose="fit",sl={1:(2,6)})}
        second={
            "reassigned":dict(purpose="tune",sl={0:(4,4),1:(4,5)},edges=[(0,1)]),
            "fitted":dict(purpose="tune",sl={0:(2,6),1:(3,9)},edges=[(0,1)]),
            "good":dict(purpose="tune",sl={0:(4,5),1:(2,6)},edges=[(0,1)]),
            "not-an-edge":dict(purpose="tune",sl={0:(4,2)},edges=[]),
            "private":dict(purpose="check",sl={0:(1,1),1:(2,2)},edges=[(0,1)])}
        with patch.object(tr.joint_model,"tracks",side_effect=[first,second,first,second]):
            good,omitted=tr.tune_tracks({}, {},mapping)
            self.assertEqual((list(good),omitted),(["good"],2))
            second.pop("good")
            with self.assertRaisesRegex(ValidationError,"调参"):
                tr.tune_tracks({},{},mapping)

    def test_unmatched_rows_do_not_become_zero_and_1_based_sl_export(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"tune.csv"
            row=dict(point="=A",sensor="cross",zone="unknown",eligibility="boundary",a=0,b=1)
            tr.export_rows(path,[row],{"=A":dict(sl={0:(0,5),1:(3.75,6)})},self.compare(),lambda:None)
            with path.open(encoding="utf-8-sig") as file:
                item,=csv.DictReader(file)
            self.assertEqual(item["track"],"'=A")
            self.assertEqual([item[k] for k in ("sample_a_1based","sample_b_1based","adjusted_dx_m","product_a")],
                             ["1","4.75","","B"])


    def test_spatial_readback_two_endpoints_and_excluded_tracks(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"tune.csv"
            item=dict(point="p",sensor="cross",zone="inside",eligibility="used",a=0,b=1,
                      coords=[(310,-89.),(311,-89.1)],before=(3,4),adjusted=(1,2),
                      shift=(1,1),balanced=(.5,.5))
            tracks={k:dict(sl={0:(1,2),1:(3,4)}) for k in ("p","excluded")}
            tr.export_rows(path,[item,dict(item,point="excluded",eligibility="near_fit")],
                           tracks,self.compare(),lambda:None)
            cameras=[{"product_id":"B"},{"product_id":"A"}]
            opts=joint_support.choices(dict(solution_sha256="ok",purpose="tune"),"ok",2)
            data=joint_support.summarize(path.read_bytes(),cameras,None,opts,
                                         dict(total=1,complete=1),replay=True)
            marker,=data["markers"]
            self.assertEqual(marker["coords"],((-50,-89),(-49,-89.1)))
            self.assertEqual(marker["adjusted"],(1,2))
            self.assertEqual(marker["track"],"p")
            with self.assertRaises(ValidationError):
                joint_support.summarize(path.read_bytes(),list(reversed(cameras)),None,
                                        opts,dict(total=1,complete=1),replay=True)


class ReviewStorage(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work=Path(temp.name)/"control"/"sample"/("a"*32)/"readbacks"/("b"*32)
        self.work.mkdir(parents=True)
        self.plan=dict(schema=1,task_id="sample",run_id="a"*32,id=self.work.name,version="c"*32,
                       source={"id":"d"*32},network_sha256="1"*64)
        self.token=fingerprint(self.plan)
        self.state=dict(self.plan,plan_sha256=self.token,completed=0,total=7,status="queued")
        atomic_json(self.work/"plan.json",self.plan)
        atomic_json(self.work/"state.json",self.state)

    def test_reject_a_valid_report_moved_between_tasks(self):
        self.assertEqual(jobs.validate(self.work,self.state,self.token),self.plan)
        other=self.work.parents[3]/"other"/self.plan["run_id"]/"readbacks"/self.work.name
        other.mkdir(parents=True)
        atomic_json(other/"plan.json",self.plan)
        with self.assertRaises(ValidationError):
            jobs.validate(other,self.state,self.token)

    def test_killed_worker_and_cancel_leave_no_export(self):
        self.assertEqual(jobs.detail(self.work)["state"]["status"],"interrupted")
        atomic_json(self.work/"state.json",self.state)
        with jobs.locked(self.work/"worker.lock"):
            jobs.cancel(self.work)
            with patch.object(tr,"evaluate") as run:
                jobs.execute(self.work,self.token)
                run.assert_not_called()
        self.assertEqual(jobs.detail(self.work)["state"]["status"],"cancelled")
        with self.assertRaises(ValidationError):
            jobs.detail(self.work,export=True)
        self.assertFalse((self.work/"review.json").exists())

    def test_spatial_replay_restricts_purpose_and_frozen_task(self):
        item=dict(state={"task_id":"task","result_sha256":"ok"},plan={"scene_map":[dict(product="A")]},
                  result=dict(locations="adjusted_endpoints",region=None,screened=dict(groups=dict(all={}))))
        svc=SimpleNamespace(store=SimpleNamespace(get_task=lambda task:dict(revision=3)))
        with patch.object(jobs,"detail",return_value=item):
            for purpose in ("check","fit"):
                with self.assertRaisesRegex(ValidationError,"调参"):
                    jobs.support(svc,self.work,dict(solution_sha256="ok",purpose=purpose))
            with self.assertRaises(ConflictError):
                jobs.support(svc,self.work,dict(solution_sha256="ok",purpose="tune",area="current",revision=2))
            with self.assertRaises(ConflictError):
                jobs.support(svc,self.work,dict(solution_sha256="old",purpose="tune"))
            item["result"].pop("locations")
            with self.assertRaisesRegex(ValidationError,"没有保存"):
                jobs.support(svc,self.work,{})

    def test_frozen_report_response_and_rejection_of_changed_files(self):
        data=b"header\nmeasure"
        def evaluate(root,plan,path,poll,advance):
            self.assertEqual(root,self.work.parents[4])
            advance("read")
            (path/"tune.csv").write_bytes(data)
            return dict(csv_sha256=hashlib.sha256(data).hexdigest(),screened=dict(groups={}))
        with patch.object(tr,"evaluate",side_effect=evaluate):
            jobs.execute(self.work,self.token)
        self.assertEqual(jobs.detail(self.work,export=True),data)
        self.assertIn("未取得共同样本",jobs.detail(self.work)["state"]["message"])
        (self.work/"tune.csv").write_bytes(data+b"extra")
        with self.assertRaises(ValidationError):
            jobs.detail(self.work,export=True)
        atomic_json(self.work/"review.json",{})
        with self.assertRaisesRegex(ValidationError,"摘要"):
            jobs.detail(self.work)
        atomic_json(self.work/"plan.json",dict(self.plan,version="3"*32))
        with self.assertRaisesRegex(ValidationError,"快照"):
            jobs.detail(self.work)

