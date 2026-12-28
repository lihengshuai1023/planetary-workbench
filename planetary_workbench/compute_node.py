"""One fixed computation on stdin/stdout. Launched only on demand, never listens."""
from __future__ import annotations

import fcntl
import os
from pathlib import Path
import resource
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
    __package__="planetary_workbench"

from . import node_contract as contract, node_stream as stream, node_retry
from .domain import ValidationError
from .node_stream import require


def environment(prefix, workspace):
    return dict(PATH=f"{prefix}/bin:/usr/bin:/bin", LC_ALL="C.UTF-8", HOME=str(workspace),
                TMPDIR=str(workspace), XDG_CACHE_HOME=str(workspace), XDG_CONFIG_HOME=str(workspace),
                OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1",
                GDAL_DATA=str(prefix/"share/gdal"), PROJ_DATA=str(prefix/"share/proj"),
                GDAL_NUM_THREADS="1", GDAL_CACHEMAX="128", GDAL_PAM_ENABLED="NO", PROJ_NETWORK="OFF",
                GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", CUDA_VISIBLE_DEVICES="")


def versions(prefix, folder):
    script=Path(__file__).resolve().with_name("node_validate.py")
    try:
        cmd=[str(prefix/"bin/python"),"-I","-B",str(script),"versions"]
        p=subprocess.run(cmd,cwd=folder,env=environment(prefix,folder),stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=False,timeout=20)
        if p.returncode:
            tail=p.stderr.decode("utf-8","replace").strip().splitlines()
            detail=tail[-1][:190] if tail else f"退出码 {p.returncode}"
            if "ModuleNotFoundError" in detail or "ImportError" in detail:
                raise ValidationError("节点科学环境缺少可用依赖，请在基础配置检查 GDAL、NumPy 和 SciPy。"+detail)
            raise ValidationError("节点环境自检程序执行失败，请核对两端程序版本。"+detail)
        return stream.decode(p.stdout)
    except (OSError,subprocess.SubprocessError) as exc:
        raise ValidationError("请确认节点和本机都已配置 GDAL、NumPy 和 SciPy") from exc


def hello(identity,prefix,folder):
    require(contract.trusted_id(identity), "未配置有效的计算节点标识")
    return dict(protocol=contract.PROTOCOL, id=identity, algorithm=contract.algorithm(),
                runtime=versions(prefix,folder))


def scratch_required(req,mode,volume):
    pixels=req["grid"]["width"]*req["grid"]["height"]
    # Temporaries from GDAL's grid normalization and final readback.
    count=len(req.get("sources",())) or int(bool(req.get("reference")))
    return volume + contract.limit(mode,req) + (5*count+12)*pixels + stream.RESERVE


def claim(lock):
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise ValidationError("节点正在运行另一项工作，请稍后重新检查或更换计算位置") from exc


def run_kernel(folder,prefix,mode,ch):
    from .command_jobs import _restrict_writes
    script=Path(__file__).resolve().with_name(contract.KERNELS[mode][1])
    cmd=[str(prefix/"bin/python"),"-I","-B",str(script)]

    def restrict():
        for res,cap in ((resource.RLIMIT_AS,12*1024**3),(resource.RLIMIT_FSIZE,stream.MAX_FILE),
                        (resource.RLIMIT_CORE,0)):
            low,high=resource.getrlimit(res)
            resource.setrlimit(res,(min(low,cap) if low>=0 else cap,high))
        _restrict_writes(folder)

    with tempfile.TemporaryFile(dir=folder) as log:
        started=last=time.monotonic()
        proc=subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,
                              cwd=folder,env=environment(prefix,folder),preexec_fn=restrict)
        try:
            while proc.poll() is None:
                if select.select([ch.reader],[],[],.25)[0]:
                    raise ValidationError("节点连接已关闭，本轮运行中止")
                now=time.monotonic()
                require(now-started<6*3600, "该节点单步上限为 6 小时，请缩小范围")
                if now-last>=3:
                    require(shutil.disk_usage(folder).free>=stream.RESERVE,"节点剩余空间不足 512 MiB")
                    ch.put(event="running",seconds=round(now-started))
                    last=now
            if proc.returncode:
                log.seek(max(0,log.tell()-1024))
                tail=log.read().decode("utf8","replace").strip().splitlines()
                # Do not expose paths, full traces or environment information.
                text=tail[-1] if tail and "/" not in tail[-1] and "\\" not in tail[-1] else ""
                raise ValidationError("栅格计算未完成，请检查输入、范围和节点资源。"+text[:300])
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()


