"""Recomputable optical proposals, distinct from control versions and restart data."""
from pathlib import Path
import re

from .auditstate import atomic_json,fingerprint

INDEX="supplement-index.json"
STAGE="控制网补试"
PAIR=re.compile(r"pair-(\d{1,2})-(\d{1,2})\.json")


def matches(path):
    match=PAIR.fullmatch(Path(path).name)
    return bool(match and 0<=int(match[1])<int(match[2])<64)


def publish(run,state,plan,poll):
    from .data_inventory import reserve_cache
    from .production import digest
    from .control_edges import planned,MAX_EDGES
    schedule=plan["schedule"]
    can_revisit=("gradient" in schedule.get("guided",{}).get("options",{}).get("methods",())
                 and any(p["planned"] and not p.get("denser") and not p.get("measured")
                         and (p.get("nearby") or p.get("common_interior")) for p in schedule["pairs"]))
    if (state.get("failed_pairs") or not schedule.get("guided",{}).get("support")
            or schedule["count"]>=min(schedule["total"],MAX_EDGES) and not can_revisit):
        return False
    cache=run/"cache"
    if cache.is_symlink() or not cache.is_dir():
        return False
    files={}
    for a,b in planned(schedule):
        path=cache/f"pair-{a}-{b}.json"
        if path.is_file() and not path.is_symlink():
            files[path.name]=digest(path,poll)
    if not files or not reserve_cache(run.parents[2],sum((cache/f).stat().st_size for f in files)):
        return False
    index=dict(schema=1,task=state["task_id"],run=state["id"],plan=state["plan_sha256"],files=files)
    atomic_json(cache/INDEX,index)
    state["supplement_index"]=fingerprint(index)
    return True


def verified(run,state,index):
    """Only finished guided jobs with no retry dependency can release these files."""
    if (not isinstance(state,dict) or not isinstance(index,dict)
            or state.get("status")!="succeeded" or not state.get("guided")
            or state.get("failed_pairs") or state.get("resumable") is not False
            or index.get("schema")!=1 or not isinstance(index.get("files"),dict)
            or state.get("task_id")!=run.parent.name or index.get("task")!=run.parent.name
            or state.get("id")!=run.name or index.get("run")!=run.name
            or not state.get("plan_sha256") or state["plan_sha256"]!=index.get("plan")):
        return {}
    try:
        if state.get("supplement_index")!=fingerprint(index):
            return {}
    except (ValueError,TypeError,RecursionError):
        return {}
    return {k:v for k,v in index["files"].items()
            if Path(k).name==k and matches(k) and isinstance(v,str) and re.fullmatch("[a-f0-9]{64}",v)}


def available(run,state):
    from .production import document
    from .domain import ValidationError
    if not state.get("supplement_index") or (run/"cache").is_symlink():
        return {}
    try:
        files=verified(run,state,document(run/"cache"/INDEX))
    except (ValidationError,OSError,RecursionError):
        return {}
    return {k:v for k,v in files.items()
            if (run/"cache"/k).is_file() and not (run/"cache"/k).is_symlink()}



def restart_sources(run, plan, poll):
    """Follow verified retries of this exact plan, newest first.

    A second stop can happen while still checking inputs, before the first
    cache hit has been copied. Never walk through a completed supplement
    parent: only that parent's explicitly retained index may be consulted.
    """
    from .control_network import _run
    from .domain import ValidationError
    from .production import RETRYABLE, document

    def identity(data):
        return fingerprint({k:v for k,v in data.items() if k not in ("id","resume_from")})

    result=[]
    current=plan.get("resume_from")
    if not current:
        return result
    task=run.parent.name
    seen={run.name}
    token=identity(plan)
    while isinstance(current,str) and current not in seen:
        poll()
        seen.add(current)
        try:
            parent=_run(run.parents[2],task,current)
            state=document(parent/"state.json")
            previous=document(parent/"plan.json")
            if (not isinstance(previous,dict) or not isinstance(state,dict) or
                    any(o.get("task_id")!=task or o.get("id")!=current for o in (state,previous)) or
                    not previous.get("guided") or fingerprint(previous)!=state.get("plan_sha256")):
                break
            folder=parent/"cache"
            if state.get("status")=="succeeded" and not state.get("failed_pairs"):
                supplement=plan["schedule"].get("supplement",{})
                if supplement.get("parent")==current and (files:=available(parent,state)):
                    result.append((folder,files))
                break
            if (not state.get("resumable") or
                    not (state.get("status") in RETRYABLE or
                         state.get("status")=="succeeded" and state.get("failed_pairs")) or
                    identity(previous)!=token):
                break
            if folder.is_dir() and not folder.is_symlink():
                result.append((folder,None))
            current=previous.get("resume_from")
        except (ValidationError,OSError,KeyError,TypeError,ValueError,RecursionError):
            break
    return result


def restart_note(run,state):
    """A count of candidate files only. Content is checked at actual reuse."""
    if not state.get("guided") or not state.get("resumable"):
        return ""
    folder=run/"cache"
    count=0
    if not folder.is_symlink() and folder.is_dir():
        try:
            count=sum(1 for f in folder.iterdir() if matches(f) and not f.is_symlink() and f.is_file())
        except OSError:
            pass
    note=f"本次留有 {count} 对匹配缓存待核对。" if count else ""
    return "。"+note+"点击“断点续算”可沿用已核实的匹配，缺失或损坏的像对会重算。"
