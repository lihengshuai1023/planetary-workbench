"""三份临时文件，两个任务共用。只验证选择和任务引用，不读像元。"""
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_archive import WorkbenchService,run_window


def main():
    with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,HOME=tmp,WORKBENCH_RENDERER="software"):
        root=Path(tmp)
        app=WorkbenchService(root/"state")
        app.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
        first=app.store.create_task(dict(name="移除引用"))["id"]
        other=app.store.create_task(dict(name="保护参考地形"))["id"]
        files=[root/name for name in ("alpha.tif","bravo.tif","terrain.tif")]
        for path in files:
            path.write_bytes(b"local input fixture")
            for task in (first,other):
                app.catalog.import_path(task,str(path))
        for task in (first,other):
            app.catalog.select_all(task,True)
        dem=next(v["id"] for v in app.catalog.references(other) if v["path"]==str(files[-1]))
        app.store.update_task(other,dict(revision=1,region=None,task=dict(name="保护参考地形",
            reference_dem=dict(product_id=dem,height_units="unknown",height_reference="unknown"))))
        with (patch.object(app.production,"start",side_effect=AssertionError("禁止生产")) as start,
              patch.object(app.transfers,"start",side_effect=AssertionError("禁止下载")) as transfer):
            print(run_window(app,dict(task=first,other=other),script_name="desktop_catalog_unlink.js",timeout=28))
            start.assert_not_called()
            transfer.assert_not_called()
        assert not app.catalog.references(first)
        assert sum(r["selected"] for r in app.catalog.references(other))==3
        assert app.store.get_task(other)["reference_dem"]["product_id"]==dem
        assert all(path.read_bytes()==b"local input fixture" for path in files)


if __name__=="__main__":
    main()
