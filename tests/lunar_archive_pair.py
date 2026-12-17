"""手动联网验收。仅下载两个固定的公开 NAC EDR 和相机缺少的 LRO 核，在独立库跑到 DEM、DOM。"""
import argparse
from pathlib import Path
import shutil
import tempfile
import time

from lunar_production import CASES, NAC, NAC_BOUNDS, SHA256, WorkbenchService, digest, execute

EDRS = tuple(name.split("_")[0] for name in NAC)
IMAGE_SIZE = 264467400


def acquire(service, task_id, target, code):
    planner = service.downloads
    result = service.searches.search(task_id, {"source":"lroc_nac", "text":code, "use_region":False})
    sid = result["id"]
    hit = next(item for item in result["items"] if item["product_id"] == code)
    service.searches.select(task_id, sid, {"ids":[hit["id"]], "selected":True})
    catalog = planner.catalog(task_id, sid, hit["id"])
    files = [item for item in catalog["files"] if item["filename"] == code+".IMG" and item["role"] == "raw"]
    if len(files) != 1:
        raise RuntimeError(f"{code} 未找到唯一的 NAC 原片")
    planner.select(task_id, sid, {"catalog_id":catalog["id"], "file_ids":[files[0]["id"]],
                                 "include_labels":False, "expected_revision":planner.cart(task_id,sid)["revision"]})
    cart = planner.check(task_id, sid)
    if cart["known_bytes"] != IMAGE_SIZE or cart["unknown_size_count"]:
        raise RuntimeError(f"{code} 与预期的产品体积不符，停止下载")
    manifest = planner.create(task_id, sid, {"target_directory":str(target), "expected_revision":cart["revision"]})
    if len(manifest["files"]) != 1:
        raise RuntimeError("文件数量不符")
    print("已核实产品", code, cart["known_bytes"], flush=True)
    transfers = service.transfers
    job = transfers.start(task_id, {"search_id":sid, "manifest_id":manifest["id"], "target_directory":str(target)})
    try:
        while job["status"] in ("queued","running"):
            time.sleep(1)
            job = transfers.get(task_id, job["id"])
    except KeyboardInterrupt:
        transfers.action(task_id, job["id"], "cancel")
        raise
    if job["status"] != "completed":
        raise RuntimeError(job["error"])
    path = target / manifest["files"][0]["relative_path"]
    sha = digest(path)
    if path.stat().st_size != IMAGE_SIZE or sha != job["files"][0]["sha256"] or sha != SHA256[path.name]:
        raise RuntimeError("下载记录与文件不符")
    transfers.import_images(task_id, job["id"], service.catalog)
    ref = next(item for item in service.catalog.references(task_id) if item["path"] == str(path))
    print("登记原片", code, sha, flush=True)
    return ref["id"], path


def run(args):
    folder = Path(tempfile.mkdtemp(prefix="nac-archive-", dir=args.output)).resolve()
    print("独立验收库", folder, flush=True)
    if shutil.disk_usage(folder).free < 16 * 1024**3:
        raise RuntimeError("需要至少 16 GiB 临时空间")
    service = WorkbenchService(folder)
    service.dependencies.configure({"prefix":str(args.prefix.resolve()), "isisdata":str(args.isisdata.resolve())})
    task = service.store.create_task({"name":"公开 NAC 原片到 DEM、DOM"})
    tid = task["id"]
    service.store.update_task(tid, {"revision":task["revision"], "task":{"name":task["name"]}, "bounds":NAC_BOUNDS})
    images = [acquire(service, tid, folder/"downloads", code) for code in EDRS]
    opts = dict(CASES["nac-pair"][2], image_ids=[img[0] for img in images], nac_spice=True, bundle=True)
    execute(service.production, tid, opts, [img[1] for img in images], archive_pair=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--isisdata", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="用来创建验收库的父目录，保留成果")
    parser.add_argument("--online", action="store_true", required=True, help="联网获取原片和核文件")
    run(parser.parse_args())
