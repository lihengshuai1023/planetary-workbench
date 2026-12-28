"""对已去重的检索候选核验足迹。原始记录保留，外接框不能替代轮廓。"""

import hashlib
import json
import zlib
import re

from . import footprint_geometry as geometry, footprint_labels, search_spatial, search_window
from .domain import ValidationError

# ShadowCam Archive SIS §6.3，首字母是观测目标，尾字母才是产品级别。
_TARGETS = {"C": "calibration", "E": "earth", "S": "star"}
_SHADOWCAM = re.compile(r"([MCES])[0-9]{9}S[EC]")


def non_lunar(row):
    if row.get("instrument") == "ShadowCam":
        match = _SHADOWCAM.fullmatch(row["product_id"])
        if match:
            return _TARGETS.get(match[1])
    return None


def _decode(raw):
    if not raw.get("pgg_search"):
        return None
    try:
        return search_spatial.raw_outline(raw)
    except (ValueError, TypeError, RuntimeError, ImportError, OverflowError):
        return None
    except Exception as exc:
        from shapely.errors import GEOSException
        if not isinstance(exc, GEOSException):
            raise
        return None


def _source(row):
    """保留经过拓扑检查的原始轮廓。已估算的四角不能在重试时升级成来源轮廓。"""
    evidence = row.get("footprint_audit", {})
    if evidence.get("local_product_id"):
        # 原记录保留当时的证据。再次核验须走 _local_matches，重查任务引用、文件和标签。
        return None
    status = evidence.get("status")
    if status not in ("estimated", "pending") and row.get("footprint") and geometry.check(row["footprint"]):
        return row["footprint"]
    raw = _decode(row.get("raw_metadata") or {})
    if raw and geometry.check(raw):
        return raw
    return None


def _same_time(a, b):
    from .stereo_pairs import utc
    a, b = utc(a), utc(b)
    return a is not None and b is not None and abs(a-b) <= 2


def _local_matches(store, task_id, pending):
    """只信本任务登记且仍与索引一致的月球标签。文件名、用户自填框和预览不作依据。"""
    from .filechecks import inspect_reference
    from .stereo_pairs import local_scene

    with store.connection() as db:
        rows = db.execute("""SELECT p.path, p.id, p.size, p.mtime_ns, p.metadata_signature, p.metadata
                      FROM products p JOIN task_products tp ON tp.product_id=p.id
                      WHERE tp.task_id=? AND json_type(p.metadata,'$.label_metadata.fields.footprint')='object'""",
                          (task_id,))
        for record in rows:
            meta = json.loads(record["metadata"])
            fields = meta["label_metadata"]["fields"]
            if (not fields.get("instrument") or not fields.get("product_id") or
                    str(fields.get("target", "")).lower() != "moon" or meta.get("label_conflicts")):
                continue
            scene = local_scene(dict(fields, path=record["path"], conflicts=False))
            if scene not in pending or not geometry.check(fields["footprint"]):
                continue
            if inspect_reference(record, include_metadata=True)["status"] == "attributes_match":
                yield scene, fields.get("observed_at"), fields["footprint"], {
                    "source": "本任务的月球影像标签", "local_product_id": record["id"]}


def _history_matches(searches, task_id, pending, original):
    from .stereo_pairs import _matching_rows, identity

    with searches.connection() as db:
        history = db.execute("""SELECT id FROM searches WHERE task_id=? AND id<>?
                             ORDER BY created_at DESC, rowid DESC""", (task_id, original or ""))
        for (sid,) in history:
            if not pending:
                return
            for row in _matching_rows(db, sid, pending):
                scene = identity(row["product_id"])
                if scene not in pending or row.get("instrument") != pending[scene]["instrument"]:
                    continue
                # 不从历史快照链反复复制推断，只用该记录本身的来源数据。
                if row.get("footprint_audit"):
                    continue
                outline = _source(row)
                if outline:
                    yield scene, row.get("observed_at"), outline, {"source": "同任务历史检索", "search_id": sid}


