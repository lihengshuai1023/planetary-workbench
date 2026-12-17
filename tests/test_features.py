import csv
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from planetary_workbench.catalog import Catalog
from planetary_workbench.domain import MOON_CRS, ValidationError, polygon
from planetary_workbench.importers import import_geojson
from planetary_workbench.service import WorkbenchService
from planetary_workbench.store import TaskStore
from planetary_workbench.workflow import ancestors, plan

TRIANGLE=[[10,-85],[20,-85],[15,-80]]
DOCUMENT={"type":"Polygon","coordinates":[TRIANGLE+[TRIANGLE[0]]]}


class PolygonTests(unittest.TestCase):
    def test_valid_ring_closure_and_explicit_coordinate_metadata(self):
        region=polygon(TRIANGLE)
        self.assertEqual(region["geometry"]["coordinates"][0][0],region["geometry"]["coordinates"][0][-1])
        self.assertEqual(region["bounds"],dict(west=10,east=20,south=-85,north=-80))
        self.assertEqual(region["coordinate_system"],MOON_CRS)

    def test_self_intersections_and_unsupported_topology_are_rejected(self):
        for vertices in [[[0,0],[1,1],[0,1],[1,0]],[[0,0],[1,0],[2,0]],
                         [[170,0],[-170,0],[170,1]],[[0,0],[1,1],[0,0]],
                         [[0,0],[1,91],[1,1]],[[0,0],[1,float("nan")],[1,1]]]:
            with self.subTest(vertices=vertices),self.assertRaises(ValidationError):polygon(vertices)

    def test_import_requires_source_crs_and_preserves_360_convention(self):
        with self.assertRaises(ValidationError):import_geojson(DOCUMENT,None)
        original={"type":"Polygon","coordinates":[[[340,-85],[350,-85],[345,-80],[340,-85]]]}
        source=MOON_CRS|{"longitude_range":[0,360]}
        region=import_geojson(original,source)
        self.assertEqual(region["source_coordinate_system"],source)
        self.assertEqual(region["geometry"]["coordinates"][0][0],[-20,-85])
        self.assertEqual(original["coordinates"][0][0],[340,-85])

    def test_earth_crs_holes_collections_and_bad_properties(self):
        bad=[DOCUMENT|{"crs":{"name":"EPSG:4326"}},DOCUMENT|{"coordinates":[TRIANGLE,TRIANGLE]},
             {"type":"FeatureCollection","features":[None]},
             {"type":"Feature","properties":[],"geometry":None},
             {"type":"FeatureCollection","features":[]}]
        for document in bad:
            with self.subTest(document=document),self.assertRaises(ValidationError):import_geojson(document,MOON_CRS)


class FeatureTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.store=TaskStore(self.root/"state");self.catalog=Catalog(self.store)
        self.task=self.store.create_task({"name":"测试任务","goal":"stereo_dem"})

    def save_polygon(self,task):
        return self.store.update_task(task["id"],{"revision":task["revision"],"task":{k:task[k] for k in ("name","goal","notes")},
            "region":{"kind":"polygon","vertices":TRIANGLE,"source":"import_geojson_explicit_crs","source_coordinate_system":MOON_CRS}})

    def test_polygon_history_and_branch_use_exact_past_configuration(self):
        saved=self.save_polygon(self.task)
        history=self.store.history(saved["id"])
        self.assertEqual([t["revision"] for t in history],[2,1])
        branch=self.store.branch(saved["id"],1,"旧配置分支")
        self.assertIsNone(branch["region"])
        self.assertEqual(branch["revision"],1)
        self.assertEqual(branch["origin"],{"task_id":saved["id"],"revision":1})
        self.assertEqual(self.save_polygon(branch)["origin"],branch["origin"])
        self.assertEqual(self.store.get_task(saved["id"]),saved)
        self.assertEqual(saved["region"]["source_coordinate_system"],MOON_CRS)
        self.assertEqual(TaskStore(self.root/"state").get_task(saved["id"]),saved)

    def test_v1_database_upgrade_preserves_existing_task(self):
        legacy=self.root/"legacy";legacy.mkdir();path=legacy/"workbench.sqlite3"
        with closing(sqlite3.connect(path)) as db,db:
            db.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY,name TEXT,goal TEXT,notes TEXT,region TEXT,revision INTEGER,created_at TEXT,updated_at TEXT)")
            db.execute("INSERT INTO tasks VALUES ('old','旧任务','catalog','',NULL,7,'time','time')")
            db.execute("PRAGMA user_version=1")
        store=TaskStore(legacy)
        self.assertEqual(store.get_task("old")["revision"],7)
        self.assertEqual([s["revision"] for s in store.history("old")],[7])
        with store.connection() as db:self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],5)

    def test_index_is_incremental_and_does_not_open_image_pixels(self):
        image=self.root/"A.IMG";image.write_bytes(b"small-image-fixture")
        original_open=Path.open
        def guarded_open(path,*args,**kwargs):
            if path.suffix.lower()==".img":raise AssertionError("影像不得被打开")
            return original_open(path,*args,**kwargs)
        with patch.object(Path,"open",guarded_open):
            first=self.catalog.import_path(self.task["id"],str(self.root))
            second=self.catalog.import_path(self.task["id"],str(self.root))
        self.assertEqual(first["added"],1);self.assertEqual(second["unchanged"],1)
        self.assertEqual(len(self.catalog.list(self.task["id"])),1)
        self.assertEqual(self.catalog.list(self.task["id"])[0]["metadata"]["checksum_status"],"not_computed")

    def test_sidecar_update_validates_footprint_and_selection_export(self):
        one=self.root/"one.tif";two=self.root/"two.IMG";one.write_bytes(b"one");two.write_bytes(b"two")
        sidecar=Path(str(one)+".meta.json")
        metadata={"product_id":"=unsafe-formula","mission":"LRO","instrument":"test", "footprint":DOCUMENT,"coordinate_system":MOON_CRS}
        sidecar.write_text(json.dumps(metadata))
        self.catalog.import_path(self.task["id"],str(self.root));items=self.catalog.list(self.task["id"])
        first=next(p for p in items if p["path"]==str(one))
        self.assertEqual(first["metadata"]["footprint_status"],"geometry_validated_source_unverified")
        self.assertNotIn("raw_metadata",first["metadata"])
        with self.store.connection() as db:
            self.assertEqual(json.loads(db.execute("SELECT metadata FROM products WHERE id=?",(first["id"],)).fetchone()[0])["raw_metadata"],metadata)
        self.catalog.select(self.task["id"],[first["id"]])
        rows=list(csv.DictReader(io.StringIO(self.catalog.export_csv(self.task["id"]).decode("utf-8-sig"))))
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]["product_id"],"'=unsafe-formula")
        sidecar.write_text(json.dumps(metadata|{"mission":"updated mission"}))
        result=self.catalog.import_path(self.task["id"],str(one))
        self.assertEqual(result["updated"],1)
        self.assertEqual(self.catalog.list(self.task["id"])[0]["metadata"]["mission"],"updated mission")
        self.assertEqual([v["selected"] for v in self.catalog.list(self.task["id"])],[True,False])

    def test_invalid_metadata_does_not_create_a_fake_verified_product(self):
        image=self.root/"bad.img";image.write_bytes(b"small")
        Path(str(image)+".meta.json").write_text('{"resolution_m": NaN}')
        report=self.catalog.import_path(self.task["id"],str(image))
        self.assertEqual(report["added"],0);self.assertTrue(report["errors"])
        self.assertEqual(self.catalog.list(self.task["id"]),[])

    def test_pagination_search_and_single_selection_preserve_other_pages(self):
        for name in ("first.img","second.img","percent%.img"):(self.root/name).write_bytes(b"small")
        self.catalog.import_path(self.task["id"],str(self.root))
        page=self.catalog.page(self.task["id"],limit=1)
        self.assertEqual(page["total"],3);self.assertEqual(len(page["items"]),1);self.assertTrue(page["has_more"])
        self.assertEqual(page["selected"],0)
        with self.assertRaises(ValidationError):self.catalog.select_all(self.task["id"],1)
        self.assertEqual(self.catalog.select_all(self.task["id"],True),{"selected":3})
        self.catalog.select_one(self.task["id"],page["items"][0]["id"],False)
        second=self.catalog.page(self.task["id"],offset=1,limit=1)
        self.assertTrue(second["items"][0]["selected"]);self.assertEqual(second["selected"],2)
        literal=self.catalog.page(self.task["id"],query="%")
        self.assertEqual(literal["matched"],1);self.assertIn("percent%",literal["items"][0]["path"])
        self.catalog.import_path(self.task["id"],str(self.root))
        self.assertEqual(self.catalog.page(self.task["id"])["selected"],2)
        self.assertEqual(self.catalog.select_all(self.task["id"],False),{"selected":0})
        self.assertFalse(any(v["selected"] for v in self.catalog.list(self.task["id"])))
        self.assertNotIn("metadata",self.catalog.references(self.task["id"])[0])

    def test_tasks_reference_same_product_without_copying_or_shared_selection(self):
        image=self.root/"same.img";image.write_bytes(b"input")
        other=self.store.create_task({"name":"另一个任务"})
        for task in (self.task,other):self.catalog.import_path(task["id"],str(image))
        first=self.catalog.list(self.task["id"])[0];second=self.catalog.list(other["id"])[0]
        self.assertEqual(first["id"],second["id"])
        self.catalog.select_all(self.task["id"],True)
        self.assertFalse(self.catalog.list(other["id"])[0]["selected"])
        self.catalog.select_all(other["id"],False)
        self.assertTrue(self.catalog.list(self.task["id"])[0]["selected"])
        self.assertEqual(list(self.root.glob("*.img")),[image])

    def test_workflow_dependency_closure_and_unimplemented_state(self):
        order=ancestors("dem")
        self.assertLess(order.index("camera_init"),order.index("bundle"))
        self.assertNotIn("dom",order)
        service=WorkbenchService(self.root/"state")
        result=service.workflow(self.task["id"],"camera_init")
        self.assertEqual([n["id"] for n in result["nodes"]],["input_audit","camera_init"])
        self.assertFalse(result["runnable"])
        self.assertTrue(all(n["blockers"] for n in result["nodes"]))
        with self.assertRaises(ValidationError):ancestors("a",{"a":("A",["b"],None),"b":("B",["a"],None)})


if __name__=="__main__":unittest.main()
