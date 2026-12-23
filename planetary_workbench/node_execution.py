"""Bridge a frozen production worker step to a single approved node operation."""
from pathlib import Path
import shutil
import time

from . import production, node_contract as contract, node_stream as stream
from .domain import ValidationError
from .node_client import connection
from .node_stream import require
from .production_inputs import check_source


class Transfer:
    def __init__(self, worker, route):
        self.worker=worker
        self.route=route
        self.paths=[]
        self.entries=[]
        self.direct=[]
        self.next=0

    def poll(self):
        self.worker.poll(True)

    def update(self, text):
        self.poll()
        self.worker.save(activity=f"节点 {self.route['identity']} · {text}")

    def progress(self, title, total):
        self.next=0
        sent=0
        def move(size):
            nonlocal sent
            sent+=size
            if time.monotonic()>=self.next or sent==total:
                self.update(f"{title} {sent/1024**2:.1f} / {total/1024**2:.1f} MiB")
                self.next=time.monotonic()+.8
        return move

    def add(self, path, expected, original=False):
        name=contract.input_name(len(self.paths))
        if time.monotonic()>=self.next:
            self.update(f"复核待发送的栅格 {len(self.paths)+1}/{self.route['files']}")
            self.next=time.monotonic()+.5
        item=stream.describe(path,name,self.poll)
        require(expected==item["sha256"],"待传输栅格与已确认的文件摘要不一致，请检查上游版本")
        if original:
            self.direct.append(item["sha256"])
        with path.open("rb") as f:
            require(f.read(4) in contract.TIFF,"节点仅接受有效的 TIFF 栅格")
        self.paths.append(path)
        self.entries.append(item)
        return name

    def build(self):
        w=self.worker
        mode=w.opts["mode"]
        plan=w.plan
        # Reconstruct all files from the approved plan and registered reports.
        # In particular, never forward the local request, environment or filenames.
        req=dict(run_id=w.run.name,kind=w.step["kind"],grid=w.grid)
        if mode=="mosaic":
            sources=[]
            for i,image in enumerate(plan["images"]):
                path=w.work/f"ortho-{i:02d}.tif"
                sources.append(self.add(path,w.state["input_hashes"][image["id"]],True))
            req.update(sources=sources,surface="declared_ortho",blend=w.opts["blend"],unit=plan["images"][0]["unit"])
        elif mode=="dom_fusion":
            index={v["id"]:v for v in plan["upstream"]["files"]}
            scenes=[]
            for scene in plan["scenes"]:
                files={}
                for role in ("product","support","illumination"):
                    if role in scene["files"]:
                        item=index[scene["files"][role]]
                        files[role]=self.add(check_source(item),item["sha256"])
                scenes.append(dict(contract.pick(scene,"step product observation sensor unit series surface terrain_sha256"),
                                   files=files))
            req.update(scenes=scenes,options=w.opts)
        else:
            groups=[]
            reports={s["id"]:s for s in w.state["completed"]}
            for g,key in zip(plan["groups"],w.parents,strict=True):
                record=reports[key]
                require(record["kind"]=="terrain_pair" and record["plan_hash"]==w.state["hash"])
                folder=production.directory(w.run/"results",key)
                layers={v["role"]:v for v in record["files"]}
                files={}
                for role in contract.review_roles(w.opts):
                    item=layers[role]
                    files[role]=self.add(production.artifact(folder,item),item["sha256"])
                groups.append(dict(contract.pick(g,"id sensor number observations"),
                              files=files,pixels=record["result"]["raster"]["valid_pixels"]))
            ref=plan["reference"]
            name=self.add(check_source(ref),ref["reference_sha256"],True) if ref else None
            req.update(groups=groups,options=w.opts,reference=name)
            if w.opts.get("weighting"):
                req["nac_prior"]=plan.get("weight_source",{}).get("prior",.5)
        require(stream.stamp(self.direct)==self.route["original"],"原始正射或 LOLA 来源发生变化，请重新检查节点")
        names=contract.safe_request(mode,req)
        require(len(names)==self.route["files"])
        self.total=stream.check_catalog(self.entries,names,self.route["volume"])
        return req

    def receive(self, ch, msg, txn, mode, req):
        require(msg.get("event")=="results" and msg.get("transaction")==txn,"回传成果与该次任务不一致")
        outgoing=msg["files"]
        require(isinstance(outgoing,list) and all(isinstance(v,dict) for v in outgoing))
        preview=any(v.get("name")=="preview.png" for v in outgoing)
        report=contract.record_name(mode)
        names=[report,*sorted(contract.expected(mode,req,preview).values())]
        total=stream.check_catalog(outgoing,names,contract.limit(mode,req))
        require(outgoing[0]["size"]<=stream.LIMIT and all(
            v["size"]<=4*1024**2 for v in outgoing if v["name"]=="preview.png"))
        work=self.worker.work
        require(total+stream.RESERVE<=shutil.disk_usage(work).free,"本机没有足够空间接收节点成果")
        progress=self.progress("接收",total)
        ch.put(event="receive",files=stream.stamp(outgoing))
        for entry in outgoing:
            path=work/entry["name"]
            ch.download(path,entry,progress)
            if path.suffix==".png":
                with path.open("rb") as f:
                    require(f.read(8)==b"\x89PNG\r\n\x1a\n")
            if path.name==report:
                require(bool(contract.results(mode,req,stream.decode(path.read_bytes())).get("preview"))==preview)
        return outgoing,total

    def execute(self, tool, arguments):
        w,route=self.worker,self.route
        mode=w.opts["mode"]
        prefix=Path(w.env["prefix"])
        require(contract.available(w.plan) and route["plan"]==w.state["hash"] and route["mode"]==mode
                and w.step==w.plan["steps"][-1] and w.step["kind"]==contract.KERNELS[mode][0]
                and tool=="python" and arguments==("-I","-B",str(Path(__file__).with_name(contract.KERNELS[mode][1]))),
                "节点仅可执行已确认的单个栅格步骤")
        started=time.monotonic()
        req=self.build()
        self.update("检查节点和版本")
        with connection(route["transport"],route["alias"],prefix,w.work,self.poll) as (ch,spec,_):
            require(route["signature"]==stream.stamp(spec) and spec["id"]==route["identity"],
                    "节点身份或环境已变化，请在计算队列中重新确认")
            envelope=dict(event="prepare",target=route["signature"],request=req,mode=mode,inputs=self.entries)
            transaction=stream.stamp(envelope)
            ch.put(**envelope)
            require(ch.get()==dict(event="ready",transaction=transaction))
            progress=self.progress("发送",self.total)
            for path,item in zip(self.paths,self.entries,strict=True):
                ch.upload(path,item,progress)
            ch.put(event="run",transaction=transaction)
            while True:
                msg=ch.get()
                if msg.get("event")=="running":
                    self.update(f"{route['label']} · {int(msg['seconds'])} 秒")
                elif msg.get("event")=="verifying":
                    self.update("核验回传文件")
                else:
                    break
            outgoing,volume=self.receive(ch,msg,transaction,mode,req)
        self.update("本机实读核对")
        (w.work/"transfer.json").write_bytes(stream.encode(req))
        w.child_env.update(PROJ_NETWORK="OFF",GDAL_PAM_ENABLED="NO")
        cmd=[str(prefix/"bin/python"),"-I","-B",str(Path(__file__).with_name("node_validate.py"))]
        self.poll()
        w.invoke("python",cmd,w.work,w.child_env,restricted=True)
        self.poll()
        require(contract.algorithm()==spec["algorithm"], "计算期间本机算法已变化，请复核程序版本")
        w.node_report=dict(transport=route["transport"],identity=spec["id"],signature=route["signature"],
                      algorithm=spec["algorithm"],runtime=spec["runtime"],operation=mode,step=w.step["id"],
                      transaction=transaction,inputs=stream.stamp(self.entries),outputs=stream.stamp(outgoing),
                      sent_files=len(self.entries),sent_bytes=self.total,received_files=len(outgoing),
                      received_bytes=volume,seconds=round(time.monotonic()-started,2),checked=True)
        w.log(f"节点完成 {transaction} · 传入 {self.total} 字节 · 取回 {volume} 字节 · 本机已实读核对")
        return ""


def perform(worker,route,tool,arguments):
    try:
        return Transfer(worker,route).execute(tool,arguments)
    except ValidationError:
        raise
    except (KeyError,ValueError,TypeError,IndexError,OverflowError) as exc:
        raise ValidationError("节点文件、栅格或报告不符合已确认的生产方案。请检查版本与输入并重试") from exc