def serve(ch,folder,identity,prefix,local):
    from .command_jobs import _landlock_version
    require(_landlock_version()>=3,"节点无法启用 Linux 写入隔离，请核查 Landlock 支持或改为本机计算")
    spec=hello(identity,prefix,folder)
    free=shutil.disk_usage(folder).free
    limit=0 if local else node_retry.capacity()
    ch.put(event="hello",spec=spec,free=free,reuse_limit=limit,space_report=True)
    message=ch.get()
    lockfile=folder.parent/".pwb-node.lock"
    if message=={"event":"check"}:
        # A check must not leave a new file or reserve a slot. Always
        # acquire the lock again after reviewing the actual job request.
        if not local and lockfile.exists():
            with lockfile.open("r+b") as lock:
                claim(lock)
        return
    if message.get("event")=="space":
        require(set(message)=={"event","catalogue"})
        existing=lockfile.exists() or (folder.parent/node_retry.PREFIX).exists()
        with tempfile.TemporaryFile(dir=folder) if local or not existing else lockfile.open("a+b") as lock:
            claim(lock)
            last=time.monotonic()
            def preflight_poll():
                nonlocal last
                if time.monotonic()-last>=3:
                    ch.put(event="restoring")
                    last=time.monotonic()
            partials={}
            checked,_=node_retry.inventory(folder,message["catalogue"],limit,preflight_poll,partials)
            partial=sum(value[1] for value in partials.values())
            ch.put(event="space",free=shutil.disk_usage(folder).free,credit=sum(size for _,size in checked)+partial,
                   **({"prefix_credit":partial} if partial else {}))
        return
    fields={"event","target","request","mode","inputs"}
    if "retry_scope" in message:
        require(limit and message.get("reuse_limit")==limit and message["retry_scope"],
                "节点中断复用条件有变化，请重新检查位置")
        fields.update(("retry_scope","reuse_limit"))
        if "segments" in message:
            fields.add("segments")
    require(set(message)==fields and message["event"]=="prepare"
            and message["target"]==stream.stamp(spec), "节点版本或标识发生变化，未接收影像")
    mode,req=message["mode"],message["request"]
    names=contract.safe_request(mode,req)
    incoming=message["inputs"]
    total=stream.check_catalog(incoming,names)
    blocks=None
    if "segments" in message:
        frame=ch.get()
        data=frame.get("blocks")
        require(set(frame)=={"event","transaction","blocks"} and frame["event"]=="segments"
                and frame["transaction"]==stream.stamp(message) and isinstance(data,list)
                and len(data)==len(incoming) and stream.stamp(data)==message["segments"],
                "分段摘要与传输清单不一致")
        blocks=[]
        for item,encoded in zip(incoming,data):
            require(isinstance(encoded,str)
                    and len(encoded)==64*((item["size"]+stream.CHUNK-1)//stream.CHUNK)
                    and all(c in "0123456789abcdef" for c in encoded),"分段摘要无效")
            blocks.append(bytes.fromhex(encoded))
    with tempfile.TemporaryFile(dir=folder) if local else lockfile.open("a+b") as lock:
        claim(lock)
        last=time.monotonic()
        def restore_poll():
            nonlocal last
            if select.select([ch.reader],[],[],0)[0]:
                raise ValidationError("节点连接已关闭，已停止恢复输入")
            if time.monotonic()-last>=3:
                require(shutil.disk_usage(folder).free>=stream.RESERVE,"节点可用空间低于 512 MiB")
                ch.put(event="restoring")
                last=time.monotonic()
        scope=message.get("retry_scope")
        prefixes={}
        with node_retry.staging(folder,scope,incoming,limit,restore_poll,
                                blocks=blocks,prefixes=prefixes,
                                required=scratch_required(req,mode,total)) as verified:
            offers=[[i,n,node_retry.proof(blocks[i],n)] for i,(n,_) in prefixes.items()]
            ch.put(event="ready",transaction=stream.stamp(message),reused=sorted(verified),
                   **({"prefixes":offers} if offers else {}))
            for i,source in enumerate(stream.origins(incoming)):
                if i!=source:
                    continue
                entry=incoming[i]
                path=folder/entry["name"]
                if i not in verified:
                    options=dict(blocks=blocks[i],prefix=prefixes.get(i)) if blocks is not None else {}
                    ch.download(path,entry,lambda _: None,**options)
                with path.open("rb") as f:
                    require(f.read(4) in contract.TIFF,"上传数据不符合 GeoTIFF 文件类型")
                verified.add(i)
            require(ch.get()==dict(event="run",transaction=stream.stamp(message)))
        stream.restore(folder,incoming,restore_poll)
        require(contract.algorithm()==spec["algorithm"],"节点算法已更改，请重新检查")
        (folder/"request.json").write_bytes(stream.encode(req))
        ch.put(event="running",seconds=0)
        run_kernel(folder,prefix,mode,ch)
        require(hello(identity,prefix,folder)==spec, "计算期间节点软件已改变，结果未送回")
        report=contract.record_name(mode)
        require(0<(folder/report).stat().st_size<=stream.LIMIT)
        record=stream.decode((folder/report).read_bytes())
        names=[report,*sorted(contract.results(mode,req,record).values())]
        last=time.monotonic()
        def poll():
            nonlocal last
            if time.monotonic()-last>=3:
                ch.put(event="verifying")
                last=time.monotonic()
        outgoing,blocks=[],[]
        remaining=contract.limit(mode,req)
        for name in names:
            entry,digests=stream.freeze(folder/name,name,poll,remaining)
            remaining-=entry["size"]
            outgoing.append(entry)
            blocks.append(digests)
        stream.check_catalog(outgoing,names,contract.limit(mode,req))
        ch.put(event="results",transaction=stream.stamp(message),files=outgoing)
        require(ch.get()==dict(event="receive",files=stream.stamp(outgoing)))
        for i,source in enumerate(stream.origins(outgoing)):
            if i==source:
                entry=outgoing[i]
                ch.upload(folder/entry["name"],entry,lambda _:None,blocks[i])


def main():
    clear=sys.argv[1:]==["--clear-retry"]
    ch=None if clear else stream.Channel(sys.stdin.buffer,sys.stdout.buffer)
    os.umask(0o077)
    def stop(*_):
        raise InterruptedError
    for sig in (signal.SIGTERM,signal.SIGHUP,signal.SIGINT):
        signal.signal(sig,stop)
    try:
        prefix=Path(os.environ.get("PLANETARY_NODE_PREFIX",""))
        scratch=Path(os.environ.get("PLANETARY_NODE_SCRATCH",""))
        local=sys.argv[1:]==["--isolated"]
        require(sys.argv[1:]==["--stdio"] or local or clear,"请使用 --stdio 启动单次节点")
        require(prefix.is_absolute() and (prefix/"bin/python").is_file(),"未配置计算节点的科研环境目录")
        require(scratch.is_absolute() and scratch.is_dir() and not scratch.is_symlink(),
                "请为节点配置独立临时目录")
        if not local:
            require(scratch.stat().st_uid==os.getuid() and not scratch.stat().st_mode&0o077,
                    "请使用当前用户独占的节点临时目录（0700）")
        if clear:
            with (scratch/".pwb-node.lock").open("a+b") as lock:
                claim(lock)
                node_retry.clean(node_retry.directory(scratch),all_files=True)
            return 0
        with tempfile.TemporaryDirectory(dir=scratch,prefix="pwb-node-") as folder:
            serve(ch,Path(folder),os.environ.get("PLANETARY_NODE_ID",""),prefix,local)
        ch.put(event="done")
        return 0
    except (Exception,KeyboardInterrupt) as exc:
        msg=str(exc) if isinstance(exc,ValidationError) else "连接中断、参数不完整或节点环境不支持本次计算"
        if clear:
            print(msg,file=sys.stderr)
            return 1
        try:
            ch.timeout=1
            ch.put(event="error",message=msg[:500])
        except Exception:
            pass
        return 1


if __name__=="__main__":
    raise SystemExit(main())

