"""Replay a frozen point set between two independent scratch workspaces, no network."""
from argparse import ArgumentParser
from contextlib import closing
from pathlib import Path

from planetary_workbench import laser,laser_points,laser_reuse
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.production import document,locked
from planetary_workbench.service import WorkbenchService


def verify(root,parent,buffer):
    src=document(parent/"binding.json")["task"]
    tid=document(root/"binding.json")["task"]
    app=WorkbenchService(root/"app")
    task=app.store.get_task(tid)
    source=parent/"app"/"laser"/src
    binding=document(parent/"laser.json")
    body=dict(origin=src,revision=task["revision"],buffer_m=buffer,**binding)
    job=laser.Job("reuse",tid)
    target=app.laser._root(tid,True)
    with locked(target/"laser.lock"):
        copy=laser_reuse.crop(task,target,source,body,job)
        folder,base,partition=laser.partition(source,binding["collection"],binding["reviewed"],job.check)
        assert copy["source_hash"]==base["source_hash"] and copy["query"]["download"]==0
        child=laser.dataset(target,copy["id"],job.check)[0]
        reviewed=document(child/"frozen.json")["reviewed"]
        _,derived,split=laser.partition(target,copy["id"],reviewed,job.check)
        roles={k:role for k,role,_,_ in partition["groups"]}
        assert all(roles[k]==role for k,role,_,_ in split["groups"])
        with (closing(laser_points.readonly(folder/"spots.db")) as old,
              closing(laser_points.readonly(child/"spots.db")) as new):
            # Independent identity check against the original orbit table.
            cols="id,orbit,utc,channel,lon,lat,height,quality,source,source_row,product,version"
            n=0
            for row in new.execute(f"SELECT {cols} FROM spots"):
                ref=old.execute(f"SELECT {cols} FROM spots WHERE id=?",(row[0],)).fetchone()
                assert ref==row
                n+=1
            assert n==derived["stats"]["points"]
        print("source / core / buffer",base["stats"]["points"],derived["stats"]["core"],derived["stats"]["buffer"])
        for role,s in split["summary"].items():
            print(role,s["orbits"],s["core"],len(s["cells"]))
        print("parent",split["inherited"],"child",reviewed)
        proof=dict(collection=copy["id"],reviewed=reviewed)
        file=root/"laser.json"
        if file.exists():
            assert document(file)==proof
        else:
            atomic_json(file,proof)


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("parent",type=Path)
    p.add_argument("--buffer",type=int,default=0)
    args=p.parse_args()
    root,parent=(t.resolve() for t in (args.root,args.parent))
    assert root!=parent and all(t.is_relative_to(Path(__file__).resolve().parents[1]/"tmp") for t in (root,parent))
    verify(root,parent,args.buffer)
