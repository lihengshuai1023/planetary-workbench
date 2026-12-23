"""Read-only replay of relative sample support for verified native camera solutions."""
import argparse
from pathlib import Path
import math

from planetary_workbench import joint_support
from planetary_workbench.production import document
from planetary_workbench.service import WorkbenchService


def replay(root):
    app=WorkbenchService(root/"app")
    seen=0
    for file in sorted(root.glob("app/control/*/*/solutions/*/solution.json")):
        result=document(file)
        state=document(file.parent/"state.json")
        if state["status"]!="succeeded":
            continue
        task=app.store.get_task(state["task_id"])
        for purpose in ("check","tune","fit"):
            groups=result["diagnostics"]["relative"][purpose]["groups"]
            if not groups:continue
            for group in ("all","cross"):
                if group not in groups:continue
                body=dict(solution_sha256=state["solution_sha256"],purpose=purpose,group=group,
                          scope="common",area="frozen")
                def inspect(**changes):
                    return joint_support.inspect(app.adjustments,state["task_id"],state["run_id"],state["id"],
                                                 dict(body,**changes))
                data=inspect()
                summary=data["summary"]
                orig=groups[group]["common"]["adjusted"]
                assert summary["total"]==groups[group]["total"]
                if not summary["rejected"]:
                    assert summary["used"]==orig["n"]
                    if orig["n"]:
                        assert math.isclose(summary["adjusted"]["rmse"],orig["rmse"])
                if task["region"] and task["region"]!=result["region"]:
                    data=inspect(revision=task["revision"],area="current")
                    assert data["summary"]["adjusted"]==summary["adjusted"]
                summary=data["summary"]
                if data["edges"]:
                    edge=data["edges"][0]
                    assert inspect(focus=list(edge["edge"]))["summary"]["used"]==edge["used"]
                spatial=data["spatial"] or {}
                print(root.name,state["options"]["mode"],purpose,group,
                      "accepted",summary["used"],"rejected",summary["rejected"],
                      "RMS",round(summary["adjusted"].get("rmse",-1),4),
                      "inside/outside",summary["inside"],summary["outside"],
                      "cells",spatial.get("tested"),spatial.get("cells"))
                seen+=1
    assert seen


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots",type=Path,nargs="+")
    for root in parser.parse_args().roots:replay(root.resolve())
