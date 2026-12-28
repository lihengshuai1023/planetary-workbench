"""Build the current task's run timeline on demand, without a second history store."""

import sqlite3


def _audits(service, task_id):
    # The audit dialog loads snapshots for its last 50 entries to check resumability.
    # Here all we need is the compact progress information, including older runs.
    service.jobs.reconcile()
    with service.store.connection() as db:
        rows = db.execute(
            """SELECT id, created_at, status, checked_count, total_count, error, resumed_from
                 FROM runs WHERE task_id=?""", (task_id,))
        return [dict(row) for row in rows]


def _progress(done, total, unit):
    if not isinstance(total, int) or total < 1:
        return ""
    return f"{done} / {total} {unit}" if isinstance(done, int) else f"共 {total} {unit}"


def _entry(source, row, task_id):
    if row.get("task_id", task_id) != task_id:
        raise ValueError("任务不一致")
    keys = ("id", "created_at", "status")
    if any(not isinstance(row[key], str) or not row[key] for key in keys):
        raise ValueError("记录缺少编号、时间或状态")
    parts = []
    detail = row.get("error") or row.get("message") or ""
    if source == "production":
        title = row.get("title") or "影像处理"
        parts.append(_progress(row["finished"], row.get("count"), "步"))
        if (row.get("attempt") or 1) > 1:
            parts.append(f"第 {row['attempt']} 次执行")
        detail = detail or row.get("activity") or ""
    elif source == "commands":
        title = row["name"]
        if row.get("engine") == "pipeline":
            parts.extend(("自定义流程", _progress(row.get("completed_steps"), row.get("step_count"), "步")))
        if row.get("outputs"):
            parts.append(f"{len(row['outputs'])} 个输出")
    elif source == "control":
        title = "导入控制网" if row.get("imported") else "地形辅助构网" if row.get("guided") else "构建控制网"
        parts.append(f"{len(row['inputs'])} 景")
        if row["versions"]:
            parts.append(f"{len(row['versions'])} 个版本")
        else:
            parts.append(_progress(row.get("completed"), row.get("total"), "步"))
    elif source == "transfers":
        title = "下载批次"
        parts.append(_progress(row.get("completed_count"), row.get("file_count"), "个文件"))
        if row.get("reused_count"):
            parts.append(f"复用 {row['reused_count']} 个")
        if row.get("failed_count"):
            parts.append(f"失败 {row['failed_count']} 个")
    else:
        title = "输入文件属性审计"
        parts.append(_progress(row["checked_count"], row["total_count"], "个文件"))
        if row["resumed_from"]:
            parts.append("恢复运行")
    if row.get("revision"):
        parts.append(f"任务版本 {row['revision']}")
    return {**{key: row[key] for key in keys}, "source": source, "title": str(title)[:160],
            "summary": " · ".join(filter(None, parts)), "note": str(detail)[:300]}


def _queue_links(service, task_id, items):
    # 直接执行的运行没有队列项。仅关联同任务、同来源、同运行编号的现存作业。
    rows = {(item["source"], item["id"]): item for item in items}
    with service.store.connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='compute_orders'").fetchone():
            return
        for order_id, engine, run_id in db.execute(
            """SELECT id, json_extract(meta,'$.engine'), json_extract(meta,'$.run_id')
                 FROM compute_orders WHERE task_id=?""", (task_id,)):
            source = {"production": "production", "command": "commands", "pipeline": "commands"}.get(engine)
            row = rows.get((source, run_id))
            if row:
                row.setdefault("queue_ids", []).append(order_id)


def timeline(service, task_id):
    service.store.get_task(task_id)
    items, issues = [], []

    def production():
        data = service.production.list(task_id)
        issues.extend(data.get("issues", []))
        return data["items"]

    # Do not read log tails, raster headers, or the command output files here.
    sources = (
        ("production", "影像处理", production),
        ("commands", "命令与流程", lambda: service.commands.history(task_id, include_logs=False, issues=issues)),
        ("audit", "文件审计", lambda: _audits(service, task_id)),
        ("transfers", "后台下载", lambda: service.transfers.list(task_id, overview=True)),
        ("control", "控制网", lambda: service.control.history(task_id, issues=issues)),
    )
    for source, label, read in sources:
        try:
            rows = read()
        except (OSError, sqlite3.Error, KeyError, ValueError, TypeError, AttributeError, RecursionError):
            issues.append(f"{label}记录读取失败，请刷新或到原页面核对")
            continue
        for row in rows:
            try:
                items.append(_entry(source, row, task_id))
            except (KeyError, ValueError, TypeError, AttributeError):
                issues.append(f"{label}中有记录无法识别，请到原页面核对")
    try:
        _queue_links(service, task_id, items)
    except (sqlite3.Error, OSError, TypeError, ValueError):
        issues.append("计算队列关联读取失败，请到队列核对")
    items.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)
    return {"task_id": task_id, "items": items, "issues": list(dict.fromkeys(issues))}
