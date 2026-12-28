"""Offline WebKit regression on two tiny synthetic rasters, in a disposable task."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from desktop_archive import run_window
from test_production_rasters import PREFIX,prepare,wait_for


def check(root):
    service,tid,ids=prepare(root,PREFIX)
    service.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
    reader=service.results
    def mosaic(blend):
        opts=dict(mode="mosaic",image_ids=ids,resolution_m=30,confirm_ortho=True,blend=blend)
        plan=service.production.plan(tid,opts)
        run=service.production.start(tid,dict(options=opts,hash=plan["hash"]))["id"]
        assert wait_for(service.production,tid,run,timeout=25)["status"]=="succeeded"
        return run,reader.request(tid,run,"layers",{})
    try:
        peer,b=mosaic("mean")
        rid,a=mosaic("first")
        layer=next(x for x in b["layers"] if x["role"]=="count")
        reference=dict(run=peer,version=b["version"],sha256=layer["sha256"],layer=layer["id"],band=1)
        reader.request(tid,rid,"series_save",dict(version=a["version"],layer=layer["id"],band=1,peers=[reference]))
        target=root/"质检 交付"
        target.mkdir()
        fixture=dict(task=tid,run=rid,peer=peer,step=layer["step"],delivery=str(target))
        result=run_window(service,fixture,script_name="desktop_mosaic_sources.js",timeout=75)
        versions=service.production.list(tid)["versions"]
        assert versions["version"]==3 and versions["restored_from"]==1 and versions["product"]["id"]==peer
        folder,=target.iterdir()
        doc=json.loads((folder/"report.json").read_text())
        assert doc["comparison"]["common"]>0 and doc["comparison"]["results"][0]["rmse"]==0
        assert [v["run"] for v in doc["comparison"]["versions"]]==[rid,peer]
        for name in ("mosaic-sources.csv","comparison.csv","comparison-pairs.csv","comparison-sites.csv"):
            assert (folder/name).is_file() and name in (folder/"SHA256SUMS").read_text()
        assert str(root) not in json.dumps(doc,ensure_ascii=False)
        print("普通镶嵌来源定位、版本对照和交付",result)
    finally:
        reader.close()


if __name__=="__main__":
    if not PREFIX:
        raise SystemExit("请设置 PLANETARY_TEST_GDAL_PREFIX")
    with TemporaryDirectory(prefix="lunar-mosaic-") as wd,patch.dict(
            os.environ,HOME=wd,WORKBENCH_RENDERER="software",ISISDATA=""):
        check(Path(wd))
