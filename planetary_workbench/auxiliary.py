"""辅助数据准备。计划只保留在服务端，下载完成且核验通过才切换工作台配置。"""
import filecmp
import os
import shutil
import subprocess
import tempfile
import threading
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .archive_files import attrs
from .auditstate import atomic_json, fingerprint
from .auxiliary_files import FilePlan, MAX_FILE, VALID, camera_needed, check_relative, nac_settings
from .dependencies import child_environment
from .data_inventory import reserve_auxiliary
from .domain import ConflictError, ValidationError
from .environment import small_json
from .isis_download import rclone_base
from .production import directory, locked, read_status, snapshot_for
from .production_inputs import check_source, describe_camera, reference
from .store import now

MISSIONS = ("base", "kplo", "lro")
MAP = ".workbench-scene-kernels.json"
MANIFEST = ".workbench-files.json"


class _ProductionBusy(BlockingIOError):
    """未取得生产锁，尚未开始准备任何文件。"""


class AuxiliaryStopped(Exception):
    """用户主动停止。仅保留已验证文件和可续传的分段。"""


def _absolute(path):
    if not isinstance(path, str) or not Path(path).is_absolute() or "\x00" in path:
        raise ValidationError("请输入本机的绝对路径")
    return Path(path).resolve()


def _root(directory_path):
    path = _absolute(directory_path)
    if path.name in MISSIONS and ((path / "kernels").is_dir() or (path / "calibration").is_dir()):
        path = path.parent
    if not any((path / k / part).is_dir() for k in MISSIONS for part in ("kernels", "calibration")):
        raise ValidationError("目录中未发现 base、lro 或 kplo 下的 kernels 或 calibration")
    return path


def _target(root, group, relative):
    path = directory(root, group, True)
    for component in Path(check_relative(relative)).parts[:-1]:
        path = directory(path, component, True)
    target = path / Path(relative).name
    if target.is_symlink() or target.exists():
        raise ValidationError("目标文件已存在，请重新检查，未覆盖 " + relative)
    return target


def _publish(source, target, size):
    if source.is_symlink() or not source.is_file() or source.stat().st_size != size:
        raise ValidationError("文件长度不符，未发布 " + target.name)
    os.link(source, target, follow_symlinks=False)


def _import_relative(payload, resolved):
    value = payload.get("relative_path")
    if not value:
        # Prefer the selected name even if it is a link into another collection.
        value = next((suffix for path in (Path(payload["path"]), resolved) for depth in (4, 3)
                      if VALID.fullmatch(suffix := "/".join(path.parts[-depth:]))), "")
    if isinstance(value, str):
        if value != value.strip():
            raise ValidationError("ISISDATA 内相对路径首尾不能有空白，请核对目标路径")
        folder, sep, name = value.rpartition("/")
        value = folder.lower() + sep + name  # ISISDATA directories have fixed names, file names are case sensitive.
    return check_relative(value)


def _copy(root, path, relative):
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_FILE:
        raise ValidationError("请选择非空辅助文件，单文件不超过 8 GiB")
    target = _target(root, "imports", relative)
    original = attrs(path.stat())
    with tempfile.TemporaryDirectory(dir=root) as temp:
        part = Path(temp) / "source"
        shutil.copyfile(path, part)
        if attrs(path.stat()) != original:
            raise ValidationError("导入期间原文件已变化")
        _publish(part, target, original[2])
    return str(target)


def _download(root, prefix, item):
    relative = check_relative(item["relative_path"])
    target = _target(root, "cache", relative)
    reserve_auxiliary(root.parent, item["size"])
    mission, name = relative.split("/", 1)
    with tempfile.TemporaryDirectory(dir=root) as temp:
        part = Path(temp) / "source"
        args = rclone_base(prefix, mission) + ["copyto", mission + ":" + name, str(part)]
        try:
            subprocess.run(args, cwd=temp, env=child_environment(prefix), check=True,
                           capture_output=True, timeout=1800)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValidationError("ISIS 文件下载失败，请重新检查并重试 " + name) from exc
        _publish(part, target, item["size"])
    return target


