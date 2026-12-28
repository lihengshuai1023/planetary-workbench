"""仅用四个临时索引条目检查处理页的像对范围，不运行生产或读取远程数据。"""
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_archive import WorkbenchService, run_window
from test_stereo_pairs import add_local


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        service=WorkbenchService(root/"state")
        try:
            service.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
            tid=service.store.create_task({"name":"像对来源"})["id"]
            add_local(service,tid,root,suffix=".cub")
            for n in (1,2):
                path=root/f"M10300000{n}RE.IMG"
                path.write_bytes(b"fixture")
                Path(str(path)+".meta.json").write_text(json.dumps({"product_id":path.stem}))
                service.catalog.import_path(tid,str(path))
            ids=[item["id"] for item in service.catalog.list(tid)]
            service.catalog.select(tid,ids[1:])
            forbidden=AssertionError("禁止联网读取、下载或运行生产")
            with (patch.object(service.tiles,"tile",side_effect=forbidden) as tiles,
                  patch.object(service.transfers,"start",side_effect=forbidden) as downloads,
                  patch.object(service.production,"start",side_effect=forbidden) as production):
                run_window(service,dict(task=tid,ids=ids[:2][::-1],selected=ids[1:],no_outline=ids[2:]),script_name="desktop_pair_sources.js")
                for guard in (tiles,downloads,production):
                    guard.assert_not_called()
            assert [item["id"] for item in service.catalog.list(tid) if item["selected"]]==ids[1:]
            print("处理页像对来源、替换确认、单景保护和目录勾选隔离通过")
        finally:
            service.downloads.close()


if __name__=="__main__":
    main()
