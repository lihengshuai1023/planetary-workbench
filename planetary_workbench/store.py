"""SQLite 持久化。大型影像不进入数据库。"""

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .domain import ConflictError, ValidationError, rectangle, validate_task, validate_region


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _comparable_region(region):
    # 旧版 bounds 保存的矩形没有 kind。只在比较时补齐，保留既有运行的原始快照。
    return {"kind": "rectangle", **region} if region is not None else None


class TaskStore:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "workbench.sqlite3"
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2, 3, 4, 5):
                raise RuntimeError(f"数据库版本 {version} 不受此程序支持，请使用对应版本")
            db.execute("""CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, goal TEXT NOT NULL,
                notes TEXT NOT NULL, region TEXT, revision INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
            # 保留原记录和引用，让其他任务的共享保护、历史分支及恢复继续有效。
            db.execute("""CREATE TABLE IF NOT EXISTS production_targets (
                task_id TEXT NOT NULL REFERENCES tasks(id), version INTEGER NOT NULL, saved_at TEXT NOT NULL,
                settings TEXT NOT NULL, PRIMARY KEY(task_id,version))""")
            db.execute("""CREATE TABLE IF NOT EXISTS production_drafts (
                task_id TEXT PRIMARY KEY REFERENCES tasks(id), version INTEGER NOT NULL,
                revision INTEGER NOT NULL, saved_at TEXT NOT NULL, form TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS product_versions (
                task_id TEXT NOT NULL REFERENCES tasks(id), version INTEGER NOT NULL,
                saved_at TEXT NOT NULL, restored_from INTEGER, product TEXT,
                affected TEXT NOT NULL DEFAULT '[]',
                PRIMARY KEY(task_id,version))""")
            if "affected" not in {row[1] for row in db.execute("PRAGMA table_info(product_versions)")}:
                db.execute("ALTER TABLE product_versions ADD COLUMN affected TEXT NOT NULL DEFAULT '[]'")
            # One explicit, single-use background registration per task.
            db.execute("""CREATE TABLE IF NOT EXISTS workflow_follows (
                task_id TEXT PRIMARY KEY REFERENCES tasks(id), receipt TEXT NOT NULL,
                revision INTEGER NOT NULL, source_id TEXT NOT NULL, kind TEXT NOT NULL,
                signature TEXT NOT NULL, focus TEXT NOT NULL, count INTEGER NOT NULL,
                status TEXT NOT NULL, message TEXT NOT NULL, updated_at TEXT NOT NULL)""")
            # 逐项登记独立于任务总览的接续授权，也不写入计算快照或断点。
            db.execute("""CREATE TABLE IF NOT EXISTS production_registrations (
                task_id TEXT NOT NULL REFERENCES tasks(id), run_id TEXT NOT NULL,
                hash TEXT NOT NULL, attempt INTEGER NOT NULL, receipt TEXT NOT NULL,
                status TEXT NOT NULL, message TEXT NOT NULL, handled TEXT NOT NULL DEFAULT '[]',
                added INTEGER NOT NULL DEFAULT 0, errors TEXT NOT NULL DEFAULT '[]',
                PRIMARY KEY(task_id,run_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS camera_preflight (
                task_id TEXT NOT NULL REFERENCES tasks(id), digest TEXT NOT NULL, created_ms INTEGER NOT NULL,
                membership TEXT NOT NULL, record TEXT NOT NULL, PRIMARY KEY(task_id,digest))""")
            db.execute("""CREATE INDEX IF NOT EXISTS preflight_by_images
                ON camera_preflight(task_id,membership,created_ms DESC)""")
            db.execute("""CREATE TABLE IF NOT EXISTS deleted_tasks (
                task_id TEXT PRIMARY KEY REFERENCES tasks(id), deleted_at TEXT NOT NULL,
                manifest TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS task_restore_signatures (
                task_id TEXT NOT NULL, path TEXT NOT NULL, original TEXT NOT NULL,
                restored TEXT NOT NULL, PRIMARY KEY(task_id,path))""")
            if 'reference_dem' not in {row[1] for row in db.execute('PRAGMA table_info(tasks)')}:
                db.execute('ALTER TABLE tasks ADD COLUMN reference_dem TEXT')
            db.execute("""CREATE TABLE IF NOT EXISTS products (
                id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL, metadata_signature TEXT NOT NULL,
                metadata TEXT NOT NULL, indexed_at TEXT NOT NULL)""")
            columns={row[1] for row in db.execute("PRAGMA table_info(products)")}
            for name,definition in [("availability","TEXT NOT NULL DEFAULT 'not_checked'"),
                                    ("availability_checked_at","TEXT"),("availability_detail","TEXT")]:
                if name not in columns:
                    db.execute(f"ALTER TABLE products ADD COLUMN {name} {definition}")
            db.execute("""CREATE TABLE IF NOT EXISTS task_products (
                task_id TEXT NOT NULL, product_id TEXT NOT NULL, selected INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY(task_id, product_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS catalog_removals (
                task_id TEXT NOT NULL, product_id TEXT NOT NULL, removed_at TEXT NOT NULL, selected INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS task_history (
                task_id TEXT NOT NULL, revision INTEGER NOT NULL, snapshot TEXT NOT NULL,
                saved_at TEXT NOT NULL, PRIMARY KEY(task_id,revision))""")
            db.execute("""CREATE TABLE IF NOT EXISTS task_branches (
                child_task_id TEXT PRIMARY KEY,parent_task_id TEXT NOT NULL,parent_revision INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY,task_id TEXT NOT NULL,snapshot TEXT NOT NULL,
                status TEXT NOT NULL,pid INTEGER,process_start TEXT,cancel_requested INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,started_at TEXT,ended_at TEXT,error TEXT,report TEXT)""")
            if "resumed_from" not in {row[1] for row in db.execute("PRAGMA table_info(runs)")}:
                db.execute("ALTER TABLE runs ADD COLUMN resumed_from TEXT")
            run_columns={row[1] for row in db.execute("PRAGMA table_info(runs)")}
            for name,definition in [("checked_count","INTEGER NOT NULL DEFAULT 0"),
                                    ("total_count","INTEGER NOT NULL DEFAULT 0"),("heartbeat_at","TEXT")]:
                if name not in run_columns:db.execute(f"ALTER TABLE runs ADD COLUMN {name} {definition}")
            # 老库可能已经用缺少 DEFAULT 的表新建过任务或分支。仅恢复可以
            # 确认从未编辑且没有版本引用的初版，不给部分还原的任务猜版号。
            if any(c["name"] == "revision" and not c["notnull"] and c["dflt_value"] is None
                   for c in db.execute("PRAGMA table_info(tasks)")):
                db.execute("""UPDATE tasks SET revision=1
                    WHERE revision IS NULL AND created_at=updated_at AND created_at!=''
                      AND NOT EXISTS (SELECT 1 FROM task_history WHERE task_id=tasks.id)
                      AND NOT EXISTS (SELECT 1 FROM task_branches WHERE parent_task_id=tasks.id)
                      AND NOT EXISTS (SELECT 1 FROM runs WHERE task_id=tasks.id)
                      AND NOT EXISTS (SELECT 1 FROM deleted_tasks WHERE task_id=tasks.id)""")
            # 对旧任务只登记真实存在的当前版本，不伪造过去的修改历史。
            for row in db.execute("SELECT * FROM tasks").fetchall():
                self.record_history(db,row)
            db.execute("PRAGMA user_version=5")

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def decode(row):
        if row is None:
            raise KeyError("任务不存在")
        item = dict(row)
        for key, label in (("region", "研究区"), ("reference_dem", "参考地形")):
            try:
                item[key] = json.loads(item[key]) if item.get(key) else None
            except (ValueError, TypeError, RecursionError) as exc:
                raise ValidationError(
                    f"任务「{item['name']}」版本 {item['revision']} 的{label}记录无法读取，请核对任务库备份。"
                ) from exc
        # 同一配置可以有多个不同阶段的运行，状态随运行单独保存。
        item["execution_status"] = "per_run"
        item["quality_status"] = "not_evaluated"
        return item

    @classmethod
    def record_history(cls, db, row):
        item=cls.decode(row)
        if type(item["revision"]) is not int or item["revision"] < 1:
            return
        origin=db.execute("SELECT parent_task_id,parent_revision FROM task_branches WHERE child_task_id=?",(item["id"],)).fetchone()
        if origin:item["origin"]={"task_id":origin[0],"revision":origin[1]}
        db.execute("INSERT OR IGNORE INTO task_history VALUES (?,?,?,?)",
                   (item["id"],item["revision"],json.dumps(item,ensure_ascii=False),item["updated_at"]))

    def list_tasks(self, *, include_deleted=False):
        where = "" if include_deleted else " WHERE id NOT IN (SELECT task_id FROM deleted_tasks)"
        with self.connection() as db:
            return [self.decode(r) for r in db.execute("SELECT * FROM tasks" + where + " ORDER BY updated_at DESC, id")]

    @classmethod
    def _active_task(cls, db, task_id):
        return cls.decode(db.execute("""SELECT * FROM tasks WHERE id=?
            AND id NOT IN (SELECT task_id FROM deleted_tasks)""", (task_id,)).fetchone())

    def get_task(self, task_id):
        with self.connection() as db:
            item=self._active_task(db, task_id)
            origin=db.execute("SELECT parent_task_id,parent_revision FROM task_branches WHERE child_task_id=?",(task_id,)).fetchone()
            if origin:item["origin"]={"task_id":origin[0],"revision":origin[1]}
            return item

    def create_task(self, payload):
        task = validate_task(payload)
        if task['reference_dem'] is not None:raise ValidationError('请创建任务后导入参考地形，再绑定产品')
        task_id, timestamp = str(uuid.uuid4()), now()
        with self.connection() as db:
            # 部分旧任务表没有 revision 默认值，新建任务和分支均明确从版本 1 开始。
            db.execute("INSERT INTO tasks(id,name,goal,notes,created_at,updated_at,revision) VALUES (?,?,?,?,?,?,1)",
                       (task_id, task["name"], task["goal"], task["notes"], timestamp, timestamp))
            row=db.execute("SELECT * FROM tasks WHERE id=?",(task_id,)).fetchone()
            self.record_history(db,row)
            item=self.decode(row)
            origin=db.execute("SELECT parent_task_id,parent_revision FROM task_branches WHERE child_task_id=?",(task_id,)).fetchone()
            if origin:item["origin"]={"task_id":origin[0],"revision":origin[1]}
            return item

    def update_task(self, task_id, payload):
        if not isinstance(payload, dict) or set(payload) not in ({"revision", "task", "bounds"}, {"revision", "task", "region"}):
            raise ValidationError("保存需要 revision、task，以及 bounds 或 region")
        revision = payload["revision"]
        if type(revision) is not int or revision < 1:
            raise ValidationError("无效的任务版本，请核对配置历史与任务库备份")
        task = validate_task(payload["task"])
        if "region" in payload:
            region = validate_region(payload["region"])
        else:
            region = rectangle(payload["bounds"]) if payload["bounds"] is not None else None
        with self.connection() as db:
            # 读取版本、判断是否有变动和写入在同一事务内，避免无改动保存绕过并发检查。
            db.execute("BEGIN IMMEDIATE")
            item = self._active_task(db, task_id)
            if task['reference_dem'] is not None and not db.execute('SELECT 1 FROM task_products WHERE task_id=? AND product_id=?',(task_id,task['reference_dem']['product_id'])).fetchone():
                raise ValidationError('参考地形产品不属于当前任务')
            if item["revision"] != revision:
                raise ConflictError(f"其他窗口已保存到版本 {item['revision']}，本窗口的版本 {revision} 未写入。")
            if "reference_dem" not in payload["task"]:
                task["reference_dem"] = item["reference_dem"]
            if (any(item[key] != value for key, value in task.items())
                    or _comparable_region(item["region"]) != _comparable_region(region)):
                # 只恢复了任务主记录时，不能重用已有历史或分支所指的版本号。
                later = db.execute("""SELECT revision FROM task_history WHERE task_id=? AND revision>?
                    UNION ALL SELECT parent_revision FROM task_branches WHERE parent_task_id=? AND parent_revision>?
                    ORDER BY 1 LIMIT 1""", (task_id, revision, task_id, revision)).fetchone()
                if later:
                    raise ConflictError(
                        f"任务当前为版本 {revision}，历史或分支已记录版本 {later[0]}。"
                        "未写入原任务，请点「另存我的修改」保留本次编辑并核对任务库备份。"
                    )
                db.execute("""UPDATE tasks SET name=?,goal=?,notes=?,region=?,reference_dem=?,
                    revision=revision+1,updated_at=? WHERE id=? AND revision=?""",
                    (task["name"], task["goal"], task["notes"], json.dumps(region) if region else None,
                     json.dumps(task["reference_dem"]) if task["reference_dem"] else None,
                     now(), task_id, revision))
                row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
                self.record_history(db, row)
                item = self.decode(row)
            origin=db.execute("SELECT parent_task_id,parent_revision FROM task_branches WHERE child_task_id=?",(task_id,)).fetchone()
            if origin:item["origin"]={"task_id":origin[0],"revision":origin[1]}
            return item

    @staticmethod
    def _snapshot(task, revision, raw):
        try:
            entry = json.loads(raw)
            if (not isinstance(entry, dict) or entry.get("id") != task["id"] or type(revision) is not int or
                    type(entry.get("revision")) is not int or entry["revision"] != revision or revision < 1):
                raise ValidationError("快照与任务或版号不符")
            # 旧快照没有 reference_dem，保留原值和原有字段，不按新版重新生成。
            validate_task({k: entry[k] for k in ("name", "goal", "notes")} |
                          {"reference_dem": entry.get("reference_dem")})
            region = entry["region"]
            if region is not None and (not isinstance(region, dict) or not isinstance(region.get("bounds"), dict)
                                       or not isinstance(region.get("geometry"), dict)
                                       or not region["geometry"].get("coordinates")):
                raise ValidationError("研究区记录不完整")
            if revision == task["revision"] and (
                any(entry.get(k) != task[k] for k in ("name", "goal", "notes", "reference_dem"))
                or _comparable_region(entry["region"]) != _comparable_region(task["region"])
            ):
                raise ValidationError("快照与已保存任务不符")
            # 单条中的 NaN 或非法字符不应令整个历史响应无法序列化。
            json.dumps(entry, ensure_ascii=False, allow_nan=False).encode()
            return entry
        except ValidationError as exc:
            raise ValidationError(f"版本 {revision} 的{exc}，不能新建分支。") from exc
        except (KeyError, ValueError, TypeError, RecursionError) as exc:
            raise ValidationError(f"版本 {revision} 的配置快照无法读取，不能新建分支。") from exc

    def history(self,task_id):
        with self.connection() as db:
            db.execute("BEGIN")
            task = self._active_task(db, task_id)
            rows = []
            for revision, raw in db.execute(
                    "SELECT revision,snapshot FROM task_history WHERE task_id=? ORDER BY revision DESC", (task_id,)):
                try:
                    entry = self._snapshot(task, revision, raw)
                except ValidationError as exc:
                    entry = {"revision": revision, "history_error": str(exc)}
                if type(revision) is int and type(task["revision"]) is int and revision > task["revision"]:
                    entry["history_ahead"] = True
                rows.append(entry)
            return rows

    def branch(self,task_id,revision,name,*,draft=None):
        name=validate_task({"name":name})["name"]
        if type(revision) is not int:
            raise ValidationError("无效的历史版本")
        if draft is not None:
            if not isinstance(draft,dict) or set(draft)!={"goal","notes","reference_dem","region"}:
                raise ValidationError("另存分支需要完整的任务配置和研究区")
            fields=validate_task({k:draft[k] for k in ("goal","notes","reference_dem")}|{"name":name})
            fields["region"]=validate_region(draft["region"])
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            task = self._active_task(db, task_id)
            row=db.execute("SELECT snapshot FROM task_history WHERE task_id=? AND revision=?",(task_id,revision)).fetchone()
            if not row:
                raise KeyError("历史版本不存在")
            old=self._snapshot(task,revision,row[0]); task_id_new=str(uuid.uuid4()); timestamp=now()
            # 冲突时一次写入旧版上尚未保存的配置。不覆盖其他窗口的修改，也不留下半成品分支。
            if draft is not None:
                ref=fields["reference_dem"]
                if (ref and ref!=old.get("reference_dem") and not db.execute(
                        "SELECT 1 FROM task_products WHERE task_id=? AND product_id=?",
                        (task_id,ref["product_id"])).fetchone()):
                    raise ValidationError("参考地形不属于原版或当前任务，请重新核对")
                old=fields
            reference=old.get('reference_dem')
            if reference and not db.execute("SELECT 1 FROM products WHERE id=?", (reference["product_id"],)).fetchone():
                raise ValidationError("参考地形的原产品记录不存在，无法创建分支，请核对任务库备份。")
            db.execute("""INSERT INTO tasks(id,name,goal,notes,region,reference_dem,created_at,updated_at,revision)
                VALUES (?,?,?,?,?,?,?,?,1)""",
                (task_id_new,name,old["goal"],old["notes"],json.dumps(old["region"]) if old["region"] else None,json.dumps(reference) if reference else None,timestamp,timestamp))
            # 指定参考地形属于配置；只继承该产品的未勾选只读引用，不继承影像输入选择。
            if reference:
                db.execute('INSERT INTO task_products(task_id,product_id,selected) VALUES (?,?,0)',(task_id_new,reference['product_id']))
            db.execute("INSERT INTO task_branches VALUES (?,?,?)",(task_id_new,task_id,revision))
            new=db.execute("SELECT * FROM tasks WHERE id=?",(task_id_new,)).fetchone()
            self.record_history(db,new)
            # 分支只继承配置快照；输入选择未纳入历史，故不从当前输入冒充历史输入。
            return self.decode(new)|{"origin":{"task_id":task_id,"revision":revision}}
