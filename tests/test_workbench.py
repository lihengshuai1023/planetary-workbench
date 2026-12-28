import http.client
import json
import math
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench.domain import ConflictError, ValidationError, rectangle
from planetary_workbench.environment import probe
from planetary_workbench.server import LocalServer
from planetary_workbench.service import WorkbenchService
from planetary_workbench.store import TaskStore


class RegionTests(unittest.TestCase):
    def test_south_pole_and_coordinate_semantics(self):
        region = rectangle(dict(west=10, east=20, south=-90, north=-80))
        self.assertEqual(region["geometry"]["coordinates"][0][0], [10, -90])
        self.assertEqual(region["coordinate_system"]["body"], "Moon")
        self.assertEqual(region["coordinate_system"]["radius_m"], 1737400)
        self.assertEqual(region["coordinate_system"]["latitude_type"], "planetocentric")

    def test_ambiguous_and_invalid_coordinates_are_rejected(self):
        base = dict(west=10, east=20, south=-90, north=-80)
        for changes in [dict(west=170, east=-170), dict(east=181), dict(west=True),
                        dict(north=math.nan), dict(north=math.inf), dict(north=-90),
                        dict(west="10"), dict(crs="EPSG:4326")]:
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                rectangle(base | changes)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = TaskStore(self.tmp.name)

    def update(self, task, **overrides):
        payload = {"revision": task["revision"], "task": {k: task[k] for k in ("name", "goal", "notes")},
                   "bounds": dict(west=10, east=20, south=-90, north=-80)}
        return self.store.update_task(task["id"], payload | overrides)

    def test_reopen_persists_task_region_and_version(self):
        task = self.store.create_task({"name": "南极研究", "goal": "stereo_dem"})
        saved = self.update(task)
        reopened = TaskStore(self.tmp.name).get_task(task["id"])
        self.assertEqual(saved, reopened)
        self.assertEqual(reopened["revision"], 2)
        self.assertEqual(reopened["region"]["bounds"]["south"], -90)
        self.assertEqual(reopened["execution_status"], "per_run")
        self.assertEqual(reopened["quality_status"], "not_evaluated")

    def test_stale_editor_cannot_overwrite_and_invalid_save_is_atomic(self):
        task = self.store.create_task({"name": "任务"})
        saved = self.update(task)
        with self.assertRaises(ConflictError):
            self.update(task)
        with self.assertRaises(ValidationError):
            self.update(saved, bounds=dict(west=1, east=1, south=-90, north=-80))
        self.assertEqual(self.store.get_task(task["id"]), saved)

    def test_remove_region_and_independent_tasks(self):
        first = self.store.create_task({"name": "一"})
        second = self.store.create_task({"name": "二"})
        saved = self.update(first)
        self.assertIsNone(self.update(saved, bounds=None)["region"])
        self.assertEqual(self.store.get_task(second["id"]), second)

    def test_bad_task_payload_and_sql_values(self):
        for payload in [[], {"name": " "}, {"name": "x", "goal": []}, {"name": "x", "run": "command"}]:
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                self.store.create_task(payload)
        task = self.store.create_task({"name": "'; DROP TABLE tasks; --"})
        self.assertEqual(self.store.get_task(task["id"])["name"], task["name"])

    def test_concurrent_save_has_one_winner(self):
        task = self.store.create_task({"name": "并行编辑"})
        barrier = threading.Barrier(2)
        results = []
        def save():
            barrier.wait()
            try:
                self.update(task)
                results.append("saved")
            except ConflictError:
                results.append("conflict")
        threads = [threading.Thread(target=save) for _ in range(2)]
        for thread in threads: thread.start()
        for thread in threads: thread.join()
        self.assertCountEqual(results, ["saved", "conflict"])

    def test_environment_is_explicit_about_unverified_capabilities(self):
        report = probe(self.tmp.name)
        self.assertEqual(report["process_audit"]["status"], "unknown")
        self.assertGreater(report["storage"]["total_bytes"], 0)
        self.assertTrue(all(t["runtime_status"]=="not_verified" for t in report["tools"]))
        self.assertNotIn("isisversion",[t["name"] for t in report["tools"]])
        self.assertEqual(sorted(p.name for p in Path(self.tmp.name).iterdir()), ["workbench.sqlite3"])

    def test_inactive_conda_tool_can_be_found_without_execution(self):
        tool_dir = Path(self.tmp.name) / "miniconda3" / "envs" / "science" / "bin"
        tool_dir.mkdir(parents=True)
        tool = tool_dir / "stereo"
        marker = Path(self.tmp.name) / "must-not-exist"
        tool.write_text(f'#!/bin/sh\ntouch "{marker}"\n')
        tool.chmod(0o755)
        with patch("planetary_workbench.environment.Path.home", return_value=Path(self.tmp.name)), \
                patch.dict(os.environ, {"ISISROOT":"", "CONDA_PREFIX":"", "PATH":""}):
            report = probe(self.tmp.name)
        stereo = next(t for t in report["tools"] if t["name"] == "stereo")
        self.assertEqual(stereo["path"], str(tool))
        self.assertEqual(stereo["status"], "found_unverified")
        self.assertFalse(marker.exists())


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.server = LocalServer(WorkbenchService(cls.tmp.name))
        cls.thread = cls.server.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.tmp.cleanup()

    def request(self, method, path, data=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        defaults = {"Authorization": f"Bearer {self.server.token}", "Content-Type": "application/json"}
        defaults.update(headers or {})
        body = raw if raw is not None else json.dumps(data).encode() if data is not None else None
        try:
            conn.request(method, path, body, defaults)
            response = conn.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            conn.close()

    def test_browser_lifetime_is_per_page_and_late_ping_does_not_reopen(self):
        server = self.server
        a, b, c = "a"*32, "b"*32, "c"*32
        def page(key, state):
            return self.request("POST", "/api/browser", {"state":state, "page":key})[0]

        self.assertNotEqual(page(a, "open"), 200)
        with patch.object(server, "browser_mode", True):
            start = time.monotonic()
            self.assertEqual(page(a, "open"), 200)
            self.assertEqual(page(b, "open"), 200)
            self.assertEqual(page(b, "closing"), 200)
            self.assertGreaterEqual(server.close_after, start + 900)
            self.assertEqual(page(a, "closing"), 200)
            last = server.close_after
            self.assertAlmostEqual(last, time.monotonic()+12, delta=2)
            self.assertEqual(page(a, "open"), 200)
            self.assertEqual(server.close_after, last)
            # A reload or back/forward restoration starts a new page lifetime.
            self.assertEqual(page(c, "open"), 200)
            self.assertGreaterEqual(server.close_after, start + 900)
            self.assertEqual(page(b, "closing"), 200)
            self.assertGreaterEqual(server.close_after, start + 900)
            self.assertEqual(page(c, "closing"), 200)
            self.assertAlmostEqual(server.close_after, time.monotonic()+12, delta=2)

    def test_browser_rejects_bad_notifications_and_accepts_previous_format(self):
        server = self.server
        with patch.object(server, "browser_mode", True):
            for payload in [None, [], "open", {"state":"hidden"}, {"state":"open","page":[]},
                            {"state":"open","page":None}, {"state":"closing","page":"XYZ"},
                            {"state":"closing","page":"x"*32}, {"state":"open","extra":True}]:
                self.assertEqual(self.request("POST", "/api/browser", payload)[0], 400, payload)
            self.assertEqual(self.request("POST", "/api/browser", {"state":"open"})[0], 200)
            self.assertEqual(self.request("POST", "/api/browser", {"state":"closing"})[0], 200)
            self.assertAlmostEqual(server.close_after, time.monotonic()+12, delta=2)

    def test_navigation_pins_are_persistent_and_limited_to_optional_modules(self):
        path = "/api/navigation"
        self.assertEqual(json.loads(self.request("GET", path)[1]), [])
        items = ["professional", "commands-panel", "commands-panel"]
        self.assertEqual(self.request("PUT", path, items)[0], 200)
        for invalid in (["input-panel"], ["other"], [1], {}):
            self.assertEqual(self.request("PUT", path, invalid)[0], 400)
        self.assertEqual(json.loads(self.request("GET", path)[1]), ["commands-panel", "professional"])
        self.assertEqual(self.request("PUT", path, [])[0], 200)

    def test_authentication_origin_and_host_checks(self):
        cases = [({"Authorization": ""}, 401), ({"Origin": "https://other.invalid"}, 403),
                 ({"Host": "attacker.invalid"}, 403)]
        for headers, expected in cases:
            with self.subTest(headers=headers):
                self.assertEqual(self.request("GET", "/api/tasks", headers=headers)[0], expected)

    def test_delete_excludes_late_writes_and_blocks_archived_subresources(self):
        task = json.loads(self.request("POST", "/api/tasks", {"name":"回收站测试"})[1])
        url = "/api/tasks/" + task["id"]
        plan = json.loads(self.request("POST", url+"/delete-preview", {})[1])
        body = {"token":plan["token"], "confirm":True, "categories":[]}
        with self.server.task_write(archiving=False):
            self.assertEqual(self.request("POST", url+"/delete", body)[0], 409)
        with self.server.task_write(archiving=True):
            self.assertEqual(self.request("PUT", url+"/selection", {"all":True})[0], 409)
        self.assertEqual(self.request("POST", url+"/delete", body)[0], 200)
        for path in ["/production", "/commands/history", "/selection", "/history"]:
            self.assertEqual(self.request("GET", url+path)[0], 404)
        self.assertEqual(self.request("PUT", url+"/selection", {"all":True})[0], 404)
        self.assertEqual(self.request("POST", url+"/restore-deleted", {"confirm":True})[0], 200)
        self.assertEqual(self.request("GET", url+"/commands/history")[0], 200)

    def test_production_session_and_fixed_operations(self):
        task = json.loads(self.request("POST", "/api/tasks", {"name": "月球影像接口"})[1])
        route = f"/api/tasks/{task['id']}/production"
        absent = "/" + "a"*32
        for path in ("", "/inputs", absent, absent+"/dem/preview.png"):
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", route+path, headers={"Authorization":""})[0], 401)
        self.assertEqual(json.loads(self.request("GET",route)[1]),{"items":[],"revision":1})
        self.assertEqual(json.loads(self.request("GET",route+"/inputs")[1]),[])
        self.assertEqual(self.request("GET",route+absent)[0],404)
        for path in ("","/plan",absent+"/resume",absent+"/dem/register",absent+"/auto-register"):
            with self.subTest(path=path):
                self.assertEqual(self.request("POST",route+path,{"path":"/tmp/raster.tif"})[0],400)
                self.assertEqual(self.request("POST",route+path,{},{"Authorization":""})[0],401)

    def test_production_inputs_only_use_verified_raster_type(self):
        service = self.server.service
        task = service.store.create_task({"name": "待处理文件"})["id"]
        folder = Path(self.tmp.name) / "processing-inputs"
        folder.mkdir()
        for name in ("unknown-dem.tif", "elevation.tif", "count.tif"):
            path = folder / name
            path.write_bytes(b"mock")
            service.catalog.import_path(task, str(path))
        with service.store.connection() as db:
            for filename, kind in (("count.tif", "count"), ("elevation.tif", "dem")):
                db.execute("UPDATE products SET metadata=json_set(metadata, '$.raster_metadata.workbench_product', ?) "
                           "WHERE path=?", (kind, str(folder / filename)))
        status, data, _ = self.request("GET", f"/api/tasks/{task}/production/inputs")
        self.assertEqual(status, 200)
        items = json.loads(data)
        self.assertEqual([item["workbench_product"] for item in items], ["count", "dem", None])
        for item in items:
            self.assertEqual(item["mtime_ns"], str(Path(item["path"]).stat().st_mtime_ns))
            self.assertFalse(item["selected"])

    def test_production_grid_feedback_targets_image_and_dem(self):
        task = json.loads(self.request("POST", "/api/tasks", {"name": "网格超限"})[1])
        route = f"/api/tasks/{task['id']}"
        region = dict(kind="polar_rectangle", pole="south", extent=[-40062, -27004, 40062, 27004])
        payload = dict(revision=1, task=dict(name=task["name"], goal="stereo_dem", notes=""), region=region)
        self.assertEqual(self.request("PUT", route, payload)[0], 200)
        with patch.object(self.server.service.dependencies, "report", return_value={"selected_prefix": "fixture"}):
            for mode, kind, params in (
                ("geometry", "image", dict(resolution_m=2)),
                ("dem", "dem", dict(resolution_m=2)),
                ("stereo_dom", "image", dict(resolution_m=2, dem_resolution_m=10)),
                ("stereo_dom", "dem", dict(resolution_m=10, dem_resolution_m=2)),
            ):
                with self.subTest(mode=mode, kind=kind):
                    data = dict(mode=mode, image_ids=["left", "right"], **params)
                    code, body, _ = self.request("POST", route + "/production/plan", data)
                    self.assertEqual(code, 400)
                    issue = json.loads(body)["grid_issue"]
                    self.assertEqual(issue["kind"], kind)
                    self.assertEqual((issue["width"], issue["height"]), (40062, 27004))
                    self.assertEqual(issue["suggestion"], dict(resolution_m=6.6, width=12140, height=8184))

    def test_create_get_update_and_reopen(self):
        code, body, _ = self.request("POST", "/api/tasks", {"name": "HTTP 任务"})
        self.assertEqual(code, 201)
        task = json.loads(body)
        payload = {"revision": 1, "task": {"name": "新名称", "goal": "dom", "notes": "记录"},
                   "bounds": {"west": 1, "east": 2, "south": -90, "north": -85}}
        code, body, _ = self.request("PUT", f"/api/tasks/{task['id']}", payload)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["revision"], 2)
        self.assertEqual(self.request("PUT", f"/api/tasks/{task['id']}", payload)[0], 409)
        code, body, _ = self.request("GET", f"/api/tasks/{task['id']}")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["name"], "新名称")

    def test_bad_json_limits_and_unknown_paths(self):
        for path in ["/api/tasks/missing", "/../../etc/passwd", "/api/tasks/missing/extra"]:
            self.assertEqual(self.request("GET", path)[0], 404)
        for raw in [b"{broken", b"x" * 65537, b"[]"]:
            self.assertEqual(self.request("POST", "/api/tasks", raw=raw)[0], 400)
        self.assertEqual(self.request("POST", "/api/tasks", raw=b"{}", headers={"Content-Type": "text/plain"})[0], 400)

    def test_served_ui_has_no_external_dependency_and_no_token(self):
        code, body, headers = self.request("GET", "/", headers={"Authorization": ""})
        self.assertEqual(code, 200)
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertNotIn(self.server.token.encode(), body)
        self.assertNotIn(b"https://", body)
        code, body, _ = self.request("GET", "/api/capabilities")
        features=json.loads(body)["features"]
        self.assertTrue(features["execution"])
        self.assertTrue(features["lunar_production"])
        self.assertFalse(features["full_workflow_execution"])

    def test_catalog_paging_audit_and_log_routes(self):
        _,body,_=self.request("POST","/api/tasks",{"name":"接口审计"})
        task_id=json.loads(body)["id"];prefix=f"/api/tasks/{task_id}"
        path=Path(self.tmp.name)/"api-fixture.img";path.write_bytes(b"temporary fixture")
        code,body,_=self.request("POST",prefix+"/catalog",{"path":str(path)})
        self.assertEqual(code,200);self.assertEqual(json.loads(body)["added"],1)
        code,body,_=self.request("GET",prefix+"/catalog-page?q=api-fixture&limit=1")
        self.assertEqual(code,200);page=json.loads(body);self.assertEqual(page["matched"],1)
        self.assertEqual(page["selected"],0)
        for invalid in ({"all":1},{"all":True,"ids":[]}):
            self.assertEqual(self.request("PUT",prefix+"/selection",invalid)[0],400)
        for state in (True,False):
            code,body,_=self.request("PUT",prefix+"/selection",{"all":state})
            self.assertEqual((code,json.loads(body)),(200,{"selected":int(state)}))
        self.assertEqual(self.request("GET",prefix+"/catalog-page?offset=bad")[0],400)
        self.assertEqual(self.request("POST",prefix+"/runs",{"command":"anything"})[0],400)
        self.assertEqual(self.request("POST",prefix+"/selection",{"id":page["items"][0]["id"],"selected":False})[0],200)
        self.assertEqual(self.request("POST",prefix+"/runs",{})[0],400)
        self.request("POST",prefix+"/selection",{"id":page["items"][0]["id"],"selected":True})
        code,body,_=self.request("POST",prefix+"/runs",{});self.assertEqual(code,200)
        run_id=json.loads(body)["id"];deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            _,body,_=self.request("GET",prefix+"/runs/"+run_id);record=json.loads(body)
            if record["status"] not in ("queued","running"):break
            time.sleep(.02)
        self.assertEqual(record["status"],"completed")
        self.assertTrue(record["output_valid"])
        self.assertEqual(self.request("GET",prefix+"/runs/"+run_id+"/log")[0],200)
        self.assertEqual(self.request("GET",prefix+"/runs")[0],200)

    def test_product_checks_and_resume_routes(self):
        _,body,_=self.request("POST","/api/tasks",{"name":"状态与恢复接口"})
        task_id=json.loads(body)["id"];prefix=f"/api/tasks/{task_id}"
        image=Path(self.tmp.name)/"detail-fixture.img";image.write_bytes(b"tiny fixture")
        self.request("POST",prefix+"/catalog",{"path":str(image)})
        _,body,_=self.request("GET",prefix+"/catalog-page");product_id=json.loads(body)["items"][0]["id"]
        self.assertEqual(self.request("PUT",prefix+"/selection",{"ids":[product_id]})[0],200)
        code,body,_=self.request("GET",prefix+"/products/"+product_id)
        self.assertEqual(code,200);self.assertEqual(json.loads(body)["availability"],"not_checked")
        self.assertEqual(self.request("POST",prefix+"/availability",{})[0],400)
        code,body,_=self.request("POST",prefix+"/availability",{"ids":[product_id]})
        self.assertEqual(code,200);self.assertEqual(json.loads(body)["results"][0]["status"],"attributes_match")
        _,body,_=self.request("POST","/api/tasks",{"name":"另一任务"});other=json.loads(body)["id"]
        self.assertEqual(self.request("GET",f"/api/tasks/{other}/products/{product_id}")[0],404)
        _,body,_=self.request("POST",prefix+"/runs",{});run_id=json.loads(body)["id"]
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            _,body,_=self.request("GET",prefix+"/runs/"+run_id)
            if json.loads(body)["status"]=="completed":break
            time.sleep(.02)
        self.assertEqual(json.loads(body)["status"],"completed")
        self.assertEqual(self.request("POST",prefix+"/runs/"+run_id+"/resume",{})[0],400)
        # 临时测试库中的中断夹具，用来验证恢复路由；正式接口不提供状态篡改能力。
        with self.server.service.store.connection() as db:db.execute("UPDATE runs SET status='interrupted' WHERE id=?",(run_id,))
        code,body,_=self.request("POST",prefix+"/runs/"+run_id+"/resume",{})
        self.assertEqual(code,200);new=json.loads(body)
        self.assertEqual(new["resumed_from"],run_id)
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            _,body,_=self.request("GET",prefix+"/runs/"+new["id"])
            if json.loads(body)["status"]=="completed":break
            time.sleep(.02)
        self.assertEqual(json.loads(body)["report"]["reused_after_recheck"],1)

    def test_expanded_panels_persist_only_known_sections(self):
        endpoint = "/api/panels/expanded"
        def read():
            code, body, _ = self.request("GET", endpoint)
            self.assertEqual(code, 200)
            return json.loads(body)
        self.assertEqual(read(), [])
        saved = ["cn-ground-more", "prod-tune"]
        self.assertEqual(self.request("PUT", endpoint, saved + saved)[0], 200)
        for bad in ({"prod-tune": True}, ["prod-tune", "other"], [{}], ["cn-start"]):
            self.assertEqual(self.request("PUT", endpoint, bad)[0], 400)
        self.assertEqual(read(), saved)
        path = Path(self.tmp.name) / "advanced-panels.json"
        path.write_text("[", encoding="utf-8")
        self.assertEqual(read(), [])
        self.assertEqual(self.request("PUT", endpoint, [])[0], 200)
        self.assertEqual(read(), [])

    def test_basemap_registry_preferences_and_preparation_boundaries(self):
        code,body,_=self.request("GET","/api/basemaps")
        self.assertEqual(code,200)
        self.assertTrue(next(item for item in json.loads(body) if item["key"]=="2k")["available"])
        preferences={"source":"none","opacity":.5,"show_grid":False}
        self.assertEqual(self.request("PUT","/api/basemaps/preferences",preferences)[0],200)
        _,body,_=self.request("GET","/api/basemaps/preferences");self.assertEqual(json.loads(body),preferences)
        self.assertEqual(self.request("POST","/api/basemaps/2k/prepare",{})[0],200)
        self.assertEqual(self.request("POST","/api/basemaps/4k/prepare",{"url":"https://unknown.invalid"})[0],400)
        self.assertEqual(self.request("POST","/api/basemaps/other/prepare",{})[0],400)
        self.assertEqual(self.request("GET","/basemap-cache/4k.jpg")[0],404)

    def test_environment_fix_routes_do_not_accept_arbitrary_commands(self):
        code,body,_=self.request('GET','/api/environment');self.assertEqual(code,200)
        report=json.loads(body);self.assertNotIn('isisversion',[tool['name'] for tool in report['tools']])
        self.assertTrue(all('runtime_status' in tool for tool in report['tools']))
        self.assertEqual(self.request('POST','/api/environment/verify',{'command':'anything'})[0],400)
        self.assertEqual(self.request('POST','/api/environment/plan',{'kind':'arbitrary-command'})[0],400)
        self.assertEqual(self.request('PUT','/api/environment/profile',{'prefix':'relative','isisdata':None})[0],400)
        self.assertEqual(self.request('GET','/api/environment/active')[0],200)

    def test_setup_failure_available_in_first_configuration_report(self):
        self.server.service.setup_error="请保留旧环境，重新检查可用空间"
        self.server.service.setup_started=True
        code,body,_=self.request("GET","/api/environment")
        self.assertEqual(code,200)
        setup=json.loads(body)["setup"]
        self.assertTrue(setup["auto_started"])
        self.assertIn("旧环境",setup["startup_issue"])
        later=json.loads(self.request("GET","/api/environment")[1])["setup"]
        self.assertNotIn("startup_issue",later)
        self.assertNotIn("auto_started",later)

    def test_confirm_setup_accepts_only_reuse_guard_or_plain_start(self):
        path="/api/environment/jobs/fixture/start"
        with patch.object(self.server.service.dependencies, "start", return_value={"accepted":True}) as start:
            for body in ({"require_existing":False},{"require_existing":1},
                         {"require_existing":True,"other":1},[],{"path":"/tmp/other"}):
                self.assertEqual(self.request("POST",path,body)[0],400)
            start.assert_not_called()
            self.assertEqual(self.request("POST",path,{"require_existing":True})[0],200)
            start.assert_called_once_with("fixture",require_existing=True)
            start.reset_mock()
            self.assertEqual(self.request("POST",path,{})[0],200)
            start.assert_called_once_with("fixture")

    def test_label_read_api_uses_only_selected_task_product_and_fixed_arguments(self):
        image=Path(self.tmp.name)/'label-test.img'
        image.write_bytes(b'PDS_VERSION_ID = PDS3\nINSTRUMENT_ID = SHADOWCAM\nTARGET_NAME = MOON\nEND\n\xff')
        _,body,_=self.request('POST','/api/tasks',{'name':'标签接口测试','goal':'catalog'})
        task=json.loads(body)
        self.assertEqual(self.request('POST',f"/api/tasks/{task['id']}/catalog",{'path':str(image)})[0],200)
        _,body,_=self.request('GET',f"/api/tasks/{task['id']}/catalog")
        product=json.loads(body)[0]
        route=f"/api/tasks/{task['id']}/products/{product['id']}/label"
        self.assertEqual(self.request('POST',route,{'path':'/etc/passwd'})[0],400)
        code,body,_=self.request('POST',route,{})
        self.assertEqual(code,200);self.assertEqual(json.loads(body)['metadata']['instrument'],'SHADOWCAM')
        self.assertEqual(self.request('POST',f"/api/tasks/{task['id']}/products/other/label",{})[0],404)

    def test_region_export_is_authenticated_and_uses_saved_region(self):
        code,body,_=self.request('POST','/api/tasks',{'name':'区域导出'})
        task=json.loads(body)
        self.assertEqual(self.request('GET',f"/api/tasks/{task['id']}/region.json")[0],400)
        self.request('PUT',f"/api/tasks/{task['id']}",{'revision':1,'task':{'name':'区域导出'},'bounds':{'west':10,'east':20,'south':-85,'north':-80}})
        route=f"/api/tasks/{task['id']}/region.json"
        self.assertEqual(self.request('GET',route,headers={'Authorization':''})[0],401)
        code,body,_=self.request('GET',route)
        self.assertEqual(code,200);self.assertEqual(json.loads(body)['properties']['coordinate_system']['body'],'Moon')

    def test_raster_inspection_route_and_reference_binding_are_scoped_to_task(self):
        from test_reference_dem import HEADER
        image=Path(self.tmp.name)/'reference-api.tif';image.write_bytes(b'header fixture')
        _,body,_=self.request('POST','/api/tasks',{'name':'DEM 接口','goal':'dom'});task=json.loads(body)
        self.request('POST',f"/api/tasks/{task['id']}/catalog",{'path':str(image)})
        _,body,_=self.request('GET',f"/api/tasks/{task['id']}/catalog");product=json.loads(body)[0]
        route=f"/api/tasks/{task['id']}/products/{product['id']}/raster"
        self.assertEqual(self.request('POST',route,{'path':'/etc/passwd'})[0],400)
        with patch.object(self.server.service, 'environment', return_value={'selected_prefix':'/fixture/gdal'}), \
                patch('planetary_workbench.raster_metadata.probe_raster',return_value=HEADER):
            code,body,_=self.request('POST',route,{})
        self.assertEqual(code,200);self.assertEqual(json.loads(body)['metadata']['raster_metadata']['width'],3)
        reference={'product_id':product['id'],'height_units':'unknown','height_reference':'unknown'}
        code,body,_=self.request('PUT',f"/api/tasks/{task['id']}",{'revision':1,'task':{'name':'DEM 接口','goal':'dom','reference_dem':reference},'region':None})
        self.assertEqual(code,200);self.assertEqual(json.loads(body)['reference_dem'],reference)

    def test_camera_diagnostic_route_is_fixed_and_records_real_failure_status(self):
        from test_labels import ISIS
        from planetary_workbench.labels import read_label
        cube=Path(self.tmp.name)/'camera-api.cub';cube.write_text(ISIS)
        _,body,_=self.request('POST','/api/tasks',{'name':'相机接口','goal':'stereo_dem'});task=json.loads(body)
        self.request('POST',f"/api/tasks/{task['id']}/catalog",{'path':str(cube)})
        _,body,_=self.request('GET',f"/api/tasks/{task['id']}/catalog");product=json.loads(body)[0]
        route=f"/api/tasks/{task['id']}/products/{product['id']}/camera"
        self.assertEqual(self.request('POST',route,{'command':'spiceinit'})[0],400)
        report={'status':'failed','error':'missing test SPICE kernel','source_label':read_label(cube)}
        with patch('planetary_workbench.camera_diagnostic.diagnose',return_value=report):code,body,_=self.request('POST',route,{})
        self.assertEqual(code,200);self.assertEqual(json.loads(body)['metadata']['camera_diagnostic']['status'],'failed')
        self.assertFalse(product['selected'])
        self.assertEqual(self.request('PUT',f"/api/tasks/{task['id']}/selection",{'ids':[product['id']]})[0],200)
        code,body,_=self.request('POST',f"/api/tasks/{task['id']}/workflow",{})
        self.assertEqual(json.loads(body)['camera_diagnostics']['failed'],1)
        repair_route=route.replace('/camera','/camera-repair-plan')
        self.assertEqual(self.request('POST',repair_route,{'group':'anything'})[0],400)
        with patch.object(self.server.service.dependencies,'plan_camera_repair',return_value={'id':'review-only'}) as planned:
            code,body,_=self.request('POST',repair_route,{})
        self.assertEqual(code,200);self.assertEqual(json.loads(body)['id'],'review-only')
        self.assertEqual(planned.call_args.args[0],task['id'])


if __name__ == "__main__":
    unittest.main()