def _overlay(old, new, paths):
    """在新目录逐层合并差异，绝不通过旧目录的软链接写入。"""
    tree = {}
    for relative, source in paths.items():
        parts = Path(check_relative(relative)).parts
        branch = tree
        for name in parts[:-1]:
            branch = branch.setdefault(name, {})
        branch[parts[-1]] = source

    def expand(current, dest, branch):
        if current and current.is_dir():
            for entry in current.iterdir():
                if entry.name in branch or entry.name in (MAP, MANIFEST) or entry.name.startswith("."):
                    continue
                actual = entry.resolve()
                if dest == new and new.is_relative_to(actual):
                    continue
                (dest / entry.name).symlink_to(actual, target_is_directory=entry.is_dir())
        for name, item in branch.items():
            if isinstance(item, dict):
                (dest / name).mkdir()
                expand(current / name if current else None, dest / name, item)
            else:
                (dest / name).symlink_to(item.resolve(strict=True))
    expand(old, new, tree)


class Auxiliary:
    def __init__(self, service):
        self.service = service
        self.base = service.store.data_dir
        self.root = self.base / "auxiliary"
        self.guard = threading.Lock()
        self.jobs = {}

    @contextmanager
    def _exclusive(self):
        try:
            with locked(self.base / "auxiliary.lock"):
                directory(self.base, "auxiliary", True)
                yield
        except BlockingIOError as exc:
            raise ConflictError("辅助数据准备、实算或清理正在进行，请稍后重试") from exc

    def _sources(self):
        path = self.root / "sources.json"
        if not path.exists():
            return []
        roots = small_json(path, 65536).get("roots")
        if not isinstance(roots, list):
            raise ValidationError("辅助目录登记文件无效")
        return [_absolute(p) for p in roots]

    def _source_version(self):
        # Adding a manual file changes the containing directory even when the list
        # of registered roots is unchanged. Only inspect supported import folders.
        imports = self.root / "imports"
        folders = sorted((str(p), attrs(p.stat())) for pattern in
                         ("*/calibration", "*/calibration/nac_darks", "*/kernels/*")
                         for p in imports.glob(pattern) if p.is_dir())
        return fingerprint([list(map(str, self._sources())), folders])

    def _context(self):
        report = self.service.dependencies.report()
        current = next((v["path"] for v in report["auxiliary"] if v["name"] == "ISISDATA"), None)
        return report, Path(current).resolve() if current else None

    def _previous(self, current):
        if not current or current.parent != self.root / "views":
            return None
        try:
            previous = small_json(current / MANIFEST, 16 * 1024**2).get("previous")
            if previous and _absolute(previous).is_dir():
                return previous
        except (ValueError, OSError):
            pass
        return None

    def restore(self, payload):
        with self._exclusive():
            report, current = self._context()
            previous = self._previous(current)
            if (not previous or payload != {"current": str(current), "previous": previous, "confirm": True}
                    or payload["confirm"] is not True):
                raise ValidationError("上次启用的目录不可用或已有变化，请刷新后重试")
            prod = directory(self.base, "production", True)
            with locked(prod / "production.lock"):
                self.service.dependencies.configure({"prefix": report["selected_prefix"], "isisdata": previous},
                                                    expected_fingerprint=report["fingerprint"])
            with self.guard:
                self.jobs.clear()
            return self.sources()

    def sources(self):
        report, current = self._context()
        def describe(path):
            return {"path": str(path), "missions": [name for name in MISSIONS if (path / name).is_dir()]}
        return {"prefix": report["selected_prefix"], "current": describe(current) if current else None,
                "previous": self._previous(current),
                "roots": [describe(p) for p in self._sources()],
                "imports": describe(self.root / "imports"), "cache": describe(self.root / "cache")}

    def change(self, action, payload):
        if not isinstance(payload, dict) or set(payload) - {"path", "relative_path"}:
            raise ValidationError("请提供本地目录或文件路径")
        with self._exclusive():
            path = _absolute(payload.get("path"))
            if action == "import":
                result = _copy(self.root, path, _import_relative(payload, path))
                return {**self.sources(), "imported": result}
            roots = self._sources()
            if action == "add":
                path = _root(str(path))
                if path not in roots:
                    roots.append(path)
            elif action == "remove" and path in roots:
                roots.remove(path)
            else:
                raise ValidationError("找不到该辅助数据目录")
            if len(roots) > 32:
                raise ValidationError("已达到 32 个辅助目录，请移除不再使用的登记")
            atomic_json(self.root / "sources.json", {"roots": list(map(str, roots))})
            return self.sources()

    def _failed_cameras(self, task_id, run_id):
        """失败运行重新制订方案时，需要整组原输入中尚未附相机表的影像。"""
        from .production_plan import MODES
        from .production_recheck import verified

        run = self.service.production._run(task_id, run_id)
        state = read_status(run)
        snap = snapshot_for(run, state)
        if state["status"] != "failed" or snap["revision"] != self.service.store.get_task(task_id)["revision"]:
            raise ConflictError("原运行状态或任务版本已变化，请从当前影像处理输入检查 SPICE")
        opts = snap["options"]
        if (opts.get("mode") not in MODES or opts["mode"] in ("calibrate", "mosaic")
                or any(k in snap for k in ("upstream", "camera_solution", "control_network"))):
            raise ValidationError("仅支持从相机初始化失败的运行检查 SPICE")
        images = verified(snap, state)["images"]
        ids = [i["id"] for i in images]
        if ids != opts.get("image_ids") or len(set(ids)) != len(ids):
            raise ValidationError("原运行的输入顺序或编号不一致，请重新检查处理方案")
        steps = [s for s in snap["steps"] if s["kind"] == "camera" and "spiceinit" in s["tools"]]
        required = {idx for idx, i in enumerate(images) if i.get("attached_camera") is False}
        if (not any(s["id"] == state.get("active_step") for s in steps)
                or len(steps) != len(required) or {s["index"] for s in steps} != required):
            raise ValidationError("失败步骤不属于这组影像的相机初始化，请重新检查处理方案")
        # 同一运行重试后即使再次失败，也必须重新确认这次的补齐计划。
        attempt = (state["hash"], state.get("attempt"), state["active_step"])
        return {item["id"]: item for idx, item in enumerate(images) if idx in required}, attempt

    def _images(self, task_id, options, poll=lambda:None):
        images = []
        if "search_id" in options:
            search = self.service.searches
            if options["stage"] != "spice" or not isinstance(options["search_id"], str):
                raise ValidationError("检索勾选只支持按观测时段准备 SPICE，定标请使用本地影像")
            _, doc, selected = search._record(task_id, options["search_id"])
            for row in search._selected(doc, selected):
                poll()
                if not row["observed_at"] or not row["stop_time"]:
                    raise ValidationError(row["product_id"] + " 缺少观测起止时间，请用本地输入检查")
                images.append(dict(id=row["id"], product_id=row["product_id"], sensor="nac" if row["mission"] == "LRO" else "shadowcam",
                                   start=row["observed_at"], stop=row["stop_time"], level="unknown"))
        else:
            catalog = self.service.catalog
            ids = options.get("image_ids")
            frozen = None
            if "run_id" in options:
                frozen, attempt = self._failed_cameras(task_id, options["run_id"])
                ids = list(frozen)
            elif ids is None:
                ids = [p["id"] for p in catalog.references(task_id) if p["selected"]]
            if not isinstance(ids, list) or any(not isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
                raise ValidationError("请选择不同的任务输入")
            for key in ids:
                poll()
                item = catalog.detail(task_id, key)
                if item["metadata"].get("label_conflicts"):
                    raise ValidationError("输入的伴随元数据与标签冲突，请先核对")
                ref = reference(item)
                if frozen and any(frozen[key].get(k) != ref[k] for k in ("path", "attrs")):
                    raise ConflictError(f"{ref['name']} 已不匹配原运行的文件，请从当前输入重新检查")
                path = Path(ref["path"])
                try:
                    image = describe_camera(path, declared=True)
                    if image["sensor"] == "nac" and image["level"] == "edr":
                        image.update(nac_settings(path))
                except ValidationError as exc:
                    raise ValidationError(f"{path.name} · {exc}") from exc
                check_source(ref)
                if frozen:
                    if any(frozen[key].get(k) != image[k] for k in
                           ("sensor", "product_id", "start", "stop", "attached_camera", "label_sha256")):
                        raise ConflictError(f"{path.name} 标签已不匹配原运行，请从当前输入重新检查")
                    image["failed_attempt"] = attempt
                images.append({**ref, **image})
        if not images:
            raise ValidationError("请先勾选影像，或在影像处理中添加本次输入")
        return images

    def plan(self, task_id, options, *, poll=lambda:None):
        if (not isinstance(options, dict) or set(options) - {"stage", "search_id", "image_ids", "run_id", "online"}
                or options.get("stage") not in ("calibrate", "camera", "spice")
                or type(options.get("online")) is not bool
                or len({"image_ids", "search_id", "run_id"}.intersection(options)) > 1
                or "run_id" in options and (options["stage"] != "spice" or not isinstance(options["run_id"], str))):
            raise ValidationError("请选择处理阶段、影像来源与是否联网检查")
        report, current = self._context()
        if not report["selected_prefix"]:
            raise ValidationError("请先在「基础配置」中选择现有 ISIS 处理环境")
        prefix = Path(report["selected_prefix"])
        roots = [p for p in [current, self.root / "imports", *self._sources(), self.root / "cache"] if p and p.is_dir()]
        images = self._images(task_id, options, poll)
        files = FilePlan(prefix, roots, options["online"])
        for image in images:
            poll()
            files.add_image(image, options["stage"])
        cameras = [i for i in images if camera_needed(i, options["stage"])]
        kernels = {"files": [], "scenes": [], "warnings": [], "blockers": []}
        if cameras:
            from . import scene_kernels
            kernels = scene_kernels.plan(self.base, prefix, roots, cameras, online=options["online"],poll=poll)
        items = list(files.files.values()) + kernels["files"]
        for item in items:
            check_relative(item["relative_path"])
            if item.get("path"):
                p = Path(item["path"])
                item["attrs"] = attrs(p.stat())
                item["path"] = str(p)
        missing = [f for f in items if not f.get("path")]
        for item in missing:
            item["resumed"]=scene_kernels.partial_bytes(self.base,item) if item.get("kind") else 0
        blockers = sorted(files.blockers) + kernels["blockers"]
        warnings = sorted(files.warnings) + kernels["warnings"]
        if not items and not blockers:
            warnings.append("所选影像在此阶段无需另行补充辅助文件")
        return {"id": uuid.uuid4().hex, "options": options, "task_id": task_id, "prefix": str(prefix),
                "environment": report["fingerprint"], "selection": fingerprint(images),
                "selection_ids": fingerprint(sorted(item["id"] for item in images)),
                "sources": self._source_version(), "image_count": len(images),
                "files": items, "kernels": kernels, "warnings": warnings, "blockers": blockers,
                "download_count": len(missing), "bytes": sum(f["size"]-f["resumed"] for f in missing),
                "resumed":sum(f["resumed"] for f in missing)}

    def _validate(self, plan):
        report, current = self._context()
        if (report["fingerprint"] != plan["environment"] or plan["sources"] != self._source_version()
                or plan["selection"] != fingerprint(self._images(plan["task_id"], plan["options"]))):
            raise ConflictError("环境、辅助目录或影像选择已变化，请重新检查")
        for item in plan["files"]:
            if item.get("path") and attrs(Path(item["path"]).stat()) != item["attrs"]:
                raise ConflictError("辅助文件已变化，请重新检查 " + item["relative_path"])
        return current

    def apply(self, plan, update=lambda message: None, *, cache_only=False, poll=lambda:None, report=lambda **_:None):
        # 旧版生产作业和按景补充共用 LRO 断点文件，下载到切换期间均需互斥。
        prod = directory(self.base, "production", True)
        with ExitStack() as stack:
            try:
                stack.enter_context(locked(prod / "production.lock"))
            except BlockingIOError as exc:
                raise _ProductionBusy("生产环境正忙，本次未启动。请在空闲后重新确认。") from exc
            return self._apply(plan, update, cache_only=cache_only,poll=poll,report=report)

    def _apply(self, plan, update, *, cache_only=False,poll=lambda:None,report=lambda **_:None):
        from . import scene_kernels
        if cache_only and not (plan["blockers"] and plan["download_count"]):
            raise ValidationError("请先联网查询可补齐的文件")
        if (plan["blockers"] and not cache_only) or not plan["files"]:
            raise ValidationError("有未解决的缺项或无需准备，请重新检查")
        poll()
        old = self._validate(plan)
        prefix = Path(plan["prefix"])
        if plan["download_count"]:
            if any(f.get("resumed",0)>scene_kernels.partial_bytes(self.base,f) for f in plan["files"] if f.get("kind")):
                raise ConflictError("核文件续传位置发生变化，请重新检查")
            if not plan["options"]["online"]:
                raise ValidationError("本地检查计划不允许下载")
            if shutil.disk_usage(self.root).free < plan["bytes"] + 64 * 1024**2:
                raise ValidationError("工作台磁盘剩余空间不足，请先检查空间占用")
            inventory = self.service.inventory
            limit = inventory.settings()["cache_limit_bytes"]
            if limit and inventory.refresh()["cache_bytes"] + plan["bytes"] > limit:
                raise ValidationError("预计超出缓存容量上限，请先清理或调整上限")
        paths, failures, completed = {}, [], []
        number=0
        for item in plan["files"]:
            poll()
            relative = check_relative(item["relative_path"])
            if item.get("path"):
                path = Path(item["path"])
            else:
                number+=1
                update(f"正在补充 {number} / {plan['download_count']} · {relative}")
                def progress(name,position,size):
                    report(progress=dict(index=number,total=plan["download_count"],name=name,position=position,size=size))
                progress(Path(relative).name,item.get("resumed",0),item["size"])
                try:
                    if item.get("kind"):
                        path = scene_kernels.obtain(self.base, prefix, item, poll=poll, progress=progress)
                    else:
                        path = _download(self.root, prefix, item)
                    completed.append(relative)
                    report(completed=completed.copy())
                    progress(Path(relative).name,item["size"],item["size"])
                except (ValidationError,OSError) as exc:
                    failures.append(dict(relative_path=relative,products=item["products"],reason=str(exc)[:350]))
                    report(failures=failures.copy())
                    continue
            if not path.is_file() or path.stat().st_size != item["size"]:
                raise ValidationError("辅助文件长度不符 " + relative)
            paths[relative] = path.resolve()
        poll()
        if failures:
            raise ValidationError(f"已缓存 {len(completed)} 个，{len(failures)} 个失败，未启用不完整数据。"
                                  f"请重新检查剩余项 · {failures[0]['reason']}")
        self._validate(plan)
        if cache_only:
            # 无法覆盖全部观测时只填充缓存，绝不发布不完整的 ISISDATA。
            return {"current": str(old) if old else None, "changed": False, "cached": plan["download_count"]}
        update("正在核验辅助文件与观测时间覆盖")
        task = plan["task_id"]
        same_files = old and all((old / k).resolve() == p for k, p in paths.items())
        if same_files and not plan["kernels"]["scenes"]:
            self.service.inventory.record_use(paths.values(), task)
            return {"current": str(old), "changed": False}
        views = directory(self.root, "views", True)
        dest = views / uuid.uuid4().hex
        dest.mkdir(mode=0o700)
        switched = False
        try:
            poll()
            _overlay(old, dest, paths)
            if plan["kernels"]["scenes"]:
                scene_kernels.verify(prefix, dest, plan["kernels"], previous_root=old)
                if same_files and (old / MAP).is_file() and filecmp.cmp(old / MAP, dest / MAP, shallow=False):
                    self._validate(plan)
                    self.service.inventory.record_use(paths.values(), task)
                    return {"current": str(old), "changed": False}
            elif old and (old / MAP).is_file():
                shutil.copyfile(old / MAP, dest / MAP)
            atomic_json(dest / MANIFEST, {"paths": list(map(str, paths.values())), "task_id": task,
                        "created_at": now(), "previous": str(old) if old else None,
                        "products": {f["relative_path"]: f["products"] for f in plan["files"]}})
            if (dest / MANIFEST).stat().st_size > 16 * 1024**2:
                raise ValidationError("辅助文件清单过大，请分批准备")
            self._validate(plan)
            poll()
            report(committing=True)
            self.service.dependencies.configure({"prefix": str(prefix), "isisdata": str(dest)},
                                                expected_fingerprint=plan["environment"])
            switched = True
        finally:
            if not switched and self.service.dependencies.profile().get("isisdata") != str(dest):
                shutil.rmtree(dest)
        self.service.inventory.record_use(paths.values(), task)
        return {"current": str(dest), "previous": str(old) if old else None, "changed": True}

    def submit(self, task_id, action, payload):
        self.service.store.get_task(task_id)
        with self.guard:
            if action=="stop":
                active=self.jobs.get(task_id,{})
                if (active.get("status")!="running" or payload!={"id":active.get("run_id")}
                        or active.get("committing")):
                    raise ConflictError("当前批次已结束或正在切换目录，无法再停止")
                active.update(stopping=True,message="正在停止，等当前请求返回后保留已缓存文件和核续传位置…")
                return {"status":"stopping"}
            if any(j["status"] == "running" for j in self.jobs.values()):
                raise ConflictError("已有辅助数据任务正在执行")
            # 启动失败时仍可使用原先核对过的计划。
            job = self.jobs.get(task_id, {}).copy()
            if action in ("apply", "cache"):
                if (job.get("status") != "ready" or payload != {"id": job["plan"]["id"], "confirm": True}
                        or payload.get("confirm") is not True):
                    raise ValidationError("请重新检查并确认本次补充计划")
                job.pop("retry_apply", None)
                job.update(status="running", message="正在复核并准备文件")
            elif action == "plan":
                job = {"status": "running", "message": "正在核对影像及辅助文件"}
            else:
                raise ValidationError("未知辅助操作")
            job.update(run_id=uuid.uuid4().hex,stopping=False,committing=False,progress=None,completed=[],failures=[])
            def poll():
                if job.get("stopping"):
                    raise AuxiliaryStopped()
            def report(**attrs):
                with self.guard:
                    poll()
                    job.update(attrs)
            def run():
                try:
                    with self._exclusive():
                        if action == "plan":
                            plan = self.plan(task_id, payload,poll=poll)
                            report(plan=plan, status="ready", message="检查完成")
                        else:
                            inventory = self.service.inventory
                            refresh = job["plan"]["download_count"] and inventory.settings()["cache_limit_bytes"]
                            result = {}
                            try:
                                result = self.apply(job["plan"], lambda msg: report(message=msg), cache_only=action=="cache",
                                                    poll=poll,report=report)
                            except _ProductionBusy as exc:
                                # 从预览到确认之间也可能有别的任务开始。保留原方案，绝不自动重发。
                                refresh = False
                                job.update(status="ready", message=str(exc), retry_apply=True)
                                return
                            finally:
                                if refresh:
                                    inventory.refresh_after_commit(result)
                            message = "已核验并启用" if result["changed"] else "已复用当前数据"
                            if action=="cache":
                                message = f"已缓存 {result['cached']} 个文件，仍有缺项，未切换辅助目录"
                            if result.get("refresh_warning"):
                                message += "。请更新数据索引 · " + result["refresh_warning"]
                            job.update(result=result, status="done", message=message)
                except AuxiliaryStopped:
                    job.update(status="stopped",message="已停止。保留已缓存文件及核续传位置，重新检查可继续补齐。")
                except Exception as exc:
                    job.update(status="failed", message=str(exc)[:1000] or "准备失败，请重新检查")
            try:
                threading.Thread(target=run, daemon=True, name="auxiliary").start()
            except (RuntimeError, OSError) as exc:
                raise ValidationError("无法启动辅助数据任务，请稍后重试") from exc
            self.jobs[task_id] = job
            return {"status": "running"}

    def _selection_matches(self, task_id, plan):
        opts = plan["options"]
        if "run_id" in opts:
            try:
                return fingerprint(self._images(task_id, opts)) == plan["selection"]
            except (ValueError, KeyError, TypeError, OSError):
                return False
        if "image_ids" in opts:
            # 影像处理页的临时顺序由前端与 options 比对。
            return True
        if "search_id" in opts:
            ids = self.service.searches.selection(task_id, opts["search_id"])["selected_ids"]
        else:
            with self.service.store.connection() as db:
                ids = [row[0] for row in db.execute(
                    "SELECT product_id FROM task_products WHERE task_id=? AND selected=1", (task_id,))]
        return fingerprint(sorted(ids)) == plan["selection_ids"]

    def status(self, task_id):
        self.service.store.get_task(task_id)
        with self.guard:
            job = self.jobs.get(task_id, {"status": "idle"}).copy()
            if job["status"] == "running":
                job.pop("plan", None)
            elif plan := job.get("plan"):
                if plan["sources"] != self._source_version():
                    return {"status": "stale", "message": "辅助来源已变化，请重新点击「检查所需文件」。"}
                if not self._selection_matches(task_id, plan):
                    if "run_id" in plan["options"]:
                        return {"status": "stale", "message": "原运行或影像已变化，请从影像处理页重新检查 SPICE。"}
                    return {"status": "stale", "message": "影像勾选已变化，请重新点击「检查所需文件」。"}
                if job["status"] == "ready" and plan["files"] and (not plan["blockers"] or plan["download_count"]):
                    from .compute_worker import production_slot_busy
                    if production_slot_busy(self.base, shared=False):
                        job["apply_blocked"] = "实算或清理正在占用生产环境。检查结果已保留，空闲后请再确认，不会自动启用或下载。"
                job["plan"] = {k: plan[k] for k in ("id", "image_count", "download_count", "bytes",
                               "warnings", "blockers", "options","resumed")}
                job["plan"].update(scenes=plan["kernels"]["scenes"], files=[
                    {k: item.get(k) for k in ("relative_path", "path", "source", "size", "products","resumed")}
                    for item in plan["files"]])
            return job
