"""自定义命令桌面实测。可用 PLANETARY_TEST_CRATER_PAIR 指定含 images 和 csv 的样例目录。"""
import os
from pathlib import Path
import shutil
import sys
import tempfile

from desktop_archive import WorkbenchService, run_window
from planetary_workbench.production import digest


DEMO = """from pathlib import Path
import argparse
parser = argparse.ArgumentParser()
parser.add_argument("image",type=Path)
parser.add_argument("--aux",type=Path,required=True)
parser.add_argument("--gain",type=float,required=True)
parser.add_argument("--output",type=Path,required=True)
args = parser.parse_args()
args.output.write_text(f"{args.image.stat().st_size} {args.aux.read_text()} {args.gain}")
"""


def main(capture=None):
    with tempfile.TemporaryDirectory(prefix="desktop-custom-") as folder:
        root = Path(folder)
        service = WorkbenchService(root / "state")
        service.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
        tid = service.store.create_task({"name":"月球撞击坑匹配"})["id"]
        script = root / "影像信息.py"
        script.write_text(DEMO)
        aux = root / "标签.txt"
        aux.write_text("测试标签")
        images = []
        pair = os.environ.get("PLANETARY_TEST_CRATER_PAIR")
        if pair:
            (root/"images").mkdir()
            (root/"csv").mkdir()
            for path in sorted((Path(pair)/"images").glob("*.tif"))[:2]:
                shutil.copyfile(path, root/"images"/path.name)
                csv = Path(pair)/"csv"/(path.stem+".csv")
                shutil.copyfile(csv, root/"csv"/csv.name)
                service.catalog.import_path(tid, str(root/"images"/path.name))
                images.append(path.name)
            assert len(images) == 2
            image = images[0]
        else:
            image = "test.tif"
            (root/image).write_bytes(b"II*\0demo")
            service.catalog.import_path(tid, str(root/image))
        originals = {p:digest(p) for p in root.rglob("*") if p.is_file() and "state" not in p.parts}
        fixture = dict(task=tid, program=str(script), python=sys.executable, aux=str(aux), image=image, images=images)
        if prefix := os.environ.get("PLANETARY_TEST_GDAL_PREFIX"):
            service.dependencies.configure({"prefix":prefix,"isisdata":None})
            fixture["sgbm"]=True
        result = run_window(service, fixture, capture, script_name="desktop_custom.js")
        assert all(digest(p)==expected for p,expected in originals.items())
        runs = service.commands.history(tid)
        outputs = {f["name"]:Path(f["path"]) for run in runs for f in run["outputs"]}
        assert "测试标签" in outputs["result.txt"].read_text()
        if pair:
            crater = next(r for r in runs if r["name"]=="matchcrater")
            summary = service.commands.table(tid, crater["id"], "crater-summary.csv")
            assert len(summary["rows"]) == 1 and int(summary["rows"][0][-1]) > 0
            print(crater["message"])
        print("WebKit 自定义命令实测通过",result)


if __name__ == "__main__":
    main()
