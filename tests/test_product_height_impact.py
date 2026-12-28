"""Offline adoption and restoration, using registered miniature step reports only."""
import tempfile
from types import SimpleNamespace
import unittest

from planetary_workbench import production, workflow_product as product
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ConflictError
from planetary_workbench.store import TaskStore


class HeightImpact(unittest.TestCase):
    def setUp(self):
        store=TaskStore(self.enterContext(tempfile.TemporaryDirectory()))
        self.task=store.create_task(dict(name="采用核对"))
        self.tid=self.task["id"]
        self.jobs=production.Production(SimpleNamespace(store=store),None)
        self.root=self.jobs._task_folder(self.tid,True)
        self.number=0

    def record(self,mode,outputs=(),parent=None,step=None):
        self.number+=1
        folder=self.root/f"{self.number:032x}"
        folder.mkdir()
        steps=[dict(id=k,label=k,kind=kind,index=None,dependencies=[]) for k,kind,_ in outputs]
        snap=dict(task_id=self.tid,revision=1,options=dict(mode=mode),steps=steps,images=[])
        if parent:
            snap["upstream"]=dict(id=parent["id"],hash=parent["hash"],revision=1)
            if step:
                row=next(s for s in parent["outputs"] if s["id"]==step)
                snap["options"]["step_id"]=step
                snap["upstream"]["files"]=[dict(row,step=step,role="product")]
        state=dict(task_id=self.tid,id=folder.name,status="succeeded",revision=1,attempt=1,
                   hash=fingerprint(snap),count=len(steps),completed=[],input_hashes={})
        for spec,(key,kind,content) in zip(steps,outputs):
            dest=folder/"results"/key
            dest.mkdir(parents=True)
            path=dest/"product.tif"
            path.write_bytes(content)
            file=dict(role="product",name=path.name,size=len(content),attrs=attrs(path.stat()),
                      sha256=production.digest(path))
            report=dict(id=key,kind=kind,label=key,plan_hash=state["hash"],parents={},inputs={},
                        files=[file],result=dict(raster=dict(valid_pixels=1)))
            atomic_json(dest/"step.json",report)
            state["completed"].append(report)
        atomic_json(folder/"snapshot.json",snap)
        atomic_json(folder/"state.json",state)
        if outputs:
            return product._product(self.jobs,self.task,{},folder.name,full=True)
        return folder.name

    def preview(self,item,version,restore=None):
        body=dict(id=item["id"],revision=1,hash=item["hash"],attempt=1,version=version,restore=restore)
        shown=product.change(self.jobs,self.tid,dict(body,action="preview"))
        return shown,dict(body,action="confirm",receipt=shown["receipt"])

    def adopt(self,item,version,expected,restore=None):
        shown,body=self.preview(item,version,restore)
        self.assertEqual([row["id"] for row in shown["affected"]],expected)
        saved=product.change(self.jobs,self.tid,body)
        self.assertEqual(saved["affected"],shown["affected"])
        self.assertEqual(saved["version"],version+1)
        durable=product.describe(self.jobs,self.task)
        self.assertTrue(durable["ready"])
        self.assertEqual(durable["affected"],saved["affected"])
        return saved["affected"]

    def test_swap_restore_and_legacy_check_without_files(self):
        dem=self.record("dem",[("dem","dem",b"one")])
        combo=self.record("stereo_dom",[("dem","dem",b"two"),("mosaic","mosaic",b"one")])
        original=self.record("height_check",parent=dem,step="dem")
        combined=self.record("height_check",parent=combo)
        self.record("dom_fusion",parent=combo)
        self.adopt(dem,0,[])
        hits=self.adopt(combo,1,[original])
        self.assertEqual(hits[0].get("mode"),"height_check")
        self.adopt(dem,2,[combined],restore=1)

    def test_identical_terrain_and_dom_only_do_not_invalidate_height_checks(self):
        old=self.record("stereo_dom",[("dem","dem",b"same"),("mosaic","mosaic",b"one")])
        other=self.record("stereo_dom",[("dem","dem",b"same"),("mosaic","mosaic",b"two")])
        dem=self.record("dem",[("dem","dem",b"same")])
        dom=self.record("dom",[("mosaic","mosaic",b"new")])
        self.record("height_check",parent=old,step="dem")
        self.record("height_check",parent=dem,step="dem")
        for a,b in ((old,other),(old,dem),(old,dom),(dem,dom),(dem,old)):
            with self.subTest(a=a["id"],b=b["id"]):
                self.assertEqual(product._affected(self.jobs,self.tid,a,b),[])

    def test_dom_fusion_uses_orthos_not_the_combined_runs_height_checks(self):
        old=self.record("stereo_dom",[("dem","dem",b"old"),("mosaic","mosaic",b"one")])
        other=self.record("stereo_dom",[("dem","dem",b"new"),("mosaic","mosaic",b"two")])
        self.record("height_check",parent=old,step="dem")
        consumer=self.record("dom_fusion",parent=old)
        left=dict(id="a"*32,mode="dom_fusion",sources=[old])
        right=dict(id="b"*32,mode="dom_fusion",sources=[other])
        for before,after in ((old,right),(left,right),(left,other)):
            hits=product._affected(self.jobs,self.tid,before,after)
            self.assertEqual([row["id"] for row in hits],[consumer])

    def test_retained_parent_and_changed_impact_after_preview(self):
        first=self.record("dem",[("dem","dem",b"a")])
        next_run=self.record("stereo_dom",[("dem","dem",b"b"),("mosaic","mosaic",b"c")])
        self.adopt(first,0,[])
        shown,confirm=self.preview(next_run,1)
        self.assertFalse(shown["affected"])
        check=self.record("height_check",parent=first,step="dem")
        retained=dict(next_run,sources=[first])
        self.assertEqual(product._affected(self.jobs,self.tid,first,retained),[])
        with self.assertRaises(ConflictError):
            product.change(self.jobs,self.tid,confirm)
        self.adopt(next_run,1,[check])
