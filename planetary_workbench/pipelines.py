"""可复用的命令流程。模板保存来源关系，运行时才绑定当前任务输入和前步产物。"""
import json
from pathlib import Path
import re
import uuid

from . import asp_library, command_custom, command_library
from .auditstate import fingerprint
from .catalog import EXTENSIONS
from .command_jobs import BASENAME, _output
from .domain import ConflictError, ValidationError
from .pipeline_variables import Variables, enabled, expand, output_template, recipe_keys, step_keys
from .production import MAX_DOCUMENT
from .store import now

MAX_STEPS = 32
MAX_CALLS = 512
RUN_SOURCES = {"DETECTIONS": ("yolo_crater",), "ADJUSTMENTS": asp_library.BUNDLES, "FEATURES": ("ipfind",)}


def _check(ok, message):
    if not ok:
        raise ValidationError(message)


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS command_pipelines (
        id TEXT PRIMARY KEY, title TEXT NOT NULL UNIQUE, data TEXT NOT NULL,
        version INTEGER NOT NULL, updated TEXT NOT NULL)""")


def templates(store):
    with store.connection() as db:
        _schema(db)
        return [dict(id=i, version=v, recipe=json.loads(data), updated=updated)
                for i, v, data, updated in db.execute(
                    "SELECT id,version,data,updated FROM command_pipelines ORDER BY updated DESC,id")]


def edit(store, body, recipe=None):
    keys = {"id", "version"} | ({"recipe"} if recipe else set())
    _check(isinstance(body, dict) and set(body) == keys, "请指定流程及其保存版本")
    key, version = body["id"], body["version"]
    _check(type(version) is int and isinstance(key, str) and
           ((not key and version == 0 and recipe) or (re.fullmatch("[a-f0-9]{32}", key) and version > 0)),
           "无效的流程编号或版本")
    with store.connection() as db:
        _schema(db)
        db.execute("BEGIN IMMEDIATE")
        if key and not db.execute("SELECT 1 FROM command_pipelines WHERE id=? AND version=?", (key, version)).fetchone():
            raise ConflictError("流程已被修改或删除，请刷新后重新选择")
        if recipe is None:
            db.execute("DELETE FROM command_pipelines WHERE id=?", (key,))
            return {}
        if db.execute("SELECT 1 FROM command_pipelines WHERE title=? AND id<>?", (recipe["title"], key)).fetchone():
            raise ConflictError("已有同名流程，请更改名称或打开原流程编辑")
        if not key and db.execute("SELECT count(*) FROM command_pipelines").fetchone()[0] >= 100:
            raise ValidationError("已保存 100 个流程，请先移除不再使用的模板")
        key = key or uuid.uuid4().hex
        updated = now()
        db.execute("INSERT OR REPLACE INTO command_pipelines VALUES (?,?,?,?,?)",
                   (key, recipe["title"], json.dumps(recipe, ensure_ascii=False), version + 1, updated))
    return dict(id=key, version=version+1, recipe=recipe, updated=updated)


def _binding(field, binding, steps, index, *, deferred=False):
    key, mode = field["name"], field["mode"]
    _check(isinstance(binding, dict), key+" 请指定输入来源")
    kind = binding.get("kind")
    if field.get("persistent"):
        _check(mode == "input" and kind == "input", key+" 需要长期可用的本地文件，请为半径模型指定原始输入序号，核文件使用固定路径或逐景参数")
    if kind in ("step", "run", "group"):
        number = binding.get("step")
        _check(type(number) is int and 0 <= number < index, key+" 只能引用之前的步骤")
        if kind == "run":
            _check(set(binding) == {"kind", "step"} and mode == "run" and
                   steps[number]["name"] in RUN_SOURCES.get(key, ()), key+" 的来源命令不匹配")
            return
        keys = {"kind", "step", "output"}
        if kind == "group" and not field.get("multiple"):
            pos = binding.get("index")
            _check(type(pos) is int and 0 <= pos < 256, key+" 请选择第 1 至 256 景的逐景成果")
            keys.add("index")
        output = binding.get("output")
        if deferred and isinstance(output, str) and "${" in output:
            _check(mode in ("input", "file") and set(binding) == keys and output_template(output),
                   key+" 请仅填写输出文件名，不含目录")
            return
        _check(mode in ("input", "file") and set(binding) == keys and
               isinstance(output, str) and BASENAME.fullmatch(output) and ".." not in output and not output.endswith("."),
               key+" 请填写前面步骤生成的文件名，不含目录")
        suffix = Path(output).suffix.lower()
        _check(mode != "input" or suffix in EXTENSIONS, key+" 需要影像，请选择相应的上一步成果")
        _check(field["type"] != "cube" or suffix == ".cub", key+" 需要 CUB 影像")
        _check(not field.get("suffixes") or suffix in field["suffixes"], key+" 需要 "+"、".join(field.get("suffixes") or []))
        return
    _check(mode == "input", key+" 请关联前面步骤的成果")
    if kind == "input":
        pos = binding.get("index")
        _check(set(binding) == {"kind", "index"} and type(pos) is int and 0 <= pos < 256,
               key+" 请输入 1 至 256 的输入序号")
    else:
        _check(set(binding) == {"kind"} and (kind == "each" or kind == "all" and field.get("multiple")),
               key+" 请检查输入方式")


def _scope(steps, requested):
    """选步仅裁剪执行图，模板序号、输入序号及汇总分界都沿用原流程。"""
    n = len(steps)
    if requested is not None:
        _check(isinstance(requested, list) and 0 < len(requested) <= n and
               all(type(i) is int and 0 <= i < n for i in requested) and len(set(requested)) == len(requested),
               "请选择不重复且仍在流程中的步骤")
    needed = set(range(n) if requested is None else requested)
    split = n
    # 引用只准向前。反向扫描可同时收齐所有上游，之后只核对将要用到的命令定义。
    for i in reversed(range(n)):
        step = steps[i]
        _check(isinstance(step, dict) and step_keys(step)
               and isinstance(step["name"], str) and isinstance(step["params"], dict)
               and isinstance(step["bindings"], dict), f"第 {i+1} 步 · 步骤格式无效")
        for key, b in step["bindings"].items():
            if not isinstance(b, dict):
                continue
            if b.get("kind") == "group":
                split = i
            if i in needed and b.get("kind") in ("step", "group", "run"):
                parent = b.get("step")
                _check(type(parent) is int and 0 <= parent < i, f"第 {i+1} 步 · {key} 只能引用之前的步骤")
                needed.add(parent)
    return needed, split


def validate_step(step, index, definition, steps, *, deferred=False):
    """按目标机命令定义核对本步及其引用，不要求其他步骤已通过校验。"""
    params, bindings = step["params"], step["bindings"]
    fields = {p["name"]:p for p in definition["parameters"] if not p.get("blocked") or p.get("offline_only")}
    _check(isinstance(params, dict) and isinstance(bindings, dict) and not set(params).intersection(bindings)
           and not (set(params) | set(bindings)) - fields.keys(), "不支持的参数或重复指定的来源")
    pending = False
    for key, value in params.items():
        p = fields[key]
        _check(p["mode"] in ("value", "output", "file", "directory") and isinstance(value, str),
               key+" 请选择输入来源")
        if deferred and "${" in value:
            pending = True
            if p["mode"] == "output":
                _check(output_template(value), key+" 输出只允许文件名，不含目录")
        elif p["mode"] == "output" and value:
            _output(value, p)
    # 模板保存不要求先导入影像。占位值只用于调用同一套类型、范围和互斥校验。
    trial = dict(params)
    for key, b in bindings.items():
        field = fields[key]
        _binding(field, b, steps, index, deferred=deferred)
        if field["mode"] == "file":
            if deferred and "${" in b["output"]:
                pending = True
            else:
                trial[key] = "/" + b["output"]
        else:
            ids = [fingerprint([key, n])[:32] for n in range(max(1, field.get("min_items", 1)))]
            trial[key] = ids if field.get("multiple") else ids[0]
    if pending:
        return  # 变量类型及命令间互斥关系须待逐景展开后交给正式命令校验。
    validator = command_custom.validate if command_custom.recognizes(step["name"]) else command_library.validate
    validator(definition, trial)


class Flow:
    def __init__(self, service, task_id, recipe, *, steps=None):
        _check(isinstance(recipe, dict) and recipe_keys(recipe), "流程应包含名称、步骤，可选变量和逐景设置")
        requested = steps
        title, steps = recipe["title"], recipe["steps"]
        _check(isinstance(title, str) and title.isprintable() and 1 <= len(title.strip()) <= 64,
               "请填写 1–64 字的流程名称")
        _check(isinstance(steps, list) and 1 <= len(steps) <= MAX_STEPS, "请添加 1 至 32 个命令步骤")
        _check(len(json.dumps(recipe, ensure_ascii=False).encode()) <= 48*1024, "流程配置过长，请拆分保存")
        self.service, self.task = service, service.store.get_task(task_id)
        self.env = service.environment()
        self.recipe = dict(recipe, title=title.strip())
        self.variables = Variables(recipe)
        self.definitions, self.calls = {}, []
        self.each = False
        self.needed, self.split = _scope(steps, requested)
        self.requested = sorted(requested) if requested is not None else None
        prefix = self.env.get("selected_prefix")
        for i, step in enumerate(steps):
            if i not in self.needed:
                continue
            try:
                name = step["name"]
                _check(isinstance(name, str) and re.fullmatch("[a-z][a-z0-9_]{0,63}", name), "无效的命令名称")
                if name not in self.definitions:
                    self.definitions[name] = (command_custom.detail(service.store, prefix, name)
                                              if command_custom.recognizes(name) else command_library.detail(prefix, name))
                definition = self.definitions[name]
                _check(definition.get("runnable") and definition["name"] == name,
                       definition.get("reason") or "请选择可独立运行的命令")
                example = self.variables.inspect(step, i)
                validate_step(example, i, definition, steps, deferred=True)
                self.each |= any(b["kind"] == "each" for b in step["bindings"].values())
            except (ValidationError, KeyError) as exc:
                raise ValidationError(f"第 {i+1} 步 · {exc}") from exc
        # 首次汇总是执行分界。左侧按景依次执行，右侧只能引用明确选定的逐景成果。
        for i, step in enumerate(steps):
            if i not in self.needed:
                continue
            for key, binding in step["bindings"].items():
                kind = binding["kind"]
                label = f"第 {i+1} 步 · {key} "
                if kind == "group":
                    _check(self.each and binding["step"] < self.split, label+"请从前面的逐景步骤选择成果")
                elif i >= self.split:
                    _check(kind != "each", label+"已进入整组阶段，请指定输入序号或选择逐景成果")
                    if kind in ("step", "run"):
                        _check(binding["step"] >= self.split, label+"请汇总逐景成果或选择具体景的成果")

    def linked_file(self, field, number, product_id=None):
        index, output = self.links[field["name"]][product_id]
        previous = self.calls[index]
        # ISIS 有些工具会自动追加后缀、分片，或直接改写传入的工作副本。
        if previous["engine"] == "ISIS":
            expected = previous["outputs"]
            if expected and output not in expected and not any(
                    output.lower().startswith(tuple(Path(n).stem.lower()+sep for sep in "._-")) for n in expected):
                raise ValidationError(f"请核对第 {previous['step_no']} 步的输出文件名 {output}")
        elif output not in previous["outputs"]:
            raise ValidationError(f"第 {previous['step_no']} 步未声明输出 {output}，请核对文件名")
        return dict(id=product_id or fingerprint([index, output])[:32], from_step=index, output=output,
                    path=output, local=f"input-{number:03d}"+Path(output).suffix.lower())

    def prior(self, key, sources):
        index = self.runs[key]
        old = self.calls[index]
        images = {s["id"]: s for s in old["sources"] if s.get("id") in old["params"]["IMAGES"]}
        extra, files = [], []
        for item in sources:
            if key == "ADJUSTMENTS" and not item["local"].endswith(".cub"):
                continue
            src = images.get(item["id"])
            _check(src is not None and all(src.get(k) == item.get(k) for k in ("attrs", "path", "metadata")),
                   f"{key} 需要使用与第 {old['step_no']} 步一致的影像")
            start, end = Path(src["local"]).stem, Path(item["local"]).stem
            if key == "ADJUSTMENTS":
                name, local = old["params"]["OUTPUT"]+"-"+start+".adjust", "adjusted-"+end+".adjust"
            elif key == "FEATURES":
                name, local = start+".vwip", end+".vwip"
                extra = ["--distance-metric", "Hamming" if old["params"]["METHOD"]=="ORB" else "L2"]
            else:
                name = next(r["csv"] for r in old["yolo"]["records"] if r["id"] == src["id"])
                local = end+".csv"
            files.append(dict(id=fingerprint([index, name])[:32], from_step=index, output=name, local=local, path=name))
        _check(files, key+" 未找到对应的输入影像")
        return files, extra

    def _bind(self, step, calls, ids, batch, i):
        self.links, self.runs = {}, {}
        context = self.variables.context(batch, i)
        params = {key:expand(value, context) for key, value in step["params"].items()}
        fields = {p["name"]: p for p in self.definitions[step["name"]]["parameters"]}
        for key, b in step["bindings"].items():
            kind = b["kind"]
            if kind == "run":
                self.runs[key] = calls[batch, b["step"]]
                values = [fingerprint(["run", self.runs[key]])[:32]]
            elif kind in ("step", "group"):
                if kind == "step":
                    indices = [calls[batch, b["step"]]]
                else:
                    positions = self.scene_positions
                    if "index" in b:
                        _check(b["index"] < len(ids), f"{key} 缺少第 {b['index']+1} 景的成果，请补充输入或调整序号")
                        positions = [b["index"]]
                    indices = [calls[pos, b["step"]] for pos in positions]
                links = []
                for n in indices:
                    values_for_name = self.variables.scene(self.calls[n]["batch"]-1) if kind == "group" else context
                    output = expand(b["output"], values_for_name)
                    if "${" in b["output"]:
                        _binding(fields[key], dict(b, output=output), self.recipe["steps"], i)
                    links.append((n, output))
                if fields[key]["mode"] == "file":
                    self.links[key] = {None: links[0]}
                    values = ["/"+links[0][1]]
                else:
                    # 与单步使用的影像 ID 一样，调整、特征及检测表必须跟随对应的景。
                    self.links[key] = {fingerprint(link)[:32]: link for link in links}
                    values = list(self.links[key])
            elif kind == "all":
                values = [ids[n] for n in self.scene_positions]
            else:
                pos = batch if kind == "each" else b["index"]
                _check(pos < len(ids), f"{key} 缺少第 {pos+1} 景，请补充流程输入或修改来源")
                values = [ids[pos]]
            _check(values, key+" 请先添加流程输入")
            params[key] = values if fields[key].get("multiple") else values[0]
        if step["name"] == "matchcrater" and self.links and not (params.get("CSV_DIR") or self.runs):
            raise ValidationError("请指定前面步骤的检测成果或外部 CSV 目录")
        return dict(name=step["name"], params=params)

    def _schedule(self, ids):
        steps = self.recipe["steps"]
        batches = self.scene_positions if self.each else [0]
        _check(batches, "请先导入或选择待逐景处理的影像")
        scheduled, skipped = set(), {}

        def add(batch, i, child=None):
            if (batch, i) in scheduled:
                return
            if "when" in steps[i]:
                location = f"第 {batch+1} 景 · " if i in self.variables.scenes else ""
                try:
                    active = enabled(steps[i], self.variables.context(batch, i))
                except ValidationError as exc:
                    raise ValidationError(f"第 {i+1} 步 · {location}{exc}") from exc
                if not active:
                    if child is not None:
                        raise ValidationError(f"第 {child+1} 步 · {location}依赖的第 {i+1} 步因条件未满足而跳过，"
                                              "请同步调整条件或修改输入来源")
                    skipped[batch, i] = dict(step_no=i+1, batch=batch+1, when=steps[i]["when"])
                    return
            scheduled.add((batch, i))
            _check(len(scheduled) <= MAX_CALLS, "本次展开超过 512 步，请减少输入或分批运行")
            for key, binding in steps[i]["bindings"].items():
                if binding["kind"] == "group":
                    # 若仅取第 k 景，上游只需处理该景，不能把未选景重新编号。
                    positions = [binding["index"]] if "index" in binding else self.scene_positions
                    for pos in positions:
                        _check(pos < len(ids), f"{key} 缺少第 {pos+1} 景的成果，请补充输入或调整序号")
                        _check(pos in self.scene_positions, f"{key} 第 {pos+1} 份输入为半径模型，没有逐景成果")
                        add(pos, binding["step"], i)
                elif binding["kind"] in ("step", "run"):
                    add(batch, binding["step"], i)

        for i in self.requested if self.requested is not None else range(len(steps)):
            for batch in batches if i < self.split else [-1]:
                add(batch, i)
        _check(scheduled, "本次所有步骤均未满足条件，请核对 when、逐景设置或调整执行范围")
        self.skipped = list(skipped.values())
        return sorted(scheduled, key=lambda item: (item[0] < 0, *item))

    def compile(self, ids, *, resume_plan=None):
        _check(isinstance(ids, list) and len(ids) <= 256 and all(isinstance(k, str) for k in ids)
               and len(set(ids)) == len(ids), "请选择不重复的任务输入，单次最多 256 景")
        tid = self.task["id"]
        self.refs = {r["id"]: r for r in self.service.catalog.references(tid)}
        _check(all(k in self.refs for k in ids), "部分影像不属于本任务，请重新选择")
        steps = self.recipe["steps"]
        names = [Path(self.refs[k]["path"]).name for k in ids]
        self.variables.bind(names)
        # 半径模型随任务登记，但不能作为相机参与逐景定标、初始化或影像汇总。
        # 即使只选上游步骤也保留原始编号及角色，避免改变 INDEX 和已有断点。
        models = {b["index"] for s in steps if s["name"] == "spiceinit"
                  for b in [s["bindings"].get("MODEL")] if isinstance(b, dict)
                  and b.get("kind") == "input" and type(b.get("index")) is int and 0 <= b["index"] < len(ids)}
        self.scene_positions = [i for i in range(len(ids)) if i not in models]
        schedule = self._schedule(ids)
        self.calls = []
        if self.each and (len(ids) > 1 or self.split < len(steps)):
            for i, step in enumerate(steps[:self.split]):
                if i not in self.needed:
                    continue
                _check(any(b["kind"] in ("each", "step", "run") for b in step["bindings"].values()),
                       f"第 {i+1} 步 · {step['name']} 未使用逐景输入或成果，会重复处理同一组文件。"
                       "请改为逐景处理，或在此步骤选择前面步骤的逐景成果进行汇总")
        originals, used = {}, set()
        size = 0
        calls = {}
        for batch, i in schedule:
            phase = "整组 · " if batch < 0 else (f"第 {batch+1} 景 · " if self.each else "")
            step = steps[i]
            label = phase + f"{i+1}. {step['name']}"
            try:
                body = self._bind(step, calls, ids, batch, i)
                call = self.service.commands._plan(tid, body, flow=self)
            except ValidationError as exc:
                raise ValidationError(f"{label} · {exc}") from exc
            call.update(label=label, batch=batch+1, step_no=i+1)
            size += len(json.dumps(call, indent=2, ensure_ascii=False).encode())
            _check(size < MAX_DOCUMENT, "流程展开后过长，请分批处理")
            calls[batch, i] = len(self.calls)
            self.calls.append(call)
            for source in call["sources"]:
                if "from_step" not in source:
                    originals[source["path"]] = source
                    used.add(source.get("id"))
        omitted = {ids[s["batch"]-1] for s in self.skipped if s["step_no"]-1 in self.variables.scenes}
        _check(self.requested is not None or not set(ids)-used-omitted,
               "有影像未被流程使用，请移除多余输入，或将输入来源改为逐景或全部输入")
        plan = dict(task_id=tid, revision=self.task["revision"], name="流程 · "+self.recipe["title"],
                    engine="pipeline", params={}, argv=[], sources=list(originals.values()), recipe=self.recipe,
                    input_ids=ids, input_names=names, steps=self.calls)
        if self.skipped:
            plan["skipped"] = self.skipped
        if models:
            plan["model_inputs"] = sorted(models)
        if self.skipped or self.requested is not None:
            plan["unused_inputs"] = [i for i, key in enumerate(ids) if key not in used]
        if self.requested is not None:
            from .pipeline_reuse import resolve
            plan["requested_steps"] = self.requested
            resolve(self.service, plan, resume_plan)
        _check(len(json.dumps(plan, ensure_ascii=False, indent=2).encode()) < MAX_DOCUMENT-4096,
               "流程计划过大，请减少输入或拆分步骤")
        return plan


def _source_label(source, plan):
    if "from_step" not in source:
        return source["path"]
    position = source["from_step"]
    if ("requested_steps" in plan or plan.get("skipped") or "cases" in plan["recipe"] or
            "variables" in plan["recipe"]):
        parent = plan["steps"][position]
        batch = f"第 {parent['batch']} 景" if parent["batch"] else "整组"
        return f"{batch} · 第 {parent['step_no']} 步 {parent['name']} · {source['output']}"
    return f"第 {position+1} 步 · {source['output']}"


def dispatch(service, task, action, method, read):
    if method=="GET" and not action:
        return templates(service.store)
    _check(method=="POST" and len(action)==1, "未知流程操作")
    body = read()
    _check(isinstance(body, dict), "请提交有效的流程设置")
    op = action[0]
    if op == "audit":
        from .pipeline_audit import audit
        _check(set(body) == {"source"}, "请先导入流程文件")
        return audit(service, task, body)
    if op == "export-kit":
        from .pipeline_kit import export
        return export(service, body)
    if op in ("read-file", "write-file", "read-member", "extract-member"):
        from . import pipeline_files
        return pipeline_files.dispatch(service, task, op, body)
    if op in ("builtins", "export-guide", "export-catalog", "diagnose"):
        from . import pipeline_templates
        return pipeline_templates.dispatch(service, task, op, body)
    if op=="import":
        from .pipeline_inputs import import_inputs
        return import_inputs(service, task, body)
    if op=="remove":
        return edit(service.store, body)
    _check(op in ("save", "preview", "start"), "未知流程操作")
    if op=="save":
        flow = Flow(service, task, body.get("recipe"))
        return edit(service.store, body, flow.recipe)
    fields = {"recipe","ids","token"} if op=="start" else {"recipe","ids"}
    _check(set(body) == fields or (set(body) == fields | {"steps"} and isinstance(body["steps"], list)),
           "请先检查流程和输入")
    flow = Flow(service, task, body.get("recipe"), steps=body.get("steps"))
    plan = flow.compile(body["ids"])
    token = fingerprint(plan)
    if op=="start":
        if token != body["token"]:
            raise ConflictError("流程、数据、任务或运行环境已变化，请重新检查流程")
        return service.commands._launch(task, plan, token)
    from .pipeline_reuse import summary
    info = summary(plan)
    return dict(token=token, inputs=plan["input_names"], per_scene=flow.each, bytes=sum(s["attrs"][2] for s in plan["sources"]),
                **info, unused_inputs=plan.get("unused_inputs", []), model_inputs=plan.get("model_inputs", []),
                steps=[dict(label=s["label"], step_no=s["step_no"], batch=s["batch"],
                            role=info["step_roles"][i], reuse_run=info["reuse_runs"][i],
                            argvs=[] if "reuse" in s else s.get("crater", {}).get("argvs", [s["argv"]]),
                            sources=[{"local":v["local"], "source":_source_label(v, plan)} for v in s["sources"]],
                            outputs=list(s["reuse"]["files"]) if "reuse" in s else s["outputs"])
                       for i,s in enumerate(plan["steps"])])
