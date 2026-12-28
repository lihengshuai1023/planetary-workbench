"""Reversible task-level adoption using two miniature offline GDAL runs."""
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

from test_production_rasters import AVAILABLE, PREFIX, prepare, wait_for
from planetary_workbench import production_targets as goals
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.workflow_board import board
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.workflow_product import _affected, _lineage, _previous, _product, change


class VersionImpact(unittest.TestCase):
    def test_multiple_repair_generations_and_invalid_links(self):
        jobs=SimpleNamespace(_run=lambda tid,rid:Path(tid)/rid)
        parents={}
        link=None
        for k in ("", "rework", "rematch"):
            snap=dict(options=dict(mode="terrain_fusion"))
            if k:
                snap[k]=dict(source=link)
            rid=str(len(parents)+1)*32
            link=dict(id=rid,revision=1,hash=fingerprint(snap))
            parents[rid]=(dict(link,status="succeeded"),snap)
        with patch("planetary_workbench.production.document",side_effect=lambda f:parents[f.parent.name][0]), \
             patch("planetary_workbench.production.snapshot_for",side_effect=lambda run,s:parents[run.name][1]):
            sources=_lineage(jobs,"tid",dict(upstream=link))
            self.assertEqual([p["id"] for p in sources[0]["previous"]],["2"*32,"1"*32])
            with self.assertRaisesRegex(ValidationError,"返工依据"):
                _previous(jobs,"tid",dict(snap,rematch=dict(source=dict(link,hash="c"*64))))
            parents[rid][1]["rematch"]["source"]=link
            with self.assertRaisesRegex(ValidationError,"循环"):
                _previous(jobs,"tid",snap)

    def test_combined_product_excludes_candidate_and_requires_formal_terrain(self):
        jobs=SimpleNamespace(_run=lambda tid,rid:Path(tid)/rid)
        task=dict(id="task",revision=1)
        def output(key,kind,valid,candidate=False):
            return dict(id=key,kind=kind,files=[dict(role="product",name="out.tif",sha256="e"*64,size=8)],
                        result=dict(candidate=candidate,raster=dict(valid_pixels=valid)))
        rows=[output("local-dem","dem",0,True),output("formal-dem","dem",2),output("mosaic","mosaic",3)]
        snap=dict(options=dict(mode="stereo_dom"),steps=rows)
        state=dict(status="succeeded",revision=1,hash="c"*64,completed=rows)
        with patch("planetary_workbench.production.document",return_value=state), \
             patch("planetary_workbench.production.snapshot_for",return_value=snap), \
             patch("planetary_workbench.production.invalid_steps",return_value={}):
            version=_product(jobs,task,{},"a"*32)
            self.assertEqual([v["id"] for v in version["outputs"]],["formal-dem","mosaic"])
            for bad in (True, "2", None, -3):
                rows[1]["result"]["raster"]["valid_pixels"]=bad
                with self.subTest(bad=bad),self.assertRaisesRegex(ValidationError,"有值格"):
                    _product(jobs,task,{},"a"*32)
            rows[1]["result"]["raster"]["valid_pixels"]=2
            rows[1]["result"]["raster"]["area_pixels"]=1
            with self.assertRaisesRegex(ValidationError,"有值格"):
                _product(jobs,task,{},"a"*32)
            rows[1]["result"]["raster"]["area_pixels"]=2
            rows[1]["files"].append(dict(rows[1]["files"][0]))
            with self.assertRaisesRegex(ValidationError,"投影栅格"):
                _product(jobs,task,{},"a"*32)
            rows[1]["files"].pop()
            rows[1]["result"]["raster"]["valid_pixels"]=0
            with self.assertRaisesRegex(ValidationError,"有值格"):
                _product(jobs,task,{},"a"*32)
            rows.pop(1)
            with self.assertRaisesRegex(ValidationError,"正式 DEM"):
                _product(jobs,task,{},"a"*32)

    def test_first_adoption_of_local_repair_and_shared_ancestors(self):
        with tempfile.TemporaryDirectory() as name:
            task = Path(name) / "task"
            task.mkdir()
            def make(code, *parents):
                folder = task / (code * 32)
                folder.mkdir()
                snap = dict(task_id=task.name, revision=1, steps=[], images=[])
                if parents:
                    snap.update(upstream=parents[0], additional_parents=parents[1:])
                state = dict(id=folder.name, task_id=task.name, revision=1, hash=fingerprint(snap),
                             completed=[], status="succeeded", count=0)
                atomic_json(folder/"state.json",state)
                atomic_json(folder/"snapshot.json",snap)
                return dict(id=folder.name, hash=state["hash"], revision=1)
            original, edited, unrelated = make("1"),make("2"),make("9")
            left, right = make("3",original),make("4",original)
            mixed = make("5",left,right)
            side = make("6",unrelated,left)
            make("7",unrelated)
            make("8",edited)
            jobs = SimpleNamespace(_task_folder=lambda _:task)
            new = dict(edited, mode="terrain_fusion", previous=[original], sources=[])
            affected = _affected(jobs, task.name, None, new)
            self.assertEqual([r["id"] for r in affected], [i["id"] for i in (left,right,mixed,side)])
            self.assertFalse(_affected(jobs, task.name, new, None))
            old = dict(original, mode="terrain_fusion", sources=[])
            self.assertEqual(_affected(jobs, task.name, old, dict(new,previous=[])), affected)


