"""Exercise draft, selection, run lookup and task changes in an isolated desktop."""
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_archive import run_window
from test_workflow_board import sample_inputs


def main():
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,HOME=tmp,WORKBENCH_RENDERER="software"):
        app, tid = sample_inputs(Path(tmp))
        other = app.store.create_task(dict(name="空目录", goal="catalog"))["id"]
        app.basemaps.save_preferences(dict(source="2k",opacity=1.0,show_grid=True))
        ids = [p["id"] for p in app.catalog.references(tid)]
        with (patch.object(app.production, "start", side_effect=AssertionError("不能自动执行")) as start,
              patch.object(app.transfers, "start", side_effect=AssertionError("不能自动下载")) as transfer):
            print(run_window(app, dict(task=tid,other=other,ids=ids),script_name="desktop_planning_inputs.js"))
            start.assert_not_called()
            transfer.assert_not_called()
        assert app.store.get_task(tid)["revision"]==3
        assert app.store.get_task(tid)["goal"]=="stereo_dem"
        assert {p["id"] for p in app.catalog.references(tid) if p["selected"]}==set(ids)
        assert not app.production.list(tid)["items"]


if __name__=="__main__":
    main()
