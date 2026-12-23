"""Read-only check of an existing solution against a new orthophoto spacing.

The two test projects stay isolated. Never register or move a solution between
task libraries, never solve again, and never open a user-supplied destination.
"""
from argparse import ArgumentParser
from collections import Counter
from pathlib import Path
import re
import tempfile

from pyproj import Proj

from planetary_workbench import camera_native as native, control_partition as lattice
from planetary_workbench import joint_adjustment as joint
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench import joint_model, joint_replay, joint_envelope
from planetary_workbench.domain import ValidationError
from planetary_workbench.production import artifact, document, read_status, snapshot_for


def require(ok, why):
    if not ok:
        raise ValidationError(why)


class Library:
    def __init__(self, root):
        root=root.resolve()
        require(root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp"),"仅允许独立测试库")
        ref=document(root/"binding.json")
        self.root=root
        self.task=ref["task"]
        self.run=root/"app"/"production"/self.task/ref["production"]
        require(self.run.resolve().is_relative_to(root),"运行不在隔离库")
        self.state=read_status(self.run)
        self.plan=snapshot_for(self.run,self.state)
        self.grid=self.plan["grids"]["output"]
        self.scenes={im["product_id"]:im for im in self.plan["images"]}
        require(len(self.scenes)==len(self.plan["images"]),"相机产品 ID 不唯一")
        steps={s["id"]:s for s in self.plan["steps"]}
        self.cameras={self.plan["images"][steps[r["id"]]["index"]]["product_id"]:r
                      for r in self.state["completed"] if r["kind"]=="camera"}

    def network(self, name):
        require(re.fullmatch("[A-Za-z0-9_-]{1,40}",name),"仅接受已有网络名称")
        job=document(self.root/("network-"+name+".json"))
        require(job["task"]==self.task and job["production"]==self.run.name,"任务或正射版本不符")
        net=joint._run(self.root/"app",self.task,job["run"])
        version,token=joint._version(net,joint._state(net),job["version"])
        require(not joint._stale(version["images"]),"构网来源已变化")
        guided=version["schedule"]["guided"]
        require(guided["run"]==self.run.name,"构网未采用此正射")
        return job,version,token

    def camera(self, product, full):
        rec=self.cameras[product]
        file,=[f for f in rec["files"] if f["role"]=="product"]
        path=artifact(self.run/"results"/rec["id"],file,full=full)
        return path,file["sha256"],rec["result"]["camera_method"]

    def input_hash(self, product):
        return self.state["input_hashes"][self.scenes[product]["id"]]


def correspondence(old, new, job, full):
    require(old.plan["region"]==new.plan["region"],"研究区不同")
    require(old.plan["environment"]==new.plan["environment"],"运行环境不同")
    require(set(old.scenes)==set(new.scenes),"两版影像清单不同")
    require(Counter(old.state["input_hashes"].values())==Counter(new.state["input_hashes"].values()),
            "原片或地形摘要变化")
    result=joint.frozen(old.root/"app",old.task,job["solution"],job["request"]["ids"],
                        full=full,verify_control=True)
    solved={r["product_id"]:r for r in result["updated"]}
    require(len(solved)==len(result["updated"])==len(old.scenes)
            and set(solved)==set(old.scenes),"相机解没有唯一覆盖原任务")
    counts=Counter()
    for product,cam in solved.items():
        a,b=old.scenes[product],new.scenes[product]
        require(all(a[key]==b[key] for key in ("samples","lines","sensor","product_id","level","unit",
                      "start","stop","instrument","observation","label_sha256")) and
                old.input_hash(product)==new.input_hash(product),f"{product} 不可交换使用")
        require(all(cam[k]==b[k] for k in ("product_id","instrument","sensor","level")),
                "相机解与本次生产输入类型不符")
        src,sha,method=old.camera(product,full)
        require(cam["input_sha256"]==sha and cam["prior_pointing"]==native.pointing_hash(src),
                "原相机版本或指向表不符")
        require(cam["correction"]=="embedded_jigsaw" and
                native.pointing_hash(Path(cam["path"]))==cam["updated_pointing"],
                "当前测试只接受已核对内嵌姿态改正的版本")
        if product not in new.cameras:
            counts["pending "+method]+=1
            continue
        path,current,how=new.camera(product,full)
        require(how==method and cam["prior_pointing"]==native.pointing_hash(path),
                "目标相机处理步骤或初始姿态不一致")
        if current==sha:
            counts["identical "+method]+=1
        else:
            require(method=="scaled_cdr" and joint_replay.without_history(src)==joint_replay.without_history(path),
                    f"{product} 的非历史内容不同，不能沿用相机诊断")
            counts["history only "+method]+=1
    print("nominal input, fixed reference and radius hashes",len(new.state["input_hashes"]))
    print("existing solution",job["solution"]["id"],len(solved),dict(counts))
    print("coverage of completed camera checks",len(new.cameras),"/",len(new.scenes))
    return result


def replay(old,new,job,new_name,solved,original,rescaled,save):
    """Diagnose on tune-only raw sample/line observations; no adjustment."""
    require(len(new.cameras)==len(new.scenes),"投影及相机准备尚未全部完成")
    current,net,token=new.network(new_name)
    actual=lattice.describe(new.grid,net["schedule"]["guided"]["options"])
    require(actual==rescaled,"留出格与原实验分区不对应，不能用作同区复核")
    prior=joint._run(old.root/"app",old.task,job["run"])
    work=joint._work(prior,solved["binding"]["id"])
    state,solution=joint._read(work)
    require(state["solution_sha256"]==solved["binding"]["solution_sha256"],"相机版本已变化")
    plan=document(work/"plan.json")
    require(fingerprint(plan)==solution["plan_sha256"],"原始方案摘要异常")
    index={c["product_id"]:c for c in solved["updated"]}
    camera_files={new.camera(k,False)[0]:v for k,v in index.items()}
    matched={i:camera_files[Path(im["path"])] for i,im in enumerate(net["images"])}
    require(len(matched)==len(index)==len({c["index"] for c in matched.values()}),"相机对应关系不是一对一")
    tracks={k:t for k,t in joint_model.tracks(net).items() if t["purpose"]=="tune"}
    require(tracks,"当前版本没有调参组")
    project=Proj(original["proj"])
    spacing=version_spacing(old,job)
    training=joint_replay.FitLocations(spacing)
    old_csv=joint.checked_bytes(work/"output"/"rays.csv",solution["exports"]["rays.csv"],256*1024**2)
    training.read(old_csv,project)
    limit=solution["options"]["roundtrip_px"]
    def advance(i,c,n):
        print("read only",i+1,c["product_id"],n,"positions",flush=True)
    with tempfile.TemporaryDirectory(dir=new.root,prefix="readback-") as tmp:
        runtime=native.Runtime(Path(tmp),plan["runtime"])
        runtime.build()
        before,after=joint_replay.reproject(runtime,tracks,net["images"],matched,solved["surface"],limit,advance)
        runtime.verify()
    result=joint_replay.assess(tracks,matched,solution,before,after,[original,actual],training,
                               project,max(original["resolution_m"],actual["resolution_m"])*2)
    prior_net,_=joint._version(prior,joint._state(prior),job["version"])
    joint_envelope.attach(result,tracks,matched,prior_net,solution,work)
    print("tune tracks",len(tracks),"positions",len(before),len(after),result["track_status"])
    for label in ("all_tune","screened"):
        for name in ("all","cross","nac","shadowcam"):
            group=result[label]["groups"].get(name)
            if not group:
                continue
            print(label,name,group["total"],group["complete"],"common RMSE",
                  {k:round(v.get("rmse",-1),5) for k,v in group["common"].items()})
            if current["run"]==job["run"] and current["version"]==job["version"] and label=="all_tune":
                expected=job["tune"][name]["common"]
                for key,metric in group["common"].items():
                    require(metric["n"]==expected[key]["n"] and
                            (not metric["n"] or abs(metric["rmse"]-expected[key]["rmse"])<1.e-5),
                            "同版调参组复算不一致 "+name+" "+key)
    require(token==new.network(new_name)[2],"新网络已变化")
    result.update(source=solved["binding"],target_sha256=token,target_run=current["run"],
                  old_partition=original,new_partition=actual,scene_ids=[c["product_id"] for c in matched.values()],
                  roundtrip_limit=limit,absolute_accuracy="not_evaluated")
    if save:
        require(re.fullmatch(r"[a-zA-Z0-9_-]{1,55}",save),"记录名不合规")
        path=new.root/("replay-"+save+".json")
        require(not path.exists() and not path.is_symlink(),"不覆盖原有结果，请换用新的记录名")
        atomic_json(path,result)


def version_spacing(old,job):
    net=joint._run(old.root/"app",old.task,job["run"])
    v,_=joint._version(net,joint._state(net),job["version"])
    return v["schedule"]["guided"]["options"]["spacing"]*old.grid["resolution_m"]


def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument("reference",type=Path)
    p.add_argument("trial",type=Path)
    p.add_argument("--prior",default="gradient-dense")
    p.add_argument("--full",action="store_true")
    p.add_argument("--measure",help="Existing network in the target library, tune group only")
    p.add_argument("--save",help="Save a new read-only diagnostic summary in the test library")
    args=p.parse_args()
    old,new=Library(args.reference),Library(args.trial)
    job,version,token=old.network(args.prior)
    original=lattice.describe(old.grid,version["schedule"]["guided"]["options"])
    split=lattice.rescale(original,new.grid)
    print("target options",split["options"],"block (m)",split["block_m"],"centre shift (m)",split["shift_m"])
    print("cells",[(k,split["grid"][k]) for k in ("cols","rows","fit","tune","check")])
    solved=correspondence(old,new,job,args.full)
    require(token==solved["network_sha256"],"控制版本不匹配")
    if args.measure:
        replay(old,new,job,args.measure,solved,original,split["grid"],args.save)
    print("no camera or task modified",fingerprint(job["solution"]))


if __name__=="__main__":
    main()
