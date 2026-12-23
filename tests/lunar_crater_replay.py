"""Check detector table binding and crater proposal ID pairs without running YOLO."""
import argparse
import csv
from io import StringIO
import hashlib
import json
from pathlib import Path

from planetary_workbench import control_craters as catalogs,crater_links as linker
from planetary_workbench.domain import ValidationError


def replay(root):
    results=[]
    for path in sorted(root.glob("实例_R*/result.json")):
        d=json.loads(path.read_bytes())
        cfg=d["settings"]
        views=d["sources"]
        gt=views[0]["geotransform"]
        assert gt==views[1]["geotransform"] and gt[1]==-gt[5] and not gt[2] and not gt[4]
        grid=dict(resolution_m=gt[1],extent=[gt[0],None,None,gt[3]],width=views[0]["width"],height=views[0]["height"])
        opts=catalogs.options(dict(confidence=cfg["selected_score"],cap=cfg["cap"],cell=cfg["cell_size"],
            allocation=cfg["policy"],min_diameter=8.,max_diameter=300.,minimum=3,ratio=2.,
            gate=cfg["fit_gate_m"]/gt[1],min_side=20.,max_side=650.,shape=.035,distortion=20.),cfg["geo_search_m"]/gt[1])
        items=[]
        for view,tab in zip(views,d["catalogs"],strict=True):
            raw=(path.parent/tab["path"]).read_bytes()
            assert hashlib.sha256(raw).hexdigest()==tab["sha256"]
            assert hashlib.sha256(Path(view["file"]).read_bytes()).hexdigest()==view["sha256"]
            text=StringIO()
            writer=csv.DictWriter(text,fieldnames=catalogs.ARCHIVE,extrasaction="ignore")
            writer.writeheader()
            writer.writerows(json.loads(raw))
            data=text.getvalue().encode()
            rows,meta=catalogs.parse(data,grid,dict(opts,max_saturation=None if view["id"]=="NAC" else .1),view["id"])
            if rows:
                wrong=dict(grid,extent=[gt[0]+50,None,None,gt[3]])
                try:
                    catalogs.parse(data,wrong,opts,view["id"])
                except ValidationError:
                    pass
                else:
                    raise AssertionError("mismatched affine accepted")
            assert not meta["source"] or meta["source"]==view["id"]
            items.append(rows)
        selected=[linker.choose(v,opts) for v in items]
        print(path.parent.name,"selected",list(map(len,selected)),d["n_nodes"])
        assert list(map(len,selected))==d["n_nodes"]
        methods=linker.match(*selected,opts)
        all_ids=set()
        for name,r in methods.items():
            expected={(p["nac_id"],p["sc_id"]) for p in d["methods"][name]["pairs"]}
            ids={tuple(p["ids"]) for p in r["pairs"]}
            all_ids.update(ids)
            print(name,"pairs",len(ids),"reference",len(expected),"different",len(expected^ids),"shift",r.get("offset_px"))
            assert ids==expected
        hints,counts=linker.nominate(*items,opts)
        print("nominations",len(hints),counts)
        assert {tuple(p["ids"]) for p in hints}==all_ids
        results.append(len(hints))
    assert len(results)>=2 and 0 in results and max(results)>0


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    replay(p.parse_args().root.resolve())
