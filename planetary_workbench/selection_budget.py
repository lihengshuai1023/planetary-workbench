"""按一套选片方案的全部缺项核算下载预算，原始清单和选片预估保持不变。"""

import hashlib
import json
import time

from . import download_manifest as archive
from .archive_files import strong_etag, verified_files
from .domain import ConflictError, ValidationError
from .effective_coverage import scene_id
from .production_inputs import check_source


def missing_primary_notice(scenes):
    names = "、".join(sorted(scenes)[:3])
    return (f"{names} 等 {len(scenes)} 景" if len(scenes) > 3 else names) + (
        " 原计划仅补 XML，本地 CUB 主文件缺失或无法核实。请恢复主文件并复核，或重新计算选片后应用方案。已下载文件保留。")


def _label_base(hit):
    # 只核对保存时的路径和文件属性。XML 与 CUB 内容的一致性仍由登记流程验证。
    if hit.get("state") != "label":
        return False
    try:
        check_source(hit)
    except (KeyError, TypeError, ValueError, RuntimeError, OSError, ValidationError):
        return False
    return True


def _ids(plan):
    return list(dict.fromkeys(mid for mid in (plan.get("manifest_ids") or [plan.get("manifest_id")]) if mid))


def _plan(db, tid, sid, mid):
    """补单会沿用已成功的清单。即使已换方案，也要取仍包含该清单的最后一版。"""
    tables = {r[0] for r in db.execute("""SELECT name FROM sqlite_master
        WHERE type='table' AND name IN ('smart_plans','selection_history')""")}
    if "smart_plans" in tables:
        row = db.execute("SELECT document FROM smart_plans WHERE task_id=? AND search_id=?", (tid, sid)).fetchone()
        if row:
            current = json.loads(row[0])
            if mid in _ids(current):
                return current
    if "selection_history" in tables:
        row = db.execute("""SELECT document FROM selection_history
            WHERE task_id=? AND search_id=? AND (json_extract(document,'$.manifest_id')=? OR
                EXISTS (SELECT 1 FROM json_each(document,'$.manifest_ids') WHERE value=?))
            ORDER BY version DESC LIMIT 1""", (tid, sid, mid, mid)).fetchone()
        if row:
            return json.loads(row[0])
    return None


def _completed(db, tid, sid, ids):
    """按文件去重。已下载后再次命中同一目录，不能把第一次下载从总预算中抹掉。"""
    result = {}
    if not ids or not db.execute("SELECT 1 FROM sqlite_master WHERE name='download_jobs'").fetchone():
        return result
    for fid, size, reused in db.execute("""SELECT f.file_id, json_extract(f.state,'$.total_bytes'),
            json_extract(f.state,'$.reused') FROM download_jobs j JOIN download_files f ON j.id=f.job_id
            WHERE j.task_id=? AND j.search_id=? AND j.manifest_id IN (SELECT value FROM json_each(?))
            AND json_extract(f.state,'$.status')='completed' AND json_extract(f.state,'$.sha256') IS NOT NULL
            ORDER BY j.created_at DESC,j.rowid DESC""", (tid, sid, json.dumps(ids))):
        if type(size) is int and size > 0 and (fid not in result or result[fid][1]):
            result[fid] = (size, bool(reused))
    return result


