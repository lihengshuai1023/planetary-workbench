"""仅监听回环地址的本地应用接口。此版本不提供远程访问。"""

import hmac
import json
import logging
import re
import secrets
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit,parse_qs

from .domain import ConflictError, ProductionBusyError, ValidationError
from .dependencies import DependencySpaceError
from .basemap import basemap_status
from .importers import import_geojson
from .production_grid import GridLimitError
from .production_extent import MissingFootprints
from .production_rematch import RematchBaselineError
from .pair_geometry import SightRangeError
from .updates import UpdateManager
from .joint_adjustment import SurfaceChoiceError

WEB_ROOT = Path(__file__).parent / "web"
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}
STATIC.update({f"/{rel}":(rel,content_type) for rel,content_type in [
    ('input_guard.js','text/javascript; charset=utf-8'),
    ('image-picker.js','text/javascript; charset=utf-8'),
    ('search.js','text/javascript; charset=utf-8'),
    ('record-json.js','text/javascript; charset=utf-8'),
    ('camera.js','text/javascript; charset=utf-8'),
    ('files.js','text/javascript; charset=utf-8'),
    ('batch.js','text/javascript; charset=utf-8'),
    ('transfers.js','text/javascript; charset=utf-8'),
    ('locations.js','text/javascript; charset=utf-8'),
    ('workbench.js','text/javascript; charset=utf-8'),
    ('task_delete.js','text/javascript; charset=utf-8'),
    ('task_delete.css','text/css; charset=utf-8'),
    ('setup.js','text/javascript; charset=utf-8'),
    ('setup.css','text/css; charset=utf-8'),
    ('updates.js','text/javascript; charset=utf-8'),
    ('updates.css','text/css; charset=utf-8'),
    ('browser.js','text/javascript; charset=utf-8'),
    ('sensor.js','text/javascript; charset=utf-8'),
    ('sensor.css','text/css; charset=utf-8'),
    ('trials.js','text/javascript; charset=utf-8'),
    ('terrain_fusion.js','text/javascript; charset=utf-8'),
    ('height_check.js','text/javascript; charset=utf-8'),
    ('derived_tools.js','text/javascript; charset=utf-8'),
    ('dom_fusion.js','text/javascript; charset=utf-8'),
    ('production_pairs.js','text/javascript; charset=utf-8'),
    ('camera_change.js','text/javascript; charset=utf-8'),
    ('pair_survey.js','text/javascript; charset=utf-8'),
    ('pair_survey.css','text/css; charset=utf-8'),
    ('result_refresh.js','text/javascript; charset=utf-8'),
    ('result_pair_review.js','text/javascript; charset=utf-8'),
    ('result_rework.js','text/javascript; charset=utf-8'),
    ('result_issues.js','text/javascript; charset=utf-8'),
    ('result_assessment.js','text/javascript; charset=utf-8'),
    ('result_terrain.js','text/javascript; charset=utf-8'),
    ('result_delivery.js','text/javascript; charset=utf-8'),
    ('result_planar.js','text/javascript; charset=utf-8'),
    ('result_spots.js','text/javascript; charset=utf-8'),
    ('result_sources.js','text/javascript; charset=utf-8'),
    ('result_view.js','text/javascript; charset=utf-8'),
    ('result_view.css','text/css; charset=utf-8'),
    ('compute_chain.js','text/javascript; charset=utf-8'),
    ('compute.js','text/javascript; charset=utf-8'),
    ('compute.css','text/css; charset=utf-8'),
    ('timeline.js','text/javascript; charset=utf-8'),
    ('timeline.css','text/css; charset=utf-8'),
    ('production_progress.js','text/javascript; charset=utf-8'),
    ('production.js','text/javascript; charset=utf-8'),
    ('workflow_product.js','text/javascript; charset=utf-8'),
    ('workflow.js','text/javascript; charset=utf-8'),
    ('workflow.css','text/css; charset=utf-8'),
    ('production.css','text/css; charset=utf-8'),
    ('reference.js','text/javascript; charset=utf-8'),
    ('laser.js','text/javascript; charset=utf-8'),
    ('laser.css','text/css; charset=utf-8'),
    ('reference.css','text/css; charset=utf-8'),
    ('data-center.js','text/javascript; charset=utf-8'),
    ('data-center.css','text/css; charset=utf-8'),
    ('effective.js','text/javascript; charset=utf-8'),
    ('selection.js','text/javascript; charset=utf-8'),
    ('search_workspace.js','text/javascript; charset=utf-8'),
    ('partitions.js','text/javascript; charset=utf-8'),
    ('targets.js','text/javascript; charset=utf-8'),
    ('targets.css','text/css; charset=utf-8'),
    ('effective.css','text/css; charset=utf-8'),
    ('search_workspace.css','text/css; charset=utf-8'),
    ('pair_conditions.js','text/javascript; charset=utf-8'),
    ('analysis.js','text/javascript; charset=utf-8'),
    ('analysis.css','text/css; charset=utf-8'),
    ('custom.js','text/javascript; charset=utf-8'),
    ('pipeline_graph.css','text/css; charset=utf-8'),
    ('pipeline_graph.js','text/javascript; charset=utf-8'),
    ('pipelines.js','text/javascript; charset=utf-8'),
    ('pipelines.css','text/css; charset=utf-8'),
    ('pipeline_exchange.js','text/javascript; charset=utf-8'),
    ('pipeline_scope.js','text/javascript; charset=utf-8'),
    ('pipeline_exchange.css','text/css; charset=utf-8'),
    ('pipeline_fields.js','text/javascript; charset=utf-8'),
    ('pipeline_fields.css','text/css; charset=utf-8'),
    ('pipeline_inputs.js','text/javascript; charset=utf-8'),
    ('pipeline_inputs.css','text/css; charset=utf-8'),
    ('commands.js','text/javascript; charset=utf-8'),
    ('commands.css','text/css; charset=utf-8'),
    ('joint_observations.js','text/javascript; charset=utf-8'),
    ('joint_support.js','text/javascript; charset=utf-8'),
    ('control_craters.js','text/javascript; charset=utf-8'),
    ('control_bundle.js','text/javascript; charset=utf-8'),
    ('fine_review.js','text/javascript; charset=utf-8'),
    ('control_replay.js','text/javascript; charset=utf-8'),
    ('control_routes.js','text/javascript; charset=utf-8'),
    ('control_connectivity.js','text/javascript; charset=utf-8'),
    ('control_support.js','text/javascript; charset=utf-8'),
    ('control_edit.js','text/javascript; charset=utf-8'),
    ('control.js','text/javascript; charset=utf-8'),
    ('control.css','text/css; charset=utf-8'),
    ("map.js","text/javascript; charset=utf-8"),
    ("globe.js","text/javascript; charset=utf-8"),
    ("globe.css","text/css; charset=utf-8"),
    ("planetary.js","text/javascript; charset=utf-8"),
    ("planetary.css","text/css; charset=utf-8"),
    ("callisto.js","text/javascript; charset=utf-8"),
    ("callisto.css","text/css; charset=utf-8"),
    ("assets/callisto-1440.jpg","image/jpeg"),
    ("assets/callisto-mask.json","application/json"),
    ("vendor/ol.js","text/javascript; charset=utf-8"),
    ("vendor/proj4.js","text/javascript; charset=utf-8"),
    ("vendor/ol.css","text/css; charset=utf-8"),
    ("assets/moon-2025-2k.jpg","image/jpeg")]})


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, service, port=0):
        self.service = service
        self.updates = UpdateManager()
        self.browser_mode = False
        self._browser_pages = {}
        self.token = secrets.token_urlsafe(32)
        self._gate = threading.Lock()
        self._writers = 0
        self._archiving = False
        super().__init__(("127.0.0.1", port), Handler)
        self.origin = f"http://127.0.0.1:{self.server_port}"

    def browser_heartbeat(self, payload):
        """Track visits, including tabs opened by copying the same session."""
        if not isinstance(payload, dict) or payload.get("state") not in ("open", "closing"):
            raise ValidationError("无效的窗口状态")
        page = payload.get("page")
        # Older clients send only state. They share a single legacy entry.
        if set(payload) != {"state"} and (
                set(payload) != {"state", "page"} or
                not isinstance(page, str) or not re.fullmatch("[a-f0-9]{32}", page)):
            raise ValidationError("无效的窗口标识")
        with self._gate:
            now = time.monotonic()
            self._browser_pages = {key: entry for key, entry in self._browser_pages.items()
                                   if entry[1] > now}
            # A delayed ping must not reopen a page after pagehide. A new
            # visit (including pageshow from the back cache) has a new id.
            if page is not None and self._browser_pages.get(page, (False,))[0]:
                return
            closing = payload["state"] == "closing"
            self._browser_pages[page] = (closing, now + (12 if closing else 900))
            self.close_after = max(expiry for _, expiry in self._browser_pages.values())

    def server_close(self):
        if hasattr(self.service,'results'):
            self.service.results.close()
        super().server_close()

    @property
    def launch_url(self):
        return f"{self.origin}/#token={self.token}"

    def start(self):
        if hasattr(self.service,"compute"):
            self.service.compute.ensure()
            from .workflow_follow import ensure
            ensure(self.service)
        thread = threading.Thread(target=self.serve_forever, name="workbench-api", daemon=True)
        thread.start()
        return thread

    @contextmanager
    def task_write(self, *, archiving):
        # 文件可跨任务共享。避免在核实归属与移动之间，又有请求登记引用或启动作业。
        # 普通写请求可以并行，尤其是长时间检索和对应的取消操作。
        with self._gate:
            if self._archiving or (archiving and self._writers):
                raise ConflictError("正在更新任务或文件，请稍后重试")
            self._writers += 1
            self._archiving = archiving
        try:
            yield
        finally:
            with self._gate:
                self._writers -= 1
                self._archiving = False


