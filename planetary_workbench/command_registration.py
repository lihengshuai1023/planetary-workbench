"""单命令和流程共用的成果登记。历史只查当前关联，不重放登记。"""
import json

from .archive_files import attrs
from .auditstate import fingerprint
from .catalog import Catalog
from .domain import ConflictError, ValidationError
from .production import digest, directory, document
from .store import TaskStore


def register_image(catalog, run, output, *, source=None, custom=False, guard=None):
    """source 仅来自刚发布的已核对命令。显式手动登记允许恢复先前移除的关联。"""
    from .command_jobs import BASENAME, _importable

    name = output["name"]
    if not output.get("importable") or not BASENAME.fullmatch(name) or ".." in name:
        raise ValidationError("请选择已发布的影像")
    try:
        path = directory(run, "results") / name
    except KeyError as exc:
        raise ValidationError("成果目录缺失，请核对原位置") from exc
    tid = run.parent.name

    def check():
        if (str(path) != output["path"] or path.resolve() != path or not path.is_file()
                or attrs(path.stat()) != output["attrs"]):
            raise ValidationError("命令结果已变化或缺失，请核对文件")

    check()
    if digest(path) != output["sha256"]:
        raise ValidationError("命令结果已变化或缺失，请核对文件")
    if (source or custom) and not _importable(path, custom=True):
        raise ValidationError("影像格式或数据块不完整，请核对原始成果")

    def confirm(db, staged, stats):
        # 与任务关联在同一事务内核对。并发移除先提交时必须回滚本次重新关联。
        catalog.store._active_task(db, tid)
        check()
        if staged != [path] or stats["errors"]:
            raise ValidationError("，".join(stats["errors"]) or "未能核对已发布的影像")
        row = db.execute("""SELECT p.id FROM products p JOIN task_products t ON t.product_id=p.id
                            WHERE t.task_id=? AND p.path=? AND p.size=? AND p.mtime_ns=?""",
                         (tid, str(path), *output["attrs"][2:4])).fetchone()
        if not row:
            raise ConflictError("目录已变化，请刷新后核对")
        if source:
            if guard:
                guard()
            if stats["updated"]:
                raise ConflictError("同路径已有不同版本，请手动核对")
            if stats["linked"] and db.execute(
                    "SELECT 1 FROM catalog_removals WHERE task_id=? AND product_id=?",
                    (tid, row["id"])).fetchone():
                raise ConflictError("已从本地输入移除，如需恢复请手动登记")
            db.execute("""UPDATE products SET metadata=json_set(metadata,'$.command_source',json(?))
                          WHERE id=?""", (json.dumps(source, ensure_ascii=False), row["id"]))

    return catalog.import_references(tid, {path: output["attrs"]}, before_commit=confirm)


def published(run, plan, token, images):
    """仅由成功发布的 worker 调用一次。逐件处理，单件错误不改变计算结果。"""
    from .command_jobs import RUN_ID

    db = run.parents[2] / "workbench.sqlite3"
    if (run.parents[1].name != "commands" or not db.is_file() or db.resolve() != db
            or plan["task_id"] != run.parent.name or not RUN_ID.fullmatch(run.name)):
        raise ValidationError("无法确认所属任务库")
    request, result = run / "plan.json", run / "state.json"
    versions = (attrs(request.lstat()), attrs(result.lstat()))

    def guard():
        if versions != (attrs(request.lstat()), attrs(result.lstat())):
            raise ConflictError("运行记录已变化，请核对本次成果")

    state = document(result)
    if (state["id"] != run.name or state["task_id"] != run.parent.name or state["status"] != "succeeded"
            or state["engine"] != plan["engine"] or state["name"] != plan["name"]
            or fingerprint(document(request)) != token or fingerprint(plan) != token):
        raise ValidationError("命令或流程的发布记录不符")
    records = {f["name"]: f for f in state["outputs"]}
    guard()
    catalog = Catalog(TaskStore(db.parent))
    added = failed = 0
    first = ""
    for item in images:
        try:
            if records.get(item["name"]) != item:
                raise ValidationError("文件与已发布记录不符")
            step = item.get("step")
            call = plan["steps"][step - 1] if step else plan
            source = dict(task_id=run.parent.name, run_id=run.name, plan_hash=token,
                          command=call["name"], engine=call["engine"], sha256=item["sha256"])
            if step:
                source.update(step=step, step_no=item["step_no"], batch=item["batch"])
            stats = register_image(catalog, run, item, source=source, guard=guard)
            added += stats["linked"]
        except Exception as exc:
            failed += 1
            if not first:
                reason = str(exc) if isinstance(exc, (ValidationError, ConflictError)) else "请核对文件和任务目录"
                first = f"{item['name']} · {reason}"[:240]
    message = f"本次自动加入本地输入 {added} 份"
    if failed:
        message += f"，{failed} 份未加入。{first}"
    return dict(active=False, added=added, failed=failed, message=message)


def annotate(store, tid, runs):
    """一次查询当前任务。界面属性不写进断点或原文件清单。"""
    files = []
    for row in runs:
        if row["status"] != "succeeded" or not isinstance(row.get("outputs"), list):
            continue
        for item in row["outputs"]:
            if not isinstance(item, dict) or not item.get("importable"):
                continue
            for key in ("product_id", "final_image", "removed"):
                item.pop(key, None)
            item["registered"] = False
            if not row.get("directory_issue") and not item.get("issue"):
                files.append((row["id"], item))
    if not files:
        return
    with store.connection() as db:
        refs = {r["path"]: r for r in db.execute("""
            SELECT p.path,t.product_id,p.size,p.mtime_ns,
                CASE WHEN json_valid(p.metadata) THEN json_extract(p.metadata, '$.command_source.run_id') END AS source_run,
                CASE WHEN json_valid(p.metadata) THEN json_extract(p.metadata, '$.command_source.sha256') END AS checksum
            FROM products p LEFT JOIN task_products t ON t.product_id=p.id AND t.task_id=?
            WHERE p.path IN (SELECT value FROM json_each(?))""",
            (tid, json.dumps([f["path"] for _, f in files])))}
    for run_id, item in files:
        ref = refs.get(item["path"])
        if ref and item["attrs"][2:4] == [ref["size"], ref["mtime_ns"]]:
            if ref["product_id"]:
                item.update(registered=True, product_id=ref["product_id"])
            if ref["source_run"] == run_id and ref["checksum"] == item.get("sha256"):
                item.update(final_image=True, removed=not item["registered"])
