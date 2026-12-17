"""在临时工作台模拟截断与补全，验证真实桌面 API、取消检索及切换历史。"""

import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from desktop_archive import FIXTURES, WorkbenchService, download_manifest, run_window, online_search
from test_search_batches import Portal, shadowcam_rows


def main():
    with tempfile.TemporaryDirectory() as folder:
        service = WorkbenchService(Path(folder))
        service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
        task = service.store.create_task({"name": "影像分批检索"})
        rows = shadowcam_rows()
        for i, row in enumerate(rows):
            row["url"] = "/mds/shadowcam_published/" + str(i)
        with patch.object(online_search, "fetch", side_effect=Portal(rows, unavailable=True)):
            first = service.searches.search(task["id"], {"text":"M", "use_region":False})
        service.searches.select(task["id"], first["id"], {"ids":[first["items"][0]["id"]],"selected":True})
        portal = Portal(rows)

        def delayed(url):
            time.sleep(1)
            return portal(url)

        links = (FIXTURES / "file_links_shadowcam.html").read_bytes().splitlines()
        raw = b"\n".join(row for row in links if b"Primary Raw" in row)

        def product_page(url, canonical):
            return url, raw.replace(b"M013049982S", canonical.rsplit("/", 1)[1].encode())

        with patch.object(download_manifest, "read_product_page", side_effect=product_page):
            result = run_window(service, {"task":task["id"], "old":first["id"]},
                                script_name="desktop_batches.js", response=delayed, timeout=100)
        assert len(service.searches.history(task["id"])) == 2
        saved = service.downloads.history(task["id"], first["id"])
        assert len(saved) == 2
        groups = [service.downloads.get(task["id"], first["id"], item["id"]) for item in saved]
        assert [entry["file_count"] for entry in groups] == [2, 1000]
        assert len({f["id"] for group in groups for f in group["files"]}) == 1002
        print("WebKit 分批进度、取消、历史补全、尾页、清单容量与续选通过", result)


if __name__ == "__main__":
    main()
