"""Numerical comparison on read-only inputs, separate from control-group production.

Run in the selected scientific environment. All copies and output live in
a fresh test folder. No archived programs or pickled objects are loaded.
"""
import argparse
from pathlib import Path
import hashlib
import json
import os
import shutil
import numpy as np

from planetary_workbench.height_native import Cameras


def prepare(folder,archive,inputs):
    inventory=json.loads((archive/"current_nominal_cube_label_inventory.json").read_text())
    folder.mkdir(mode=0o700)
    for i,key in enumerate(sorted(inventory)):
        original=inputs/Path(key).name
        meta=inventory[key]
        with original.open("rb") as src,(folder/f"scene-{i}.cub").open("xb") as out:
            h=hashlib.sha256(src.read(meta["label_bytes_read"]).rstrip(b"\r\n")).hexdigest()
            assert h==meta["label_sha256"] and original.stat().st_size==meta["file_bytes"]
            src.seek(0)
            shutil.copyfileobj(src,out,length=4*1024**2)


def compare(label,actual,expected,tol):
    value=float(np.abs(actual-expected).max())
    print(label,value,flush=True)
    assert value<=tol


def run(root,archive,inputs,solve):
    folder=root/"replay"
    if inputs:
        prepare(folder,archive,inputs)
    os.chdir(folder)
    data=np.load(archive/"fresh_nominal_rays_and_triangulation.npz",allow_pickle=False)
    fit=~data["held"]
    n=int(fit.sum())
    assert n==546
    scenes=np.tile(np.arange(3),n)
    track=np.arange(n).repeat(3)
    obs=data["observations"][fit].reshape(-1,2)
    initial=data["nominal_triangulated_XYZ"][fit]
    jac=np.load(archive/"fit_native_point_jacobian_step0.5.npz",allow_pickle=False)
    with Cameras(root/"height_camera",[f"scene-{i}.cub" for i in range(3)]) as cam:
        rays=cam.evaluate("R",scenes,obs)
        compare("centres",rays[:,:3].reshape(n,3,3),data["camera_centres"][fit],1e-6)
        compare("directions",rays[:,3:].reshape(n,3,3),data["unit_vectors"][fit],1e-12)
        d=cam.evaluate("D",scenes,initial[track],.5)
        compare("pixels",d[:,:2].reshape(n,3,2),jac["nominal_predictions"],1e-6)
        compare("jacobian",d[:,2:].reshape(n,3,3,2).transpose(0,1,3,2),jac["J"],1e-5)
        if solve:
            replay(archive,cam,data,fit,n,track,scenes,obs,rays,initial,jac)


class ArchivedGrid:
    """The original 80 m reference used only as a numerical regression."""
    def __init__(self,archive,n):
        grid=np.load(archive/"local_LOLA_80m_height.npz",allow_pickle=False)
        assert float(grid["reference_radius_m"])==1737400
        self.gt=grid["geotransform"]
        self.values=grid["height_m"].astype(float)
        self.values[~grid["valid"].astype(bool)]=np.nan
        self.sigma=np.full(n,30.)
        self.active=np.ones(n,dtype=bool)

    def height(self,xy):
        gt=self.gt
        u=(xy[:,0]-gt[0])/gt[1]-.5
        v=(xy[:,1]-gt[3])/gt[5]-.5
        i,j=np.floor(u).astype(int),np.floor(v).astype(int)
        a,b=u-i,v-j
        assert (i>=0).all() and (j>=0).all()
        h=self.values
        A,B,C,D=h[j,i],h[j,i+1],h[j+1,i],h[j+1,i+1]
        z=(1-b)*((1-a)*A+a*B)+b*((1-a)*C+a*D)
        assert np.isfinite(z).all()
        return z,np.column_stack((((1-b)*(B-A)+b*(D-C))/gt[1],((1-a)*(C-A)+a*(D-B))/gt[5]))

    def evaluate(self,p,strict=True):
        from planetary_workbench.height_surface import residual
        return residual(p,"+proj=stere +lat_0=-90 +k=1 +lon_0=0 +R=1737400 +units=m",self.height)


def replay(archive,cam,data,fit,n,track,scenes,obs,rays,initial,jac):
    from planetary_workbench.height_solver import Layout,Bundle,triangulate
    x,_=triangulate(rays,track,n)
    compare("ray initial m",x,initial,2e-5)
    grid=ArchivedGrid(archive,n)
    opts=dict(huber=1.5,height_huber=1000,tolerance=1e-8,diff_m=.5,max_iterations=15,
              camera_limit_m=200,point_limit_m=500)
    compare("gradient",grid.evaluate(initial)[1],jac["height_gradient"],1e-7)
    b=Bundle(cam,Layout(track,scenes,3,0),obs,np.tile([2,2,0],(len(obs),1)),grid,opts)
    def progress(i,cost,obj):
        print("LM",i+1,cost,obj,flush=True)
    solutions={}
    for enabled,name in ((False,"no_additional_DEM_height_residual"),(True,"DEM30_primary")):
        a=b.assess(x,np.zeros((3,3)),enabled)
        print("stable",a["stable"],[i["condition"] for i in a["steps"]])
        ref=np.load(archive/(name+"_fit_solution.npz"),allow_pickle=False)
        result=b.solve(x,enabled,progress)
        s=result["summary"]
        print(name,s["status"],s["fit_pixel"]["rmse"],s["height"]["rmse"],s["translation_m"],flush=True)
        compare("camera m",result["t"],ref["camera_world_translation_m"],.01)
        compare("point m",result["xyz"],ref["fit_point_XYZ"],.01)
        compare("height m",result["dh"],ref["fit_height_difference_m"],.01)
        print("terminal",s["history"][-1].get("probe"),s["observability"]["gradient"])
        assert a["stable"]
        solutions[name]=result["t"]
    assert s["status"]=="converged"
    from planetary_workbench.height_solver import third_view
    from io import StringIO
    import csv
    held=data["observations"][~fit]
    triplets={("check",i,j,k):[(n,q[i],q[j],q[k]) for n,q in enumerate(held)]
              for i,j,k in [(0,1,2),(0,2,1),(1,2,0)]}
    text=StringIO()
    records=third_view(cam,triplets,solutions,csv.writer(text))
    original=json.loads((archive/"all_208_tracks_all_cases_all3directions.json").read_text())["all_summaries"]
    for direction,item in zip(("AB_predict_C","AC_predict_B","BC_predict_A"),records):
        for key in solutions:
            tests=original[key][direction]
            compare(direction+" pixel RMSE",item[key]["all"]["rmse"],tests["third_view_norm_native_px"]["RMSE"],1e-4)
            assert item[key]["all"]["n"]==tests["successful_third_view_predictions"]
            rows=[r for r in csv.reader(StringIO(text.getvalue())) if r[5]==key and int(r[4])==item["third"] and r[7]]
            points=np.array([[float(v) for v in r[7:10]] for r in rows])
            z=grid.evaluate(points)[0]
            rms=float(np.sqrt(np.mean(z**2)))
            compare(direction+" height RMS",rms,tests["same_DEM_height_difference_m"]["RMSE"],.001)
            print(direction,key,"same DEM",rms,"third image",item[key]["all"]["rmse"])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("archive",type=Path)
    p.add_argument("--prepare",type=Path)
    p.add_argument("--solve",action="store_true")
    args=p.parse_args()
    run(args.root.resolve(),args.archive.resolve(),args.prepare,args.solve)
