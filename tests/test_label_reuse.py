"""An archived XML may be registered only for its pinned, previously catalogued cube."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import (archive_files, download_manifest, effective_coverage, online_search,
                                  selection_apply, selection_local, transfer_worker)
from planetary_workbench.coverage_grid import Grid
from planetary_workbench.domain import ValidationError
from planetary_workbench.filechecks import inspect_reference
from planetary_workbench.labels import indexed_xml
from planetary_workbench.pds4 import Observation
from planetary_workbench.service import WorkbenchService
from test_production import shadow
from test_production_rasters import REGION
from test_pds4 import observation
from test_transfers import Body, FIXTURES


class LabelReuse(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.s=WorkbenchService(self.root/"state")
        self.addCleanup(self.s.downloads.close)
        self.t=self.s.store.create_task({"name":"补标签"})["id"]
        self.s.store.update_task(self.t,dict(revision=1,task=dict(name="补标签"),region=REGION))
        self.scene="M013049982S"
        self.cube=shadow(self.root/(self.scene+"C.cub"),self.scene+"E",raw=False)
        self.md5=hashlib.md5(self.cube.read_bytes(),usedforsecurity=False).hexdigest()
        self.xml=(observation(self.cube).replace("Raw","Calibrated").replace("a"*32,self.md5)
                  .replace(">32<",">8<").replace(">12<",">3072<").replace(">true<",">false<")
                  .replace("2023-01-03T00:00:00Z","2023-01-04T01:54:42.100350Z"))
        self.s.catalog.import_path(self.t,str(self.cube))
        self.key=self.s.catalog.references(self.t)[0]["id"]
        fixtures=json.loads((FIXTURES/"ser_shadowcam.json").read_text())
        fixtures[0]["data"][0].update(lines="8",start_time="2023-01-04 01:54:42.100350+00",
                                     stop_time="2023-01-04 01:55:05.847371+00")
        with patch.object(online_search,"fetch",return_value=(fixtures,"fixture")):
            page=self.s.searches.search(self.t,{"use_region":True,"text":"M013049982"})
        self.sid=page["id"]
        self.row=page["items"][0]
        grid=Grid(self.s.store.get_task(self.t)["region"])
        effective_coverage.save(self.s.searches,self.t,grid,self.scene,dict(status="estimated",source="fixture",sample_m=1),
                                grid.inside,None,dict(signal=grid.inside,texture=grid.inside))

    def _supplement(self):
        result=self.s.smart.run(self.t,self.sid,dict(q=self.scene))
        choice=result["plans"][0]
        self.assertEqual(choice["items"][0]["local"]["state"],"label",choice["items"])
        self.assertEqual(choice["bytes"],archive_files.MAX_LABEL)
        page=Body(self.row["source_url"],(FIXTURES/"file_links_shadowcam.html").read_bytes())
        with patch.object(download_manifest,"request",return_value=page):
            plan=self.s.smart.apply(self.t,self.sid,dict(token=result["token"],strategy="local"))
        mid=plan["manifest_id"]
        budget=plan["download_budget"]
        self.assertEqual((budget["label_only_scenes"],budget["file_count"],budget["unknown_labels"]),(1,1,1))
        self.assertFalse(budget["requires_confirmation"])
        file,=self.s.downloads.get(self.t,self.sid,mid)["files"]
        self.assertEqual(file["filename"],self.scene+"C.xml")
        manager=self.s.transfers
        with patch.object(manager,"_spawn",side_effect=lambda jid,lock:transfer_worker.execute(manager.store,jid)), \
             patch.object(download_manifest,"request",side_effect=lambda url,**kw:Body(url,self.xml.encode())):
            job=manager.start(self.t,dict(search_id=self.sid,manifest_id=mid,target_directory=str(self.root/"labels")))
        self.assertEqual(job["status"],"completed",job["error"])
        self.assertFalse(self.cube.with_suffix(".xml").exists())
        return job

    def test_supplement_then_reuse(self):
        manager=self.s.transfers
        with patch.object(selection_local,"_digest",wraps=selection_local._digest) as reads:
            job=self._supplement()
        self.assertEqual(reads.call_count,1)
        updated=selection_apply.saved(self.s,self.t)
        self.assertEqual(updated["download_budget"]["known_bytes"],len(self.xml.encode()))
        self.assertEqual(updated["pending"],[],updated["items"][0]["local"])
        self.assertEqual(manager.get(self.t,job["id"])["files"][0]["registration"],"label_linked")
        self.assertEqual(updated["input_ids"],[self.key])
        item=self.s.catalog.read_label(self.t,self.key)
        self.assertFalse(item["selected"])
        xml=indexed_xml(self.cube,item["metadata_signature"])
        self.assertTrue(xml.is_relative_to(self.root/"labels"))
        self.assertEqual(self.s.catalog.import_path(self.t,str(self.cube))["unchanged"],1)
        self.assertEqual(hashlib.md5(self.cube.read_bytes(),usedforsecurity=False).hexdigest(),self.md5)
        with self.assertRaises(ValidationError):
            Observation(xml).label(self.cube)
        moved=xml.rename(xml.with_suffix(".bak"))
        self.assertEqual(manager.get(self.t,job["id"])["files"][0]["registration"],"changed")
        self.assertEqual(inspect_reference(item,include_metadata=True)["status"],"metadata_changed")
        with self.assertRaisesRegex(ValidationError,"重新核验"):
            indexed_xml(self.cube,item["metadata_signature"])
        moved.rename(xml)
        xml.write_text(self.xml+" ")
        with self.assertRaises(ValidationError):
            self.s.catalog.read_label(self.t,self.key)

    def test_manual_retry_rejects_task_changed_while_checking_cube(self):
        with patch.object(transfer_worker,"link_stereo"):
            job=self._supplement()
        manager=self.s.transfers
        self.assertEqual(manager.get(self.t,job["id"])["files"][0]["registration"],"label_ready")
        digest=selection_local._digest
        def change(*args):
            result=digest(*args)
            self.s.store.update_task(self.t,dict(revision=2,task=dict(name="另一版"),region=REGION))
            return result
        with patch.object(selection_local,"_digest",side_effect=change),self.assertRaisesRegex(ValidationError,"未关联"):
            manager.import_images(self.t,job["id"],self.s.catalog)
        self.assertEqual(manager.get(self.t,job["id"])["files"][0]["registration"],"label_stale")
        self.assertIsNone(indexed_xml(self.cube,self.s.catalog.detail(self.t,self.key)["metadata_signature"]))
        self.assertEqual(selection_apply.saved(self.s,self.t)["pending"],[self.scene])

    def test_cancel_cube_check_and_manual_retry(self):
        with patch.object(transfer_worker,"link_stereo"):
            job=self._supplement()
        manager=self.s.transfers
        def stop():
            raise transfer_worker.Stopped("pause")
        with self.assertRaises(transfer_worker.Stopped):
            transfer_worker.link_stereo(manager.store,job,stop)
        self.assertIsNone(indexed_xml(self.cube,self.s.catalog.detail(self.t,self.key)["metadata_signature"]))
        with patch.object(selection_local,"_digest",wraps=selection_local._digest) as reads, \
             patch.object(download_manifest,"request",side_effect=AssertionError("无需再次下载")):
            outcome=manager.import_images(self.t,job["id"],self.s.catalog)
        self.assertEqual(reads.call_count,1)
        self.assertEqual(outcome["linked_labels"],1)
        self.assertEqual(manager.get(self.t,job["id"])["files"][0]["registration"],"label_linked")
        self.assertEqual(selection_apply.saved(self.s,self.t)["input_ids"],[self.key])

    def test_known_label_cost_does_not_charge_for_the_cube(self):
        label=dict(id="f"*64,role="label",filename=self.scene+"C.xml")
        with self.s.searches.connection() as db:
            self.s.downloads._save_sizes(db,self.t,self.sid,[(self.row["id"],label,
                dict(remote_status="reachable_not_verified",bytes=100))])
        self.assertEqual(self.s.downloads.cached_sizes(self.t,self.sid,[self.row["id"]]),{})
        for budget,expected in ((99,0),(100,1)):
            result=self.s.smart.run(self.t,self.sid,dict(q=self.scene,budget=budget))
            self.assertEqual(result["plans"][0]["count"],expected)
            self.assertEqual(result["plans"][0]["bytes"],100*expected)

    def test_bad_content_cannot_associate(self):
        from planetary_workbench.production_inputs import reference
        local=dict(reference(self.s.catalog.detail(self.t,self.key)),state="label")
        download=self.root/"separate"
        download.mkdir()
        xml=download/(self.scene+"C.xml")
        xml.write_text(self.xml.replace(self.md5,"f"*32))
        doc=Observation(xml)
        with self.assertRaisesRegex(ValidationError,"校验值"):
            self.s.catalog.link_downloaded_label(self.t,local,self.scene,xml,dict(file_attrs=doc.identity,sha256=doc.sha))
        self.assertIsNone(indexed_xml(self.cube,self.s.catalog.detail(self.t,self.key)["metadata_signature"]))
