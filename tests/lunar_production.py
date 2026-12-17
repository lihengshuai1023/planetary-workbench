"""可选月球实算验收。只在新建的隔离目录中运行，预先检查固定公共样例。"""

import argparse
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from planetary_workbench.production import ACTIVE, digest
from planetary_workbench.dependencies import child_environment
from planetary_workbench.service import WorkbenchService

NAC = ["M181058717LE_crop.cub", "M181073012LE_crop.cub"]
SHADOW = ["M013142801SE.cub", "M048942633SE.cub"]
EDR = "M117027072RE.IMG"
CDR = "M117027072RC.IMG"
DEM = "run-DEM.tif"
SHA256 = {
    "M181058717LE.IMG": "2e1e52f0b5337aba04ca782f6d87ef4c71e9ae617f275fa0f4800b676212bfa1",
    "M181073012LE.IMG": "b42db839236106d2767bcf930f49a4644ef6d9dbddc81cf152c3bef2d70d19a8",
    SHADOW[0]: "b429b44316e6e87332b0e1ad4c127bbd6e55e7f8bdb1ef08d862d6145563648c",
    SHADOW[1]: "a487eb72671318facb429418bc6d1ea29bb47d21742b4a2d2d066827325a87bb",
    NAC[0]: "4f93ea5ead3970fe0ba0425465190812b48ee4c5d24b812d82aa9a9a59a1c4a2",
    NAC[1]: "d415a3d679a40015a52efc759458eb1f804a60bbc86307806fbb3a9c4b901503",
    EDR: "dcbba3e5dc8ef0dfd81e74ed2de752d8635596ccec47da77fbe37e0b5388356e",
    CDR: "a4ff2d2c9910f7feeccaa6c790b1d906c55009d769134206a0dd368db774f2bc",
    DEM: "c5b313014f74ba9c85f1a2520b67c71295014ab0cc257e2dbdb5d37b0f9ad74d",
}
NAC_BOUNDS = {"west": 15.30, "east": 15.326, "south": -9.628, "north": -9.602}
CASES = {
    "nac-pair": (
        NAC,
        NAC_BOUNDS,
        {"mode": "stereo_dom", "resolution_m": 2, "dem_resolution_m": 4, "auto_margin": 384},
    ),
    "nac-reference": (NAC, NAC_BOUNDS, {"mode": "dom", "resolution_m": 2}),
    "nac-cdr": (
        [CDR],
        {"west": 71.945, "east": 71.96, "south": 42.984, "north": 42.998},
        {"mode": "geometry", "resolution_m": 2},
    ),
    "nac-edr": (
        [EDR],
        {"west": 71.945, "east": 71.96, "south": 42.984, "north": 42.998},
        {"mode": "geometry", "resolution_m": 2},
    ),
    "shadowcam": (
        SHADOW[:1],
        {"west": 8, "east": 9.5, "south": -89.331, "north": -89.316},
        {"mode": "geometry", "resolution_m": 2},
    ),
    "shadowcam-pair": (
        SHADOW,
        {"west": 27.4, "east": 28.7, "south": -89.108, "north": -89.087},
        {"mode": "stereo_dom", "resolution_m": 3, "dem_resolution_m": 8, "auto_margin": 1100},
    ),
}


def sample(root, name):
    path = root / name
    if name == DEM and not path.exists():
        path = root / "sample_run" / DEM
    if not path.is_file() or digest(path) != SHA256[name]:
        raise ValueError(f"缺少固定样例或内容不同 · {path}")
    return path.resolve()