@unittest.skipUnless(AVAILABLE and PREFIX, "需要配置小样 GDAL 运行环境")
class Adoption(unittest.TestCase):
    def test_two_products_restore_stale_and_reset(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        service, tid, ids = prepare(Path(temp.name), PREFIX)
        self.addCleanup(service.results.close)
        jobs = service.production
        revision = service.store.get_task(tid)["revision"]

        def mosaic(blend):
            opts = dict(mode="mosaic", image_ids=ids, resolution_m=30, confirm_ortho=True, blend=blend)
            plan = jobs.plan(tid, opts)
            self.assertTrue(plan["runnable"], plan["blockers"])
            run_id = jobs.start(tid, dict(options=opts, hash=plan["hash"]))["id"]
            run = wait_for(jobs, tid, run_id, timeout=25)
            self.assertEqual(run["status"], "succeeded", run["error"])
            return run

        def preview(run, version, restore=None):
            data = dict(revision=revision, version=version, id=run.get("id"), hash=run.get("hash"),
                        attempt=run.get("attempt"), restore=restore)
            shown = change(jobs, tid, dict(data, action="preview"))
            self.assertEqual((shown["task_id"],shown["revision"],shown["base_version"],shown["restore"]),
                             (tid,revision,version,restore))
            return dict(data, action="confirm", receipt=shown["receipt"])

        self.assertNotIn("versions", jobs.list(tid))
        one = mosaic("mean")
        first = preview(one, 0)
        self.assertNotIn("versions", jobs.list(tid))
        with self.assertRaises(ConflictError):
            change(jobs, tid, dict(first, receipt="a"*64))
        for wrong in (dict(attempt=True),dict(attempt=1.),dict(hash=""),dict(hash=None)):
            with self.subTest(wrong=wrong), self.assertRaises(ValidationError):
                change(jobs,tid,dict(first,**wrong))
        saved=change(jobs, tid, first)
        self.assertEqual(saved["receipt"],first["receipt"])
        self.assertEqual((saved["task_id"],saved["revision"],saved["base_version"],saved["version"]),(tid,revision,0,1))
        with self.assertRaises(ConflictError):
            change(jobs, tid, first)
        two = mosaic("first")
        listed = jobs.list(tid)
        self.assertEqual([i["id"] for i in listed["items"] if i.get("adopted")], [one["id"]])
        self.assertEqual(board(service, tid, {"route":"dom"})["lineage"][0]["id"], one["id"])
        self.assertEqual(board(service, tid, {"route":"dom", "focus":two["id"]})["lineage"][0]["id"], two["id"])
        self.assertEqual(change(jobs, tid, preview(two, 1))["version"], 2)
        with self.assertRaises(ConflictError):
            preview(one, 2, 2)
        self.assertEqual(change(jobs, tid, preview(one, 2, 1))["version"], 3)
        versions = jobs.list(tid)["versions"]
        self.assertEqual(versions["restored_from"], 1)
        self.assertTrue(versions["ready"])
        self.assertEqual([s["version"] for s in versions["history"]], [3, 2])
        self.assertEqual(versions["product"]["id"], one["id"])
        pending = preview(two, 3)
        goals.save(service.store, tid, dict(version=0, settings=goals.presets()["standard"]["values"]))
        with self.assertRaises(ValidationError):
            change(jobs, tid, pending)
        current = board(service, tid, {"route":"dom"})
        self.assertFalse(current["versions"]["ready"])
        self.assertFalse(current["lineage"])
        self.assertIn("验收目标", current["versions"]["reason"])
        self.assertIsNone(change(jobs, tid, preview({}, 3))["product"])
        self.assertEqual(len(jobs.list(tid)["items"]), 2)
        self.assertEqual(len(jobs.list(tid)["versions"]["history"]), 2)
        # A malformed history entry cannot hide the remaining runs or be
        # mistaken for a release. Only the disposable database is changed.
        with service.store.connection() as db:
            db.execute("UPDATE product_versions SET product=? WHERE task_id=? AND version=2",('{"id":null}',tid))
        index=jobs.list(tid)
        self.assertEqual(index["versions"]["unreadable_history"],[2])
        self.assertEqual([r["version"] for r in index["versions"]["history"]],[3])
        with service.store.connection() as db:
            db.execute("UPDATE product_versions SET product=? WHERE task_id=? AND version=4",("bad-json",tid))
        index=jobs.list(tid)
        self.assertEqual(len(index["items"]),2)
        self.assertFalse(index["versions"]["ready"])
        self.assertTrue(index["versions"]["unreadable"])
        self.assertIn("v4",index["versions"]["reason"])
        with self.assertRaisesRegex(ValidationError,"v4"):
            preview(one,4)