class Handler(BaseHTTPRequestHandler):
    server_version = "PlanetaryWorkbench/0.1"

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, fmt, *args):
        # 不记录 URL、用户参数和会话令牌。
        logging.getLogger("workbench.http").debug("HTTP request completed")

    def send_payload(self, status, body, content_type="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        if self.headers.get("Host") != urlsplit(self.server.origin).netloc:
            self.send_payload(403, {"error": "不允许的主机"})
            return False
        origin = self.headers.get("Origin")
        if origin and origin != self.server.origin:
            self.send_payload(403, {"error": "不允许的来源"})
            return False
        supplied = self.headers.get("Authorization", "")
        if not hmac.compare_digest(supplied.encode(), f"Bearer {self.server.token}".encode()):
            self.send_payload(401, {"error": "会话已失效，请使用启动器重新打开"})
            return False
        return True

    @staticmethod
    def image_conditions(query):
        if "conditions" not in query:
            return {}
        try:
            fields = json.loads(query["conditions"][0])
            if not isinstance(fields, dict):
                raise ValueError()
            return fields
        except (ValueError, RecursionError):
            raise ValidationError("影像筛选条件格式无效") from None

    def read_json(self,limit=65536):
        if self.headers.get("Transfer-Encoding"):
            raise ValidationError("不支持分块请求")
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            raise ValidationError("请求必须使用 application/json")
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValidationError("无效的请求长度") from exc
        if not 0 < size <= limit:
            raise ValidationError(f"请求应为 1–{limit} 字节")
        try:
            return json.loads(self.rfile.read(size))
        except (ValueError, UnicodeError) as exc:
            raise ValidationError("无效的 JSON") from exc

    def dispatch(self):
        path = urlsplit(self.path).path
        if self.command=="GET" and path.startswith('/lunar-tiles/') and len(path.split('/'))==6:
            _,_,layer,z,y,x=path.split('/')
            try:
                data=self.server.service.tiles.tile(layer,int(z),int(y),int(x.removesuffix('.png')))
                self.send_payload(200,data,'image/png')
            except ValidationError:raise
            except ValueError:raise ValidationError("无效的瓦片坐标")
            except Exception:
                self.send_payload(503,{'error':'高清瓦片当前不可用；已缓存内容仍可浏览，请稍后重试'})
            return
        if self.command == "GET" and path in STATIC:
            filename, content_type = STATIC[path]
            if not (WEB_ROOT/filename).is_file():
                self.send_payload(404,{"error":"本地资源缺失"})
                return
            content=(WEB_ROOT / filename).read_bytes()
            if path=="/" and self.server.browser_mode:
                content=content.replace(b"</head>", b'<script defer src="/browser.js"></script></head>')
            self.send_payload(200, content, content_type)
            return
        if self.command=="GET" and path in ("/basemap-cache/2k.jpg","/basemap-cache/4k.jpg"):
            key=path.split("/")[-1][:-4]
            state=self.server.service.basemaps.status(key)
            if not state["available"] or state["metadata"]["url"]!=path:
                self.send_payload(404,{"error":"底图缓存不可用"});return
            self.send_payload(200,(self.server.service.basemaps.directory(key)/"display.jpg").read_bytes(),"image/jpeg");return
        if not self.authorized():
            return
        if self.command in ("POST", "PUT") and path.startswith("/api/tasks/"):
            parts = path.split("/")
            archiving = len(parts) == 5 and parts[4] in ("delete", "restore-deleted", "purge-deleted")
            with self.server.task_write(archiving=archiving):
                return self.dispatch_api(path)
        return self.dispatch_api(path)

    def dispatch_api(self, path):
        service = self.server.service
        if path == "/api/updates" and self.command == "GET":
            self.send_payload(200, self.server.updates.status())
            return
        if path.startswith("/api/updates/") and self.command == "POST":
            self.send_payload(200, self.server.updates.action(path.split("/", 3)[3], self.read_json(1024)))
            return
        if self.command=="POST" and path=="/api/browser" and self.server.browser_mode:
            self.server.browser_heartbeat(self.read_json())
            self.send_payload(200,{})
            return
        parts = path.split("/")
        if parts[:3] == ["", "api", "callisto"]:
            payload = self.read_json() if self.command in ("POST", "PUT") else None
            result = service.callisto.dispatch(self.command, parts[3:], payload)
            self.send_payload(200, result)
            return
        if parts[:3] == ["", "api", "tasks"] and len(parts) >= 5:
            if len(parts) == 5 and self.command == "POST" and parts[4] in ("restore-deleted", "purge-deleted"):
                op = service.task_delete.restore if parts[4] == "restore-deleted" else service.task_delete.purge
                self.send_payload(200, op(parts[3], self.read_json()))
                return
            # 各类子资源（包括旧的检索和下载地址）只对活动任务开放。
            service.store.get_task(parts[3])
        if path == "/api/deleted-tasks" and self.command == "GET":
            result = service.task_delete.history()
        elif len(parts) == 5 and parts[:3] == ["", "api", "tasks"] and self.command == "POST" and parts[4] in ("delete-preview", "delete"):
            op = service.task_delete.preview if parts[4] == "delete-preview" else service.task_delete.execute
            result = op(parts[3], self.read_json())
        elif len(parts)==6 and parts[:3]==["","api","tasks"] and parts[4]=="laser":
            if self.command=="GET" and parts[5] in ("status","history"):
                result=(service.laser.status if parts[5]=="status" else service.laser.history)(parts[3])
            elif self.command=="POST":
                result=service.laser.submit(parts[3],parts[5],self.read_json())
            else:
                raise ValidationError("请核对激光点请求")
        elif path.startswith("/api/tasks/") and path.split("/")[4:5] == ["reference-dem"]:
            from .reference_import import import_dem, list_dems
            parts = path.split("/")
            task_id, action = parts[3], parts[5:]
            if self.command == "GET" and not action:
                result = list_dems(service, task_id)
            elif self.command == "POST" and action == ["import"]:
                payload = self.read_json()
                if (not isinstance(payload, dict) or set(payload) not in ({"path"}, {"path","buffer_token"})
                        or ("buffer_token" in payload and not isinstance(payload["buffer_token"], str))):
                    raise ValidationError("请选择一个本机参考 DEM 文件")
                result = import_dem(service, task_id, payload["path"], buffer_token=payload.get("buffer_token"))
            elif self.command == "POST" and action == ["lola"]:
                from .lola_catalog import search
                task = service.store.get_task(task_id)
                if self.read_json() != {"revision":task["revision"]}:
                    raise ConflictError("任务已变更，请重新打开任务后检索 LOLA DEM")
                if not task["region"]:
                    raise ValidationError("请先绘制并保存研究区")
                result = search(task["region"])
            elif self.command == "POST" and action == ["download"]:
                result = service.lola.start(task_id, self.read_json())
            elif self.command == "GET" and action == ["download"]:
                result = service.lola.status(task_id)
            elif self.command == "POST" and action == ["stop"]:
                result = service.lola.stop(task_id, self.read_json())
            else:
                raise ValidationError("未知参考 DEM 操作")
        elif path.startswith("/api/tasks/") and path.split("/")[4:5] == ["control"]:
            parts = path.split("/")
            task_id, action = parts[3], parts[5:]
            nets = service.control
            if self.command == "GET" and not action:
                result = nets.overview(task_id)
            elif self.command == "GET" and action == ["runs"]:
                result = nets.history(task_id, issues=[])
            elif len(action)>=2 and action[1]=="readbacks":
                from . import joint_transfer_jobs as review
                run=nets._folder(task_id,action[0])
                if self.command=="GET" and len(action)==2:
                    result=review.choices(service,task_id,run)
                elif self.command=="POST" and action[2:]==["preview"]:
                    result=review.transfer.preview(nets.root,task_id,run.name,self.read_json(4096))
                elif self.command=="POST" and len(action)==2:
                    result=review.start(nets.root,task_id,run,self.read_json(4096))
                elif self.command=="POST" and len(action)==4 and action[3]=="compare":
                    result=review.compare(run,action[2],self.read_json(4096))
                elif (self.command=="POST" and len(action)==7 and action[3]=="compare"
                      and action[6] in ("A","B")):
                    result=review.compare(run,action[2],dict(baseline=action[4],token=action[5]),
                                          spatial=(service,self.read_json(4096),action[6]))
                elif (self.command=="GET" and len(action)==7 and action[3]=="compare"
                      and action[6]=="pairs.csv"):
                    data=review.compare(run,action[2],dict(baseline=action[4],token=action[5]),export=True)
                    self.send_payload(200,data,"text/csv; charset=utf-8")
                    return
                elif self.command=="POST" and len(action)==4 and action[3] in ("remeasure","remeasure-windows","remeasure-map","remeasure-nearby.csv"):
                    from . import joint_fine_report as fine
                    work=review.work_for(run,action[2])
                    args=self.read_json(4096)
                    if action[3]=="remeasure":
                        result=fine.page(work,args)
                    elif action[3]=="remeasure-nearby.csv":
                        data=fine.spatial(service,work,args,export_local=True)
                        self.send_payload(200,data,"text/csv; charset=utf-8")
                        return
                    elif action[3]=="remeasure-map":
                        result=fine.spatial(service,work,args)
                    else:
                        result=fine.windows(service,work,args)
                elif self.command=="GET" and len(action)==5 and action[4]=="remeasure.csv":
                    from . import joint_fine_report as fine
                    data=fine.export(review.work_for(run,action[2]),action[3])
                    self.send_payload(200,data,"text/csv; charset=utf-8")
                    return
                elif self.command=="POST" and len(action)==4 and action[3]=="nearby.csv":
                    data=review.support(service,review.work_for(run,action[2]),self.read_json(4096),export_local=True)
                    self.send_payload(200,data,"text/csv; charset=utf-8")
                    return
                elif self.command=="POST" and len(action)==4 and action[3]=="support":
                    result=review.support(service,review.work_for(run,action[2]),self.read_json(4096))
                elif self.command=="POST" and len(action)==4 and action[3]=="cancel" and self.read_json()=={}:
                    result=review.cancel(review.work_for(run,action[2]))
                elif self.command=="GET" and len(action)==3:
                    result=review.detail(review.work_for(run,action[2]))
                elif self.command=="GET" and len(action)==4 and action[3]=="tune.csv":
                    data=review.detail(review.work_for(run,action[2]),export=True)
                    self.send_payload(200,data,"text/csv; charset=utf-8")
                    return
                else:
                    raise ValidationError("未知的相机复核操作")
            elif len(action)>=2 and action[1]=="solutions":
                joint=service.adjustments
                run=action[0]
                if self.command=="GET" and len(action)==2:
                    result=joint.history(task_id,run)
                elif self.command=="POST" and action[2:]==["preview"]:
                    result=joint.preview(task_id,run,self.read_json())
                elif self.command=="POST" and len(action)==2:
                    result=joint.start(task_id,run,self.read_json())
                elif self.command=="POST" and len(action)==4 and action[3]=="support":
                    from . import joint_support
                    result=joint_support.inspect(joint,task_id,run,action[2],self.read_json())
                elif self.command=="POST" and len(action)==4 and action[3]=="compare":
                    result=joint.compare(task_id,run,action[2],self.read_json())
                elif self.command=="POST" and len(action)==4 and action[3]=="cancel" and self.read_json()=={}:
                    result=joint.cancel(task_id,run,action[2])
                elif self.command=="GET" and len(action)==3:
                    result=joint.detail(task_id,run,action[2])
                elif self.command=="GET" and len(action)==4:
                    self.send_payload(200,joint.export(task_id,run,*action[2:]),"text/csv; charset=utf-8")
                    return
                else:
                    raise ValidationError("未知联合平差操作")
            elif self.command == "POST" and action == ["partition"]:
                from .control_partition import suggest
                result=suggest(service,task_id,self.read_json())
            elif self.command == "POST" and action == ["crater-inputs"]:
                from .control_craters import available
                result=available(service,task_id,self.read_json())
            elif self.command == "POST" and action == ["import"]:
                result = nets.start_import(task_id,self.read_json(14*1024**2))
            elif self.command == "POST" and action == ["plan"]:
                result = nets.preview(task_id,self.read_json(14*1024**2))
            elif self.command == "POST" and not action:
                result = nets.start(task_id, self.read_json(14*1024**2))
            elif self.command == "POST" and len(action)==2 and action[1]=="retry":
                result = nets.retry(task_id, action[0],self.read_json(4096))
            elif self.command == "POST" and len(action)==2 and action[1]=="cancel" and self.read_json()=={}:
                result = nets.cancel(task_id,action[0])
            elif self.command == "POST" and len(action)==2 and action[1]=="review":
                result = nets.review(task_id,action[0],self.read_json())
            elif self.command == "POST" and len(action)==2 and action[1]=="support":
                from . import control_support
                result=control_support.inspect(nets,task_id,action[0],self.read_json(4096))
            elif self.command == "POST" and len(action)==2 and action[1]=="supplement":
                result = nets.supplement(task_id,action[0],self.read_json(128*1024))
            elif self.command == "POST" and len(action)==2 and action[1] in ("point","patch","edit","pair-windows"):
                handler = {"point":nets.inspect_point, "patch":nets.patch, "edit":nets.edit,
                           "pair-windows":nets.paired_windows}[action[1]]
                result = handler(task_id, action[0], self.read_json(256*1024))
                if action[1]=="edit" and "version" in result:
                    from .control_network import page
                    result = page(result)
            elif self.command == "POST" and len(action)==2 and action[1]=="filter":
                from .control_network import page
                result = page(nets.filter(task_id,action[0],self.read_json(2*1024**2)))
            elif self.command == "GET" and len(action)==2:
                result = nets.detail(task_id,*action)
            elif self.command == "GET" and len(action)==3:
                if action[1]=="image":
                    self.send_payload(200,nets.image(task_id,action[0],action[2]),"image/png")
                else:
                    self.send_payload(200,*nets.export(task_id,*action))
                return
            else:
                raise ValidationError("未知控制网操作")
        elif path.startswith("/api/tasks/") and path.split("/")[4:5] == ["commands"]:
            from .command_api import dispatch
            parts = path.split("/")
            if self.command=="GET" and len(parts)==8 and parts[6]=="image":
                self.send_payload(200, service.commands.image(parts[3], parts[5], parts[7]), "image/png")
                return
            read = self.read_json
            if parts[5:] == ["pipelines", "write-file"]:
                read = lambda: self.read_json(8 * 1024 * 1024)
            result = dispatch(service, parts[3], parts[5:], self.command, read)
        elif path.startswith("/api/tasks/") and path.split("/")[4:5] == ["analysis"]:
            from . import terrain_analysis
            parts = path.split("/")
            task_id, action = parts[3], parts[5:]
            if action == ["targets"] and self.command in ("GET","POST"):
                from . import production_targets as targets
                record = (targets.get(service.store,task_id) if self.command == "GET"
                          else targets.save(service.store,task_id,self.read_json()))
                result = dict(record, presets=targets.presets())
            elif action == ["camera-review"] and self.command in ("GET","POST"):
                monitor=service.smart.cameras
                result=(monitor.status(task_id) if self.command=="GET" else
                        monitor.run(task_id,self.read_json(256*1024)))
            elif action == ["camera-review-inputs"] and self.command=="POST":
                from . import pair_initial
                result=pair_initial.inspect(service,task_id,self.read_json())
            elif action == ["camera-review-map"] and self.command=="POST":
                result=service.smart.cameras.view(task_id,self.read_json())
            elif action == ["camera-review-image"] and self.command=="POST":
                result=service.smart.cameras.picture(task_id,self.read_json())
            elif action == ["camera-review-saved"] and self.command=="POST":
                result=service.smart.cameras.saved(task_id,self.read_json())
            elif action == ["camera-review-apply"] and self.command=="POST":
                result=service.smart.cameras.apply(task_id,self.read_json())
            elif action == ["smart-history"] and self.command=="GET":
                from .selection_apply import history
                result=history(service,task_id)
            elif len(action)==2 and action[0]=="smart-history" and self.command=="GET":
                from .selection_apply import saved
                if not action[1].isdecimal() or len(action[1])>18:
                    raise ValidationError("请选择有效的方案版本")
                result=saved(service,task_id,version=int(action[1]))
            elif action == ["smart-plan"] and self.command in ("GET","POST"):
                from .selection_apply import saved
                request = self.read_json() if self.command=="POST" else {}
                if request != {} and (not isinstance(request, dict) or set(request) != {"manifest_id"}
                                      or not isinstance(request["manifest_id"], str) or not request["manifest_id"]):
                    raise ValidationError("选片复核不接受替换文件")
                result=saved(service,task_id,refresh=self.command=="POST",manifest_id=request.get("manifest_id"))
            elif action == ["pairs"] and self.command == "GET":
                result = service.pairs.status(task_id)
            elif action == ["pairs"] and self.command == "POST":
                result = service.pairs.run(task_id, self.read_json())
            elif action == ["pairs","stop"] and self.command == "POST":
                result = service.pairs.stop(task_id, self.read_json())
            elif action == ["pairs","coverage"] and self.command == "POST":
                result = service.pairs.coverage(task_id, self.read_json())
            elif action == ["pairs","selection"] and self.command == "POST":
                result = service.pairs.mark(task_id, self.read_json())
            elif action == ["terrain"] and self.command == "GET":
                result = terrain_analysis.history(service,task_id)
            elif action == ["terrain"] and self.command == "POST":
                result = terrain_analysis.analyze(service,task_id,self.read_json())
            elif len(action) == 3 and action[0] == "terrain" and self.command == "GET":
                data, content_type = terrain_analysis.artifact(service,task_id,action[1],action[2])
                self.send_payload(200,data,content_type)
                return
            else:
                raise ValidationError("未知影像分析操作")
        elif path.startswith("/api/data/"):
            result = self.data_action(service, path.removeprefix("/api/data/"))
        elif path.startswith("/api/tasks/") and path.split("/")[4:5] == ["auxiliary"]:
            parts = path.split("/")
            if len(parts) == 5 and self.command == "GET":
                result = service.auxiliary.status(parts[3])
            elif len(parts) == 6 and self.command == "POST":
                result = service.auxiliary.submit(parts[3], parts[5], self.read_json())
            else:
                raise ValidationError("未知辅助数据操作")
        elif path.startswith('/api/tasks/') and path.split('/')[4:5]==['compute']:
            parts=path.split('/')
            if len(parts)==5 and self.command=='GET':
                result=service.compute.status(parts[3])
            elif len(parts)==6 and self.command=='POST':
                result=service.compute.request(parts[3],parts[5],self.read_json())
            else:
                raise ValidationError("未知计算队列操作")
        elif path.startswith('/api/tasks/') and path.split('/')[4:5]==['production']:
            parts=path.split('/')
            task_id=parts[3]
            jobs=service.production
            if len(parts)==5 and self.command=='GET':
                result=jobs.list(task_id)
                if any(row.get("auto_register", {}).get("active") for row in result["items"]):
                    from .workflow_follow import ensure
                    ensure(service)
            elif len(parts)==5 and self.command=='POST':
                result=jobs.start(task_id,self.read_json())
            elif len(parts)==6 and parts[5]=='plan' and self.command=='POST':
                result=jobs.plan(task_id,self.read_json())
            elif len(parts)==6 and parts[5]=='group-sources' and self.command=='GET':
                from . import terrain_groups
                result=terrain_groups.catalog(service,task_id)
            elif len(parts)==7 and parts[6]=='group-sources' and self.command=='GET':
                from . import terrain_groups
                result=terrain_groups.catalog(service,task_id,parts[5])
            elif len(parts)==6 and parts[5]=='tiling' and self.command=='POST':
                from .production_grid import recommend_tiles
                result=recommend_tiles(service,task_id,self.read_json(128*1024))
            elif len(parts)==6 and parts[5]=='draft' and self.command in ('GET','PUT'):
                from . import production_draft
                result=(production_draft.load(service.store,task_id) if self.command=='GET' else
                        production_draft.save(service.store,task_id,self.read_json()))
            elif len(parts)==6 and parts[5]=='inputs' and self.command=='GET':
                from .production_catalog import inputs
                result=inputs(service.store,task_id)
            elif len(parts)==6 and self.command=='GET':
                result=jobs.detail(task_id,parts[5])
            elif len(parts)==7 and parts[6]=='auto-register' and self.command=='POST':
                from .production_registration import request
                result=request(service,task_id,parts[5],self.read_json(4096))
            elif len(parts)==7 and parts[6]=='ortho-sources' and self.command=='GET':
                from . import dom_groups
                result=dom_groups.catalog(service,task_id,parts[5])
            elif len(parts)==7 and parts[6]=='weight-sources' and self.command=='GET':
                from . import terrain_prior
                service.store.get_task(task_id)
                result=terrain_prior.catalog(service.store.data_dir,task_id,parts[5])
            elif len(parts)==7 and parts[6]=='camera-change' and self.command in ('GET','POST'):
                from . import camera_change
                result=(camera_change.catalog(service,task_id,parts[5]) if self.command=='GET' else
                        camera_change.preview(service,task_id,parts[5],self.read_json(4096)))
            elif len(parts)==7 and self.command=='POST':
                if self.read_json()!={}:raise ValidationError('运行控制不接受替换参数或命令')
                result=jobs.control(task_id,parts[5],parts[6])
            elif len(parts)==8 and parts[6]=='view' and self.command=='POST':
                result=service.results.request(task_id,parts[5],parts[7],self.read_json(256*1024))
                if parts[7]=='tile':
                    self.send_payload(200,result,'image/png')
                    return
            elif len(parts)==8 and parts[7]=='sensor-quality' and self.command=='GET':
                result=jobs.quality(task_id,parts[5],parts[6])
            elif len(parts)==8 and parts[7]=='preview.png' and self.command=='GET':
                self.send_payload(200,jobs.preview(task_id,parts[5],parts[6]),'image/png')
                return
            elif len(parts)==8 and parts[7]=='register' and self.command=='POST':
                body=self.read_json()
                if body!={} and not (isinstance(body,dict) and set(body)=={"handoff"} and body["handoff"] is True):
                    raise ValidationError('只能加入本次运行的已发布成果')
                result=jobs.register(task_id,parts[5],parts[6],preserve_removals=bool(body))
            else:raise ValidationError('不支持的实算操作')
        elif path.startswith('/api/tasks/') and path.split('/')[4:5]==['downloads']:
            parts=path.split('/')
            task_id=parts[3]
            if len(parts)==5 and self.command=='POST':
                result=service.transfers.start(task_id,self.read_json(128*1024))
            elif len(parts)==5 and self.command=='GET':
                query=parse_qs(urlsplit(self.path).query)
                result=service.transfers.list(task_id,query.get('manifest_id',[None])[0],
                                              overview=query.get("overview")==["1"])
            elif len(parts)==6 and self.command=='GET':
                result=service.transfers.get(task_id,parts[5])
            elif len(parts)==7 and self.command=='POST':
                options=self.read_json()
                allowed = ({"network", "engine", "budget_confirmation"} if parts[6] in ("retry", "resume") else
                           {"network"} if parts[6] == "switch-network" else set())
                if (not isinstance(options, dict) or set(options) - allowed
                        or any(v is None for v in options.values())):
                    raise ValidationError('下载操作不接受替换路径、来源或命令')
                if parts[6]=='import':
                    result=service.transfers.import_images(task_id,parts[5],service.catalog)
                else:
                    result=service.transfers.action(task_id,parts[5],parts[6],**options)
            else:raise ValidationError('不支持的下载操作')
        elif path.startswith('/api/tasks/') and path.split('/')[4:5]==['searches']:
            parts=path.split('/');task_id=parts[3]
            if len(parts)==5 and parts[4]=='searches':
                if self.command=='POST':result=service.searches.search(task_id,self.read_json(256*1024))
                elif self.command=='GET':result=service.searches.history(task_id)
                else:raise ValidationError('不支持此检索操作')
            elif len(parts)==6 and parts[5]=='directory':
                if self.command=='GET':result=service.searches.directory(task_id)
                elif self.command=='POST':result=service.searches.directory(task_id,self.read_json())
                else:raise ValidationError('不支持此目录操作')
            elif len(parts)==6 and parts[5]=='progress':
                if self.command=='GET':
                    result=service.searches.progress(task_id)
                elif self.command=='POST':
                    payload=self.read_json()
                    if not isinstance(payload,dict) or set(payload)!={'stop'} or not isinstance(payload['stop'],str):
                        raise ValidationError('请指定要停止的检索')
                    result=service.searches.progress(task_id,payload['stop'])
                else:raise ValidationError('不支持此检索操作')
            elif len(parts) in (6,7) and parts[4]=='searches':
                search_id=parts[5];query=parse_qs(urlsplit(self.path).query)
                if self.command=='GET' and (len(parts)==6 or parts[6] in ('selection','footprints')):
                    try:offset=int(query.get('offset',['0'])[0])
                    except ValueError:raise ValidationError('无效的检索分页')
                if len(parts)==7 and parts[6]=='footprints' and self.command=='GET':
                    from . import search_footprints
                    result=search_footprints.page(service.searches,task_id,search_id,offset,query.get('key',[''])[0])
                elif len(parts)==7 and parts[6]=='selection' and self.command=='GET':
                    result=service.searches.selection(task_id,search_id,offset)
                elif len(parts)==7 and parts[6]=='selection-review' and self.command=='POST':
                    ids=self.read_json(65536)
                    if not isinstance(ids,list):
                        raise ValidationError("请指定本页已勾选影像")
                    result=service.searches.selection(task_id,search_id,subset=ids)
                elif len(parts)==7 and parts[6]=='selection' and self.command=='POST':
                    result=service.searches.select_matching(task_id,search_id,self.read_json())
                elif len(parts)==6 and self.command=='GET':
                    try:
                        minimum=float(query['min_coverage'][0]) if 'min_coverage' in query else None
                        min_effective=float(query['min_effective'][0]) if 'min_effective' in query else None
                    except ValueError:raise ValidationError('无效的最低研究区覆盖率')
                    try:
                        min_scene_rate=float(query['min_scene_rate'][0]) if 'min_scene_rate' in query else None
                    except ValueError:raise ValidationError('无效的最低整景有效成像率')
                    result=service.searches.page(task_id,search_id,offset,query.get('q',[''])[0],
                                                 query.get('relation',['all'])[0],minimum,query.get('order',['source'])[0],
                                                 query.get('product_type',[''])[0],min_effective,query.get('effective_status',['all'])[0],
                                                 self.image_conditions(query),min_scene_rate=min_scene_rate,
                                                 threshold_view=query.get('threshold_view',['matched'])[0])
                    sizes = service.downloads.cached_sizes(task_id, search_id, [v["id"] for v in result["items"]])
                    for item in result["items"]:
                        if item["id"] in sizes:
                            item["size_files"] = sizes[item["id"]]
                elif len(parts)==7 and parts[6]=='smart' and self.command=='GET':
                    result=service.smart.status(task_id,search_id)
                elif len(parts)==7 and parts[6]=='smart' and self.command=='POST':
                    result=service.smart.run(task_id,search_id,self.read_json(256*1024))
                elif len(parts)==7 and parts[6]=='smart-pair-map' and self.command=='POST':
                    result=service.smart.pair_map(task_id,search_id,self.read_json())
                elif len(parts)==7 and parts[6]=='smart-saving' and self.command in ('GET','POST'):
                    result=service.smart.saving_status(task_id,search_id,self.read_json() if self.command=='POST' else None)
                elif len(parts)==7 and parts[6]=='smart-apply' and self.command=='POST':
                    result=service.smart.apply(task_id,search_id,self.read_json())
                elif len(parts)==7 and parts[6]=='smart-plan' and self.command in ('GET','POST'):
                    from .selection_apply import saved
                    if self.command=='POST' and self.read_json()!={}:
                        raise ValidationError("选片复核不接受替换文件")
                    result=saved(service,task_id,search_id,refresh=self.command=='POST')
                elif len(parts)==7 and parts[6]=='partitions' and self.command=='POST':
                    from .effective_partitions import preview
                    result=preview(service,task_id,search_id,self.read_json(256*1024))
                elif len(parts)==7 and parts[6]=='partition-selection' and self.command=='POST':
                    from .effective_partitions import select_contributors
                    result=select_contributors(service,task_id,search_id,self.read_json(256*1024))
                elif len(parts)==7 and parts[6]=='effective' and self.command=='GET':
                    result=service.effective.status(task_id,search_id)
                elif len(parts)==7 and parts[6]=='effective' and self.command=='POST':
                    result=service.effective.request(task_id,search_id,self.read_json(256*1024))
                elif len(parts)==7 and parts[6]=='effective-projection' and self.command=='POST':
                    result=service.effective.prepare_projection(task_id,search_id,self.read_json())
                elif len(parts)==7 and parts[6]=='effective-view' and self.command=='POST':
                    result=service.effective.view(task_id,search_id,self.read_json())
                elif len(parts)==7 and parts[6]=='file-sizes' and self.command=='POST':
                    result=service.downloads.sizes(task_id,search_id,self.read_json())
                elif len(parts)==7 and parts[6]=='verify-footprints' and self.command=='POST':
                    if self.read_json()!={}:raise ValidationError('核验足迹仅使用原检索记录')
                    result=service.searches.verify_footprints(task_id,search_id)
                elif len(parts)==7 and parts[6]=='review-region' and self.command=='POST':
                    if self.read_json()!={}:raise ValidationError('轮廓检查只使用检索记录保存的研究区，不接受替换区域')
                    result=service.searches.review_region(task_id,search_id)
                elif len(parts)==7 and parts[6]=='additions' and self.command=='POST':
                    payload=self.read_json()
                    if (not isinstance(payload,dict) or set(payload)-{'expected_selection_key'} or
                            not isinstance(payload.get('expected_selection_key',''),str)):
                        raise ValidationError('新增影像只从原检索记录核对')
                    result=service.searches.select_additions(task_id,search_id,**payload)
                elif len(parts)==7 and parts[6]=='complete' and self.command=='POST':
                    if self.read_json()!={}:raise ValidationError('补全检索只使用原检索快照')
                    result=service.searches.complete(task_id,search_id)
                elif len(parts)==7 and parts[6]=='selection' and self.command=='PUT':result=service.searches.select(task_id,search_id,self.read_json())
                elif len(parts)==7 and parts[6]=='local-files' and self.command=='GET':
                    result=service.local_files.report(task_id,search_id,query.get('manifest_id',[''])[0])
                elif len(parts)==7 and parts[6]=='local-files' and self.command=='PUT':
                    result=service.local_files.bind(task_id,search_id,self.read_json(128*1024))
                elif len(parts)==7 and parts[6] in ('local-files','import-local') and self.command=='POST':
                    payload=self.read_json()
                    options={}
                    if parts[6]=='import-local' and isinstance(payload,dict) and 'expected_revision' in payload:
                        revision=payload['expected_revision']
                        if not isinstance(revision,str):
                            raise ValidationError('请核对已显示的本地关联版本')
                        options['expected_revision']=revision
                    if not isinstance(payload,dict) or set(payload)!={'manifest_id',*options}:
                        raise ValidationError('本地检查仅接受已保存的清单编号')
                    method=service.local_files.scan if parts[6]=='local-files' else service.local_files.import_images
                    result=method(task_id,search_id,payload['manifest_id'],**options)
                elif len(parts)==7 and parts[6]=='files' and self.command=='POST':
                    payload=self.read_json()
                    if not isinstance(payload,dict) or set(payload)!={'product_id'} or not isinstance(payload['product_id'],str):raise ValidationError('文件发现只接受检索结果中的产品标识')
                    result=service.downloads.catalog(task_id,search_id,payload['product_id'])
                elif len(parts)==7 and parts[6]=='batch-series' and self.command=='POST':
                    result=service.downloads.series(task_id,search_id,self.read_json())
                elif len(parts)==7 and parts[6]=='batch-files':
                    if self.command=='GET':
                        result=service.downloads.batch_preview(task_id,search_id)
                    elif self.command=='POST':
                        result=service.downloads.batch(task_id,search_id,self.read_json())
                    else:raise ValidationError('不支持此批量选择操作')
                elif len(parts)==7 and parts[6]=='clear-cart' and self.command=='POST':
                    result=service.downloads.clear_cart(task_id,search_id,self.read_json())
                elif len(parts)==7 and parts[6]=='remove-files' and self.command=='POST':
                    result=service.downloads.remove_files(task_id,search_id,self.read_json(128*1024))
                elif len(parts)==7 and parts[6]=='download-cart':
                    if self.command=='GET':result=service.downloads.cart(task_id,search_id)
                    elif self.command=='PUT':result=service.downloads.select(task_id,search_id,self.read_json())
                    else:raise ValidationError('不支持此文件选择操作')
                elif len(parts)==7 and parts[6]=='check-cart' and self.command=='POST':
                    if self.read_json()!={}:raise ValidationError('远端检查不接受自定义地址')
                    result=service.downloads.check(task_id,search_id)
                elif len(parts)==7 and parts[6]=='manifest-budget' and self.command in ('GET','POST'):
                    if self.command=='POST' and self.read_json()!={}:
                        raise ValidationError('预算核对只接受已保存清单，不接受自定义地址')
                    result=service.downloads.budget(task_id,search_id,query.get('id',[''])[0],
                                                    check=self.command=='POST')
                elif len(parts)==7 and parts[6]=='manifests':
                    if self.command=='GET':result=service.downloads.history(task_id,search_id)
                    elif self.command=='POST':result=service.downloads.create(task_id,search_id,self.read_json())
                    else:raise ValidationError('不支持此清单操作')
                elif len(parts)==7 and parts[6] in ('manifest','manifest.csv') and self.command=='GET':
                    manifest_id=query.get('id',[''])[0]
                    if parts[6]=='manifest.csv':
                        self.send_payload(200,service.downloads.export_csv(task_id,search_id,manifest_id).encode(),'text/csv; charset=utf-8');return
                    result=service.downloads.get(task_id,search_id,manifest_id)
                elif len(parts)==7 and parts[6]=='detail' and self.command=='GET':result=service.searches.detail(task_id,search_id,query.get('id',[''])[0])
                elif len(parts)==7 and parts[6]=='export.csv' and self.command=='GET':
                    key=query.get('selection_key',[None])[0]
                    self.send_payload(200,service.searches.export(task_id,search_id,expected_key=key).encode(),'text/csv; charset=utf-8');return
                else:raise ValidationError('不支持此检索操作')
            else:raise ValidationError('无效的检索接口')
        elif self.command == "GET" and path == "/api/capabilities":
            result = service.capabilities()
        elif self.command == "GET" and path == "/api/environment":
            result = service.configuration()
        elif self.command=="PUT" and path=="/api/environment/profile":
            service.dependencies.configure(self.read_json())
            result=service.configuration()
        elif self.command in ("GET","PUT") and path=="/api/environment/extensions":
            from . import extensions
            prefix=service.dependencies.report()["selected_prefix"]
            data=service.store.data_dir
            result=(extensions.report(data, prefix) if self.command=="GET" else
                    extensions.configure(data, prefix, self.read_json()))
        elif self.command=="POST" and path=="/api/environment/verify":
            if self.read_json()!={}:raise ValidationError("验证不接受自定义执行参数")
            service.dependencies.verify()
            result=service.configuration()
        elif self.command=="POST" and path=="/api/environment/plan":
            payload=self.read_json()
            if not isinstance(payload,dict) or set(payload)!={"kind"}:raise ValidationError("请只指定要补充的组件")
            result=service.dependencies.plan(payload.get("kind"))
        elif self.command=="GET" and path=="/api/environment/active":
            result=service.dependencies.active()
        elif path.startswith("/api/environment/jobs/") and len(path.split("/")) in (5,6):
            parts=path.split("/");job_id=parts[4]
            if len(parts)==5 and self.command=="GET":result=service.dependencies.job(job_id)
            elif len(parts)==6 and parts[5]=="start" and self.command=="POST":
                payload=self.read_json()
                if payload=={}:
                    result=service.dependencies.start(job_id)
                elif isinstance(payload,dict) and set(payload)=={"require_existing"} and payload["require_existing"] is True:
                    result=service.dependencies.start(job_id,require_existing=True)
                else:
                    raise ValidationError("补充操作不接受自定义命令")
            else:self.send_payload(404,{"error":"接口不存在"});return
        elif self.command == "GET" and path == "/api/basemap":
            result = basemap_status()
        elif self.command == "GET" and path == "/api/basemaps":
            result=service.basemaps.catalog()
        elif self.command=="GET" and path=="/api/lunar-tiles/config":
            result=service.tiles.config()
        elif self.command=="GET" and path=="/api/navigation":
            result=service.navigation_preferences()
        elif self.command=="PUT" and path=="/api/navigation":
            result=service.save_navigation_preferences(self.read_json(512))
        elif self.command=="GET" and path=="/api/panels/expanded":
            result=service.panel_preferences()
        elif self.command=="PUT" and path=="/api/panels/expanded":
            result=service.save_panel_preferences(self.read_json(512))
        elif self.command=="GET" and path=="/api/basemaps/preferences":
            result=service.basemaps.preferences()
        elif self.command=="PUT" and path=="/api/basemaps/preferences":
            result=service.basemaps.save_preferences(self.read_json())
        elif self.command=="POST" and path.startswith("/api/basemaps/") and len(path.split("/"))==5 and path.endswith("/prepare"):
            if self.read_json()!={}:raise ValidationError("底图准备不接受自定义地址或执行参数")
            result=service.basemaps.start(path.split("/")[3])
        elif self.command=='POST' and path in ('/api/regions/shapefile/inspect','/api/regions/shapefile/import'):
            from .shapefiles import inspect,import_shape
            payload=self.read_json(6*1024**2)
            expected={'files'} if path.endswith('/inspect') else {'files','feature_index','coordinate_system'}
            if not isinstance(payload,dict) or set(payload)!=expected:raise ValidationError('SHP 导入请求字段无效')
            result=inspect(payload['files']) if path.endswith('/inspect') else import_shape(payload['files'],payload['feature_index'],payload['coordinate_system'])
        elif self.command == "POST" and path == "/api/regions/bounds":
            from .domain import validate_region
            from .meridian_regions import search_bounds
            region = validate_region(self.read_json(1024*1024))
            if region is None:
                raise ValidationError("请提供要转换的研究区")
            result = search_bounds(region)
        elif self.command == "POST" and path == "/api/regions/import":
            payload=self.read_json(1024*1024)
            if not isinstance(payload,dict):
                raise ValidationError("导入请求必须为对象")
            result=import_geojson(payload.get("document"),payload.get("coordinate_system"))
        elif path == "/api/tasks" and self.command == "GET":
            result = service.store.list_tasks()
        elif path == "/api/tasks" and self.command == "POST":
            self.send_payload(201, service.store.create_task(self.read_json()))
            return
        elif path.startswith("/api/tasks/") and len(path.split("/")) == 5:
            _,_,_,task_id,operation=path.split("/")
            if operation=="catalog" and self.command=="GET":
                result=service.catalog.list(task_id)
            elif operation=='locations' and self.command=='GET':
                result=service.local_files.locations(task_id)
            elif operation=='locations' and self.command=='POST':
                result=service.local_files.change(task_id,self.read_json())
            elif operation=="catalog-page" and self.command=="GET":
                query=parse_qs(urlsplit(self.path).query)
                try:offset=int(query.get("offset",["0"])[0]);limit=int(query.get("limit",["100"])[0])
                except ValueError:raise ValidationError("无效的分页参数")
                result=service.catalog.page(task_id,query.get("q",[""])[0],offset,limit,self.image_conditions(query))
            elif operation=="catalog-selected" and self.command=="GET":
                result=[r["id"] for r in service.catalog.references(task_id) if r["selected"]]
            elif operation=="catalog-unlink" and self.command=="POST":
                payload=self.read_json(1048576)
                if not isinstance(payload,dict) or set(payload) not in ({"ids"},{"ids","require_selected"}):
                    raise ValidationError("请明确指定要移除的任务引用")
                result=service.catalog.unlink(task_id,payload["ids"],require_selected=payload.get("require_selected",False))
            elif operation=="catalog-match" and self.command=="POST":
                result=service.catalog.select_matching(task_id,self.read_json())
            elif operation=="footprints" and self.command=="GET":
                query=parse_qs(urlsplit(self.path).query)
                result=service.catalog.footprints(task_id,query.get("search_id",[None])[0])
            elif operation=="availability" and self.command=="POST":
                payload=self.read_json()
                if not isinstance(payload,dict):raise ValidationError("文件检查请求必须为对象")
                result=service.catalog.check(task_id,payload.get("ids"))
            elif operation=="catalog" and self.command=="POST":
                payload=self.read_json()
                if not isinstance(payload,dict):
                    raise ValidationError("导入请求必须为对象")
                result=service.catalog.import_path(task_id,payload.get("path"),payload.get("recursive",False))
            elif operation=="selection" and self.command=="PUT":
                payload=self.read_json(1048576)
                if not isinstance(payload,dict):
                    raise ValidationError("选择请求必须为对象")
                if set(payload)=={"all"}:
                    result=service.catalog.select_all(task_id,payload["all"])
                elif set(payload)=={"ids"}:
                    result=service.catalog.select(task_id,payload["ids"])
                else:raise ValidationError("请选择全任务操作或指定产品清单")
            elif operation=="selection" and self.command=="POST":
                payload=self.read_json()
                if not isinstance(payload,dict):raise ValidationError("选择请求必须为对象")
                result=service.catalog.select_one(task_id,payload.get("id"),payload.get("selected"))
            elif operation=="export.csv" and self.command=="GET":
                key=parse_qs(urlsplit(self.path).query).get("selection_key",[None])[0]
                self.send_payload(200,service.catalog.export_csv(task_id,expected_key=key),"text/csv; charset=utf-8")
                return
            elif operation in ('region.json','region.zip') and self.command=='GET':
                from .region_export import export_region
                is_json=operation=='region.json'
                task=service.store.get_task(task_id)
                expected=self.headers.get("X-Task-Revision")
                if expected is not None and expected!=str(task["revision"]):
                    raise ConflictError(f"任务已更新至版本 {task['revision']}。请重新打开任务，核对研究区后再导出。")
                data=export_region(task,'json' if is_json else 'shp')
                self.send_payload(200,data,'application/json; charset=utf-8' if is_json else 'application/zip');return
            elif operation=="history" and self.command=="GET":
                result=service.store.history(task_id)
            elif operation=="timeline" and self.command=="GET":
                from .timeline import timeline
                result=timeline(service,task_id)
            elif operation=="runs" and self.command=="GET":
                result=service.jobs.list(task_id)
            elif operation=="runs" and self.command=="POST":
                if self.read_json()!={}:
                    raise ValidationError("文件审计暂不接受命令或自定义执行参数")
                result=service.jobs.start(task_id)
            elif operation in ("branch","branch-draft") and self.command=="POST":
                payload=self.read_json()
                if not isinstance(payload,dict):
                    raise ValidationError("分支请求必须为对象")
                if operation=="branch-draft" and not isinstance(payload.get("draft"),dict):
                    raise ValidationError("缺少待另存的任务配置")
                result=service.store.branch(task_id,payload.get("revision"),payload.get("name"),
                                            draft=payload.get("draft") if operation=="branch-draft" else None)
            elif operation=="workflow-board" and self.command=="POST":
                from .workflow_board import board
                result = board(service, task_id, self.read_json())
            elif operation=="workflow-product" and self.command=="POST":
                from .workflow_product import change
                result = change(service.production, task_id, self.read_json(4096))
            elif operation=="workflow-register" and self.command=="POST":
                from .workflow_path import register
                result = register(service, task_id, self.read_json())
            elif operation=="workflow-follow" and self.command=="POST":
                from .workflow_follow import request
                result = request(service, task_id, self.read_json())
            elif operation=="workflow" and self.command=="POST":
                payload=self.read_json()
                if not isinstance(payload,dict) or payload.get("target") is not None and not isinstance(payload["target"],str):
                    raise ValidationError("无效的规划目标")
                result=service.workflow(task_id,payload.get("target"))
            else:
                self.send_payload(404,{"error":"接口不存在"})
                return
        elif path.startswith("/api/tasks/") and len(path.split("/")) in (6,7):
            parts=path.split("/")
            _,_,_,task_id,kind,run_id=parts[:6]
            if kind=="products" and len(parts)==6 and self.command=="GET":
                result=service.catalog.detail(task_id,run_id)
                self.send_payload(200,result);return
            if kind=="products" and len(parts)==7 and parts[6]=='label' and self.command=='POST':
                if self.read_json()!={}:raise ValidationError('标签读取不接受路径、命令或自定义参数')
                result=service.catalog.read_label(task_id,run_id)
                self.send_payload(200,result);return
            if kind=='products' and len(parts)==7 and parts[6]=='raster' and self.command=='POST':
                if self.read_json()!={}:raise ValidationError('栅格检查不接受路径、命令或自定义参数')
                result=service.catalog.inspect_raster(task_id,run_id,service.environment()['selected_prefix'])
                self.send_payload(200,result);return
            if kind=='products' and len(parts)==7 and parts[6] in ('camera','camera-sampling') and self.command=='POST':
                if self.read_json()!={}:raise ValidationError('相机诊断不接受命令、路径或自定义采样参数')
                result=service.catalog.camera_diagnostic(task_id,run_id,service.environment(),sampling=parts[6]=='camera-sampling')
                self.send_payload(200,result);return
            if kind=='products' and len(parts)==7 and parts[6]=='camera-versions' and self.command=='GET':
                self.send_payload(200, service.catalog.camera_versions(task_id,run_id))
                return
            if kind=='products' and len(parts)==7 and parts[6]=='camera-repair-plan' and self.command=='POST':
                if self.read_json()!={}:raise ValidationError('相机缺项计划只依据已保存诊断，不接受自定义路径或命令')
                product=service.catalog.detail(task_id,run_id)
                result=service.dependencies.plan_camera_repair(task_id,product)
                self.send_payload(200,result);return
            if kind!="runs":
                self.send_payload(404,{"error":"接口不存在"});return
            if len(parts)==6 and self.command=="GET":
                result=service.jobs.get(task_id,run_id)
            elif len(parts)==7 and parts[6]=="cancel" and self.command=="POST":
                self.read_json();result=service.jobs.cancel(task_id,run_id)
            elif len(parts)==7 and parts[6]=="log" and self.command=="GET":
                result=service.jobs.log(task_id,run_id)
            elif len(parts)==7 and parts[6]=="resume" and self.command=="POST":
                if self.read_json()!={}:raise ValidationError("恢复审计不接受自定义执行参数")
                result=service.jobs.start(task_id,resume_from=run_id)
            else:
                self.send_payload(404,{"error":"接口不存在"});return
        elif path.startswith("/api/tasks/") and len(path.split("/")) == 4:
            task_id = path.split("/")[-1]
            if self.command == "GET":
                result = service.store.get_task(task_id)
            elif self.command == "PUT":
                result = service.store.update_task(task_id, self.read_json(256*1024))
            else:
                self.send_payload(405, {"error": "不支持此操作"})
                return
        else:
            self.send_payload(404, {"error": "接口不存在"})
            return
        self.send_payload(200, result)

    def data_action(self, service, action):
        if self.command == "GET" and action == "sources":
            return service.auxiliary.sources()
        if self.command == "GET" and action == "history":
            return service.cleanup.history()
        if self.command == "GET" and action.startswith("history/"):
            return service.cleanup.history(action.removeprefix("history/"))
        if self.command != "POST":
            raise ValidationError("不支持的数据管理操作")
        payload = self.read_json(128 * 1024)
        if not isinstance(payload, dict):
            raise ValidationError("需要数据管理参数")
        if action in ("add", "remove", "import"):
            return service.auxiliary.change(action, payload)
        if action == "restore":
            return service.auxiliary.restore(payload)
        if action == "refresh" and not payload:
            return service.inventory.refresh()
        if action == "recommendations" and not payload:
            return service.cleanup.recommendations()
        if action == "page" and payload.keys() <= {
            "q", "kind", "stage", "category", "task_id", "instrument", "offset", "limit", "status",
            "include_ids", "cleanup"
        }:
            return service.inventory.page(**payload)
        operations = {"settings": service.inventory.configure, "lock": service.inventory.set_locked,
                      "duplicates": service.cleanup.duplicates, "preview": service.cleanup.preview,
                      "execute": service.cleanup.execute, "kernel-preview": service.kernel_trash.preview,
                      "kernel-move": service.kernel_trash.move, "kernel-restore": service.kernel_trash.restore,
                      "kernel-purge": service.kernel_trash.purge}
        if action not in operations:
            raise ValidationError("不支持的数据管理操作")
        return operations[action](payload)

    def handle_request(self):
        try:
            self.dispatch()
        except (ValidationError, ConflictError) as exc:
            self.close_connection = True
            payload = {"error": str(exc)}
            if isinstance(exc, ProductionBusyError):
                payload["production_busy"] = True
            if isinstance(exc, GridLimitError):
                payload["grid_issue"] = exc.issue
            if isinstance(exc, MissingFootprints):
                payload["extent_issue"] = {"can_prepare": exc.can_prepare}
            if isinstance(exc, DependencySpaceError):
                payload["space_issue"] = exc.issue
            if isinstance(exc, RematchBaselineError):
                payload["rematch_issue"] = {"baseline": True}
            if isinstance(exc, SurfaceChoiceError):
                payload["surface_sources"] = exc.sources
            if isinstance(exc, SightRangeError):
                payload["sight_issue"] = {"distance":exc.suggested}
            self.send_payload(409 if isinstance(exc, ConflictError) else 400, payload)
        except KeyError:
            self.send_payload(404, {"error": "任务不存在"})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            logging.getLogger("workbench.http").exception("Local application error")
            self.close_connection = True
            self.send_payload(500, {"error": "内部错误，请查看后台日志"})

    do_GET = handle_request
    do_POST = handle_request
    do_PUT = handle_request