class Budget:
    """总额是已下载与待下载的去重文件量，不含本地复用，也不等同于网络流量。"""

    def __init__(self, db, tid, sid, plan, mid=None):
        ids = _ids(plan)
        limit = plan.get("options", {}).get("budget")
        items = {item["scene"]: item["local"] for item in plan["items"]}
        pending = set(plan.get("pending", []))
        files, scenes, part = {}, {}, set()
        for key in ids:
            row = db.execute("SELECT document FROM download_manifests WHERE task_id=? AND search_id=? AND id=?",
                             (tid, sid, key)).fetchone()
            if not row:
                raise ConflictError("选片方案的分份清单不完整，请重新应用方案")
            for file in verified_files(json.loads(row[0])):
                fid = file["id"]
                files.setdefault(fid, file)
                scenes.setdefault(fid, set()).update(scene_id(o["product_id"]) for o in file["origins"])
                if key == mid:
                    part.add(fid)
        covered = {s for group in scenes.values() for s in group}
        primary = {s for fid, group in scenes.items() if files[fid]["role"] in ("raw", "calibrated") for s in group}
        labels_only = {s for fid, group in scenes.items() if files[fid]["role"] == "label" for s in group}
        labels_only = (labels_only & pending) - primary
        # 旧版复核可能已把 label 改写为 invalid/download，不能再用同景 XML 抵扣主文件。
        self.missing_primary = {s for s in labels_only if not _label_base(items.get(s, {}))}
        self.blocked = {fid: scenes[fid] & self.missing_primary for fid in part if scenes[fid] & self.missing_primary}
        missing = (pending - primary - labels_only) | self.missing_primary
        checks = {}
        if files:
            planner = archive.DownloadPlanning
            _, cart = planner._cart(db, tid, sid)
            keys = list(files)
            for start in range(0, len(keys), 500):
                checks.update(planner._checks(db, tid, sid, set(keys[start:start+500]), cart))
        completed = _completed(db, tid, sid, ids)
        self.evidence, self.part, self.unchecked = {}, {}, []
        paid = reused = received = known = unknown = labels = label_bytes = unknown_labels = changed = 0
        digest = hashlib.sha256()
        digest.update(json.dumps([tid, sid, plan.get("version"), ids, mid, limit, sorted(missing)]).encode())
        for fid, file in sorted(files.items()):
            check = checks.get(fid, file)
            size = check["bytes"] if archive._known(check) and (
                fid in checks or archive._fresh(check.get("checked_at"))) else None
            etag = check.get("etag")
            tag = etag if strong_etag(etag) else None
            conflict = bool(size and (file.get("bytes") not in (None, size) or (
                tag and strong_etag(file.get("etag")) and tag != file["etag"])))
            state = "pending"
            if fid in completed:
                size, local = completed[fid]
                state = "reused" if local else "downloaded"
            elif all(items.get(s, {}).get("available") and s not in pending for s in scenes[fid]):
                # 「复核本地」后才认领，普通目录中仅同名或待核实的文件不抵扣。
                state = "reused"
            if state == "reused":
                reused += 1
            else:
                if state == "downloaded":
                    paid += size
                    received += 1
                elif size is None:
                    self.unchecked.append((check.get("checked_at") or "", file))
                known += size or 0
                unknown += size is None
            if file["role"] == "label":
                labels += 1
                if state != "reused":
                    label_bytes += size or 0
                    unknown_labels += size is None
            changed += conflict
            if fid in part:
                self.part[fid] = dict(bytes=size, state=state, changed=conflict)
                if size and not conflict:
                    self.evidence[fid] = dict(bytes=size, etag=tag)
            digest.update(json.dumps([fid, size, tag, state, conflict]).encode())
        over = max(0, known - limit) if limit is not None else 0
        uncertain = bool(unknown or missing or changed)
        estimate = plan.get("snapshot", {})
        self.summary = dict(
            version=plan.get("version"), parts=len(ids), file_count=len(files), budget=limit,
            estimated_bytes=estimate.get("bytes"), estimated_unknown=estimate.get("unknown_sizes", 0),
            known_bytes=known, unknown_size_count=unknown, unresolved_scenes=len(missing),
            label_count=labels, label_bytes=label_bytes, unknown_labels=unknown_labels,
            downloaded_count=received, downloaded_bytes=paid, reused_count=reused,
            local_scenes=sum(bool(v.get("available")) for k, v in items.items() if k not in covered),
            label_only_scenes=len(labels_only - self.missing_primary),
            missing_primary_scenes=len(self.missing_primary),
            missing_primary_notice=missing_primary_notice(self.missing_primary) if self.missing_primary else "",
            changed=changed, over_bytes=over, checkable=len(self.unchecked),
            status="over" if over else "unverified" if uncertain else "within" if limit is not None else "unlimited",
            requires_confirmation=limit is not None and bool(over or uncertain))
        self.token = digest.hexdigest()

    def report(self):
        return dict(self.summary, files=self.part, token=self.token)

    def require_primary(self, ids=None):
        # 可继续取得其他景的文件，不能把重新确认预算当作补齐本景主文件的授权。
        missing = self.missing_primary if ids is None else {s for fid in ids for s in self.blocked.get(fid, ())}
        if missing:
            raise ConflictError(missing_primary_notice(missing))

    def confirm(self, ids, confirmation):
        self.require_primary(ids)
        if any(self.part[fid]["changed"] for fid in ids):
            raise ConflictError("归档大小或版本与原清单不符，请重新核对来源并应用方案")
        if confirmation is not None and confirmation != self.token:
            raise ConflictError("整套方案的清单、大小或复用情况已变化，请刷新预算并重新确认")
        if self.summary["budget"] is None:
            return {}
        if not confirmation and (self.summary["requires_confirmation"] or
                                 any(self.part[fid]["state"] == "reused" for fid in ids)):
            raise ConflictError("整套方案超出预算、仍有未核实项或选中已复用文件，请先核对预算并明确确认继续")
        return {fid: self.evidence[fid] for fid in ids if fid in self.evidence}


def for_manifest(db, tid, sid, mid):
    plan = _plan(db, tid, sid, mid)
    return Budget(db, tid, sid, plan, mid) if plan else None


def review(planner, tid, sid, mid, *, check=False):
    """GET 仅读本地。用户主动检查时按原清单来源分批发 HEAD，不改普通待选及冻结文件。"""
    manifest = planner.get(tid, sid, mid)
    if not manifest.get("smart_selection"):
        return {}
    with planner.searches.connection() as db:
        db.execute("BEGIN")
        budget = for_manifest(db, tid, sid, mid)
    if not budget:
        return {}
    if not check or not budget.unchecked:
        return budget.report()
    results, started = [], time.monotonic()
    for _, file in sorted(budget.unchecked, key=lambda v: v[0])[:archive.SIZE_LIMIT]:
        if planner.size_stopping.is_set() or time.monotonic() - started >= 30:
            break
        result = archive.check_file(file)
        results.append((file["origins"][0]["product_id"], file, result))
        if result.get("source_busy"):
            break
    with planner.searches.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if not _plan(db, tid, sid, mid):
            raise ValidationError("原选片记录已移除，未保存核对结果")
        planner._save_sizes(db, tid, sid, results)
        current = for_manifest(db, tid, sid, mid)
        return dict(current.report(), checked_this_time=len(results),
                    failed_this_time=sum(not archive._known(r) for _, _, r in results))
