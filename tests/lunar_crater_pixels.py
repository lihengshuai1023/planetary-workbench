"""Use read-only HNP independent-area raster pairs with their archived detections.

The left image of these controls is a mosaic. Neither image is offered to
the camera adjustment. No detector or external experiment code is run.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import os

from planetary_workbench import control_ground,control_craters
from planetary_workbench.dependencies import child_environment


def replay(path,prefix):
    data=json.loads(path.read_bytes())
    views=data["sources"]
    image_files=[Path(i["file"]) for i in views]
    for source,file in zip(views,image_files):
        assert hashlib.sha256(file.read_bytes()).hexdigest()==source["sha256"]
    gt=views[0]["geotransform"]
    assert gt==views[1]["geotransform"]
    grid=dict(width=views[0]["width"],height=views[0]["height"],resolution_m=gt[1],
              extent=[gt[0],gt[3]+gt[5]*views[0]["height"],gt[0]+gt[1]*views[0]["width"],gt[3]])
    records=data["catalogs"]
    tables=[]
    options=control_ground.options(dict(methods=[],stride=0,search=150))
    spec=control_craters.options(dict(gate=8.,minimum=3,confidence=.4,min_diameter=8.,max_diameter=300.,
             cell=500,allocation="cap",cap=10,min_side=20.,max_side=650.,shape=.035,distortion=20.),150)
    for view,meta in zip(views,records):
        source=path.parent/meta["path"]
        assert hashlib.sha256(source.read_bytes()).hexdigest()==meta["sha256"]
        csv=source.with_suffix(".csv")
        raw=csv.read_bytes() if csv.is_file() else (",".join(control_craters.ARCHIVE)+"\n").encode()
        parsed,report=control_craters.parse(raw,grid,dict(spec,max_saturation=.1 if view["id"]!="NAC" else None),view["id"])
        assert report["total"]==len(json.loads(source.read_bytes()))
        tables.append(parsed)
    cfg=dict(tables=tables,settings=spec,algorithm=hashlib.sha256(control_craters.LINKER.read_bytes()).hexdigest())
    payload=dict(worker=str(control_ground.WORKER),images=list(map(str,image_files)),options=options,spec=cfg)
    code="""
from osgeo import gdal
import runpy,json,sys,cv2 as cv
from collections import Counter
gdal.UseExceptions()
cv.setNumThreads(1)
q=json.load(sys.stdin)
api=runpy.run_path(q["worker"])
a,b=[gdal.Open(f,gdal.GA_ReadOnly) for f in q["images"]]
assert a.GetGeoTransform()==b.GetGeoTransform()
o=q["options"]
seeds,evidence=api["crater_hints"](q["spec"],o)
proposed,rejected=Counter(),Counter()
measured=list(api["candidates"](a,b,o,[],rejected,proposed,seeds))
screened=api["screen"](measured,o,rejected)
print(json.dumps(dict(evidence=evidence,n=len(seeds),measured=measured,screened=screened,
                      proposed=proposed,rejected=rejected),allow_nan=False))
"""
    with TemporaryDirectory() as tmp:
        env=child_environment(str(prefix))
        env.update(HOME=tmp,TMPDIR=tmp,GDAL_PAM_ENABLED="NO",PROJ_NETWORK="OFF")
        proc=subprocess.run([str(prefix/"bin/python"),"-I","-B","-c",code],cwd=tmp,env=env,timeout=120,
                            input=json.dumps(payload),text=True,capture_output=True)
        if proc.returncode:
            raise RuntimeError(proc.stderr)
        out=json.loads(proc.stdout)
    print(path.parent.name,out["evidence"],"hints",out["n"],"measured",len(out["measured"]),
          "screened",len(out["screened"]),out["rejected"])
    assert out["n"]==len(data["methods"]["vote"]["pairs"])
    ids=set()
    for m in out["measured"]:
        key=tuple(m["crater"]["ids"])
        assert key not in ids and m["method"]=="landmark"
        ids.add(key)
        assert m["a"]!=m["b"] and m["roundtrip"]<=options["consistency"]
        print(key,*(round(v,3) for v in (m["corr"],m["reverse_corr"],m["roundtrip"])))
    for source,file in zip(views,image_files):
        assert hashlib.sha256(file.read_bytes()).hexdigest()==source["sha256"]


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    args=parser.parse_args()
    cases=sorted(args.root.glob("实例_R*/result.json"))
    if not cases:
        parser.error("没有找到可核验的 实例_R*/result.json")
    for case in cases:
        replay(case,Path(os.environ["PLANETARY_TEST_GDAL_PREFIX"]))