def _refresh(row):
    """按单景编号重查 SER，仅采纳同数据集、同产品和相同观测时刻的结果。"""
    from . import online_search as online

    source = "shadowcam" if row["instrument"] == "ShadowCam" else "lroc_nac"
    # 旧检索有独立 CDR 行。复核必须精确查原产品，不能换成同景 EDR。
    level = "CDR" if source=="lroc_nac" and row["product_id"].endswith(("LC","RC")) else ""
    criteria = online.criteria(dict(source=source, text=row["product_id"], use_region=False, product_type=level), {})
    data, digest = online.fetch(online.query_url(criteria))
    rows, _ = online._unpack(data, criteria)
    matches = [v for v in rows if v["identifier"] == row["product_id"]
               and _same_time(v.get("start_time"), row.get("observed_at"))]
    if len(matches) == 1:
        outline = _decode(matches[0])
        if outline and geometry.check(outline):
            return outline, dict(source="SER 单景目录复查", response_sha256=digest)
    return None


class Audit:
    def __init__(self, searches, document, report, original=None):
        from .online_search import _NAC_ID
        self.searches = searches
        self.task_id = document["task_id"]
        self.original = original
        self.report = report
        self.window = None
        # SER 关键词匹配可能同时返回左右相机，完整编号只接受对应的那一景。
        self.nac_scene = None
        if document.get("nac_metadata")=="EDR" and (match := _NAC_ID.fullmatch(document["criteria"]["text"])):
            self.nac_scene = match[1].upper()
        if document["criteria"].get("bounds"):
            self.window = search_window.Window(document["criteria"]["bounds"])
        self.total = document.get("total_loaded")
        if self.total is None and document["criteria"]["source"] == "shadowcam":
            self.total = document.get("received")
        self.unavailable = set()
        self.removed = {"shadowcam": 0, "lroc_nac": 0}
        self.counts = dict.fromkeys(("checked", "excluded", "calibration", "earth", "star", "recovered",
                                    "estimated", "remaining", "bounds_only", "multiple_targets", "outside", "errors"), 0)
        if original:
            self.counts["original_search_id"] = original
            previous = document.get("footprint_audit") or {}
            for name in ("excluded", "calibration", "earth", "star", "outside"):
                self.counts[name] = previous.get(name, 0)

    def progress(self):
        self.report(stage="verify_footprints", processed=self.counts["checked"], total=self.total,
                    remaining=self.counts["remaining"], excluded=self.counts["excluded"])

    def _unresolved(self, row):
        raw = row.get("raw_metadata") or {}
        if raw.get("pgg_search"):
            try:
                import shapely
            except ImportError:
                return None, dict(status="pending", source="SER 目录",
                                  reason="请在基础配置中补齐 Shapely，再核验目录轮廓")
        previous = row.get("footprint_audit") or {}
        label = {k: previous[k] for k in ("bounds", "url", "version") if k in previous}
        failed = False
        reason = "目录未提供足迹" if not raw.get("pgg_search") else "原始足迹坐标或形状无法通过核验"
        trusted = (row.get("source_url") and raw.get("identifier") == row["product_id"]
                   and raw.get("start_time") and re.fullmatch(r"M[0-9]{9,10}[LRS][EC]", row["product_id"])
                   and (row.get("instrument") != "ShadowCam" or
                        raw.get("image_name") in (None, row["product_id"][:-1])))
        if trusted and self.original:
            self.progress()
            if "ser" not in self.unavailable:
                try:
                    refreshed = _refresh(row)
                    if refreshed:
                        return refreshed[0], dict(status="recovered", reason="产品编号和观测时间一致", **refreshed[1])
                except ValidationError:
                    self.unavailable.add("ser")
            if "ser" in self.unavailable:
                failed = True
                reason += "，单景目录暂不可用"
        if trusted and not getattr(self, "offline", False) and row["instrument"] == "ShadowCam" and _SHADOWCAM.fullmatch(row["product_id"]):
            self.progress()
            if not label and "pds" not in self.unavailable:
                try:
                    label = footprint_labels.lookup(raw)
                    if outline := label.get("geometry"):
                        return outline, dict(status="recovered", source="ShadowCam 官方原片标签",
                                             reason="观测号、时间和月球足迹顶点通过核验",
                                             url=label["url"], version=label["version"])
                except footprint_labels.SourceUnavailable:
                    self.unavailable.add("pds")
                except footprint_labels.MissingLabel:
                    reason += "，官方未提供可用的足迹或投影范围"
                except footprint_labels.MultipleTargets as exc:
                    return None, dict(status="pending", source="ShadowCam 官方原片标签",
                                      reason=str(exc), multiple_targets=True)
                except ValidationError as exc:
                    reason += "，" + str(exc)[:120]
                    failed = True
            if not label and "pds" in self.unavailable:
                reason += "，官方标签暂不可用"
                failed = True
        if failed:
            self.counts["errors"] += 1
        if label:
            reason += "。官方投影标签仅提供外接范围，不能据此计算覆盖率"
        estimate = geometry.repair(_decode(raw), raw, label.get("bounds"))
        if estimate:
            return estimate, dict(status="estimated", source="目录四角与影像中心",
                                  reason="按原始四角重排，几何覆盖仅供估算，不参与立体像对筛选", **label)
        return None, dict(status="pending", source="ShadowCam 官方投影标签" if label else "SER 目录",
                          reason=reason, **label)

    def _resolve(self, groups):
        from .stereo_pairs import identity

        # 同批仅为无合格轮廓的少数景查历史。EDR/CDR 共享证据，左右相机分开。
        pending = {}
        for _, row in groups:
            scene = identity(row["product_id"])
            if scene and (scene.endswith("S") == (row.get("instrument") == "ShadowCam")):
                pending[scene] = row
        matches = {}
        for lookup in (_local_matches(self.searches.store, self.task_id, pending),
                       _history_matches(self.searches, self.task_id, pending, self.original)):
            if not pending:
                break
            for key, moment, outline, origin in lookup:
                if key in pending and _same_time(moment, pending[key].get("observed_at")):
                    matches[key] = moment, outline, dict(status="recovered", reason="观测、相机和时间一致", **origin)
                    del pending[key]
                if not pending:
                    break
            lookup.close()
        for group, row in groups:
            scene = identity(row["product_id"])
            match = matches.get(scene) if scene and (scene.endswith("S") == (row.get("instrument") == "ShadowCam")) else None
            if match and _same_time(match[0], row.get("observed_at")):
                yield group, match[1], match[2]
            else:
                yield group, *self._unresolved(row)

    def apply(self, groups):
        """每组对应一个景号。返回组顺序与源一致，原始元数据从不覆盖。"""
        from .online_search import scene_rows
        self.progress()
        keep, missing = [], []
        for index, group in enumerate(groups):
            if index % 100 == 0:
                self.progress()
            row = group[0]
            if self.nac_scene and row["instrument"]=="LROC NAC" and row["product_id"][:-1]!=self.nac_scene:
                self.removed["lroc_nac"] += len(group)
                continue
            if target := non_lunar(row):
                self.counts["checked"] += 1
                self.counts["excluded"] += 1
                self.counts[target] += 1
                self.removed["shadowcam"] += len(group)
                continue
            keep.append(group)
            primary = next(scene_rows(group)) if len(group) > 1 else row
            outline = _source(primary)
            note = primary.get("footprint_audit")
            for other in group:
                if other["id"] == primary["id"] or not _same_time(primary.get("observed_at"), other.get("observed_at")):
                    continue
                alternate = _source(other)
                if bool(alternate) != bool(outline):
                    outline = outline or alternate
                    note = dict(status="recovered", source="同景另一产品", reason="相机和观测时间一致")
                    break
            if not outline:
                missing.append((group, primary))
                continue
            self.counts["checked"] += 1
            if note and note.get("status") == "recovered":
                self._attach(group, outline, note)
            elif not primary.get("footprint") and (self.original or not search_spatial.preview_outline(primary)):
                self._attach(group, outline, dict(status="recovered", source="原始目录轮廓",
                                                 reason="按月球球面重新核验原始坐标"))
        outside = set()
        for group, outline, note in self._resolve(missing):
            self.counts["checked"] += 1
            if self.counts["checked"] % 100 == 0:
                self.progress()
            if outline and note["status"] == "recovered" and self.window and not self.window.overlaps(outline):
                self.counts["outside"] += 1
                self.removed["shadowcam" if group[0]["instrument"] == "ShadowCam" else "lroc_nac"] += len(group)
                outside.add(group[0]["id"])
                continue
            self._attach(group, outline, note)
        self.progress()
        return [group for group in keep if group[0]["id"] not in outside]

    def _attach(self, group, outline, note):
        status = note["status"]
        if status == "pending":
            self.counts["remaining"] += 1
            self.counts["bounds_only"] += int("bounds" in note)
            self.counts["multiple_targets"] += int(bool(note.get("multiple_targets")))
        else:
            self.counts[status] += 1
        for item in group:
            item.update(footprint=outline, footprint_audit=note)
            if status != "pending" or item.get("footprint_status") != "optional_dependency_missing":
                item["footprint_status"] = status

    def finish(self, document):
        removed = sum(self.removed.values())
        if removed:
            document.setdefault("before_audit", document["received"])
            document["received"] -= removed
            if document.get("total_reported") is not None:
                document["total_reported"] -= removed
            if "source_counts" in document:
                for source, count in self.removed.items():
                    document["source_counts"][source] -= count
        document.update(window_unknown=self.counts["remaining"], footprint_audit=self.counts)
        self.progress()


