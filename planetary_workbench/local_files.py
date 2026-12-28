"""可选的多位置匹配。登记、查找、确认引用与导入索引是四个独立操作。"""

import json
import os
import time
import uuid
from pathlib import Path

from .archive_files import attrs, directory, regular_stat, target_path, verified_files
from .auditstate import fingerprint
from .domain import ConflictError, ValidationError
from .store import now

MAX_LOCATIONS = 32
MAX_ENTRIES = 20000
MAX_MATCHES = 4000
MAX_SECONDS = 5


def check_path(path):
    with directory(path.parent) as parent:
        info = regular_stat(parent, path.name)
    if info is None:
        raise ValidationError("位置不可见，请重新匹配")
    return attrs(info)


def _duplicates(links):
    """相同归档 URL 已按 id 合并。同一清单内的不同文件不能复用同一路径或硬链接。"""
    seen, duplicates = {}, set()
    for fid, link in links.items():
        paths = [link["path"]]
        if link["attrs"][1]:
            paths.append(tuple(link["attrs"][:2]))
        for key in paths:
            previous = seen.setdefault(key, fid)
            if previous != fid:
                duplicates.update((previous, fid))
    return duplicates


class LocalFiles:
    def __init__(self, planner, catalog):
        self.planner = planner
        self.catalog = catalog
        self.tasks = planner.searches.store
        self.connection = planner.searches.connection
        with self.connection() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS data_locations (
                task_id TEXT NOT NULL,id TEXT PRIMARY KEY,path TEXT NOT NULL,recursive INTEGER NOT NULL,
                updated_at TEXT NOT NULL, UNIQUE(task_id,path));
            CREATE TABLE IF NOT EXISTS local_matches (
                task_id TEXT NOT NULL,manifest_id TEXT NOT NULL,document TEXT NOT NULL,
                PRIMARY KEY(task_id,manifest_id));
            CREATE TABLE IF NOT EXISTS archive_bindings (
                task_id TEXT NOT NULL,file_id TEXT NOT NULL,document TEXT NOT NULL,
                PRIMARY KEY(task_id,file_id));
            """)

    @staticmethod
    def _locations(db, task_id):
        return [
            dict(row) | {"recursive": bool(row["recursive"])}
            for row in db.execute(
                "SELECT id,path,recursive,updated_at FROM data_locations WHERE task_id=? ORDER BY path",
                (task_id,),
            )
        ]

    def locations(self, task_id):
        self.tasks.get_task(task_id)
        with self.connection() as db:
            return self._locations(db, task_id)

    def change(self, task_id, payload):
        self.tasks.get_task(task_id)
        if not isinstance(payload, dict):
            raise ValidationError("位置参数必须为对象")
        payload = payload.copy()
        expected = payload.pop("expected_updated_at", None)
        if expected is not None and (not isinstance(expected, str) or not ("id" in payload or "remove" in payload)):
            raise ValidationError("请核对登记位置的版本")
        remove = set(payload) == {"remove"} and isinstance(payload["remove"], str)
        if not remove:
            if (
                set(payload) not in ({"path", "recursive"}, {"path", "recursive", "id"})
                or type(payload["recursive"]) is not bool
                or not isinstance(payload.get("id", ""), str)
            ):
                raise ValidationError("请选择位置及是否包含子目录")
            path = target_path(payload["path"])
            try:
                with directory(path):
                    pass
            except OSError as exc:
                raise ValidationError("目录不可用，请选择可读的实际目录，避免链接：" + str(exc)) from exc
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            locations = self._locations(db, task_id)
            key = payload.get("remove" if remove else "id")
            if expected is not None and not any(v["id"] == key and v["updated_at"] == expected for v in locations):
                raise ConflictError("其他窗口已更改或移除此位置，未提交。请核对目录后重新选择")
            if remove:
                count = db.execute(
                    "DELETE FROM data_locations WHERE task_id=? AND id=?", (task_id, payload["remove"])
                ).rowcount
                if not count:
                    raise KeyError("位置不存在")
            else:
                if any(v["path"] == path and v["id"] != payload.get("id") for v in locations):
                    raise ConflictError("此位置已登记")
                if "id" in payload:
                    count = db.execute(
                        "UPDATE data_locations SET path=?, recursive=?, updated_at=? WHERE task_id=? AND id=?",
                        (path, int(payload["recursive"]), now(), task_id, payload["id"]),
                    ).rowcount
                    if not count:
                        raise KeyError("位置不存在")
                else:
                    if len(locations) >= MAX_LOCATIONS:
                        raise ValidationError("每个任务最多登记 32 个目录")
                    db.execute(
                        "INSERT INTO data_locations VALUES(?,?,?,?,?)",
                        (task_id, str(uuid.uuid4()), path, int(payload["recursive"]), now()),
                    )
            # 位置列表变更后，旧候选不能用于确认。已经确认的独立引用仍然保留。
            db.execute("DELETE FROM local_matches WHERE task_id=?", (task_id,))
            return self._locations(db, task_id)

    @staticmethod
    def _bindings(db, task_id, ids):
        return {
            row[0]: json.loads(row[1])
            for row in db.execute(
                "SELECT file_id,document FROM archive_bindings WHERE task_id=?", (task_id,)
            )
            if row[0] in ids
        }

    def _files(self, task_id, search_id, manifest_id):
        if not isinstance(manifest_id, str):
            raise ValidationError("需要已保存的下载清单")
        return verified_files(self.planner.get(task_id, search_id, manifest_id))

    def _binding_report(self, db, task_id, files, unavailable):
        # 关联随任务共享，新清单可能首次取得大小。冲突只针对该清单，保留用户原始关联。
        links = self._bindings(db, task_id, {f["id"] for f in files})
        conflicts = {f["id"]: "size_mismatch" for f in files if f["id"] in links
                     and f.get("bytes") not in (None, links[f["id"]]["attrs"][2])}
        conflicts.update({fid: "unavailable" for fid, token in unavailable.items()
                          if fid in links and token == fingerprint(links[fid])})
        conflicts.update(dict.fromkeys(_duplicates(links), "duplicate"))
        return dict(bindings=links, revision=fingerprint(links), binding_conflicts=conflicts)

    def report(self, task_id, search_id, manifest_id):
        files = self._files(task_id, search_id, manifest_id)
        return self._report(task_id, manifest_id, files)

    def _report(self, task_id, manifest_id, files):
        with self.connection() as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT document FROM local_matches WHERE task_id=? AND manifest_id=?",
                (task_id, manifest_id),
            ).fetchone()
            result = json.loads(row[0]) if row else {"status": "not_checked", "candidates": {}}
            result.update(self._binding_report(db, task_id, files, result.get("unavailable", {})))
            return result

    def scan(self, task_id, search_id, manifest_id):
        files = self._files(task_id, search_id, manifest_id)
        locations = self.locations(task_id)

        def latest(db):
            row = db.execute("SELECT json_extract(document,'$.id') FROM local_matches WHERE task_id=? AND manifest_id=?",
                             (task_id, manifest_id)).fetchone()
            return row[0] if row else None

        started = time.monotonic()
        report = {
            "id": str(uuid.uuid4()),
            "checked_at": now(),
            "status": "checked",
            "inspected": 0,
            "errors": [],
            "candidates": {},
            "locations_sha256": fingerprint(locations),
        }
        wanted = {}
        for file in files:
            wanted.setdefault(file["filename"].casefold(), []).append(file)
        seen, visited = set(), set()
        total = 0

        def problem(message):
            report["status"] = "partial"
            if len(report["errors"]) < 12:
                # 挂载盘可能带有无法解码的子目录名，不应使整个匹配结果无法显示。
                report["errors"].append(str(message)[:450].encode("utf-8", "backslashreplace").decode())

        def permitted():
            if (
                report["inspected"] >= MAX_ENTRIES
                or total >= MAX_MATCHES
                or time.monotonic() - started >= MAX_SECONDS
            ):
                problem("达到时间或数量上限，请缩小登记范围")
                return False
            return True

        def candidate(path, origin, saved=None):
            nonlocal total
            if path in seen or path.name.casefold() not in wanted:
                return
            seen.add(path)
            try:
                signature = check_path(path)
            except (OSError, ValidationError) as exc:
                problem(f"{path} · {exc}")
                return
            for f in wanted[path.name.casefold()]:
                rows = report["candidates"].setdefault(f["id"], [])
                if len(rows) >= 20 or total >= MAX_MATCHES:
                    problem("同名文件过多，未列出全部结果")
                    return
                basis = "name"
                if f.get("bytes") is not None:
                    basis = "name_size" if f["bytes"] == signature[2] else "size_mismatch"
                if (
                    saved
                    and saved["id"] == f["id"]
                    and saved.get("file_attrs") == signature
                    and saved.get("sha256")
                    and basis != "size_mismatch"
                ):
                    basis = "download_record"
                rows.append(
                    {
                        "id": str(uuid.uuid4()),
                        "path": str(path),
                        "attrs": signature,
                        "source": origin,
                        "basis": basis,
                    }
                )
                total += 1

        # 仅在明确点击匹配时查本任务的已下载文件和已登记影像。
        with self.connection() as db:
            previous = latest(db)
            links = self._bindings(db, task_id, {f["id"] for f in files})
            rows = db.execute(
                """SELECT j.target_directory,f.state FROM download_jobs j
                JOIN download_files f ON j.id=f.job_id WHERE j.task_id=? AND j.status='completed'
                ORDER BY coalesce(json_extract(f.state,'$.checked_at'),j.created_at) DESC,j.rowid DESC LIMIT ?""",
                (task_id, MAX_ENTRIES + 1),
            )
            for root, document in rows:
                if not permitted():
                    break
                report["inspected"] += 1
                state = json.loads(document)
                candidate(Path(root) / state["relative_path"], "download", state)
        with self.tasks.connection() as db:
            for row in db.execute(
                """SELECT p.path FROM products p JOIN task_products t ON t.product_id=p.id
                                     WHERE t.task_id=? LIMIT ?""",
                (task_id, MAX_ENTRIES + 1),
            ):
                if not permitted():
                    break
                report["inspected"] += 1
                candidate(Path(row[0]), "catalog")
        for location in locations:
            pending = [Path(location["path"])]
            while pending:
                folder = pending.pop()
                if (folder, location["recursive"]) in visited:
                    continue
                if not permitted():
                    break
                visited.add((folder, location["recursive"]))
                if location["recursive"]:
                    visited.add((folder, False))
                try:
                    with directory(folder) as handle, os.scandir(handle) as entries:
                        for entry in entries:
                            if not permitted():
                                break
                            report["inspected"] += 1
                            if entry.is_symlink() or entry.name.startswith("."):
                                continue
                            if entry.is_dir(follow_symlinks=False) and location["recursive"]:
                                pending.append(folder / entry.name)
                            elif entry.is_file(follow_symlinks=False):
                                candidate(folder / entry.name, "location")
                except (OSError, ValidationError) as exc:
                    problem(f"{folder} · {exc}")
        report["matched_files"] = sum(
            any(c["basis"] != "size_mismatch" for c in rows) for rows in report["candidates"].values()
        )
        # 仅显式匹配时复核既有引用，不删除或自动改绑。改绑后旧检查结论不再适用。
        unavailable = {}
        for fid, link in links.items():
            if any(c["path"] == link["path"] and c["attrs"] == link["attrs"]
                   for c in report["candidates"].get(fid, ())):
                continue
            if time.monotonic() - started >= MAX_SECONDS:
                problem("未能复核全部旧关联，请缩小登记范围")
                break
            try:
                if check_path(Path(link["path"])) == link["attrs"]:
                    continue
            except (OSError, ValidationError):
                pass
            unavailable[fid] = fingerprint(link)
        if unavailable:
            report["unavailable"] = unavailable
        if not locations and not report["inspected"]:
            report["status"] = "not_checked"
            report["errors"].append("尚未登记目录，本任务也没有已下载或已索引的影像")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if locations != self._locations(db, task_id):
                raise ConflictError("登记位置发生变化，请重新匹配")
            if latest(db) != previous:
                raise ConflictError("另一个窗口已更新匹配结果，请核对最新候选")
            db.execute(
                "INSERT OR REPLACE INTO local_matches VALUES(?,?,?)",
                (task_id, manifest_id, json.dumps(report)),
            )
            report.update(self._binding_report(db, task_id, files, unavailable))
        return report

    def bind(self, task_id, search_id, payload):
        if (
            not isinstance(payload, dict)
            or set(payload) != {"manifest_id", "scan_id", "choices", "expected_revision"}
            or not isinstance(payload["choices"], dict)
            or not 1 <= len(payload["choices"]) <= 1000
        ):
            raise ValidationError("关联需要清单、本次匹配标识和明确的候选选择")
        manifest_id = payload["manifest_id"]
        files = self._files(task_id, search_id, manifest_id)
        ids = {f["id"] for f in files}
        if not set(payload["choices"]) <= ids:
            raise ValidationError("选择的本地关联不属于当前清单")
        original = self._report(task_id, manifest_id, files)
        bindings = original["bindings"]
        if payload["expected_revision"] != fingerprint(bindings):
            raise ConflictError("其他窗口已经更改关联，请刷新后再试")
        changes = {}
        for fid, cid in payload["choices"].items():
            if cid is None:
                changes[fid] = None
                continue
            if not payload["scan_id"] or payload["scan_id"] != original.get("id"):
                raise ConflictError("候选已变化，请重新匹配")
            selected = next((v for v in original["candidates"].get(fid, []) if cid == v["id"]), None)
            if not selected or selected["basis"] == "size_mismatch":
                raise ValidationError("无法关联此条目，未列出或大小不符")
            try:
                if check_path(Path(selected["path"])) != selected["attrs"]:
                    raise ConflictError("本地文件已变化，请重新匹配")
            except (OSError, ValidationError) as exc:
                raise ConflictError("本地文件已无法读取，请重新匹配") from exc
            changes[fid] = {
                **selected,
                "linked_at": now(),
                "scan_id": payload["scan_id"],
                "quality_status": "not_evaluated",
            }
        updated = {k: v for k, v in (bindings | changes).items() if v}
        if any(changes.get(fid) for fid in _duplicates(updated)):
            raise ValidationError("同一份本地文件不能对应本清单中的多个来源，请分开选择或解除重复关联")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT document FROM local_matches WHERE task_id=? AND manifest_id=?",
                (task_id, manifest_id),
            ).fetchone()
            if (
                row
                and json.loads(row[0])["id"] != original.get("id")
                or not row
                and "id" in original
                or self._bindings(db, task_id, ids) != bindings
            ):
                raise ConflictError("匹配记录或关联已更新，请刷新")
            for fid, value in changes.items():
                if value is None:
                    db.execute("DELETE FROM archive_bindings WHERE task_id=? AND file_id=?", (task_id, fid))
                else:
                    db.execute(
                        "INSERT OR REPLACE INTO archive_bindings VALUES(?,?,?)",
                        (task_id, fid, json.dumps(value)),
                    )
        return self.report(task_id, search_id, manifest_id)

    def import_images(self, task_id, search_id, manifest_id, *, expected_revision=None):
        files = self._files(task_id, search_id, manifest_id)
        report = self._report(task_id, manifest_id, files)
        if expected_revision is not None and expected_revision != report["revision"]:
            raise ConflictError("本地关联已变化，请核对最新位置后再登记")
        references, skipped = {}, []
        for file in files:
            link = report["bindings"].get(file["id"])
            if not link or file["display_only"] or file["role"] not in ("raw", "calibrated", "map_projected"):
                continue
            conflict = report["binding_conflicts"].get(file["id"])
            if conflict:
                issue = {"size_mismatch":"与清单大小不符", "duplicate":"同一文件已关联多个来源",
                         "unavailable":"原位置不可用或文件已变化"}[conflict]
                skipped.append(file["filename"]+" "+issue)
            else:
                references[Path(link["path"])] = link["attrs"]
        if skipped:
            reason = f"{len(skipped)} 个旧关联未登记，请重新匹配。包括 {skipped[0]}"
            if not references:
                raise ValidationError(reason)

        def confirm(db, staged, _stats):
            # 在目录事务提交前复核已暂存文件。附加的检索库只读至事务结束，
            # 不在遍历文件时持有关联写锁，也不影响其他登记入口。
            for path in staged:
                try:
                    if check_path(path) == references[path]:
                        continue
                except (OSError, ValidationError):
                    pass
                raise ConflictError(f"{path.name} 在登记时变化，本次未登记，请重新匹配")
            db.execute("ATTACH DATABASE ? AS archive_refs", (str(self.planner.searches.path),))
            if self._bindings(db, task_id, {f["id"] for f in files}) != report["bindings"]:
                raise ConflictError("登记期间本地关联已变化，本次未登记，请核对最新位置")

        result = self.catalog.import_references(task_id, references, before_commit=confirm)
        if skipped:
            result["errors"].append(reason)
        return result
