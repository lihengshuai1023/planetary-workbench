"""三景模拟产品页。测试分批、暂停和打开指定清单，全程禁止启动下载。"""

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_archive import FIXTURES, WorkbenchService, download_manifest, online_search, run_window
from test_transfers import Body


def main():
    with tempfile.TemporaryDirectory() as folder:
        service = WorkbenchService(Path(folder))
        service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
        task = service.store.create_task({"name": "清单小样"})["id"]
        fixture = json.loads((FIXTURES / "ser_shadowcam.json").read_text())
        row = fixture[0]["data"][0]
        fixture[0].update(total_count=3, data=[
            dict(row, identifier=f"M{i:09d}SE", url=f"/mds/shadowcam_published/{i}") for i in range(3)])
        with patch.object(online_search, "fetch", return_value=(fixture, "fixture")):
            page = service.searches.search(task, {"use_region": False, "text": "M"})
        service.searches.select(task, page["id"], {"ids": [i["id"] for i in page["items"]], "selected": True})
        links = (FIXTURES / "file_links_shadowcam.html").read_bytes()
        requests = []

        def product(url, **kwargs):
            i = int(url.split("/")[-1])
            assert i in range(3)
            requests.append(i)
            return Body(url, links.replace(b"M013049982", f"M{i:09d}".encode()))

        with patch.object(service.transfers, "start", side_effect=AssertionError("禁止下载")), \
             patch.object(download_manifest, "BATCH_SIZE", 1):
            result = run_window(service, {"task": task}, script_name="desktop_series.js",
                                response=fixture, archive_request=product)
        assert sorted(requests) == [0, 1, 2], requests
        assert len(service.downloads.history(task, page["id"])) == 2
        assert not service.downloads.cart(task, page["id"])["file_count"]
        print("WebKit 三景两份独立清单，暂停、继续及指定清单打开通过", result)


if __name__ == "__main__":
    main()