def filtered_pair(service, tid, ids):
    nets = service.control
    run = nets.start(tid, {"ids": ids})
    rid = run["id"]
    try:
        while run["status"] in ACTIVE:
            time.sleep(.5)
            run = next(item for item in nets.history(tid) if item["id"] == rid)
    except KeyboardInterrupt:
        nets.cancel(tid, rid)
        raise
    if run["status"] != "succeeded":
        raise RuntimeError(run["message"])
    base = nets.detail(tid, rid, run["versions"][0]["id"])
    print("控制网初筛", base["summary"], flush=True)
    if base["stale"] or len(base["points"]) < 31:
        raise RuntimeError("控制网可用点不足或输入变化")
    worst = max((row for row in base["pairs"][0]["matches"] if row[6]), key=lambda row: row[5])
    result = nets.filter(tid, rid, {"base_version": base["version"], "excluded": [worst[6]], "save": True})
    if len(result["points"]) != len(base["points"])-1 or any(p["id"] == worst[6] for p in result["points"]):
        raise RuntimeError("手动排除未生效")
    print("复用筛选版本", result["version"], result["summary"], flush=True)
    return {"run_id": rid, "version": result["version"]}


def run(args):
    filenames, bounds, settings = CASES[args.case]
    paths = [sample(args.samples, name) for name in filenames]
    terrain = sample(args.samples, DEM) if args.case == "nac-reference" else None
    folder = Path(tempfile.mkdtemp(prefix="lunar-acceptance-", dir=args.output)).resolve()
    print("独立验收目录", folder, flush=True)
    service = WorkbenchService(folder)
    service.dependencies.configure(
        {"prefix": str(args.prefix.resolve()), "isisdata": str(args.isisdata.resolve())}
    )
    task = service.store.create_task({"name": "月球验收 " + args.case})
    tid = task["id"]

    def add(path):
        item = service.catalog.import_path(tid, str(path))
        if item["errors"]:
            raise RuntimeError(item["errors"])
        return next(r["id"] for r in service.catalog.references(tid) if r["path"] == str(path))

    opts = {**settings, "image_ids": [add(path) for path in paths]}
    if args.lro_archive:
        opts["nac_spice"] = True
    if args.matching:
        opts["matching"] = args.matching
    if args.bundle:
        opts["bundle"] = True
    config = {"name": task["name"]}
    if terrain:
        key = add(terrain)
        service.catalog.inspect_raster(tid, key, str(args.prefix.resolve()))
        config["reference_dem"] = {
            "product_id": key,
            "height_units": "m",
            "height_reference": "sphere_1737400",
        }
    service.store.update_task(tid, {"revision": 1, "task": config, "bounds": bounds})
    if args.control_network:
        opts.pop("auto_margin")
        opts["control_network"] = filtered_pair(service, tid, opts["image_ids"])
    execute(service.production, tid, opts, paths + ([terrain] if terrain else []))


def execute(jobs, tid, opts, paths, *, archive_pair=False):
    plan = jobs.plan(tid, opts)
    if archive_pair:
        budget = plan["snapshot"]["budget"]
        print("预计空间和辅助下载", budget, flush=True)
        if budget["lro_bytes"] > 600 * 1024**2:
            raise RuntimeError("核文件超过本项验收的 600 MiB 下载预算")
    if not plan["runnable"]:
        raise RuntimeError(plan["blockers"])
    rid = jobs.start(tid, {"options": opts, "hash": plan["hash"]})["id"]
    last = None
    try:
        while True:
            state = jobs.detail(tid, rid)
            if state["activity"] != last:
                last = state["activity"]
                print(last, flush=True)
            if state["status"] not in ACTIVE:
                break
            time.sleep(1)
    except KeyboardInterrupt:
        jobs.control(tid, rid, "cancel")
        raise
    verify_results(jobs, tid, rid, state, opts, paths, archive_pair=archive_pair)


