"""Bridge a frozen production worker step to a single approved node operation."""
from pathlib import Path
import shutil
import time

from . import production, node_contract as contract, node_stream as stream, node_retry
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
        self.blocks=[]
        self.prefixes={}
        self.scanned=0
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

    def reuse(self,ch,transaction):
        while True:
            msg=ch.get()
            if msg.get("event")!="restoring":
                break
            self.update("节点正在复核上次中断的栅格")
        require(msg.get("event")=="ready" and msg.get("transaction")==transaction)
        saved=msg.get("reused",[])
        origins=set(stream.origins(self.entries))
        require(isinstance(saved,list) and all(type(i) is int and i in origins for i in saved)
                and len(set(saved))==len(saved) and (not saved or self.route.get("retry_scope")),
                "节点请求复用的栅格与已批准范围不一致，未传输")
        offers=msg.get("prefixes",[])
        require(isinstance(offers,list) and len(offers)<=len(origins) and
                (not offers or (self.route.get("retry_scope") and self.route.get("protocol")==contract.PROTOCOL)))
        prefixes={}
        for row in offers:
            require(isinstance(row,list) and len(row)==3)
            i,n,proof=row
            require(type(i) is int and i in origins and i not in saved and i not in prefixes
                    and type(n) is int and 0<n<self.entries[i]["size"] and n%stream.CHUNK==0
                    and i<len(self.blocks) and proof==node_retry.proof(self.blocks[i],n),
                    "节点分段与本次输入不符，未传输。请重新检查节点或关闭续传")
            prefixes[i]=n
        size=sum(self.entries[i]["size"] for i in saved)+sum(prefixes.values())
        require(size<=self.route.get("reuse_limit",0),"节点复用量超过批准范围")
        self.prefixes=prefixes
        if saved or prefixes:
            self.update(f"复用 {len(saved)} 份完整栅格，续传 {len(prefixes)} 份，少传 {size/1024**2:.1f} MiB")
        return set(saved),size

    def add(self, path, expected, original=False):
        name=contract.input_name(len(self.paths))
        if time.monotonic()>=self.next:
            self.update(f"复核待发送的栅格 {len(self.paths)+1}/{self.route['files']}")
            self.next=time.monotonic()+.5
        item,blocks=stream.freeze(path,name,self.poll,min(self.route["volume"],stream.MAX_TRANSFER)-self.scanned,
                                  magic=contract.TIFF)
        require(expected==item["sha256"],"待传输栅格与已确认的文件摘要不一致，请检查上游版本")
        self.scanned+=item["size"]
        self.blocks.append(blocks)
        if original:
            self.direct.append(item["sha256"])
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
        from .production_targets import support_goal
        req.update(support_goal(plan))
        if mode in contract.MOSAICS:
            sources=[]
            surface=contract.MOSAICS[mode]
            if mode!="mosaic":
                reports={s["id"]:s for s in w.state["completed"]}
                steps={s["id"]:s for s in plan["steps"]}
                require(len(w.parents)==len(plan["images"]),"单景正射缺项，未传输栅格")
            for i,image in enumerate(plan["images"]):
                path=w.work/f"ortho-{i:02d}.tif"
                require(image["unit"]==plan["images"][0]["unit"],"正射单位不一致，未传输栅格")
                if mode=="mosaic":
                    sources.append(self.add(path,w.state["input_hashes"][image["id"]],True))
                else:
                    key=w.parents[i]
                    record=reports[key]
                    layers=[v for v in record["files"] if v["role"]=="product"]
                    require(record["kind"]==steps[key]["kind"]=="ortho" and steps[key]["index"]==i
                            and record["plan_hash"]==w.state["hash"] and record["result"]["surface"]==surface
                            and record["result"]["unit"]==image["unit"] and len(layers)==1,
                            "正射来源、版本或参考地形与本次方案不一致，未传输栅格")
                    sources.append(self.add(path,layers[0]["sha256"]))
            req.update(sources=sources,surface=surface,blend=w.opts["blend"],unit=plan["images"][0]["unit"])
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
        _,wire=stream.wire_size(outgoing)
        progress=self.progress("接收",wire)
        ch.put(event="receive",files=stream.stamp(outgoing))
        for i,source in enumerate(stream.origins(outgoing)):
            if i!=source:
                continue
            entry=outgoing[i]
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
        require(route.get("protocol")==contract.PROTOCOL,"节点协议已更新，请在计算队列重新检查并授权位置")
        mode=w.opts["mode"]
        prefix=Path(w.env["prefix"])
        require(contract.available(w.plan) and route["plan"]==w.state["hash"] and route["mode"]==mode
                and w.step==w.plan["steps"][-1] and w.step["kind"]==contract.KERNELS[mode][0]
                and tool=="python" and arguments==("-I","-B",str(Path(__file__).with_name(contract.KERNELS[mode][1]))),
                "节点仅可执行已确认的单个栅格步骤")
        started=time.monotonic()
        req=self.build()
        sent_files,sent_bytes=stream.wire_size(self.entries)
        if "wire_bytes" in route:
            require((sent_files,sent_bytes)==(route["wire_files"],route["wire_bytes"]),
                    "去重后的栅格清单与已确认的传输范围不一致，请重新检查节点")
        self.update("检查节点和版本")
        with connection(route["transport"],route["alias"],prefix,w.work,self.poll) as (ch,spec,_):
            require(route["signature"]==stream.stamp(spec) and spec["id"]==route["identity"],
                    "节点身份或环境已变化，请在计算队列中重新确认")
            envelope=dict(event="prepare",target=route["signature"],request=req,mode=mode,inputs=self.entries)
            if route.get("retry_scope"):
                require(route["transport"]=="ssh" and route["reuse_limit"]==getattr(ch,"reuse_limit",0),
                        "节点续传设置有变，请重新检查并确认计算位置")
                segments=[b.hex() for b in self.blocks]
                envelope.update(retry_scope=route["retry_scope"],reuse_limit=route["reuse_limit"],
                                segments=stream.stamp(segments))
                w.save(node_retry=dict(scope=route["retry_scope"],volume=self.total,
                                       catalogue=stream.stamp([route["retry_scope"],self.entries])))
            transaction=stream.stamp(envelope)
            ch.put(**envelope)
            if "segments" in envelope:
                ch.put(event="segments",transaction=transaction,blocks=segments)
            reused,reused_bytes=self.reuse(ch,transaction)
            sent_files-=len(reused)
            sent_bytes-=reused_bytes
            progress=self.progress("发送",sent_bytes)
            for i,source in enumerate(stream.origins(self.entries)):
                if i==source and i not in reused:
                    ch.upload(self.paths[i],self.entries[i],progress,self.blocks[i],start=self.prefixes.get(i,0))
            ch.put(event="run",transaction=transaction)
            while True:
                msg=ch.get()
                if msg.get("event")=="running":
                    self.update(f"{route['label']} · {int(msg['seconds'])} 秒")
                elif msg.get("event")=="verifying":
                    self.update("核验回传文件")
                elif msg.get("event")=="restoring":
                    self.update("节点正在核验并还原同内容栅格")
                else:
                    break
            outgoing,volume=self.receive(ch,msg,transaction,mode,req)
        received_files,received_bytes=stream.wire_size(outgoing)
        if received_files<len(outgoing):
            self.update("本机核验并还原同内容成果")
            stream.restore(w.work,outgoing,self.poll)
        # A logical input that shared the wire transfer still has its own
        # provenance. Recheck it before publishing any results.
        if sent_files<len(self.entries) or self.prefixes:
            self.update("复核省去传输的原栅格")
            for i,source in enumerate(stream.origins(self.entries)):
                item=self.entries[i]
                if i!=source or i in reused or i in self.prefixes:
                    require(stream.describe(self.paths[i],item["name"],self.poll)==item,
                            "传输期间未单独发送的栅格已变化，请核对原件后重试")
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
                      sent_files=sent_files,sent_bytes=sent_bytes,received_files=received_files,
                      reused_files=len(reused),reused_bytes=reused_bytes,
                      prefix_files=len(self.prefixes),prefix_bytes=sum(self.prefixes.values()),
                      received_bytes=received_bytes,input_files=len(self.entries),input_bytes=self.total,
                      output_files=len(outgoing),output_bytes=volume,protocol=contract.PROTOCOL,
                      seconds=round(time.monotonic()-started,2),checked=True)
        w.log(f"节点完成 {transaction} · 传入 {sent_bytes} 字节 · 取回 {received_bytes} 字节 · 本机已实读核对")
        return ""


def perform(worker,route,tool,arguments):
    try:
        return Transfer(worker,route).execute(tool,arguments)
    except ValidationError:
        raise
    except (KeyError,ValueError,TypeError,IndexError,OverflowError) as exc:
        raise ValidationError("节点文件、栅格或报告不符合已确认的生产方案。请检查版本与输入并重试") from exc

