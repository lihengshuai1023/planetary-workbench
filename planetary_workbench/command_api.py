"""任务命令库，包含 ISIS、ASP、自定义程序和工作台流程。"""
import json
import re

from . import asp_library, command_custom, gdal_library
from .auditstate import fingerprint
from .domain import ConflictError, ValidationError

_WORKFLOWS = {
    "gdal_mosaic": ("月球正射影像镶嵌", "工作台调用 GDAL 栅格接口逐块重投影并合成，生成计数图。无需单独命令行。",
                    (("blend", "mean", "mean 取均值，first 按输入顺序取首个有效值"),
                     ("resolution_m", "", "输出米/像元"), ("mask", "", "任务研究区，保留空洞"))),
    "terrain_visibility": ("地形遮挡分析", "在影像处理的地形遮挡窗口按指定方向或观测位置追踪月球地形。",
                           (("azimuth", "", "真北起顺时针方位角"), ("elevation", "", "相对地平线的仰角"),
                            ("resolution_m", "", "采样间距，默认自动估算"), ("distance_m", "", "有限追踪距离"))),
}


def workflow(name, full=False):
    title, brief, fields = _WORKFLOWS[name]
    panel = "production-panel"
    reason = "在影像处理中选择输入、调整参数和检查方案"
    item = dict(engine="workflow",name=name,title=title,brief=brief,category="工作台流程",runnable=False,reason=reason,panel=panel)
    if full:
        item.update(description=brief+" 以下为本工作台调用的主要参数，随所选处理阶段生成。",examples=[],
                    parameters=[dict(name=key,default=value,brief=note,description=note,group="处理参数",
                                     type="string",mode="value",required=False,options=[]) for key,value,note in fields])
    return item


