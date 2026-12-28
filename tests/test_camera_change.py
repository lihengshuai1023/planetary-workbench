"""A new camera solution creates a clean branch, never a partial in-place update."""
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from planetary_workbench import camera_change as cc
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ValidationError,ConflictError
from planetary_workbench.labels import metadata_signature
from planetary_workbench.production_plan import options


def binding(v):
    return dict(run_id="a"*32,version="b"*32,id=v*32,solution_sha256=v*64)


class Changes(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.task=dict(id="a"*32,revision=9,region={"coordinates":[1,2]})
        self.tid=self.task["id"]
        self.service=SimpleNamespace(store=SimpleNamespace(data_dir=self.root,get_task=lambda tid:self.task))
        self.base=self.root/"production"/self.tid
        self.ids=["aaaa0000-0000-0000-0000-00000000000"+str(i) for i in range(3)]
        cams=[dict(image_id=i,product_id="Scene"+str(k),sensor="nac",serial=i,level="calibrated",input_sha256=i,
                   prior_pointing="abc",updated_pointing="cda",group=0,correction="embedded_jigsaw") for k,i in enumerate(self.ids)]
        self.old=dict(binding=binding("1"),surface=dict(sha256="e"*64),updated=cams)
        self.new=copy.deepcopy(self.old)
        self.new["binding"]=binding("2")
        self.new["updated"][0].update(correction="asp_translation",adjustment={"translation_m":[3,4,0]})
        self.pairs=[dict(left=self.ids[0],right=self.ids[1]),
                    dict(left=self.ids[1],right=self.ids[2],backup_for=0,backup_below=75.)]
        old_options=dict(camera_solution=self.old["binding"],pairs=self.pairs,mode="dem",image_ids=self.ids,
                         matching="asp_bm",auto_margin=192,resolution_m=10.,camera_review="2"*64,
                         confirm_calibrated=True)
        self.parent=self.record("a",opts=old_options,camera_solution=self.old,images=[dict(id=i) for i in self.ids],
                                camera_review=dict(options=dict(step=8)))
        self.child=self.record("b",self.parent,"terrain_fusion")
        self.grand=self.record("c",self.child,"final_ortho")
        self.dom=self.record("d",self.grand,"dom_fusion")
        self.check=self.record("e",self.child,"height_check")
        self.other=self.record("f",mode="dem")
        self.real_frozen=cc.joint.frozen
        context=patch.object(cc.joint,"frozen",return_value=self.new)
        self.frozen=context.start()
        self.addCleanup(context.stop)
        self.body=dict(source=self.parent["id"],hash=self.parent["hash"],revision=9,binding=binding("2"))
    def record(self,name,parent=None,mode=None,opts=None,**kwargs):
        d=self.base/(name*32)
        d.mkdir(parents=True)
        o=opts or dict(mode=mode)
        if parent:
            o.update(parent_id=parent["id"])
            kwargs.update(upstream={k:parent[k] for k in ("id","hash","revision")})
        snap=dict(task_id=self.tid,revision=7,steps=[],options=o,region=self.task["region"],title=name,**kwargs)
        state=dict(id=d.name,hash=fingerprint(snap),status="succeeded",revision=7,count=0,completed=[],
                   created_at="2026-10-13",task_id=self.tid)
        atomic_json(d/"snapshot.json",snap)
        atomic_json(d/"state.json",state)
        return state
    def preview(self):
        return cc.preview(self.service,self.tid,self.dom["id"],self.body)

    def network(self):
        self.service.control=cc.control_network.ControlNetworks(self.service)
        self.service.adjustments=cc.joint.JointAdjustment(self.service)
        run=self.root/"control"/self.tid/("a"*32)
        folder=run/"versions"/("b"*32)
        folder.mkdir(parents=True)
        images=[]
        for key in self.ids:
            file=self.root/(key+".cub")
            file.write_bytes(b"original")
            images.append(dict(id=key,path=str(file),attrs=attrs(file.stat()),size=file.stat().st_size,
                               mtime_ns=file.stat().st_mtime_ns,metadata_signature=metadata_signature(file)))
        header=dict(task_id=self.tid,run_id=run.name,version=folder.name,images=images)
        token=cc.control_network.write_data(folder/"network.json",header)
        atomic_json(run/"state.json",dict(task_id=self.tid,id=run.name,inputs=images,status="succeeded",
                    created_at="2026-10-12",versions=[dict(id=folder.name,sha256=token,summary={})]))
        return run,token

    def solution(self,network,key,records=None,**changes):
        run,token=network
        work=run/"solutions"/(key*32)
        rows=copy.deepcopy(records if records is not None else self.old["updated"])
        for i,row in enumerate(rows):
            group=work/"output"/("g"+str(row["group"]))
            group.mkdir(parents=True,exist_ok=True)
            file=group/f"scene-{i}.cub"
            file.write_bytes(b"camera")
            row.update(attrs=attrs(file.stat()),index=i)
        info=dict(id=work.name,run_id=run.name,task_id=self.tid,version="b"*32,
                  network_sha256=token,options=dict(mode="joint"))
        info.update(changes)
        result=dict(info,cameras=rows,surface={"path":None})
        atomic_json(work/"solution.json",result)
        state=dict(info,status="succeeded",created_at="2026-10-13",solution_sha256=fingerprint(result))
        atomic_json(work/"state.json",state)
        return {k:state[k] for k in cc.BINDING}

    def test_damaged_history_isolated_by_job_and_network(self):
        network=self.network()
        run=network[0]
        good=self.solution(network,"2")
        self.solution(network,"3",task_id="f"*32)
        self.solution(network,"4",options=dict(mode="joint",height=None))
        self.solution(network,"5",version="9"*32)
        self.solution(network,"6",options=dict(mode="future"))
        self.solution(network,"7",options=dict(mode="joint",height=dict(motion="bad")))
        bad=run.parent/("c"*32)
        bad.mkdir()
        atomic_json(bad/"state.json",dict(task_id="other",id=bad.name))
        with self.assertRaises(ValidationError):
            self.service.adjustments.history(self.tid,run.name,refresh=False)
        result=cc.catalog(self.service,self.tid,self.dom["id"])
        self.assertEqual([r["binding"] for r in result["candidates"]],[good])
        self.assertEqual(len(result["issues"]),6)
        self.assertEqual(result["title"],"a")
        self.frozen.assert_not_called()
        with patch.object(cc.joint,"frozen",self.real_frozen):
            plan=cc.preview(self.service,self.tid,self.dom["id"],dict(self.body,binding=good,origin=self.dom["hash"]))
        self.assertEqual(plan["impact"]["binding"],good)
        with patch.object(cc.joint,"status",side_effect=PermissionError("blocked")),self.assertRaises(PermissionError):
            cc.catalog(self.service,self.tid,self.dom["id"])

    def test_catalog_excludes_incompatible_and_stale_before_preview(self):
        network=self.network()
        good=self.solution(network,"2",list(reversed(self.old["updated"])))
        rows=self.old["updated"]
        self.solution(network,"3",rows[:2])
        self.solution(network,"4",[dict(rows[0],group=1),*rows[1:]])
        self.solution(network,"5",[dict(rows[0],prior_pointing="other"),*rows[1:]])
        stale=self.solution(network,"6")
        (network[0]/"solutions"/stale["id"]/"output/g0/scene-0.cub").write_bytes(b"modified")
        with patch.object(cc.control_network,"_version",wraps=cc.control_network._version) as read:
            result=cc.catalog(self.service,self.tid,self.parent["id"])
            self.assertEqual(read.call_count,1)
            self.assertTrue(read.call_args.kwargs["header"])
        self.assertEqual([r["binding"] for r in result["candidates"]],[good])
        self.assertEqual(result["excluded"],{"coverage":1,"groups":1,"source":2})
        (self.root/(self.ids[0]+".cub")).write_bytes(b"modified")
        self.assertEqual(cc.catalog(self.service,self.tid,self.parent["id"])["candidates"],[])
        self.task["region"]=None
        with self.assertRaisesRegex(ConflictError,"研究区"):
            cc.catalog(self.service,self.tid,self.parent["id"])

    def test_changed_clicked_record_and_wrong_derived_camera_block_replay(self):
        with self.assertRaisesRegex(ConflictError,"所选运行"):
            cc.preview(self.service,self.tid,self.dom["id"],dict(self.body,origin=self.child["hash"]))
        for mode,meta in (("terrain_fusion",dict(camera_solution=dict(binding=binding("3")))),
                          ("height_check",dict(validation=dict(camera=binding("3"))))):
            other=self.record("7" if mode=="height_check" else "8",self.parent,mode,**meta)
            with self.assertRaisesRegex(ValidationError,"不同相机"):
                cc.trace(self.base,other["id"])
        wrong=self.record("9",dict(self.parent,revision=11),"terrain_fusion")
        self.assertNotIn(wrong["id"],[r["id"] for r in cc.downstream(self.base,self.parent)["runs"]])

    def test_preview_exact_ancestry_shared_camera_and_backup(self):
        old=copy.deepcopy(self.old)
        p=self.preview()
        self.assertEqual(p["reference"]["source"],self.parent["id"])
        self.assertEqual(p["images"][2]["image_id"],self.ids[2])
        self.assertEqual(p["options"]["pairs"],self.pairs)
        self.assertNotIn("camera_review",p["options"])
        self.assertNotIn("confirm_calibrated",p["options"])
        self.assertEqual(p["review"],dict(step=8))
        self.assertEqual(p["impact"]["cameras"][0]["delta_m"],5)
        self.assertEqual([r["changed"] for r in p["impact"]["pairs"]],[True,False])
        self.assertEqual(p["impact"]["pairs"][1]["backup"],0)
        self.assertEqual(self.old,old)
        self.frozen.assert_called_once_with(self.root,self.tid,self.new["binding"],self.ids)
        self.new["updated"][1]["updated_pointing"]="other"
        self.assertTrue(all(r["changed"] for r in self.preview()["impact"]["pairs"]))
        self.new["surface"]["sha256"]="a"*64
        self.assertTrue(all("shape" in r["reasons"] for r in self.preview()["impact"]["cameras"]))
    def test_reference_camera_replacement_preserves_solar_and_trace_distances(self):
        original=self.record("3",opts=dict(mode="ortho",image_ids=self.ids,camera_solution=self.old["binding"],
                             trace_m=120.,sun_m=240.,resolution_m=2.),camera_solution=self.old,
                             images=[dict(id=i) for i in self.ids])
        request=dict(self.body,source=original["id"],hash=original["hash"])
        data=cc.preview(self.service,self.tid,original["id"],request)
        self.assertEqual((data["options"]["sun_m"],data["options"]["trace_m"]),(240.,120.))

    def test_image_extent_preserved_but_task_boundary_still_checked(self):
        saved=self.task["region"]
        self.task["region"]=dict(coordinates=[3,4])
        old=self.record("7",opts=dict(mode="ortho",image_ids=self.ids,camera_solution=self.old["binding"],
                        output_scope="images",resolution_m=2.),camera_solution=self.old,
                        images=[dict(id=i) for i in self.ids],task_region=saved,output_scope="images")
        request=dict(self.body,source=old["id"],hash=old["hash"])
        with self.assertRaises(ConflictError):
            cc.preview(self.service,self.tid,old["id"],request)
        self.task["region"]=saved
        data=cc.preview(self.service,self.tid,old["id"],request)
        self.assertEqual(data["options"]["output_scope"],"images")

    def test_no_cross_task_or_invented_children(self):
        self.assertEqual(cc.trace(self.base,self.check["id"])[0],self.parent)
        self.assertEqual({item["id"] for item in cc.downstream(self.base,self.parent)["runs"]},
                         {v["id"] for v in (self.check,self.child,self.grand,self.dom)})
        path=self.base/self.child["id"]/"state.json"
        atomic_json(path,dict(self.child,task_id="f"*32))
        with self.assertRaises(ValidationError):
            self.preview()
        self.assertIn(self.child["id"],cc.downstream(self.base,self.parent)["unreadable"])
        with self.assertRaises(ValidationError):
            cc.trace(self.base,"../outside")

    def test_trace_does_not_silently_change_the_first_group(self):
        ref={k:self.other[k] for k in ("id","hash","revision")}
        merged=self.record("7",self.parent,"terrain_fusion",additional_parents=[ref])
        final=self.record("8",merged,"height_check")
        self.assertEqual([row["id"] for row in cc.downstream(self.base,self.other)["runs"]],
                         [merged["id"],final["id"]])
        with self.assertRaisesRegex(ValidationError,"多组"):
            cc.trace(self.base,final["id"])
    def test_change_saved_against_original_hash_and_new_review(self):
        p=self.preview()
        o=options(dict(p["options"],camera_solution=self.new["binding"],camera_change=p["reference"]))
        with self.assertRaisesRegex(ValidationError,"重新复核"):
            cc.certify(self.root,self.task,o)
        with self.assertRaisesRegex(ValidationError,"重新复核"):
            cc.certify(self.root,self.task,dict(o,camera_review=p["impact"]["previous_review"]))
        o["camera_review"]="c"*64
        v=cc.certify(self.root,self.task,o)
        self.assertEqual(v["source_revision"],7)
        self.assertEqual(v["revision"],9)
        self.assertEqual(v["current_pairs"],self.pairs)
        for k in ("proof","hash"):
            change=dict(o["camera_change"])
            change[k]="8"*64
            with self.assertRaises(ConflictError):
                cc.certify(self.root,self.task,dict(o,camera_change=change))
        with self.assertRaises(ConflictError):
            cc.certify(self.root,dict(self.task,revision=10),o)
        self.new["updated"][1]["updated_pointing"]="other"
        with self.assertRaises(ConflictError):
            cc.certify(self.root,self.task,o)
    def test_invalid_camera_and_old_area(self):
        for vector in ([1,2],[1,2,None],[1,2,float("nan")]):
            proposed=copy.deepcopy(self.new)
            proposed["updated"][0]["adjustment"]["translation_m"]=vector
            with self.assertRaisesRegex(ValidationError,"平移量"):
                cc.compare(self.old,proposed)
        for key,value in (("serial","bad"),("image_id","external"),("input_sha256","stale"),("level","edr")):
            proposed=copy.deepcopy(self.new)
            proposed["updated"][0][key]=value
            with self.assertRaises(ValidationError):
                cc.compare(self.old,proposed)
        with self.assertRaises(ValidationError):
            cc.compare(self.old,self.old)
        with self.assertRaises(ValidationError):
            cc.compare(self.old,dict(self.new,updated=self.new["updated"][:2]))
        self.task["region"]=None
        with self.assertRaisesRegex(ConflictError,"研究区"):
            self.preview()
    def test_model_preserves_legacy_defaults_without_guessing_unknown_parameters(self):
        self.assertEqual(cc.model({}),"Jigsaw")
        self.assertEqual(cc.model({"height":{}}),"三维平移 · 有约束")
        self.assertEqual(cc.model({"height":{"motion":"transverse","apply":"unconstrained"}}),"视线垂面平移 · 无附加约束")
        for value in (None,[],{"apply":"unsupported"},{"motion":"unknown"}):
            with self.assertRaises(ValidationError):
                cc.model({"height":value})
    def test_unknown_fields_and_late_response(self):
        for k,v in (("path","/tmp"),("revision",True),("binding",dict(binding("2"),path="bad"))):
            with self.assertRaises(ValidationError):
                cc.preview(self.service,self.tid,self.dom["id"],dict(self.body,**{k:v}))
        with self.assertRaises(ConflictError):
            cc.preview(self.service,self.tid,self.dom["id"],dict(self.body,revision=8))
        for bad in (None,{},dict(self.preview()["reference"],source="../bad")):
            with self.assertRaises(ValidationError):
                cc.settings(bad,dict(camera_solution=self.new["binding"]))