class DirectoryAudit(Audit):
    """仅跨任务复用来源可验证的足迹，绝不缓存其他任务的标签、选择或覆盖率。"""
    def __init__(self, searches, document, report, connections):
        super().__init__(searches,document,report)
        self.connections=connections
        self.counts["reused"]=0
        self.offline=document["criteria"].get("directory_mode")=="offline" or not document["batch_count"]

    def _unresolved(self,row):
        # 官方补回的轮廓可能落在本次检索框外。只缓存轮廓，是否入选每次重新判断。
        if row["instrument"]!="ShadowCam":
            return super()._unresolved(row)
        db=self.connections["shadowcam"]
        key=hashlib.sha256(b"xml-outline-v1"+json.dumps(row["raw_metadata"],sort_keys=True).encode()).digest()
        saved=db.execute("SELECT result FROM proofs WHERE signature=?",(key,)).fetchone()
        if saved:
            shape, note = json.loads(zlib.decompress(saved[0]))
            if shape:
                self.counts["reused"]+=1
                return shape, note
            if self.offline:
                # 仅供定位和说明，不作为有效足迹，也不能阻止下次联网补查。
                return None, note
        outline,note=super()._unresolved(row)
        if ((outline and note.get("source")=="ShadowCam 官方原片标签") or
                (not outline and ("bounds" in note or note.get("multiple_targets")))):
            blob=zlib.compress(json.dumps([outline,note]).encode())
            db.execute("INSERT OR REPLACE INTO proofs VALUES(?,?)",(key,blob))
        return outline,note

    def apply(self, groups):
        from .online_search import _normalize_rows
        slots, pending, keys = [], [], {}
        for source,raw in groups:
            key=hashlib.sha256(b"public-outline-v1"+json.dumps(raw,sort_keys=True,separators=(',',':')).encode()).digest()
            db=self.connections[source]
            found=db.execute("SELECT result FROM proofs WHERE signature=?",(key,)).fetchone()
            if found:
                group=json.loads(zlib.decompress(found[0]))
                for item,metadata in zip(group,raw):
                    item["raw_metadata"]=metadata
                note=group[0].get("footprint_audit")
                if note:
                    self._attach(group,group[0]["footprint"],note)
                self.counts["reused"]+=1
                self.counts["checked"]+=1
                slots.append(group)
            else:
                group=_normalize_rows(raw,{"source":source})
                keys[group[0]["id"]]=(db,key,len(slots))
                slots.append(None)
                pending.append(group)
        for group in super().apply(pending):
            db,key,index=keys[group[0]["id"]]
            slots[index]=group
            note=group[0].get("footprint_audit")
            if note and (note["status"]!="recovered" or note["source"] not in
                         ("原始目录轮廓","同景另一产品")):
                continue
            evidence=[{k:v for k,v in item.items() if k!="raw_metadata"} for item in group]
            blob=zlib.compress(json.dumps(evidence,ensure_ascii=False).encode(),1)
            db.execute("INSERT OR REPLACE INTO proofs VALUES(?,?)",(key,blob))
        for db in self.connections.values():
            db.commit()
        return [group for group in slots if group is not None]
