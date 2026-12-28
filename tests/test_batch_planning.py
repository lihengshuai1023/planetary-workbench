"""跨页选择仅使用 SER 元数据和真实官方页链接夹具。"""

import json
import urllib.error
from contextlib import contextmanager
from unittest.mock import patch

from planetary_workbench import download_manifest as planner, online_search
from planetary_workbench.domain import ConflictError, ValidationError
from test_transfers import Body, FIXTURES, RAW_NAME, TransferFixture


class BatchPlanningTests(TransferFixture):
    def setUp(self):
        super().setUp()
        self.client = self.service.downloads
        self.searches = self.service.searches
        self.select([self.search["items"][0]["id"]])
        self.links = (FIXTURES / "file_links_shadowcam.html").read_bytes()

    def select(self, ids, value=True):
        return self.searches.select(self.tid, self.sid, {"ids": ids, "selected": value})

    def batch_payload(self, **options):
        preview = self.client.batch_preview(self.tid, self.sid)
        return {
            "variant": "raw",
            "include_labels": True,
            "offset": 0,
            "count": len(preview["ids"]),
            "expected_revision": self.cart()["revision"],
            "selection_sha256": preview["selection_sha256"],
        } | options

    def batch(self, payload):
        return self.client.batch(self.tid, self.sid, payload)

    def cart(self):
        return self.client.cart(self.tid, self.sid)

    def respond(self, url, **kwargs):
        return Body(url, self.links)

    def test_split_isolated_resume_selection_and_receipts(self):
        fixture=json.loads((FIXTURES/"ser_shadowcam.json").read_text())
        row=fixture[0]["data"][0]
        fixture[0].update(total_count=3,data=[
            dict(row,identifier=f"M{i:09d}SE",url=f"/mds/shadowcam_published/{i}") for i in range(3)])
        with patch.object(online_search,"fetch",return_value=(fixture,"fixture")):
            page=self.searches.search(self.tid,{"use_region":False,"text":"M"})
        self.sid=page["id"]
        self.select([item["id"] for item in page["items"]])
        before=self.cart()
        spec=dict(selection_sha256=self.batch_payload()["selection_sha256"],variant="raw",include_labels=True,size=2)
        def call(position):
            return self.client.series(self.tid,self.sid,dict(spec,position=position))
        def reply(url,**kw):
            i=int(url.split("/")[-1])
            return Body(url,self.links.replace(b"M013049982",f"M{i:09d}".encode()))
        with patch.object(planner,"request",side_effect=reply) as reader,patch.object(planner,"BATCH_SIZE",1):
            self.assertEqual(call(-1)["position"],0)
            self.assertIsNone(call(0)["receipt"])
            self.assertEqual(call(-1)["position"],1)
            self.assertEqual(self.client.batch_preview(self.tid,self.sid)["series"],
                             [dict(variant="raw",size=2,include_labels=True,position=1)])
            with self.assertRaises(ConflictError):call(0)
            self.assertEqual(call(1)["receipt"]["files"],4)
            self.assertEqual(call(2)["receipt"]["files"],2)
            self.assertEqual(reader.call_count,3)
            parts=call(-1)["receipts"]
            self.assertEqual([p["number"] for p in parts],[1,2])
            self.assertEqual([p["part"] for p in self.client.history(self.tid,self.sid)],[2,1])
            # Reopen an early checkpoint which kept all receipts in one field.
            with self.searches.connection() as db:
                db.execute("DELETE FROM download_series_parts WHERE search_id=?",(self.sid,))
                db.execute("UPDATE download_series SET receipts=? WHERE search_id=?",(json.dumps(parts),self.sid))
            reopened=planner.DownloadPlanning(self.searches)
            try:
                snapshot=reopened.series(self.tid,self.sid,dict(spec,position=-1))
                self.assertEqual(snapshot["receipts"],parts)
                self.assertEqual(snapshot["position"],3)
            finally:
                reopened.close()
            self.assertEqual(before,self.cart())
            self.select([page["items"][0]["id"]],False)
            self.assertNotIn("series",self.client.batch_preview(self.tid,self.sid))
            with self.assertRaises(ConflictError):call(-1)
            self.assertEqual(reader.call_count,3)

    def test_isolate_incomplete_chunk_and_continue(self):
        fixture=json.loads((FIXTURES/"ser_shadowcam.json").read_text())
        row=fixture[0]["data"][0]
        fixture[0].update(total_count=2,data=[
            dict(row,identifier=f"M{i:09d}SE",url=f"/mds/shadowcam_published/{i}") for i in range(2)])
        with patch.object(online_search,"fetch",return_value=(fixture,"fixture")):
            page=self.searches.search(self.tid,{"use_region":False,"text":"M"})
        self.sid=page["id"]
        self.select([item["id"] for item in page["items"]])
        spec=dict(selection_sha256=self.batch_payload()["selection_sha256"],variant="raw",
                  include_labels=True,size=2,isolate=True)
        def call(position):
            return self.client.series(self.tid,self.sid,dict(spec,position=position))
        with patch.object(planner,"BATCH_SIZE",1):
            with patch.object(self.client,"_discover",side_effect=ValidationError("需核对产品")):
                self.assertEqual(call(0)["position"],1)
            with patch.object(planner,"request",side_effect=lambda url,**kw:
                              Body(url,self.links.replace(b"M013049982",b"M000000001"))):
                receipt=call(1)["receipt"]
            self.assertEqual(receipt["skipped"],1)
            self.assertEqual(receipt["files"],2)
            self.assertEqual(call(-1)["receipts"],[receipt])
            self.assertEqual(self.client.batch_preview(self.tid,self.sid)["series"][0]["isolate"],True)
            self.assertEqual(len(self.client.history(self.tid,self.sid)),1)

    def test_isolate_empty_series_receipt_without_saving_empty_document(self):
        spec=dict(selection_sha256=self.batch_payload()["selection_sha256"],variant="raw",
                  include_labels=True,position=0,size=1)
        def call(**kw):
            return self.client.series(self.tid,self.sid,spec|kw)
        before=self.cart()
        with patch.object(self.client,"_discover",side_effect=ValidationError("缺少产品")):
            self.assertTrue(call()["stopped"])
            receipt=call(isolate=True)["receipt"]
            self.assertIsNone(receipt["id"])
            self.assertEqual(receipt["issues"][0]["index"],1)
            self.assertEqual(call(isolate=True,position=-1)["receipts"],[receipt])
            self.assertEqual(call(position=-1)["position"],0)
            self.assertEqual(before,self.cart())
            self.assertEqual(self.client.history(self.tid,self.sid),[])

    def test_series_preserves_other_pending_files_and_rejects_oversize(self):
        self.plan(("M013049982SE_hist.csv",))
        before=self.cart()
        spec=dict(selection_sha256=self.batch_payload()["selection_sha256"],variant="raw",include_labels=True,position=0)
        with patch.object(planner,"request",side_effect=AssertionError("禁止联网")):
            with self.assertRaises(ValidationError):
                self.client.series(self.tid,self.sid,dict(spec,size=501))
            r=self.client.series(self.tid,self.sid,dict(spec,size=1))
            part=self.client.get(self.tid,self.sid,r["receipt"]["id"])
            self.assertEqual(part["file_count"],2)
            self.assertFalse(any(f["filename"].endswith(".csv") for f in part["files"]))
            self.assertEqual(before,self.cart())

    def test_edr_only_search_keeps_calibrated_single_and_batch_download(self):
        from test_search_batches import Portal
        portal = Portal(json.loads((FIXTURES / "ser_lroc.json").read_text())[0]["data"])
        with patch.object(online_search, "fetch", side_effect=portal):
            page = self.searches.search(self.tid, dict(source="lroc_nac", use_region=False, text="m117027072rc.img"))
        self.assertEqual(len(portal.queries), 1)
        self.assertEqual(portal.queries[0]["common-tsvector-text_search"], "M117027072RE")
        self.assertEqual(portal.queries[0]["luna_lroc_pds_nac_edrcdr-selectval-edr_cdr_indicator"], "EDR")
        self.assertEqual((page["received"],page["total_loaded"]), (1,1))
        self.sid = page["id"]
        item, = page["items"]
        self.assertEqual(item["product_ids"], ["M117027072RE"])
        self.assertEqual(item["size_estimates"], {"raw":132231168,"calibrated":264462336})
        self.assertEqual(self.searches.page(self.tid,self.sid,q="M117027072RC")["matched"],1)
        self.assertEqual(self.searches.page(self.tid,self.sid,q="M117027072LC")["matched"],0)
        self.select([item["id"]])
        self.links = (FIXTURES / "file_links_lroc.html").read_bytes()
        with patch.object(planner, "request", side_effect=self.respond):
            single = self.client.catalog(self.tid, self.sid, item["id"])
            self.assertEqual([v["filename"] for v in single["files"] if v["role"] in ("raw","calibrated")],
                             ["M117027072RE.IMG","M117027072RC.IMG"])
            self.batch(self.batch_payload(variant="calibrated"))
        chosen, = self.cart()["files"]
        self.assertEqual(chosen["filename"], "M117027072RC.IMG")
        self.assertIn("LRO-L-LROC-3-CDR",chosen["url"])
        self.assertEqual(chosen["estimated_bytes"], 264462336)
        self.assertIsNone(chosen["bytes"])

    def test_exact_main_files_and_labels_retain_manual_selections_and_old_snapshot(self):
        self.plan(("M013049982SE_hist.csv",))
        with patch.object(planner, "request", side_effect=AssertionError("已有经核对的来源快照")):
            for variant, filename in [
                ("raw", RAW_NAME),
                ("calibrated", "M013049982SC.cub"),
                ("map_projected", "M013049982S_map_raw.tif"),
                ("browse", "M013049982SC_browse.png"),
            ]:
                result = self.batch(self.batch_payload(variant=variant))
                self.assertEqual(result["results"][0]["filename"], filename)
                self.assertEqual(result["results"][0]["added"], 2)
                repeated = self.batch(self.batch_payload(variant=variant))
                self.assertEqual(repeated["revision"], result["revision"])
                self.assertEqual(repeated["results"][0]["added"], 0)
        cart = self.cart()
        self.assertEqual(cart["file_count"], 9)
        with self.assertRaises(ConflictError):
            self.client.clear_cart(self.tid, self.sid, {"expected_revision": 1})
        cleared = self.client.clear_cart(self.tid, self.sid, {"expected_revision": cart["revision"]})
        self.assertEqual(cleared["file_count"], 0)
        self.assertGreater(cleared["revision"], cart["revision"])
        self.assertEqual(self.client.get(self.tid, self.sid, self.manifest["id"]), self.manifest)
        self.assertEqual(self.searches.page(self.tid, self.sid)["selected_count"], 1)

    def test_lroc_same_camera_source_pages_deduplicate_keep_provenance_and_skip_missing(self):
        fixture = json.loads((FIXTURES / "ser_lroc.json").read_text())
        with patch.object(online_search, "fetch", return_value=(fixture, "fixture")):
            page = self.searches.search(
                self.tid, {"source": "lroc_nac", "use_region": False, "text": "M117027072"}
            )
        self.sid = page["id"]
        self.select([item["id"] for item in page["items"]])
        self.links = (FIXTURES / "file_links_lroc.html").read_bytes()
        self.assertEqual([row['scene_id'] for row in page['items']], ['M117027072R', 'M117027072L'])
        with patch.object(planner, "request", side_effect=self.respond) as request:
            result = self.batch(self.batch_payload(variant="calibrated"))
        self.assertEqual(request.call_count, 2)
        self.assertEqual(sum("error" in r for r in result["results"]), 1)
        self.assertEqual(len(result["results"]), 2)
        self.assertFalse(result["results"][-1]["label_listed"])
        cart = self.cart()
        self.assertEqual(cart["file_count"], 1)
        self.assertEqual(cart["files"][0]["filename"], "M117027072RC.IMG")
        self.assertEqual(len(cart["files"][0]["origins"]), 1)
        self.assertIn(cart["files"][0]["origins"][0]["product_id"], {row['id'] for row in page['items']})

    def test_cross_page_subset_and_throttling_preserve_earlier_products(self):
        fixture = json.loads((FIXTURES / "ser_shadowcam.json").read_text())
        row = fixture[0]["data"][0]
        fixture[0].update(
            total_count=53,
            data=[
                dict(row, identifier=f"M{i:09d}SE", url=f"/mds/shadowcam_published/{i}") for i in range(53)
            ],
        )
        with patch.object(online_search, "fetch", return_value=(fixture, "fixture")):
            page = self.searches.search(self.tid, {"use_region": False, "text": "M"})
        self.sid = page["id"]
        for found in (page, self.searches.page(self.tid, self.sid, 50)):
            self.select([item["id"] for item in found["items"]])

        def limited(url, **kw):
            number = int(url.rsplit("/", 1)[1])
            if number == 51:
                raise urllib.error.HTTPError(url, 429, "rate limit", {}, None)
            return Body(url, self.links.replace(b"M013049982", f"M{number:09d}".encode()))

        with patch.object(planner, "request", side_effect=limited) as request:
            result = self.batch(self.batch_payload(offset=49, count=4, include_labels=False))
        self.assertEqual(request.call_count, 3)
        self.assertIn("429", result["stopped"])
        self.assertEqual(self.cart()["file_count"], 2)
        self.assertEqual(
            [v["filename"] for v in result["results"]], ["M000000049SE.cub", "M000000050SE.cub"]
        )

    def test_snapshot_and_revision_checked_both_before_and_after_page_request(self):
        payload = self.batch_payload()

        def deselect(url, **kwargs):
            self.select([self.search["items"][0]["id"]], False)
            return self.respond(url)

        with patch.object(planner, "request", side_effect=deselect) as request:
            for _ in range(2):
                with self.assertRaises(ConflictError):
                    self.batch(payload)
            self.assertEqual(request.call_count, 1)
        self.assertFalse(self.cart()["files"])
        with self.searches.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM file_catalogs").fetchone()[0], 0)
        self.select([self.search["items"][0]["id"]])

        def select_manual(url, **kw):
            self.plan(("M013049982SE_hist.csv",))
            return self.respond(url)

        with patch.object(planner, "request", side_effect=select_manual):
            with self.assertRaises(ConflictError):
                self.batch(payload)
        self.assertEqual(self.cart()["files"][0]["filename"], "M013049982SE_hist.csv")

    def test_invalid_arguments_and_cross_task_rejected_before_fetch(self):
        payload = self.batch_payload()
        other = self.service.store.create_task({"name": "other"})["id"]
        with patch.object(planner, "request", side_effect=AssertionError("不应联网")):
            for invalid in [
                {"offset": 1},
                {"offset": -1},
                {"count": 0},
                {"count": True},
                {"count": 6},
                {"variant": "url"},
                {"variant": []},
                {"url": "x"},
                {"include_labels": 1},
            ]:
                with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                    self.batch(payload | invalid)
            with self.assertRaises(KeyError):
                self.client.batch(other, self.sid, payload)
            with self.assertRaises(KeyError):
                self.client.batch_preview(other, self.sid)
            with self.client.batch_lock, self.assertRaises(ConflictError):
                self.batch(payload)

    def test_single_receipt_returns_committed_choice_even_if_second_window_changes_it(self):
        with patch.object(planner,"request",side_effect=self.respond):
            catalog=self.client.catalog(self.tid,self.sid,self.search["items"][0]["id"])
        ids={f["filename"]:f["id"] for f in catalog["files"]}
        request=dict(catalog_id=catalog["id"],expected_revision=0,file_ids=[ids[RAW_NAME]],include_labels=False)
        connection=self.searches.connection
        swapped=False
        @contextmanager
        def after_commit():
            nonlocal swapped
            with connection() as db:
                yield db
                changed=db.total_changes
            if changed and not swapped:
                swapped=True
                self.client.select(self.tid,self.sid,request|dict(expected_revision=1,file_ids=[ids["M013049982SC.cub"]]))
        with patch.object(self.searches,"connection",after_commit):
            committed=self.client.select(self.tid,self.sid,request)
        self.assertEqual((committed["revision"],committed["files"][0]["filename"]),(1,RAW_NAME))
        current=self.cart()
        self.assertEqual((current["revision"],current["files"][0]["filename"]),(2,"M013049982SC.cub"))
        with self.assertRaises(ConflictError):
            self.client.create(self.tid,self.sid,dict(target_directory="",expected_revision=committed["revision"]))

    def test_final_save_checks_selection_and_cart_in_the_same_write(self):
        before=self.batch_payload()
        with patch.object(planner,"request",side_effect=self.respond):
            revision=self.batch(before)["revision"]
        request=dict(target_directory="",expected_revision=revision,selection_sha256=before["selection_sha256"])
        self.select([self.search["items"][0]["id"]],False)
        with self.assertRaisesRegex(ConflictError,"勾选"):
            self.client.create(self.tid,self.sid,request)
        self.assertEqual(self.client.history(self.tid,self.sid),[])
        self.assertEqual(self.cart()["file_count"],2)
        with self.assertRaises(ValidationError):
            self.client.create(self.tid,self.sid,request|{"selection_sha256":None})
        # 手动打开待选列表核对后，仍可保存已加入的产品。
        del request["selection_sha256"]
        saved=self.client.create(self.tid,self.sid,request)
        assemble=self.client._document
        def changed(*args):
            result=assemble(*args)
            self.client.clear_cart(self.tid,self.sid,dict(expected_revision=revision))
            return result
        with patch.object(self.client,"_document",side_effect=changed), self.assertRaisesRegex(ConflictError,"待选"):
            self.client.create(self.tid,self.sid,request)
        self.assertEqual([r["id"] for r in self.client.history(self.tid,self.sid)],[saved["id"]])

    def test_multiple_product_records_count_distinct_urls_and_preserve_each_origin(self):
        data=json.loads((FIXTURES/"ser_shadowcam.json").read_text())
        row=data[0]["data"][0]
        data[0].update(data=[row,dict(row,identifier="M013049982SC")],total_count=2)
        nac=json.loads((FIXTURES/"ser_lroc.json").read_text())
        with patch.object(online_search,"fetch",side_effect=[(data,"a"),(nac,"b")]):
            result=self.searches.search(self.tid,dict(source="combined",text="M",use_region=False))
        self.sid=result["id"]
        ids=[v["id"] for v in result["items"] if v["instrument"]=="ShadowCam"]
        self.select(ids)
        preview=self.client.batch_preview(self.tid,self.sid)
        self.assertTrue(preview["shadowcam_only"])
        with patch.object(planner,"request",side_effect=self.respond):
            reply=self.batch(self.batch_payload())
        self.assertEqual([v["added"] for v in reply["results"]],[2,0])
        cart=self.cart()
        self.assertEqual(cart["file_count"],2)
        for item in cart["files"]:
            self.assertEqual({v["product_id"] for v in item["origins"]},set(ids))
        self.select([v["id"] for v in result["items"] if v["instrument"]=="LROC NAC"])
        self.assertFalse(self.client.batch_preview(self.tid,self.sid)["shadowcam_only"])
