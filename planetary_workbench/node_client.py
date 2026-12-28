"""Explicit, per-queue-item routing to a compatible trusted raster worker."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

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


class _RetryHandshake(ValidationError):
    """Only raised on explicit SSH transport failures before node hello."""


def _ssh_failure(errors):
    # SSH is launched in the C locale. Only map known client diagnostics,
    # never return connection logs, server banners, paths or usernames.
    end=os.fstat(errors.fileno()).st_size
    text=os.pread(errors.fileno(),4096,max(0,end-4096)).lower()
    if any(k in text for k in (b"host key",b"host identification",b"certificate",b"known_hosts")):
        return ValidationError("SSH 主机身份校验未通过。请联系管理员核实主机密钥及证书后再试")
    if any(k in text for k in (b"permission denied",b"authentication",b"identity file",b"signing failed")):
        return ValidationError("SSH 未通过无交互身份验证。请检查专用账户、登录权限和密钥配置")
    if b"planetary-workbench-node" in text and (b"not found" in text or b"no such file" in text):
        return ValidationError("SSH 会话找不到 planetary-workbench-node，请核对节点安装和非交互 PATH")
    if any(k in text for k in (b"connection timed out",b"connection reset by peer",b"connection refused",
                               b"no route to host",b"network is unreachable",b"temporary failure in name resolution")):
        return _RetryHandshake("建立节点连接时网络暂时不可用，请检查网络或 SSH 服务")
    if b"could not resolve hostname" in text:
        return ValidationError("无法解析 SSH 主机名，请检查别名、SSH 配置和名称解析")
    return ValidationError("节点尚未响应，请检查 SSH 别名、已确认的主机密钥、无交互登录和节点程序")


def _compatible(spec,local):
    if spec==local:
        return
    issues=[]
    if spec.get("protocol")!=local["protocol"]:
        issues.append("传输协议")
    if spec.get("algorithm")!=local["algorithm"]:
        issues.append("工作台节点程序")
    remote=spec.get("runtime")
    if not isinstance(remote,dict):
        issues.append("科研环境信息")
    else:
        for key,label in (("python","Python"),("gdal","GDAL"),("proj","PROJ"),("numpy","NumPy"),("scipy","SciPy")):
            if remote.get(key)!=local["runtime"].get(key):
                issues.append(label)
    detail="、".join(issues) or "节点响应字段"
    raise ValidationError(f"两端的{detail}不一致，请检查版本后重新确认计算位置。未传输栅格")


@contextmanager
def _session(transport,alias,prefix,folder,poll):
    cmd,env=command(transport,alias,prefix,folder)
    try:
        with tempfile.TemporaryFile(dir=folder) as errors:
            proc=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=errors,
                                  env=env,cwd=folder,bufsize=0,start_new_session=True)
            try:
                ch=stream.Channel(proc.stdout,proc.stdin,poll,timeout=45)
                try:
                    message=ch.get()
                except stream.Disconnected as exc:
                    if transport=="ssh":
                        raise _ssh_failure(errors) from exc
                    raise
                spec=message.get("spec",{})
                require(message.get("event")=="hello" and isinstance(spec,dict)
                        and contract.trusted_id(spec.get("id")) and type(message.get("free")) is int
                        and message["free"]>=0, "节点响应缺少唯一标识或磁盘信息")
                local=node.hello(spec["id"],prefix,folder)
                _compatible(spec,local)
                ch.reuse_limit=message.get("reuse_limit",0)
                ch.space_report=message.get("space_report") is True
                require(type(ch.reuse_limit) is int and 0<=ch.reuse_limit<=stream.MAX_TRANSFER,
                        "节点返回的续传容量无效")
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


@contextmanager
def connection(transport,alias,prefix,folder,poll=lambda:None):
    for attempt in (1,2):
        started=False
        try:
            poll()
            with _session(transport,alias,prefix,folder,poll) as state:
                started=True
                yield state
            return
        except _RetryHandshake as exc:
            if started or transport!="ssh":
                raise
            if attempt==2:
                raise ValidationError(f"{exc}。已重试 1 次，未传输栅格") from exc
            for _ in range(5):
                poll()
                time.sleep(.2)


def scope(snap):
    from .production_inputs import check_source
    from .production import digest
    mode=snap["options"]["mode"]
    names=[]
    volume=0
    grid=snap["grids"]["output"]
    direct=[]
    known=[]
    def include(item,sha):
        require(type(item["size"]) is int and 0<item["size"]<=stream.MAX_FILE,
                "单件栅格需大于零且不得超过 24 GiB，请缩小范围或改为本机计算")
        known.append(dict(sha256=sha,size=item["size"]))
    if mode=="mosaic":
        for image in snap["images"]:
            path=check_source(image)
            require(0<image["size"]<=stream.MAX_FILE,"单件正射栅格超过 24 GiB 或为空，请检查输入")
            direct.append(digest(path))
            include(image,direct[-1])
            check_source(image)
            names.append(path.name)
            volume+=image["size"]
        count=len(names)
        layers="已有正射原值栅格，含文件内嵌元数据"
    elif mode in contract.MOSAICS:
        names=[s["product_id"] for s in snap["images"]]
        count=len(names)
        ceiling=grid["width"]*grid["height"]*5+1024**2
        require(0<count<=240 and ceiling<=stream.MAX_FILE and
                len({s["unit"] for s in snap["images"]})==1,"请检查正射数量、格网大小和同一辐射单位")
        volume=count*ceiling
        layers="本机生成的单景正射原值，含文件内嵌元数据。原片、相机及地形留在本机"
    elif mode=="terrain_fusion":
        require(not snap["options"].get("point_fusion"),"逐点联合需核对本机已登记的原始点和分区，请选择本机运行")
        require(not snap.get("additional_parents"),"跨组融合需要在本机核对每组相机和覆盖范围，请选择本机运行")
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
            include(ref,ref["reference_sha256"])
            names.append("LOLA · "+ref["lola_id"])
            direct.append(ref["reference_sha256"])
            count+=1
            volume+=ref["size"]
            layers+="，以及完整 LOLA 参考地形"
    else:
        require(not snap.get("additional_parents"),"跨组正射需在本机逐组核对地形与相机版本，请选择本机运行")
        names=[s["product"] for s in snap["scenes"]]
        count=len(snap["upstream"]["files"])
        volume=sum(f["size"] for f in snap["upstream"]["files"])
        for f in snap["upstream"]["files"]:
            include(f,f["sha256"])
        layers="单景正射原值与已有地形支撑图"
        if snap["options"].get("sun_guided"):
            layers+="，以及逐景太阳光照图"
    require(0<volume<=stream.MAX_TRANSFER,"输入合计超过单步 64 GiB，请缩小范围或在本机执行")
    wire={}
    if len(known)==count:
        files,size=stream.wire_size(known)
        wire=dict(wire_files=files,wire_bytes=size)
    return dict(names=names,layers=layers,files=count,volume=volume,estimate=mode in ("terrain_fusion","dom","stereo_dom"),
                wire=wire,original=stream.stamp(direct))


def _prior_retry(q,job,route):
    """Only a bound, previously approved attempt can identify an upload."""
    if not route.get("retry_scope") or route!=job.get("remote") or not job.get("run_id"):
        return None
    from .compute_engine import _bound_state
    try:
        _,state=_bound_state(q.svc,job,read_only=True)
        previous=state.get("node_retry")
        if (isinstance(previous,dict) and previous.get("scope")==route["retry_scope"]
                and isinstance(previous.get("catalogue"),str) and re.fullmatch("[0-9a-f]{64}",previous["catalogue"])
                and type(previous.get("volume")) is int and 0<previous["volume"]<=route["volume"]
                and (route.get("estimate") is not False or previous["volume"]==route["volume"])):
            return previous
    except (KeyError,OSError,ValueError,TypeError):
        pass
    return None


def inspect(q,job,transport,alias,*,reuse=False):
    from .compute_engine import validate_keys
    validate_keys(job["payload"],"options hash")
    require(type(reuse) is bool and (not reuse or transport=="ssh"),"仅远程节点可申请中断输入复用")
    require(job["engine"]=="production" and job["info"].get("node"),
            "当前只支持最终正射镶嵌、DEM 融合或 DOM 融合。其他步骤继续在本机执行")
    plan=q.svc.production.plan(job["task_id"],job["payload"]["options"])
    snap=plan["snapshot"]
    require(plan["hash"]==job["info"]["token"]==job["payload"]["hash"] and plan["runnable"]
            and contract.available(snap),"来源或生产方案有变化，请重新检查并加入队列")
    prefix=Path(snap["environment"]["prefix"])
    mode=snap["options"]["mode"]
    data=scope(snap)
    req=dict(grid=snap["grids"]["output"],options=snap["options"],
             sources=snap["images"] if mode in contract.MOSAICS else [],groups=snap.get("groups",[]),
             scenes=snap.get("scenes",[]),reference=snap.get("reference"))
    credit=partial=0
    volume=data["volume"]
    with tempfile.TemporaryDirectory(dir=q.root,prefix="node-check-") as tmp:
        with connection(transport,alias,prefix,Path(tmp)) as (ch,spec,free):
            limit=getattr(ch,"reuse_limit",0)
            route=dict(transport=transport,alias=alias,identity=spec["id"],signature=stream.stamp(spec),
                       mode=mode,step=snap["steps"][-1]["id"],label=contract.available(snap),plan=plan["hash"],
                       volume=volume,files=data["files"],estimate=data["estimate"],original=data["original"],
                       protocol=spec["protocol"],**data["wire"])
            if reuse:
                route.update(reuse_limit=limit,retry_scope=stream.stamp([job["id"],route]))
            if getattr(ch,"space_report",False):
                prior=_prior_retry(q,job,route)
                ch.put(event="space",catalogue=prior and prior["catalogue"])
                while (reply:=ch.get()).get("event")=="restoring":
                    pass
                if prior:
                    volume=prior["volume"]
                credit=reply.get("credit")
                partial=reply.get("prefix_credit",0)
                free=reply.get("free")
                require(reply.get("event")=="space" and type(free) is int and free>=0 and type(credit) is int
                        and type(partial) is int and 0<=partial<=credit and partial%stream.CHUNK==0
                        and 0<=credit<=(min(limit,volume) if prior else 0),"节点未返回有效的续传空间核验结果")
            else:
                ch.put(event="check")
    require(not reuse or limit,"节点未开启中断复用，请取消勾选或联系节点管理员")
    required=node.scratch_required(req,mode,volume)-credit
    if transport=="isolated":
        required+=snap["budget"]["estimated_bytes"]
    require(required<=free,"节点磁盘不足，预计需要至少 %.2f GiB，当前剩余 %.2f GiB。请先释放空间或选择其他节点" %
                                    (required/1024**3,free/1024**3))
    return dict(route=route,required=required,free=free,credit=credit,prefix_credit=partial,
                layers=data["layers"],names=data["names"],
                receiving_limit=contract.limit(mode,req),runtime=spec["runtime"],approval=stream.stamp([job["id"],route]))


def configure(q,tid,action,body):
    from . import compute_queue as cq
    from .compute_engine import validate_keys
    keys={"node_check":"id transport alias","node_set":"id transport alias approval","node_clear":"id"}[action]
    if isinstance(body,dict) and "order_stamp" in body:
        keys+=" order_stamp"
    if action!="node_clear" and isinstance(body,dict) and "reuse" in body:
        keys+=" reuse"
    validate_keys(body,keys)
    def get(db):
        q.store._active_task(db,tid)
        job=cq.checked(db,cq.entry(db,body["id"],True),tid)
        cq.require_current(job,body)
        if job["status"] not in (*cq.HELD,*cq.FAILED):
            raise ConflictError("请先暂缓调度，再调整计算位置")
        return job
    with q.store.connection() as db:
        saved=get(db)
    route=None
    if action!="node_clear":
        preview=inspect(q,saved,body["transport"],body["alias"],reuse=body.get("reuse",False))
        if action=="node_check":
            return preview
        require(body["approval"]==preview["approval"],"节点或输入摘要有变化，请重新检查传输清单")
        route=preview["route"]
    with q.write() as db:
        job=get(db)
        if (job["updated_at"]!=saved["updated_at"] or (route and
                q.store._active_task(db,tid)["revision"]!=job["info"]["revision"])):
            raise ConflictError("任务已更新，请重新确认计算位置")
        if action=="node_clear" and not job.get("remote"):
            return cq.public(job)
        return cq.public(cq.save(db,job,remote=route,
                   message=("已绑定节点，启动该项时生效" if route else "后续重试或启动使用本机") if job["status"]=="held" else job["message"]))

