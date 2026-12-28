"""Replay a scratch guided network and verify the actual solver's role separation."""
from argparse import ArgumentParser
from collections import Counter
import csv
import io
from pathlib import Path

from lunar_joint import verified_solution,wait
from planetary_workbench import joint_support
from planetary_workbench.production import document
from planetary_workbench.service import WorkbenchService


def verify(root,args):
    app=WorkbenchService(root/"app")
    task=document(root/"binding.json")["task"]
    history=app.control.history(task,refresh=False)
    run=next(i for i in history if i["status"]=="succeeded" and i.get("guided") and
             (not args.run or i["id"]==args.run))
    rid=run["id"]
    version=run["versions"][0]["id"]
    net=app.control.detail(task,rid,version)
    assert not net["stale"] and net["summary"]["connected"]
    totals=net["summary"]["reviewed"]
    assert all(totals.get(k) for k in ("fit","check","tune"))
    print("network",rid,totals)
    raw=net["overrides"]
    cells={}
    for track in raw.values():
        purpose=track["purpose"]
        assert track["spatial_role"]==purpose
        for item in (track["evidence"],*track.get("edge_evidence",[])):
            for cell in item["spatial_cells"]:
                assert cells.setdefault(tuple(cell),purpose)==purpose
    api=app.adjustments
    body=dict(version=version,options=dict(mode="joint",anchors=[0],surface_index=0))
    started=None
    if args.start:
        assert not api.history(task,rid)
        plan=api.preview(task,rid,body)
        job=api.start(task,rid,dict(body,reviewed=plan["reviewed"]))
        started=wait(lambda:next(i for i in api.history(task,rid) if i["id"]==job["id"]))
    job,result=verified_solution(api,task,rid,version,"joint",started)
    if net["version"]!=version or job["network_sha256"]!=run["versions"][0]["sha256"]:
        raise ValueError("量测网络版本或摘要与求解记录不一致")
    print("solver",result["tracks"],job["id"])
    for purpose in ("fit","tune","check"):
        binding=result["binding"]
        view=joint_support.inspect(api,task,rid,job["id"],dict(solution_sha256=binding["solution_sha256"],
            purpose=purpose,scope="all",group="all"))
        assert all(raw[p["track"]]["purpose"]==purpose for p in view["markers"])
        assert view["summary"]["points"]<=totals[purpose]
        print(purpose,"tracks",view["summary"]["points"],"rows",view["summary"]["used"],
              "RMSE",view["summary"]["adjusted"].get("rmse"))
    endpoint_roles={}
    holds=Counter()
    for track in raw.values():
        role=track["purpose"]
        native={m["index"]:(m["sample"],m["line"]) for m in track["measures"] if m["active"]}
        for link in track["links"]:
            for i in link:
                key=i,*native[i]
                assert endpoint_roles.setdefault(key,role)==role
                if role!="fit":
                    holds[role,key]+=1
    expected=sum(n>1 for n in holds.values())
    assert result["diagnostics"]["shared_holdout_endpoints"]==expected
    print("same-role repeated endpoints",expected,"across roles",0)
    indices={im["product_id"]:i for i,im in enumerate(document(root/"app"/"control"/task/rid/
        "solutions"/job["id"]/"plan.json")["cameras"])}
    stream=io.StringIO(api.export(task,rid,job["id"],"rays.csv").decode("utf-8-sig"))
    measured=set()
    for r in csv.DictReader(stream):
        identity=(indices[r["product_id"]],float(r["sample_zero"]),float(r["line_zero"]))
        assert endpoint_roles[identity]==r["purpose"]
        measured.add(identity)
    if not measured or measured!=set(endpoint_roles):
        raise ValueError("未核对到完整的原像端点")
    print("unique native observations",len(measured))


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("--start",action="store_true")
    p.add_argument("--run")
    args=p.parse_args()
    root=args.root.resolve()
    assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp")
    verify(root,args)
