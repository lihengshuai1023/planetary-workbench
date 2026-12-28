"""Display-only resection smoke on isolated registered cameras. No production is started."""
import argparse
import base64
from io import BytesIO
from pathlib import Path
from time import monotonic
from PIL import Image
import numpy as np

from lunar_pair_survey import setup
from planetary_workbench.auditstate import fingerprint


def run(root,step,sensors,level,check_before):
    app,tid,body=setup(root)
    engine=app.smart.cameras
    opts=dict(step=step,pixel_sigma=.5,position_sigma=.5,spacing=10.,rmse=10.,visibility_m=600.,surface="camera")
    start=monotonic()
    task=app.store.get_task(tid)
    result=engine.run(tid,dict(body,settings=opts))
    base=fingerprint(result)
    print("previews",round(monotonic()-start,2),result["coverage"],"preflight",result.get("before"))
    if check_before:
        if not result.get("before"):
            raise ValueError("缺少同一批相机和研究区的初始复核。请先在测试目录运行 lunar_preflight.py，并使用相同的 --step。")
        assert result["before"]["settings_equal"] and result["before"]["terrain_equal"]
    for sensor in sensors:
        row=max((r for r in result["candidates"] if r["sensor"]==sensor),key=lambda v:v["valid"])
        summary=engine.view(tid,dict(token=result["token"],key=row["key"]))
        assert len(summary["pictures"])==2
        for j,which in enumerate(["sample",level]):
            before=monotonic()
            name=row["scenes"][0]
            req=dict(token=result["token"],scene=name,level=which)
            data=engine.picture(tid,req)
            if not j:
                assert summary["pictures"][0]==data
            else:
                assert not data["reused"] and engine.picture(tid,req)==dict(data,reused=True)
            raw=base64.b64decode(data.pop("image"),validate=True)
            img=Image.open(BytesIO(raw))
            ar=np.asarray(img)
            assert ar.shape==(result["grid"]["height"],result["grid"]["width"],4)
            assert (ar[:,:,3]==255).any() and ar[:,:,3].astype(bool).sum()<=result["grid"]["cells"]
            assert np.unique(ar[:,:,0]).size>20
            print(round(monotonic()-before,2),data)
            (root/(name+"-"+which+".png")).write_bytes(raw)
    assert fingerprint(result)==base
    repeat=engine.run(tid,dict(body,settings=opts))
    assert repeat["reused"]==len(body["ids"]) and repeat["coverage"]==result["coverage"]
    assert app.store.get_task(tid)==task
    print("previews OK")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("root",type=Path)
    p.add_argument("--step",type=int,default=8)
    p.add_argument("--sensors",nargs="+",default=["shadowcam"],choices=("shadowcam","nac"))
    p.add_argument("--level",default="medium",choices=("medium","fine"))
    p.add_argument("--check-before",action="store_true")
    args=p.parse_args()
    run(args.root.resolve(),args.step,args.sensors,args.level,args.check_before)
