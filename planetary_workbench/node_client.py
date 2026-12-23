"""Explicit, per-queue-item routing to a compatible trusted raster worker."""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from . import compute_node as node, node_stream as stream, node_contract as contract
from .domain import ConflictError, ValidationError
from .node_stream import require

SSH_OPTIONS=("BatchMode=yes","StrictHostKeyChecking=yes","UpdateHostKeys=no",
             "ForwardAgent=no","ClearAllForwardings=yes","PermitLocalCommand=no",
             "ControlMaster=no","ControlPath=none","ConnectTimeout=12",
             "ConnectionAttempts=1","ServerAliveInterval=15","ServerAliveCountMax=3")


def command(transport, alias, prefix, scratch):
    if transport=="isolated":
        require(alias=="","本机隔离计算无需主机名")
        cmd=[sys.executable,"-I","-B",str(Path(__file__).resolve().with_name("compute_node.py")),"--isolated"]
        env=dict(PATH="/usr/bin:/bin",LC_ALL="C.UTF-8",PLANETARY_NODE_ID="local-isolated",
                 PLANETARY_NODE_PREFIX=str(prefix),PLANETARY_NODE_SCRATCH=str(scratch))
        return cmd,env
    require(transport=="ssh" and contract.trusted_id(alias),
            "请填写已有的 SSH 主机别名或主机名。用户名、端口等由系统 SSH 配置管理")
    require(Path("/usr/bin/ssh").is_file(),"请先安装系统的 OpenSSH 客户端")
    cmd=["/usr/bin/ssh","-T","-x",*["-o"+o for o in SSH_OPTIONS],alias,"planetary-workbench-node"]
    env={k:os.environ[k] for k in ("HOME","USER","LOGNAME","SSH_AUTH_SOCK") if k in os.environ}
    env.update(PATH="/usr/bin:/bin",LC_ALL="C.UTF-8")
    return cmd,env


@contextmanager
def connection(transport,alias,prefix,folder,poll=lambda:None):
    cmd,env=command(transport,alias,prefix,folder)
    try:
        with tempfile.TemporaryFile(dir=folder) as errors:
            proc=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=errors,
                                  env=env,cwd=folder,bufsize=0,start_new_session=True)
            try:
                ch=stream.Channel(proc.stdout,proc.stdin,poll,timeout=45)
                try:
                    message=ch.get()
                except ValidationError as exc:
                    if transport=="ssh":
                        raise ValidationError(f"{exc}。请检查 SSH 别名、已确认的主机密钥、无交互登录和节点程序") from exc
                    raise
                spec=message.get("spec",{})
                require(message.get("event")=="hello" and isinstance(spec,dict)
                        and contract.trusted_id(spec.get("id")) and type(message.get("free")) is int
                        and message["free"]>=0, "节点响应缺少唯一标识或磁盘信息")
                local=node.hello(spec["id"],prefix,folder)
                require(spec==local,"两端的程序、GDAL、PROJ 或数值库版本不同，请核对后再试。未传输栅格")
                ch.timeout=120
                yield ch,spec,message["free"]
                require(ch.get()=={"event":"done"} and proc.wait(timeout=10)==0,
                        "未确认节点完成并清理，未接收成果")
            finally:
                proc.stdin.close()
                proc.stdout.close()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
    except (OSError,subprocess.SubprocessError) as exc:
        raise ValidationError("节点连接或读写中断，请检查空间和连接。已完成的上游步骤可复用") from exc