def presets(store, prefix, action, body=None):
    """显式保存命令参数，跨任务可用，不持久化文件引用、预览令牌和输出路径。"""
    with store.connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS command_presets (
                   name TEXT NOT NULL, title TEXT NOT NULL, params TEXT NOT NULL,
                   PRIMARY KEY (name,title))""")
        if action != "list":
            keys = {"name","title","params"} if action=="save" else {"name","title"}
            if not isinstance(body,dict) or set(body) - {"expected_params","expected_revision"} != keys:
                raise ValidationError("预设格式无效")
            name,title = body["name"],body["title"]
            if (not isinstance(name,str) or not re.fullmatch(r"[a-z0-9_-]{1,80}",name)
                    or not isinstance(title,str) or not 1<=len(title.strip())<=48 or not title.isprintable()):
                raise ValidationError("请填写 1–48 字的预设名称")
            title = title.strip()
            if "expected_revision" in body and not name.startswith("custom_"):
                raise ValidationError("仅自定义程序支持核对定义版本")
            if action=="save":
                from . import command_library
                definition = (command_custom.detail(store, prefix, name) if command_custom.recognizes(name)
                              else command_library.detail(prefix,name))
                params = body["params"]
                allowed = {p["name"] for p in definition["parameters"] if p["mode"]=="value" and not p.get("blocked")}
                if not isinstance(params,dict) or set(params)-allowed or not all(
                        isinstance(v,str) and len(v)<=2048 and v.isprintable() for v in params.values()):
                    raise ValidationError("只能保存命令的非文件参数")
                if definition.get("engine")=="custom":
                    params = command_custom.validate(definition, params, partial=True)
                elif definition.get("engine")=="ASP":
                    from .asp_schema import validate
                    params=validate(definition,params,partial=True)
                params = {k:v for k,v in params.items() if v.strip()}
                data = json.dumps(params,ensure_ascii=False)
                if len(data.encode())>16384:
                    raise ValidationError("预设参数过长")
            db.execute("BEGIN IMMEDIATE")
            if "expected_revision" in body:
                from . import custom_library
                custom_library._init(db)
                custom_library._check_revision(db,name,body)
            row = db.execute("SELECT params FROM command_presets WHERE name=? AND title=?",(name,title)).fetchone()
            if "expected_params" in body and body["expected_params"] != (json.loads(row[0]) if row else None):
                raise ConflictError("同名预设已变更，请重新打开参数预设后核对")
            if action=="remove":
                db.execute("DELETE FROM command_presets WHERE name=? AND title=?",(name,title))
            else:
                if not params:
                    raise ValidationError("请至少填写一项非文件参数，空预设未保存")
                if not row and db.execute("SELECT count(*) FROM command_presets").fetchone()[0]>=200:
                    raise ValidationError("已保存 200 个预设，请先清理不用的预设")
                db.execute("INSERT OR REPLACE INTO command_presets VALUES (?,?,?)",(name,title,data))
        return [dict(name=n,title=t,params=json.loads(p)) for n,t,p in
                db.execute("SELECT name,title,params FROM command_presets ORDER BY name,title")]


def _prior_runs(jobs, task, names):
    """参数选项只读取本任务可用的记录摘要，实际预览仍会逐项核验输入及成果。"""
    for row in jobs.history(task, include_logs=False, issues=[]):
        params = row.get("params")
        if (row.get("engine") == "pipeline" or row["status"] != "succeeded"
                or row["name"] not in names or not isinstance(params, dict)):
            continue
        images = params.get("IMAGES")
        if not isinstance(images, list) or not images or not all(isinstance(i, str) and i for i in images):
            continue
        if row["name"] == "yolo_crater":
            detections = row.get("detections")
            if (not isinstance(detections, list) or not all(isinstance(d, dict) for d in detections)
                    or [d.get("id") for d in detections] != images or not params.get("OUTPUT")):
                continue
        yield row


def dispatch(service, task, action, method, read):
    from . import command_library
    service.store.get_task(task)
    jobs = service.commands
    if action[:1]==["pipelines"]:
        from . import pipelines
        return pipelines.dispatch(service, task, action[1:], method, read)
    if method=="GET" and action==["history"]:
        return jobs.history(task, issues=[])
    if method=="GET" and len(action)==3 and action[1]=="table":
        return jobs.table(task, action[0], action[2])
    if method=="POST":
        if action in (["custom"], ["remove-custom"]):
            from . import custom_library
            if action==["custom"]:
                return custom_library.save(service.store, read())
            return custom_library.remove(service.store, read())
        if action==["preview"]:
            return jobs.preview(task,read())
        if action==["start"]:
            return jobs.start(task,read())
        if len(action)==2 and action[-1]=="cancel" and read()=={}:
            return jobs.cancel(task,action[0])
        if len(action)==2 and action[-1]=="resume" and read()=={}:
            return jobs.resume(task,action[0])
        if len(action)==2 and action[-1]=="register":
            return jobs.register(task,action[0],read())
    if method=="GET" and action==["presets"]:
        return presets(service.store,None,"list")
    if method=="POST" and action==["remove-preset"]:
        return presets(service.store,None,"remove",read())
    prefix = service.environment().get("selected_prefix")
    if method=="POST" and action==["presets"]:
        return presets(service.store,prefix,"save",read())
    disabled = jobs.disabled_reason()
    if method=="GET" and action==["dense-matchers"]:
        from .stereo_custom import available
        return available(service.store, disabled)
    if method=="GET" and action==["sgbm-example"]:
        from .stereo_custom import example
        return example(prefix)

    def available(item):
        return {**item,"runnable":False,"reason":disabled} if disabled and item["runnable"] else item

    if method=="GET" and not action:
        items = [available(dict(i,engine="ISIS")) for i in command_library.commands(prefix) if not asp_library.recognizes(i["name"])]
        items.extend(available(i) for i in asp_library.commands(prefix))
        items.extend(available(i) for i in gdal_library.commands(prefix))
        items.extend(available(i) for i in command_custom.commands(service.store, prefix))
        items.extend(workflow(name) for name in _WORKFLOWS)
        inputs = [{k:p[k] for k in ("id","path","size","selected")} for p in service.catalog.list(task)]
        from .pipelines import templates
        return dict(prefix=prefix,items=items,inputs=inputs,pipelines=templates(service.store))
    if method=="GET" and len(action)==2 and action[0]=="detail":
        name = action[1]
        if name in _WORKFLOWS:
            return workflow(name,True)
        entry = available(command_custom.detail(service.store, prefix, name)
                          if command_custom.recognizes(name) else command_library.detail(prefix,name))
        entry = command_library.single_command(entry)
        if entry.get("spec"):
            # 编辑版本仅供界面提交，不进入导出的定义和已有流程的编译指纹。
            entry["command_schema"] = fingerprint(entry)
            entry["definition_revision"] = fingerprint(entry["spec"])
        for field in entry["parameters"]:
            if field["mode"]!="run":
                continue
            if field["name"]=="DETECTIONS":
                runs = list(_prior_runs(jobs,task,("yolo_crater",)))
                field["options"] = [r["id"] for r in runs]
                field["option_details"] = [
                    dict(value=r["id"], images=r["params"]["IMAGES"],
                         brief=f"{r['params']['OUTPUT']} · {len(r['params']['IMAGES'])} 景 · "
                               f"置信度 {r['params'].get('CONF','未记录')} · {r['created_at'][:19].replace('T',' ')} UTC · {r['id'][:8]}")
                    for r in runs]
                continue
            prior = asp_library.BUNDLES if field["name"]=="ADJUSTMENTS" else ("ipfind",)
            runs = list(_prior_runs(jobs,task,prior))
            field["options"] = [row["id"] for row in runs]
            field["option_details"] = [
                {"value":row["id"],"brief":f"{row['name']} · {row['params'].get('OUTPUT','')} · "
                 f"{len(row['params']['IMAGES'])} 景 · {row['created_at'][:19].replace('T',' ')} UTC · {row['id'][:8]}"}
                for row in runs]
        return entry
    raise ValidationError("未知的命令库请求")
