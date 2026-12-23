"""Read back image-plane farthest gaps and individual solve counts in test libraries.

Checks a previously frozen measurement and its original images, never changes a
network. Direct links are checked once per endpoint. The independent reference
calculation uses GEOS and does not read tune or check residuals.
"""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
import csv
import io
import math

from shapely.geometry import MultiPoint

from planetary_workbench.control_support import inspect
from planetary_workbench.production import document
from planetary_workbench.service import WorkbenchService


def replay(root):
    assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp")
    app = WorkbenchService(root/"app")
    runs = 0
    for file in sorted(root.glob("app/control/*/*/solutions/*/solution.json")):
        f = document(file)
        s = document(file.parent/"state.json")
        if s["status"] != "succeeded":
            continue
        tid, rid, sid = f["task_id"], f["run_id"], f["id"]
        net = app.control.detail(tid,rid,f["version"])
        ids = {p["id"] for p in net["points"]}
        assert all(t.get("status") == "fit" or k not in ids for k,t in net.get("overrides",{}).items())
        binding = {k:s[k] for k in ("run_id","version","id","solution_sha256")}
        plan = document(file.parent/"plan.json")
        accepted, rejected = defaultdict(set), defaultdict(set)
        products = {c["product_id"]:i for i,c in enumerate(plan["cameras"])}
        raw = app.adjustments.export(tid,rid,sid,"measurements.csv").decode("utf-8-sig")
        for row in csv.DictReader(io.StringIO(raw)):
            key = row["point_id"]
            assert key in ids
            (rejected if row["rejected"] == "True" else accepted)[products[row["product_id"]]].add(key)
        assert sum(map(len,accepted.values())) == f["diagnostics"]["fit_residuals_px"]["n"]
        graph = inspect(app.control,tid,rid,dict(view="network",base_version=f["version"],binding=binding))
        before, after = graph["original"], graph["adjusted"]
        assert before["points"] == sum(len(p["measures"])>1 for p in net["points"])
        for key in ("components","articulations","edges"):
            assert before[key] == net["support"][key]
        assert before["critical"] == len(net["support"]["single_tracks"])
        expected = {(a,b): n for g in f["groups"] for a,b,n in g["pair_support"] if n}
        assert expected == {(p["left"],p["right"]):p["points"] for p in after["links"]}
        assert set(after["articulations"]) == {i for g in f["groups"] for i in g["support"]["articulations"]}
        assert set(after["weak_edges"]) == {tuple(sorted(e)) for g in f["groups"] for e in g["support"]["weak_edges"]}
        anchors = {g["anchor"] for g in f["groups"]}
        assert {c["index"] for c in after["scenes"] if c["anchor"]} == anchors
        totals = Counter()
        original = []
        largest = []
        for i,img in enumerate(net["images"]):
            result = inspect(app.control,tid,rid,dict(index=i,base_version=f["version"],binding=binding))
            count = Counter(result["counts"])
            assert count["retained"]+count["unpaired"] == len(accepted[i])
            assert count["rejected"] == len(rejected[i])
            assert dict(result["partners"]) == {p["left"]+p["right"]-i:p["points"] for p in before["links"]
                                                 if i in (p["left"],p["right"])}
            single_xyz = sum(len(p["measures"])==1 and p["id"] in accepted[i] for p in net["points"])
            assert after["scenes"][i]["points"] + single_xyz == count["retained"]
            assert sum(count.values()) == img["measures"] == result["original"]["total"]
            xy = [(x,y) for p in net["points"] for j,x,y in p["measures"] if j == i]
            assert math.isclose(result["original"]["outside_pct"],
                                100*(1-MultiPoint(xy).convex_hull.area/img["width"]/img["height"]),abs_tol=1.e-6)
            lines = sorted({-1,img["height"],*(math.floor(y+.5) for x,y in xy)})
            longest = max(b-a-1 for a,b in zip(lines,lines[1:]))
            assert (result["original"]["line_gap"] or {}).get("count",0) == longest
            original.append(100-result["original"]["outside_pct"])
            largest.append((result["support"]["line_gap"] or {}).get("pct",0))
            totals.update(count)
        print(root.name, sid[:8], f["options"]["mode"], len(net["images"]), dict(totals),
              "links",before["edges"],"->",after["edges"],"components",after["count"],"median hull pct", round(median(original),3), "median longest gap pct",round(median(largest),3))
        runs+=1
    assert runs


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("roots",type=Path,nargs="+")
    for root in parser.parse_args().roots:
        replay(root.resolve())
