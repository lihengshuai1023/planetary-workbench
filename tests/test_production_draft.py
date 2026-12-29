"""处理草稿只保存在临时任务库，使用几个字节的模拟输入。"""

import tempfile
import unittest
from pathlib import Path

from planetary_workbench import production_draft as drafts
from planetary_workbench.catalog import Catalog
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.store import TaskStore


class Drafts(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = TaskStore(self.root)
        self.task = self.store.create_task({"name": "影像处理"})["id"]
        self.image = self.root / "scene.img"
        self.image.write_bytes(b"img")
        ids = []
        Catalog(self.store).import_path(self.task, str(self.image), imported_ids=ids)
        self.image_id = ids[0]
        values = dict.fromkeys(drafts._FIELDS, "")
        values.update(mode="dem", blend="mean", zone="center", matching="asp_mgm", res="8")
        values.update({"crop-mode": "manual", "batch-size": "12"})
        self.form = dict(values=values, target=0, bundle=False, tiling=True, tile=512, binding=False,
                         resEdited=True, trial=True, methods=["asp_mgm"], windows=["1,2,3,4"],
                         order=[[self.image_id, 3, str(self.image.stat().st_mtime_ns)]], reference=None)
        self.body = dict(form=self.form, version=0, revision=1)

    def test_reopen_preserves_order_and_checks_files(self):
        drafts.save(self.store, self.task, self.body)
        reopened = TaskStore(self.root)
        state = drafts.load(reopened, self.task)
        self.assertEqual(state["form"], self.form)
        self.assertEqual(state["invalid"], [])
        self.assertEqual(self.store.get_task(self.task)["revision"], 1)
        self.image.write_bytes(b"changed")
        self.assertEqual(drafts.load(reopened, self.task)["invalid"], [self.image_id])
        self.image.unlink()
        self.assertEqual(drafts.load(reopened, self.task)["invalid"], [self.image_id])

    def test_partial_and_completed_window_choices_survive_reopen(self):
        form=self.form|{"values":self.form["values"]|{"zone":"many","crop-mode":"auto"}}
        for version,zones in enumerate([[],["steep"],["steep","weak","center"]]):
            data=form|dict(trial_zones=zones)
            drafts.save(self.store,self.task,dict(self.body,version=version,form=data))
            self.assertEqual(drafts.load(TaskStore(self.root),self.task)["form"],data)
        for bad in ("flat",["area"],["x"],["dark","dark"],[{}]):
            with self.assertRaises(ValidationError):
                drafts.save(self.store,self.task,dict(self.body,version=3,form=form|dict(trial_zones=bad)))

    def local_form(self):
        order = list(self.form["order"])
        for i in (2, 3, 4):
            path = self.root / f"scene-{i}.cub"
            path.write_bytes(b"cub")
            ids = []
            Catalog(self.store).import_path(self.task, str(path), imported_ids=ids)
            order.append([ids[0], 3, str(path.stat().st_mtime_ns)])
        a, b, c, _ = [r[0] for r in order]
        links = [dict(left=c, right=b, method="asp_mgm"),
                 dict(left=b, right=a, backup_for=0, backup_below=72.4)]
        batch = dict(products=["M123456781LE", "M123456782R", "M123456783LC", "M123456784SE"],
                     rows=links, limits=dict(min_direct=45, max_lr_px=0.3), trial_picks="1，2,", picks_stale=False)
        return dict(self.form, order=order, windows=[], values=self.form["values"] | {"crop-mode": "auto"},
                    bundle=True, local_batch=batch)

    def test_camera_draft_keeps_only_the_exact_prepared_combination(self):
        form = self.local_form()
        batch = form.pop("local_batch")
        form["values"]["mode"] = "camera"
        form.update(trial=False, bundle=False, order=form["order"][:3])
        links = dict(inputs=form["order"], pairs=batch["rows"], backup_limits=batch["limits"])
        form["camera_pairs"] = links
        drafts.save(self.store, self.task, dict(self.body, form=form))
        self.assertEqual(drafts.load(TaskStore(self.root), self.task)["form"], form)
        for changes in (dict(order=form["order"][::-1]), dict(binding=True),
                        dict(values=dict(form["values"], mode="dem")),
                        dict(camera_pairs=dict(links, pairs=links["pairs"][:1]))):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                drafts.save(self.store, self.task, dict(self.body, version=1, form=form | changes))

    def test_local_pairs_keep_unused_inputs_main_backup_and_incomplete_picks(self):
        form = self.local_form()
        drafts.save(self.store, self.task, dict(self.body, form=form))
        reopened = drafts.load(TaskStore(self.root), self.task)
        self.assertEqual(reopened["form"], form)
        self.assertEqual(reopened["invalid"], [])
        (self.root / "scene-2.cub").write_bytes(b"edited")
        self.assertEqual(drafts.load(self.store, self.task)["invalid"], [form["order"][1][0]])
        Catalog(self.store).import_path(self.task, str(self.root / "scene-2.cub"))
        with self.assertRaises(ConflictError):
            drafts.save(self.store, self.task, dict(self.body, form=form, version=1))

    def test_empty_local_links_can_be_reopened_and_draft_can_return_to_single(self):
        form = self.local_form()
        form["local_batch"].update(rows=[], trial_picks="", picks_stale=True)
        for version, f in enumerate([form, self.form]):
            drafts.save(self.store, self.task, dict(self.body, version=version, form=f))
            self.assertEqual(drafts.load(TaskStore(self.root), self.task)["form"], f)

    def test_local_draft_rejects_ambiguous_links_paths_and_bad_thresholds(self):
        form = self.local_form()
        batch = form["local_batch"]
        first, second = batch["rows"]
        a, b, c, d = [r[0] for r in form["order"]]
        for changes in (dict(products=batch["products"][:3]), dict(products=["/input.cub", *batch["products"][1:]]),
                        dict(products=["M123456782RE", *batch["products"][1:]]),
                        dict(products=["M123456782LE", *batch["products"][1:]]),
                        dict(trial_picks="/other"), dict(trial_picks="0"*1025), dict(picks_stale=1),
                        dict(rows=[dict(left=a, right=d)]), dict(rows=[dict(first, method=None)]),
                        dict(rows=[dict(first, left=[])]), dict(rows=[dict(first, right="unregistered")]),
                        dict(rows=[dict(first, left=b)]), dict(rows=[first, dict(left=b, right=c)]),
                        dict(rows=[dict(first, path="root")]), dict(rows=[dict(first, backup_below=20)]),
                        dict(rows=[first, dict(second, backup_for=1)]),
                        dict(rows=[first, second, dict(left=c, right=a, backup_for=1)]),
                        dict(rows=[first, dict(second, backup_below=float("nan"))]),
                        dict(limits=dict(max_gap_m2=None)), dict(limits=dict(max_p95_m=float("nan"))),
                        dict(limits=dict(min_direct=True)), dict(limits=dict(min_direct=101)),
                        dict(limits=dict(max_lr_px=float("inf"))), dict(limits=dict(other=1)), dict(spice_web=True)):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                drafts.save(self.store, self.task, self.body | {"form": dict(form, local_batch=batch | changes)})
        for changes in (dict(binding=True), dict(windows=[""]), dict(local_batch=[]),
                        dict(values=form["values"] | {"mode":"stereo_dom"}),
                        dict(values=form["values"] | {"crop-mode":"manual"})):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                drafts.save(self.store, self.task, self.body | {"form": form | changes})
        self.assertEqual(drafts.load(self.store, self.task), {"version":0, "form":None})

    def test_local_scope_is_persisted_without_accepting_geometry_or_paths(self):
        scope=dict(grid_key="f"*64,options=dict(mode="grid",rows=3,cols=3),tile_ids=["R1C2"])
        form=dict(self.form,partition_scope=scope)
        drafts.save(self.store,self.task,self.body|dict(form=form))
        self.assertEqual(drafts.load(TaskStore(self.root),self.task)["form"],form)
        for change in (dict(tile_ids=["/tmp/file"]),dict(geometry={}),dict(tile_ids=[])):
            with self.assertRaises(ValidationError):
                drafts.save(self.store,self.task,dict(self.body,version=1,form=dict(form,partition_scope=scope|change)))

    def test_image_extent_is_a_choice_not_user_supplied_geometry(self):
        form=dict(self.form,output_scope="images")
        drafts.save(self.store,self.task,self.body|dict(form=form))
        self.assertEqual(drafts.load(TaskStore(self.root),self.task)["form"],form)
        for invalid in (dict(output_scope={}),dict(output_scope="both"),dict(partition_scope={})):
            with self.assertRaises(ValidationError):
                drafts.save(self.store,self.task,dict(self.body,version=1,form=form|invalid))

    def test_explicit_study_crop_survives_even_if_first_saved_in_camera_mode(self):
        # 仅在草稿中记录这一选择，不改变已有生产快照协议。
        form = dict(self.form, output_scope="task", windows=[], trial=False, bundle=False,
                    values=dict(self.form["values"], mode="camera"))
        drafts.save(self.store, self.task, self.body | dict(form=form))
        self.assertEqual(drafts.load(TaskStore(self.root), self.task)["form"]["output_scope"], "task")

    def test_safe_return_to_stereo_after_camera_preparation(self):
        from planetary_workbench.production_plan import options
        form = self.local_form()
        form.pop("local_batch")
        form.update(order=form["order"][:2], trial=False, bundle=False, camera_return="stereo_dom")
        form["values"]["mode"] = "camera"
        drafts.save(self.store, self.task, self.body | dict(form=form))
        self.assertEqual(drafts.load(TaskStore(self.root), self.task)["form"], form)
        request = dict(mode="camera", image_ids=[i[0] for i in form["order"]], camera_return="stereo_dom")
        self.assertEqual(options(request)["camera_return"], "stereo_dom")
        for invalid, changes in (
                (dict(camera_return="camera"), dict(camera_return="camera")),
                (dict(camera_return="custom"), dict(camera_return="custom")),
                (dict(image_ids=request["image_ids"][:1]), dict(order=form["order"][:1])),
                (dict(mode="dem"), dict(values=form["values"] | dict(mode="dem")))):
            with self.assertRaises(ValidationError):
                options(request | invalid)
            with self.assertRaises(ValidationError):
                drafts.save(self.store, self.task, dict(self.body, version=1, form=form | changes))

    def test_grid_overrides_are_optional_independent_and_bounded(self):
        for version, grid in enumerate(({"image": "7.5", "dem": "8"}, {"image": "", "dem": None})):
            form = self.form | {"grid": grid}
            drafts.save(self.store, self.task, dict(self.body, version=version, form=form))
            self.assertEqual(drafts.load(TaskStore(self.root), self.task)["form"], form)
        for bad in (None, [], {"dem": "8"}, {"image": 2, "dem": "5"}, {"image": "x" * 65, "dem": None},
                    {"image": "2", "dem": "5", "other": "ignored"}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                drafts.save(self.store, self.task, dict(self.body, version=2, form=self.form | {"grid": bad}))

    def test_late_raster_failure_cannot_overwrite_restorable_draft(self):
        drafts.save(self.store, self.task, self.body)
        image = self.root / "bad.tif"
        image.write_bytes(b"bad")
        ids = []
        Catalog(self.store).import_path(self.task, str(image), imported_ids=ids)
        with self.store.connection() as db:
            db.execute("UPDATE products SET metadata=json_set(metadata, '$.raster_failure.read_error',1) WHERE id=?",
                       (ids[0],))
        form = self.form | {"order": [[ids[0], 3, str(image.stat().st_mtime_ns)]],
                            "values": self.form["values"] | {"mode": "mosaic"}, "windows": []}
        with self.assertRaisesRegex(ConflictError, "异常"):
            drafts.save(self.store, self.task, dict(self.body, version=1, form=form))
        saved = drafts.load(TaskStore(self.root), self.task)
        self.assertEqual(saved["version"], 1)
        self.assertEqual(saved["form"], self.form)
        self.assertEqual(saved["invalid"], [])

    def test_follow_partition_is_saved_without_stale_edge(self):
        form = dict(self.form, follow_partition=True, tile=None)
        drafts.save(self.store, self.task, self.body | {"form": form})
        self.assertEqual(drafts.load(TaskStore(self.root), self.task)["form"], form)
        for change in ({"tile":512}, {"follow_partition":1}, {"tiling":False}, {"fixed_tile":True}):
            with self.assertRaises(ValidationError):
                drafts.save(self.store, self.task, dict(self.body, version=1, form=form | change))
        fixed=dict(self.form,fixed_tile=True,follow_partition=False)
        drafts.save(self.store,self.task,dict(self.body,version=1,form=fixed))
        self.assertEqual(drafts.load(TaskStore(self.root), self.task)["form"], fixed)

    def test_cross_task_and_concurrent_writes(self):
        other = self.store.create_task({"name": "另一个任务"})["id"]
        drafts.save(self.store, self.task, self.body)
        self.assertIsNone(drafts.load(self.store, other)["form"])
        with self.assertRaises(ConflictError):
            drafts.save(self.store, other, self.body)
        with self.assertRaises(ConflictError):
            drafts.save(self.store, self.task, self.body)
        drafts.save(self.store, self.task, dict(form=None, version=1, revision=1))
        self.assertEqual(drafts.load(self.store, self.task), {"form": None, "version": 2})
        with self.assertRaises(ConflictError):
            drafts.save(self.store, self.task, self.body | {"version": 1})
        self.assertTrue(self.image.exists())

    def test_reregistered_sidecar_requires_review(self):
        drafts.save(self.store, self.task, self.body)
        self.image.with_suffix(".img.meta.json").write_text('{"mission":"LO"}')
        Catalog(self.store).import_path(self.task, str(self.image))
        self.assertEqual(drafts.load(self.store, self.task)["invalid"], [self.image_id])

    def test_revision_changes_and_damaged_record(self):
        drafts.save(self.store, self.task, self.body)
        self.store.update_task(self.task, {"task": {"name": "新配置"}, "bounds": None, "revision": 1})
        self.assertEqual(drafts.load(self.store, self.task)["revision"], 1)
        with self.assertRaises(ConflictError):
            drafts.save(self.store, self.task, self.body | {"version": 1})
        with self.store.connection() as db:
            db.execute("UPDATE production_drafts SET form='[]'")
        self.assertTrue(drafts.load(self.store, self.task)["damaged"])
        drafts.save(self.store, self.task, dict(form=None, version=1, revision=2))

    def test_no_consents_paths_or_unbounded_payloads(self):
        for change in ({"spice": True}, {"cal": True}, {"ortho": True}, {"path": "x"},
                       {"order": self.form["order"] * 241}, {"tile": 129}, {"windows": ["a"*257]},
                       {"order": [["bad"]]}, {"values": self.form["values"] | {"command": "x"}}):
            with self.subTest(change=next(iter(change))), self.assertRaises(ValidationError):
                drafts.save(self.store, self.task, self.body | {"form": self.form | change})
