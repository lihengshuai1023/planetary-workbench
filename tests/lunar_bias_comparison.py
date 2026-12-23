"""Independent inspection of the desktop paired statistics on a scratch task.

Use an unordered keyed join, restricted to existing TUNING outputs. No
reprojection, database access, final-orbit evaluation or camera updates.
"""
import argparse
import csv
import json
from pathlib import Path

import numpy as np
from planetary_workbench.service import WorkbenchService


def record(root,app,k):
    if not k.endswith("-tune") or Path(k).name!=k:
        raise ValueError("仅核验调参组")
    info=json.loads((root/(k+".json")).read_text())
    api=lambda action,**body: app.results.request(info["task"],info["id"],action,body)
    data=api("layers")
    folder=root/"app"/"production"/info["task"]/info["id"]
    snap=json.loads((folder/"snapshot.json").read_text())
    assert snap["laser"]["purpose"]=="tune" and info["hash"]==json.loads((folder/"state.json").read_text())["hash"]
    with open(folder/"results"/"residuals"/"spot-residuals.csv",encoding="utf-8-sig",newline="") as stream:
        table={(r["id"],r["orbit"],r["x"],r["y"],r["height"]):r for r in csv.DictReader(stream)}
    assert len(table)==snap["laser"]["n"]
    return api,dict(run=info["id"],version=data["version"],layer="residuals/product"),table


def verify(root,first,second):
    app=WorkbenchService((root/"app").resolve())
    try:
        api,a,A=record(root,app,first)
        _,b,B=record(root,app,second)
        assert set(A)==set(B)
        a.pop("run")
        result=api("compare",**a,peer=b)
        print("raster common",result["common"],"cells")
        spots=result["spots"]
        print("points",spots["n"],"orbits",spots["orbits"],"sampled cells",len(spots["cells"]))
        for item in spots["layers"]:
            field=item["role"]+"_dem_minus_lola_m"
            keys=[k for k in A if A[k][field] and B[k][field]]
            assert len(keys)==item["common"]
            gained=sum(1 for k in A if not A[k][field] and B[k][field])
            lost=sum(1 for k in A if A[k][field] and not B[k][field])
            assert (item["gained"],item["lost"])==(gained,lost)
            if not keys:
                assert item["a"] is item["b"] is None
                continue
            orbits=np.array([k[1] for k in keys])
            assert len(np.unique(orbits))==item["orbits"]
            for k,table in (("a",A),("b",B)):
                values=np.array([float(table[idx][field]) for idx in keys])
                orbit_rmse=np.mean([np.mean(values[orbits==i]**2) for i in sorted(set(orbits))])**.5
                assert np.isclose(item["orbit_rmse_"+k],orbit_rmse,rtol=1.e-10)
                for name,expected in (("rmse",np.mean(values**2)**.5),("bias",np.mean(values)),
                                      ("p95",np.percentile(abs(values),95)),("median",np.median(values))):
                    assert np.isclose(item[k][name],expected,rtol=1.e-10)
            print(item["role"],item["common"],gained,lost,"rmse",item["a"]["rmse"],item["b"]["rmse"],
                  "bias",item["a"]["bias"],item["b"]["bias"],"better/worse",item["better"],item["worse"])
        main=spots["layers"][0]
        assert sum(c["n"] for c in spots["cells"])==main["common"]==sum(v["n"] for v in spots["support"].values())
        for c in spots["cells"]:
            for key in ("best","worst"):
                if p:=c[key]:
                    t=next(k for k in A if k[0]==p["spot"])
                    assert float(t[2])==p["x"] and float(t[3])==p["y"]
                    assert float(A[t]["product_dem_minus_lola_m"])==p["a"]
                    assert float(B[t]["product_dem_minus_lola_m"])==p["b"]
                    assert int(A[t]["cell"])==c["cell"]
    finally:
        app.results.close()


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("first")
    p.add_argument("second")
    args=p.parse_args()
    verify(args.root,args.first,args.second)