def verify_results(jobs, tid, rid, state, opts, paths, *, archive_pair=False):
    if state["status"] != "succeeded" or state["invalid_steps"]:
        raise RuntimeError(state["error"] or state["invalid_steps"])
    expected = {
        "geometry": {"geometry-01"},
        "dom": {"reference", "ortho-01", "ortho-02", "mosaic"},
        "stereo_dom": {"stereo", "dem", "ortho-01", "ortho-02", "mosaic"},
    }
    if archive_pair:
        expected["stereo_dom"].update(("calibrate-01", "calibrate-02", "camera-01", "camera-02"))
    if opts.get("bundle"):
        expected["stereo_dom"].add("bundle")
    if not expected[opts["mode"]].issubset({s["id"] for s in state["completed"]}):
        raise RuntimeError("处理步骤不完整")
    for step in state["completed"]:
        folder = Path(state["directory"]) / step["id"]
        for file in step["files"]:
            if digest(folder / file["name"]) != file["sha256"]:
                raise RuntimeError("已归档的文件摘要不匹配")
            if file["role"] == "preview" and not jobs.preview(tid, rid, step["id"]).startswith(b"\x89PNG"):
                raise RuntimeError("预览图损坏")
        result = step["result"]
        if step["kind"] == "bundle":
            if "control_network" in opts:
                network = result["control_network"]
                if (not opts["control_network"].items() <= network.items()
                        or network["count"] != len(state["snapshot"]["control_network"]["matches"])
                        or not any(f["role"] == "control_match" for f in step["files"])):
                    raise RuntimeError("平差没有保留指定控制网的直接量测")
            for camera in result["adjustment"]:
                print(
                    camera["product_id"],
                    "相对平差前后中位残差",
                    camera["initial"]["median_px"],
                    camera["final"]["median_px"],
                )
            continue
        if step["kind"] == "stereo" and opts.get("auto_margin") and len(result["locations"]) != 2:
            raise RuntimeError("未反算出两幅匹配窗口")
        info = result.get("raster") or result["cloud"]
        if not 0 < info["valid_pixels"] <= info["area_pixels"]:
            raise RuntimeError("有效像元数量异常")
        print(
            step["id"],
            info["width"],
            "×",
            info["height"],
            "有效",
            info["valid_pixels"],
            "/",
            info["area_pixels"],
        )
    if opts["mode"] in ("stereo_dom", "dom"):
        prefix = state["snapshot"]["environment"]["prefix"]
        env = child_environment(prefix)
        env.update(GDAL_PAM_ENABLED="NO", PROJ_NETWORK="OFF")
        subprocess.run([str(Path(prefix) / "bin/python"), "-I", "-B", str(HERE / "lunar_pixels.py"),
                        state["directory"], str(opts["resolution_m"]), str(opts.get("dem_resolution_m", 0))],
                       check=True, env=env, timeout=90)
    for path in paths:
        if digest(path) != SHA256[path.name]:
            raise RuntimeError("验收输入发生变化")
    print("已检查实际产物、输入摘要与预览。精度待独立检核。", state["directory"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=CASES, default="nac-pair")
    parser.add_argument("--matching", choices=("asp_bm", "asp_mgm"), help="双景匹配算法")
    parser.add_argument("--bundle", action="store_true", help="双景立体前执行相对平差")
    parser.add_argument("--control-network", action="store_true", help="NAC 先构网、筛选，再用保存的同名点全幅平差")
    parser.add_argument("--samples", type=Path, required=True, help="已解包的样例目录")
    parser.add_argument("--prefix", type=Path, required=True, help="ISIS / ASP 环境根目录")
    parser.add_argument("--isisdata", type=Path, required=True)
    parser.add_argument("--output", type=Path, help="新验收库的父目录，默认系统临时目录。验收后保留成果")
    parser.add_argument(
        "--lro-archive", action="store_true", help="允许 nac-edr 或 nac-cdr 从 NASA NAIF 获取所需 LRO 核文件"
    )
    args = parser.parse_args()
    if args.control_network:
        if args.case != "nac-pair":
            parser.error("--control-network 仅用于 nac-pair")
        args.bundle = True
    if (args.matching or args.bundle) and not args.case.endswith("-pair"):
        parser.error("--matching 和 --bundle 仅用于双景立体处理")
    if args.lro_archive and args.case not in ("nac-edr", "nac-cdr"):
        parser.error("--lro-archive 仅用于 nac-edr 和 nac-cdr")
    run(args)


if __name__ == "__main__":
    main()
