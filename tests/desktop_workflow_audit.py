"""小型离线总览回归。仅审计一个临时文件，禁止生产或下载。"""
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_archive import WorkbenchService,run_window
from test_production import shadow


def main():
    with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,HOME=tmp,WORKBENCH_RENDERER="software"):
        root=Path(tmp)
        app=WorkbenchService(root/"state")
        app.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
        task=app.store.create_task(dict(name="输入检查",goal="catalog"))["id"]
        other=app.store.create_task(dict(name="镶嵌路线",goal="catalog"))["id"]
        for product in ("M013142801SE","M013142817SE"):
            app.catalog.import_path(task,str(shadow(root/(product+".cub"),product)))
        ids=[ref["id"] for ref in app.catalog.references(task)]
        app.catalog.select(task,ids[:1])
        with (patch.object(app.production,"start",side_effect=AssertionError("禁止生产")) as start,
              patch.object(app.transfers,"start",side_effect=AssertionError("禁止下载")) as transfer):
            print(run_window(app,dict(task=task,other=other,ids=ids),script_name="desktop_workflow_audit.js",timeout=35))
            start.assert_not_called()
            transfer.assert_not_called()
        runs=app.jobs.list(task)
        assert len(runs)==1 and runs[0]["status"]=="completed"
        assert app.store.get_task(other)["goal"]=="catalog"


if __name__=="__main__":
    main()