def scope(snap):
    from .production_inputs import check_source
    from .production import digest
    mode=snap["options"]["mode"]
    names=[]
    volume=0
    grid=snap["grids"]["output"]
    direct=[]
    if mode=="mosaic":
        for image in snap["images"]:
            path=check_source(image)
            direct.append(digest(path))
            check_source(image)
            names.append(path.name)
            volume+=image["size"]
        count=len(names)
        layers="已有正射原值栅格，含文件内嵌元数据"
    elif mode=="terrain_fusion":
        group=snap["groups"]
        names=[f"第 {g['number']} 对 · "+" + ".join(g["observations"]) for g in group]
        count=len(group)*len(contract.review_roles(snap["options"]))
        # The review rasters have not yet been calculated when the job is held.
        volume=count*(grid["width"]*grid["height"]*5+1024**2)
        layers="每对的筛后高程、质量、估计误差、交会角、有效点数与风险图"
        if snap["options"].get("weighting"):
            layers+="，均值射线差、左右差及离散度。只传先验系数，激光光斑和逐点表留在本机"
        if snap["reference"]:
            ref=snap["reference"]
            names.append("LOLA · "+ref["lola_id"])
            direct.append(ref["reference_sha256"])
            count+=1
            volume+=ref["size"]
            layers+="，以及完整 LOLA 参考地形"
    else:
        names=[s["product"] for s in snap["scenes"]]
        count=len(snap["upstream"]["files"])
        volume=sum(f["size"] for f in snap["upstream"]["files"])
        layers="单景正射原值与已有地形支撑图"
    require(0<volume<=stream.MAX_TRANSFER,"输入合计超过单步 64 GiB，请缩小范围或在本机执行")
    return dict(names=names,layers=layers,files=count,volume=volume,estimate=mode=="terrain_fusion",
                original=stream.stamp(direct))


def inspect(q,job,transport,alias):
    from .compute_engine import validate_keys
    validate_keys(job["payload"],"options hash")
    require(job["engine"]=="production" and job["info"].get("node"),
            "当前只支持已有正射镶嵌、DEM 融合或 DOM 融合。其他步骤继续在本机执行")
    plan=q.svc.production.plan(job["task_id"],job["payload"]["options"])
    snap=plan["snapshot"]
    require(plan["hash"]==job["info"]["token"]==job["payload"]["hash"] and plan["runnable"]
            and contract.available(snap),"来源或生产方案有变化，请重新检查并加入队列")
    prefix=Path(snap["environment"]["prefix"])
    mode=snap["options"]["mode"]
    with tempfile.TemporaryDirectory(dir=q.root,prefix="node-check-") as tmp:
        with connection(transport,alias,prefix,Path(tmp)) as (ch,spec,free):
            ch.put(event="check")
    data=scope(snap)
    required=node.scratch_required(dict(grid=snap["grids"]["output"],sources=snap["images"] if mode=="mosaic" else [],
                       groups=snap.get("groups",[]),scenes=snap.get("scenes",[]),reference=snap.get("reference")),
                       mode,data["volume"])
    if transport=="isolated":
        required+=snap["budget"]["estimated_bytes"]
    require(required<=free,"节点磁盘不足，预计需要至少 %.2f GiB，当前剩余 %.2f GiB。请先释放空间或选择其他节点" %
                                    (required/1024**3,free/1024**3))
    route=dict(transport=transport,alias=alias,identity=spec["id"],signature=stream.stamp(spec),
               mode=mode,step=snap["steps"][-1]["id"],label=contract.available(snap),plan=plan["hash"],
               volume=data["volume"],files=data["files"],estimate=data["estimate"],original=data["original"])
    return dict(route=route,required=required,free=free,layers=data["layers"],names=data["names"],
                runtime=spec["runtime"],approval=stream.stamp([job["id"],route]))


def configure(q,tid,action,body):
    from . import compute_queue as cq
    from .compute_engine import validate_keys
    validate_keys(body,{"node_check":"id transport alias","node_set":"id transport alias approval",
                        "node_clear":"id"}[action])
    def get(db):
        q.store._active_task(db,tid)
        job=cq.checked(db,cq.entry(db,body["id"],True),tid)
        if job["status"] not in (*cq.HELD,*cq.FAILED):
            raise ConflictError("请先暂缓调度，再调整计算位置")
        return job
    with q.store.connection() as db:
        saved=get(db)
    route=None
    if action!="node_clear":
        preview=inspect(q,saved,body["transport"],body["alias"])
        if action=="node_check":
            return preview
        require(body["approval"]==preview["approval"],"节点或输入摘要有变化，请重新检查传输清单")
        route=preview["route"]
    with q.write() as db:
        job=get(db)
        if (job["updated_at"]!=saved["updated_at"] or (route and
                q.store._active_task(db,tid)["revision"]!=job["info"]["revision"])):
            raise ConflictError("任务已更新，请重新确认计算位置")
        return cq.public(cq.save(db,job,remote=route,
                   message=("已绑定节点，启动该项时生效" if route else "后续重试或启动使用本机") if job["status"]=="held" else job["message"]))

