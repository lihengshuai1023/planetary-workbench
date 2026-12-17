"""在临时库和离线 NAC 夹具上验证极区框选、按景合并、筛选与跨页排序。"""

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_archive import Body, FIXTURES, WorkbenchService, run_window


def nac_catalog(url, **kwargs):
    if kwargs.get("method") == "HEAD":
        sizes = {"M100000059RE.IMG": 132236232, "M100000059RC.IMG": 264467400, "M100000059RC_pyr.tif": 232000}
        return Body(url, b"", total=sizes[url.rsplit("/", 1)[1]])
    assert url.endswith(("M100000059RE", "M100000059RC")), url
    links = (FIXTURES / "file_links_lroc.html").read_bytes()
    return Body(url, links.replace(b"M117027072R", b"M100000059R"))


def main(capture=None):
    from shapely.geometry import Polygon

    with tempfile.TemporaryDirectory() as folder:
        service = WorkbenchService(Path(folder))
        service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
        task = service.store.create_task({"name": "月球南极 · 框选测试", "goal": "stereo_dem"})
        other = service.store.create_task({"name": "另一任务"})
        response = json.loads((FIXTURES / "ser_lroc.json").read_text())
        group = response[0]
        rows = []
        templates = {row["edr_cdr_indicator"]: row for row in group["data"] if row["identifier"][-2] == "R"}
        # 成对产品分散在不同的原始页，合并后应得到两页、共 60 景。面积随序号单调增加。
        for n in range(60):
            lat = -89.87 + n / 140
            footprint = Polygon([(lon, lat) for lon in (45, 135, -135, -45)])
            for level in (("EDR", "CDR") if n % 2 else ("CDR", "EDR")):
                template = templates[level]
                product = f"M1000000{n:02d}R{level[0]}"
                rows.append(dict(template, identifier=product, url=template["url"].rsplit("/", 1)[0] + "/" + product,
                                 pgg_search=footprint.wkb_hex, image_lines=52165 + n,
                                 resolution=1.50125 - n / 100, incidence_angle=88 + n / 100))
        group.update(data=rows[::2] + rows[1::2], total_count=len(rows))
        with patch("desktop_archive.fixture_request", nac_catalog):
            result = run_window(service, {"task": task["id"], "other": other["id"]}, capture,
                                script_name="desktop_polar.js", response=response)
        print("WebKit 极区框选、NAC 按景合并与结果排序通过", result)


if __name__ == "__main__":
    main()
