"""Local admission for the workbench queue. Reservations are not RSS limits."""
import functools
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time

from .domain import ValidationError

MIB=1024**2
MAX_WORKERS=4
MAX_MIB=1024**3


def _available_cores():
    try:
        return sorted(os.sched_getaffinity(0))
    except (OSError,AttributeError):
        return list(range(os.cpu_count() or 1))


def _read(path):
    try:
        return Path(path).read_text(encoding="ascii").strip()
    except (OSError,UnicodeError):
        return ""


@functools.lru_cache(maxsize=2)
def _visible_uuids(_interval,visibility,device_order):
    env={"PATH":"/usr/bin:/bin","LANG":"C","CUDA_VISIBLE_DEVICES":visibility}
    if device_order:
        env["CUDA_DEVICE_ORDER"]=device_order
    try:
        probe=subprocess.run([sys.executable,"-I","-B",str(Path(__file__).with_name("cuda_visible.py"))],
                             capture_output=True,timeout=3,check=True,encoding="ascii",env=env)
        found=json.loads(probe.stdout)
        if isinstance(found,list) and all(isinstance(v,str) for v in found) and len(set(found))==len(found):
            return found
    except (ValueError,OSError,subprocess.SubprocessError):
        pass
    return []


@functools.lru_cache(maxsize=1)
def _gpus(_interval,visibility,device_order=None):
    """One read-only probe. Never broaden a CUDA visibility restriction."""
    path="/usr/bin/nvidia-smi"
    if not Path(path).is_file() or visibility in ("","-1"):
        return []
    try:
        check=subprocess.run([path,"--query-gpu=index,uuid,memory.total,memory.free,utilization.gpu,name",
                              "--format=csv,noheader,nounits"],
                          capture_output=True,timeout=2,check=True,encoding="utf-8",
                          env={"PATH":"/usr/bin:/bin","LANG":"C"})
    except (OSError,subprocess.SubprocessError,UnicodeError):
        return []
    rows=[]
    for line in check.stdout.splitlines():
        try:
            index,uuid,total,free,load,name=[x.strip() for x in line.split(",",5)]
            if (re.fullmatch(r"[0-9]{1,5}",index) and re.fullmatch(r"GPU-[0-9a-fA-F-]{36}",uuid)
                    and 0<=int(free)<=int(total) and int(total)>0):
                rows.append(dict(name=name[:100],total=int(total),available=int(free),index=index,uuid=uuid,
                                 load=int(load) if load.isdecimal() and int(load)<=100 else None))
        except ValueError:
            continue
    if visibility is None:
        return rows
    if any(s.strip().isdecimal() for s in visibility.split(",")):
        # A CUDA ordinal isn't necessarily the physical nvidia-smi index.
        # If the driver can't resolve it, don't guess or broaden visibility.
        by_uuid={r["uuid"].lower():r for r in rows}
        ids=_visible_uuids(_interval//10,visibility,device_order)
        return [by_uuid[u.lower()] for u in ids if u.lower() in by_uuid]
    allowed=[]
    for token in visibility.split(","):
        token=token.strip()
        found=[r for r in rows if token.startswith("GPU-") and r["uuid"].startswith(token)]
        if len(found)!=1 or found[0] in allowed:
            break
        allowed.append(found[0])
    return allowed


class CpuSampler:
    """Sample allowed CPUs only, without sleeping in a dispatcher or HTTP request."""
    def __init__(self):
        self.lock=threading.Lock()
        self.at=None
        self.rows={}
        self.percent={}

    def sample(self,cores):
        with self.lock:
            now=time.monotonic()
            elapsed=None if self.at is None else now-self.at
            if elapsed is not None and 0<=elapsed<.5 and self.rows.keys()==set(cores):
                return self.percent.copy()
            rows={}
            allowed=set(cores)
            for line in _read("/proc/stat").splitlines():
                if not line.startswith("cpu"):
                    break
                fields=line.split()
                if not fields[0][3:].isdigit() or int(fields[0][3:]) not in allowed:
                    continue
                # guest times are already included in user/nice.
                values=fields[1:9]
                if len(values)<5 or not all(v.isdigit() for v in values):
                    continue
                values=list(map(int,values))
                rows[int(fields[0][3:])]=(sum(values),values[3]+values[4])
            result={}
            if elapsed is not None and .5<=elapsed<=10:
                for core,(total,idle) in rows.items():
                    prev=self.rows.get(core)
                    if not prev:
                        continue
                    delta=total-prev[0]
                    if delta>0 and 0<=idle-prev[1]<=delta:
                        current=100*(1-(idle-prev[1])/delta)
                        result[core]=round(.6*current+.4*self.percent.get(core,current),1)
            self.at,self.rows,self.percent=now,rows,result
            return result.copy()


_load=CpuSampler()


def capacity(root, *, probe_gpu=True):
    cpus=_available_cores()
    total_cpu=len(cpus)
    mem={}
    for line in _read("/proc/meminfo").splitlines():
        key,_,v=line.partition(":")
        if key in ("MemAvailable","MemTotal") and v.strip().split()[0].isdigit():
            mem[key]=int(v.split()[0])//1024
    ram=mem.get("MemTotal",0)
    free=mem.get("MemAvailable",0)
    # Also respect a narrower Linux container limit when exposed.
    base=Path("/sys/fs/cgroup")
    cpu=_read(base/"cpu.max").split()
    if len(cpu)==2 and cpu[0].isdigit() and cpu[1].isdigit() and int(cpu[1]):
        total_cpu=min(total_cpu,max(1,int(cpu[0])//int(cpu[1])))
    limit=_read(base/"memory.max")
    usage=_read(base/"memory.current")
    if limit.isdigit():
        ram=min(ram,int(limit)//MIB)
        if usage.isdigit():
            free=min(free,max(0,int(limit)-int(usage))//MIB)
    drive=shutil.disk_usage(root)
    load=_load.sample(cpus)
    gpus=_gpus(int(time.monotonic()//3),os.environ.get("CUDA_VISIBLE_DEVICES"),
               os.environ.get("CUDA_DEVICE_ORDER")) if probe_gpu else []
    return dict(cpu=total_cpu,cores=cpus,ram_mib=ram,available_mib=min(ram,free),
                core_load=load,cpu_percent=round(sum(load.values())/len(load)) if load else None,
                disk_mib=drive.total//MIB,free_mib=drive.free//MIB,
                gpu=gpus[0] if gpus else None,gpus=gpus)


def defaults(host):
    return dict(parallel=1,cpu=max(1,host["cpu"]-2),ram_mib=max(512,host["ram_mib"]*3//4),
                disk_keep_mib=2048,gpu=True,ram_keep_mib=512,protect=False,adaptive=False)


def _number(value,low,high,label):
    if type(value) is not int or not low<=value<=high:
        raise ValidationError(f"{label}请填 {low} 至 {high} 之间的整数")
    return value


def verify(data,schema):
    if not isinstance(data,dict) or set(data)!=set(schema) or not isinstance(data["gpu"],bool):
        raise ValidationError("请完整填写并发与资源设置")
    for key,args in schema.items():
        if key!="gpu":
            _number(data[key],*args)
    return dict(data)


def configure(data,host):
    if not isinstance(data,dict) or any(type(data.get(k,False)) is not bool for k in ("protect","adaptive")):
        raise ValidationError("请核对资源保护选项")
    # Old clients have only the original five fields.
    values=dict(data)
    protect=values.pop("protect",False)
    adaptive=values.pop("adaptive",False)
    values.setdefault("ram_keep_mib",512)
    checked=verify(values,dict(parallel=(1,MAX_WORKERS,"同时运行数"),cpu=(1,host["cpu"],"CPU 核数"),
                       ram_mib=(512,host["ram_mib"],"内存预算 MiB"),
                       ram_keep_mib=(512,max(512,host["ram_mib"]-512),"系统内存保留 MiB"),
                       disk_keep_mib=(512,host["disk_mib"],"磁盘保留 MiB"),gpu=None))
    return dict(checked,protect=protect,adaptive=adaptive)


def reservation(spec,minimum,auto=False):
    schema=dict(cpu=(1,4096,"CPU 核数"),ram_mib=(512,MAX_MIB,"内存预留 MiB"),
                scratch_mib=(1,MAX_MIB,"工作空间预留 MiB"),gpu=None)
    if isinstance(spec,dict) and "vram_mib" in spec:
        schema["vram_mib"]=(1,MAX_MIB,"显存预留 MiB")
    if isinstance(spec,dict) and "gpu_index" in spec:
        spec=dict(spec)
        pin=spec.pop("gpu_index")
        if not spec.get("gpu") or not isinstance(pin,str) or not re.fullmatch(r"0|[1-9][0-9]{0,4}",pin):
            raise ValidationError("请选择有效的显卡编号或自动分配")
    else:
        pin=None
    checked=verify(spec,schema)
    if pin is not None:
        checked["gpu_index"]=pin
    if spec["scratch_mib"]<minimum["scratch_mib"]:
        raise ValidationError(f"磁盘预留不能低于本次估算的 {minimum['scratch_mib']} MiB")
    if minimum["gpu"] and not auto and not spec["gpu"]:
        raise ValidationError("当前命令可能使用 CUDA，请保留显卡或在命令参数中明确指定 CPU")
    if checked["gpu"]:
        checked.setdefault("vram_mib",minimum.get("vram_mib",512))
    else:
        checked.pop("vram_mib",None)
    return checked


def gpu_mode(engine,plan):
    if engine=="production":
        return "none"
    auto=False
    for step in plan.get("steps") or [plan]:
        if engine=="pipeline" and "reuse" in step:
            # 只读取已发布的上游文件，不执行该步也不占用它的显卡。
            continue
        for key,v in step["params"].items():
            if key.upper() in ("DEVICE","CUDA","GPU","ACCELERATOR") and str(v).lower().startswith("cuda"):
                return "required"
        if "yolo" in step and step["params"].get("DEVICE","auto")=="auto":
            auto=True
    return "auto" if auto else "none"


def device(spec,automatic,host,config,occupied):
    """A GPU requested explicitly must never silently become a CPU job."""
    if not spec["gpu"] or not automatic or "gpu_index" in spec:
        return spec
    if gpu_wait(spec,host,config,occupied):
        return dict(spec,gpu=False)
    return spec


def card_status(host,config,occupied):
    """Expose admission feedback without sending any other task's identity."""
    # _gpus is shared for a few seconds; never annotate its cached records.
    host["gpus"]=[dict(c) for c in host.get("gpus",[host["gpu"]] if host.get("gpu") else [])]
    for c in host["gpus"]:
        _,reason=gpu_choice(dict(gpu_index=c.get("index","0"),vram_mib=0),host,config,occupied)
        c["wait"]=reason


def gpu_choice(spec,host,config,occupied):
    """One job per card. Unknown legacy claims conservatively lock all cards."""
    if not config["gpu"]:
        return None,"队列已停用 GPU，请调整资源设置"
    cards=host.get("gpus",[host["gpu"]] if host.get("gpu") else [])
    if "gpu_index" in spec:
        cards=[c for c in cards if c.get("index","0")==spec["gpu_index"]]
        if not cards:
            return None,"指定的 CUDA 显卡不可见，请检查驱动或改为自动分配"
    if not cards:
        return None,"未检测到可用的 CUDA 显卡，请检查驱动或改用 CPU 方案"
    need=spec.get("vram_mib",512)
    cards=[c for c in cards if c["total"]>=need]
    if not cards:
        return None,f"显存预留 {need} MiB 超过显卡总量，请核对设备或调整预留"
    for job in occupied:
        slot=job.get("allocation") or job
        if slot["resources"]["gpu"]:
            cards=[c for c in cards if slot.get("gpu_index") not in (None,c.get("index","0"))
                   and not (slot.get("gpu_uuid") and slot["gpu_uuid"]==c.get("uuid"))]
    if not cards:
        return None,"等待显卡释放"
    cards=[c for c in cards if c["available"]>=need]
    if not cards:
        return None,f"等待可用显存达到 {need} MiB"
    if config.get("adaptive"):
        cards.sort(key=lambda c:(c["load"] if c.get("load") is not None else 101,-c["available"]))
    return cards[0],""


def gpu_wait(spec,host,config,occupied):
    return gpu_choice(spec,host,config,occupied)[1]


def command_environment(state,env):
    slot=state.get("compute")
    if not slot:
        return env
    selected=slot.get("gpu_selector",slot.get("gpu_index","0")) if slot["resources"]["gpu"] else "-1"
    return dict(env,CUDA_VISIBLE_DEVICES=selected)


def profile(engine,plan):
    """Group comparable jobs without including input paths, names of tasks or coordinates."""
    if engine=="production":
        opts=plan["options"]
        grid=(plan.get("grids") or {}).get("output") or {}
        scale=(grid.get("width",0)*grid.get("height",0) or plan["budget"]["estimated_bytes"])
        kind=[opts.get(k) for k in ("mode","sensor","matching","blend","algorithm","use_reference")]
        shape=[s["kind"] for s in plan["steps"]]
    else:
        scale=sum(s["attrs"][2] for s in plan["sources"])
        kind=plan["engine"]
        shape=[[s.get("engine"),s.get("name"),"reuse" in s] for s in plan.get("steps") or [plan]]
    key=[engine,kind,shape,int(scale).bit_length()]
    return hashlib.sha256(json.dumps(key,sort_keys=True).encode()).hexdigest()


def suggest(engine,plan,host):
    gpu=False
    if engine=="production":
        b=plan["budget"]
        disk=b["estimated_bytes"]
        stereo=any(s["kind"]=="stereo" for s in plan["steps"])
        memory=8192 if stereo else 4096 if plan["options"]["mode"] in ("dom_fusion","terrain_fusion") else 2048
        cpu=b.get("threads",2)
        if host["cpu"] >= 2 and host.get("ram_mib", 0) >= 6144:
            from .production_parallel import RAM_MIB, candidate
            if candidate(plan):
                memory = max(memory, RAM_MIB)
    else:
        calls=plan.get("steps") or [plan]
        gpu=gpu_mode(engine,plan)!="none"
        size=sum(s["attrs"][2] for s in plan["sources"])
        # Command outputs are unknown before execution. Include input copies
        # and a conservative allowance, adjustable upwards for external tools.
        disk=512*MIB+size*(2+min(6,len(calls)))
        memory=4096 if gpu or any(a["engine"]=="ASP" for a in calls) else 2048
        cpu=2
    return dict(cpu=max(1,min(cpu,host["cpu"])),ram_mib=memory,
                scratch_mib=max(1,math.ceil(disk/MIB)),gpu=gpu,**({"vram_mib":2048} if gpu else {}))


def disk_deficit(spec,host,config,occupied):
    required=spec["scratch_mib"]+config["disk_keep_mib"]+sum(r["resources"]["scratch_mib"] for r in occupied)
    return max(0,required-host["free_mib"])


def allocate(spec,host,config,occupied):
    """Reservations cannot displace started jobs. Return a reason and CPU affinity."""
    if len(occupied)>=config["parallel"]:
        return "已达到同时运行数",[]
    if spec["gpu"] and (reason:=gpu_wait(spec,host,config,occupied)):
        return reason,[]
    for field,cap,label in (("cpu","cpu","CPU 核数"),("ram_mib","ram_mib","内存预算")):
        budget=min(config[cap],host[cap])
        if spec[field]>budget:
            return f"{label}低于本项预留，请调整资源设置",[]
        used=sum(max(r["resources"][field],r.get("rss_mib",0)) if field=="ram_mib"
                 else r["resources"][field] for r in occupied)
        if spec[field]+used>budget:
            return f"等待{label}释放",[]
    unused=sum(max(0,r["resources"]["ram_mib"]-r.get("rss_mib",0)) for r in occupied)
    keep=config.get("ram_keep_mib",512)
    needed=spec["ram_mib"]+unused+keep
    if spec["ram_mib"]+keep>host["ram_mib"]:
        return "预留内存与系统保留量之和超过物理内存，请调整预留或资源设置",[]
    if needed>host["available_mib"]:
        return f"当前可用内存不足，保留 {keep} MiB 后还需 {needed-host['available_mib']} MiB",[]
    deficit=disk_deficit(spec,host,config,occupied)
    if deficit:
        return f"磁盘不足，含在算预留还需 {deficit} MiB，可在数据管理核查空间",[]
    busy={n for r in occupied for n in r["cores"]}
    cores=[n for n in host["cores"] if n not in busy]
    load=host.get("core_load") or {}
    if config.get("adaptive") and load:
        cores.sort(key=lambda n:load.get(n,100))
        # Keep forward progress for the first job. Missing counters must not
        # hold an old task indefinitely. Existing allocations never change.
        if occupied and all(n in load for n in cores):
            free=sum(load[n]<85 for n in cores)
            if free<spec["cpu"]:
                return f"动态调度等待 CPU 负载下降，可用低负载核心 {free} / 需要 {spec['cpu']}。已运行作业继续。",[]
    cores=cores[:spec["cpu"]]
    return ("",cores) if len(cores)==spec["cpu"] else ("等待可用 CPU 核心",[])


def assessment(spec, info, host, config, active, estimate=None):
    """The preview and dispatcher account for the same cross-task reservations."""
    busy=[]
    for job in active:
        slot=job.get("allocation") or {}
        used=slot.get("resources",job["resources"])
        if config.get("adaptive"):
            # Only delay additional claims. Never change an approved resource
            # request, migrate a running worker or deadlock the first job.
            used=dict(used,ram_mib=max(used["ram_mib"],slot.get("predicted_peak_mib",0),job.get("peak_mib",0)))
        busy.append(dict(resources=used,gpu_index=slot.get("gpu_index"),gpu_uuid=slot.get("gpu_uuid"),
                         cores=job["cores"],rss_mib=job["rss_mib"]))
    actual=device(spec,info.get("auto_gpu"),host,config,busy)
    reason,cores=allocate(actual,host,config,busy)
    if (not reason and busy and config.get("adaptive") and estimate and estimate["peak_count"]>=3
            and estimate["gpu"]==actual["gpu"] and estimate["cpu"]==actual["cpu"]
            and estimate["peak_mib"]>actual["ram_mib"]):
        if allocate(dict(actual,ram_mib=estimate["peak_mib"]),host,config,busy)[0]:
            reason,cores=f"动态调度参考历史内存峰值 {estimate['peak_mib']} MiB，等待在算项释放资源",[]
    if not reason and info["engine"]=="production" and any(
            j["engine"]=="production" and not (j["info"]["shared"] and info["shared"]) for j in active):
        reason,cores="等待独占核缓存的生产任务完成",[]
    return actual,reason,cores


def protection(job,config):
    """Only ordinary local production has a non-destructive pause boundary."""
    if config.get("protect") and job["engine"]=="production" and not job.get("remote"):
        return dict(memory=config.get("ram_keep_mib",512),disk=config["disk_keep_mib"])


def shortage(host,guard):
    if not guard:
        return {}
    return {kind:dict(available=host[field],minimum=guard[kind])
            for kind,field in (("memory","available_mib"),("disk","free_mib"))
            if host["ram_mib" if kind=="memory" else "disk_mib"]>0 and host[field]<guard[kind]}


def pressure_text(report):
    names={"memory":"系统可用内存","disk":"任务盘可用空间"}
    return "、".join(f"{names[k]} {v['available']} MiB，低于保留值 {v['minimum']} MiB"
                    for k,v in report.items())


def bind(state):
    """Set the worker affinity before any numerical process is spawned."""
    slot=state.get("compute")
    if not slot:
        return
    cores=slot["cores"]
    if not cores or not set(cores)<=set(_available_cores()):
        raise ValidationError("本轮预留的 CPU 已不可用，请核对主机设置后重试")
    if hasattr(os,"sched_setaffinity"):
        os.sched_setaffinity(0,cores)
    from .jobs import process_identity
    slot.update(pid=os.getpid(),birth=process_identity(os.getpid()))


def memory(slot):
    """Best effort RSS for a live worker and descendants, using proc start time."""
    from .jobs import process_identity
    pid=slot.get("pid")
    if not pid or not slot.get("birth") or process_identity(pid)!=slot["birth"]:
        return 0
    todo=[pid]
    seen=set()
    pages=0
    while todo and len(seen)<2048:
        p=todo.pop()
        if p in seen:
            continue
        seen.add(p)
        folder=Path("/proc")/str(p)
        data=_read(folder/"statm").split()
        if len(data)>1 and data[1].isdigit():
            pages+=int(data[1])
        try:
            for task in (folder/"task").iterdir():
                todo.extend(int(x) for x in _read(task/"children").split() if x.isdigit())
        except OSError:
            pass
    return math.ceil(pages*os.sysconf("SC_PAGE_SIZE")/MIB) if process_identity(pid)==slot["birth"] else 0
