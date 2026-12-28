"""Trusted compute contract, opt-in routing and no-network round trip."""
from contextlib import ExitStack, contextmanager
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from planetary_workbench import node_contract as contract, node_client as client, node_stream as stream
from planetary_workbench import compute_queue,node_execution,node_retry
from planetary_workbench.domain import ConflictError,ValidationError
import test_compute_queue as base
from test_production_rasters import AVAILABLE,PREFIX


class Limits(unittest.TestCase):
    def test_outbound_blocks_checked_before_first_byte_and_each_following_block(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(stream,"CHUNK",4):
            root=Path(tmp)
            path=root/"raster.tif"
            path.write_bytes(b"II*\x00good")
            w=SimpleNamespace(poll=lambda _:None,save=lambda **_:None)
            transfer=node_execution.Transfer(w,dict(identity="test",files=1,volume=8))
            transfer.add(path,stream.hash_file(path))
            sent=[]
            ch=SimpleNamespace(send=sent.append,poll=lambda:None)
            another=root/"other.tif"
            another.write_bytes(b"MM*\x00evil")
            another.replace(path)
            with self.assertRaisesRegex(ValidationError,"分段"):
                stream.Channel.upload(ch,path,transfer.entries[0],lambda _:None,transfer.blocks[0])
            self.assertEqual(sent,[])
            path.write_bytes(b"II*\x00good")
            def mutate(part):
                sent.append(part)
                path.write_bytes(b"II*\x00evil")
            ch.send=mutate
            with self.assertRaisesRegex(ValidationError,"分段"):
                stream.Channel.upload(ch,path,transfer.entries[0],lambda _:None,transfer.blocks[0])
            self.assertEqual(sent,[b"II*\x00"])
            with self.assertRaisesRegex(ValidationError,"未发送"):
                stream.Channel.upload(ch,path,transfer.entries[0],lambda _:None)
            self.assertEqual(sent,[b"II*\x00"])

    def test_net_budget_after_locked_eviction_and_verified_move(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(client.node,"hello",return_value={}),\
                patch.object(node_retry,"capacity",return_value=100),\
                patch("planetary_workbench.command_jobs._landlock_version",return_value=8):
            work=Path(tmp)/"work"
            work.mkdir()
            p=work/"input-0000.tif"
            p.write_bytes(b"II*\x00one")
            p.chmod(0o600)
            entry=stream.describe(p,p.name)
            entries=[entry,dict(entry,name="input-0001.tif")]
            scope="e"*64
            def stage():
                return node_retry.staging(work,scope,entries,100,lambda:None,required=100)
            with self.assertRaises(stream.Disconnected),stage() as verified:
                verified.add(0)
                raise stream.Disconnected("simulated")
            scratch=node_retry.directory(work.parent)
            expired=scratch/("f"*64+".input")
            expired.write_bytes(b"old")
            expired.chmod(0o600)
            os.utime(expired,(0,0))
            log=[]
            key=stream.stamp([scope,entries])
            channel=SimpleNamespace(get=lambda:dict(event="space",catalogue=key),put=lambda **kw:log.append(kw))
            with patch.object(shutil,"disk_usage",side_effect=lambda _:SimpleNamespace(free=90 if expired.exists() else 93)):
                client.node.serve(channel,work,"mock",None,False)
                self.assertEqual(log[0]["free"],90)
                self.assertEqual(log[-1],dict(event="space",free=93,credit=7))
                with patch.object(shutil,"disk_usage",return_value=SimpleNamespace(free=92)),\
                        self.assertRaisesRegex(ValidationError,"节点空间不足"),stage():
                    self.fail("insufficient storage must not claim cached files")
                self.assertFalse(p.exists())
                with stage() as verified:
                    self.assertEqual(verified,{0})
                self.assertEqual(p.read_bytes(),b"II*\x00one")
                self.assertEqual(list(scratch.iterdir()),[])

    def test_order_bound_staging_rejects_corruption_and_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            scratch=Path(tmp)
            work=scratch/"work"
            work.mkdir()
            p=work/"input-0000.tif"
            p.write_bytes(b"II*\x00one")
            p.chmod(0o600)
            entries=[stream.describe(p,p.name)]
            scope="e"*64
            def stage(key=scope,limit=10):
                return node_retry.staging(work,key,entries,limit,lambda:None)
            def interrupt(key=scope,limit=10):
                with self.assertRaises(stream.Disconnected),stage(key,limit) as seen:
                    seen.add(0)
                    raise stream.Disconnected("EOF")
            interrupt(None)
            self.assertTrue(p.exists())
            interrupt(limit=1)
            self.assertTrue(p.exists())
            interrupt()
            cache=node_retry.directory(scratch)
            stored,=list(cache.iterdir())
            self.assertFalse(p.exists())
            with stage("f"*64) as ready:
                self.assertFalse(ready)
            with stage() as ready:
                self.assertEqual(ready,{0})
                self.assertEqual(p.read_bytes(),b"II*\x00one")
            self.assertFalse(stored.exists())
            interrupt()
            stored.write_bytes(b"II*\x00two")
            with stage() as ready:
                self.assertEqual(ready,set())
            self.assertFalse(stored.exists())
            p.write_bytes(b"II*\x00one")
            p.chmod(0o600)
            interrupt()
            os.utime(stored,(0,0))
            other=cache/"keep"
            other.write_bytes(b"untouched")
            linked=cache/("a"*64+".input")
            linked.symlink_to(other)
            node_retry.clean(cache)
            self.assertFalse(stored.exists())
            node_retry.clean(cache,all_files=True)
            self.assertTrue(linked.is_symlink())
            self.assertEqual(other.read_bytes(),b"untouched")

    def test_reuse_protocol_only_completed_approved_origins(self):
        import hashlib
        raw=[b"II*\x00one",b"II*\x00two"]
        entries=[dict(name=contract.input_name(i),size=len(x),sha256=hashlib.sha256(x).hexdigest())
                 for i,x in enumerate(raw)]
        grid=dict(width=13,height=11,mask=dict(type="MultiPolygon"),resolution_m=2,radius_m=1737400,
                  wkt="Moon",extent=[1,2,3,4])
        req=dict(kind="mosaic",grid=grid,run_id="0"*32,blend="mean",unit="radiance",
                 surface="declared_ortho",sources=[v["name"] for v in entries])
        hello=dict(algorithm="test")
        message=dict(event="prepare",target=stream.stamp(hello),mode="mosaic",inputs=entries,
                     request=req,retry_scope="d"*64,reuse_limit=1024**2)
        tx=stream.stamp(message)
        with tempfile.TemporaryDirectory() as tmp,patch.object(client.node,"hello",return_value=hello),\
             patch.object(contract,"algorithm",return_value="test"),patch.object(node_retry,"capacity",return_value=1024**2),\
             patch("planetary_workbench.command_jobs._landlock_version",return_value=8),\
             patch.object(client.node.select,"select",return_value=([],[],[])),\
             patch.object(client.node,"run_kernel",side_effect=ValidationError("stop before kernel")):
            transfer=node_execution.Transfer(SimpleNamespace(poll=lambda _:None,save=lambda **_:None),
                                               dict(retry_scope="d"*64,reuse_limit=1024**2,identity="mock"))
            transfer.entries=entries
            for num in (0,1):
                seen=[]
                sent=[]
                def mock_download(p,item,notify):
                    index=entries.index(item)
                    sent.append(index)
                    if index==1 and num==0:
                        p.write_bytes(b"II")
                        raise stream.Disconnected("short second file")
                    p.write_bytes(raw[index])
                    p.chmod(0o600)
                seq=iter([message,dict(event="run",transaction=tx)])
                ch=SimpleNamespace(put=lambda **kw:seen.append(kw),get=lambda:next(seq),
                                   download=mock_download,reader=0)
                with tempfile.TemporaryDirectory(dir=tmp) as work,\
                        self.assertRaisesRegex(ValidationError,"stop before kernel" if num else "short second file"):
                    client.node.serve(ch,Path(work),"mock",None,False)
                ready=next(r for r in seen if r.get("event")=="ready")
                matches,amount=transfer.reuse(SimpleNamespace(get=lambda:ready),tx)
                self.assertEqual((matches,amount,sent),({0},7,[1]) if num else (set(),0,[0,1]))
            self.assertEqual(list(node_retry.directory(Path(tmp)).iterdir()),[])
            for bad in ([1,1],[-1],[True],[2]):
                with self.assertRaises(ValidationError):
                    transfer.reuse(SimpleNamespace(get=lambda:dict(ready,reused=bad)),tx)
            transfer.route.pop("retry_scope")
            with self.assertRaises(ValidationError):
                transfer.reuse(SimpleNamespace(get=lambda:ready),tx)

    def test_interrupted_prefix_handshake_and_suffix_only_retry(self):
        raw=b"II*\x00abcdefghijklmnop"
        grid=dict(width=13,height=11,mask=dict(type="MultiPolygon"),resolution_m=2,radius_m=1737400,
                  wkt="Moon",extent=[1,2,3,4])
        hello=dict(algorithm="test")
        with tempfile.TemporaryDirectory() as tmp,patch.object(client.node,"hello",return_value=hello),\
             patch.object(contract,"algorithm",return_value="test"),patch.object(node_retry,"capacity",return_value=64),\
             patch("planetary_workbench.command_jobs._landlock_version",return_value=8),patch.object(stream,"CHUNK",8),\
             patch.object(client.node.select,"select",return_value=([],[],[])),\
             patch.object(client.node,"run_kernel",side_effect=ValidationError("stop before kernel")):
            path=Path(tmp)/"fixture.tif"
            path.write_bytes(raw)
            item,blocks=stream.freeze(path,contract.input_name(0))
            entries=[item,dict(item,name=contract.input_name(1))]
            req=dict(kind="mosaic",grid=grid,run_id="0"*32,blend="mean",unit="radiance",
                     surface="declared_ortho",sources=[v["name"] for v in entries])
            segments=[blocks.hex()]*2
            message=dict(event="prepare",target=stream.stamp(hello),mode="mosaic",inputs=entries,
                         request=req,retry_scope="d"*64,reuse_limit=64,segments=stream.stamp(segments))
            tx=stream.stamp(message)
            route=dict(protocol=contract.PROTOCOL,retry_scope="d"*64,reuse_limit=64,identity="mock")
            t=node_execution.Transfer(SimpleNamespace(poll=lambda _:None,save=lambda **_:None),route)
            t.entries,t.blocks=entries,[blocks]*2
            # Two interrupted uploads, one tampered staging file, then a valid resume.
            for offset,stop in ((0,8),(8,16),(0,16),(16,20)):
                seen=[]
                seq=iter([message,dict(event="segments",transaction=tx,blocks=segments),
                          dict(event="run",transaction=tx)])
                def download(p,entry,progress,**options):
                    def receive(n):
                        nonlocal cursor
                        if cursor+n>stop:
                            p.chmod(0o600)
                            raise stream.Disconnected("short")
                        cursor+=n
                        return raw[cursor-n:cursor]
                    cursor=offset
                    stream.Channel.download(SimpleNamespace(receive=receive),p,entry,progress,**options)
                    self.assertEqual(p.read_bytes(),raw)
                ch=SimpleNamespace(put=lambda **kw:seen.append(kw),get=lambda:next(seq),download=download,reader=0)
                with tempfile.TemporaryDirectory(dir=tmp) as work,\
                        self.assertRaisesRegex(ValidationError,"short" if stop<20 else "stop before kernel"):
                    client.node.serve(ch,Path(work),"mock",None,False)
                ready=next(r for r in seen if r.get("event")=="ready")
                self.assertEqual(t.reuse(SimpleNamespace(get=lambda:ready),tx),(set(),offset))
                sent=[]
                stream.Channel.upload(SimpleNamespace(send=sent.append),path,item,lambda _:None,
                                      blocks,start=t.prefixes.get(0,0))
                self.assertEqual(b"".join(sent),raw[offset:])
                if offset==8:
                    prefix,=node_retry.directory(Path(tmp)).glob("*.part")
                    prefix.write_bytes(raw[:15]+b"?")
            self.assertEqual(list(node_retry.directory(Path(tmp)).iterdir()),[])
            for bad in ([[0,16,"0"*64]],[[0,7,node_retry.proof(blocks,7)]],[[1,8,node_retry.proof(blocks,8)]],
                        ready["prefixes"]*2):
                with self.assertRaises(ValidationError):
                    t.reuse(SimpleNamespace(get=lambda:dict(ready,prefixes=bad)),tx)
            route["protocol"]=contract.PROTOCOL-1
            with self.assertRaises(ValidationError):
                t.reuse(SimpleNamespace(get=lambda:ready),tx)

    def test_derived_mosaics_only_transfer_registered_orthos(self):
        grid=dict(width=13,height=11,mask=dict(type="MultiPolygon"),resolution_m=2,radius_m=1737400,
                  wkt="Moon",extent=[1,2,3,4])
        with tempfile.TemporaryDirectory() as tmp:
            work=Path(tmp)
            path=work/"ortho-00.tif"
            path.write_bytes(b"II*\x00generated")
            for mode in ("dom","stereo_dom"):
                opts=dict(mode=mode,blend="mean")
                snap=dict(options=opts,images=[dict(product_id="A",unit="radiance",path="/not-sent")],
                          steps=[dict(id="a",kind="ortho",index=0),dict(id="b",kind="mosaic")],
                          grids=dict(output=grid))
                scope=client.scope(snap)
                self.assertTrue(contract.available(snap) and scope["estimate"])
                record=dict(id="a",kind="ortho",plan_hash="test",result=dict(unit="radiance",surface=contract.MOSAICS[mode]),
                            files=[dict(role="product",sha256=stream.hash_file(path))])
                worker=SimpleNamespace(plan=snap,work=work,grid=grid,step=snap["steps"][-1],parents=["a"],opts=opts,
                                       state=dict(hash="test",completed=[record]),run=work/("1"*32),
                                       poll=lambda _:None,save=lambda **_:None)
                route=dict(scope,identity="mock")
                req=node_execution.Transfer(worker,route).build()
                self.assertEqual(req["sources"],["input-0000.tif"])
                self.assertNotIn("/not-sent",str(req))
                self.assertEqual(contract.record_name(mode),"validated.json")
                with self.assertRaises(ValidationError):
                    contract.safe_request(mode,dict(req,surface="declared_ortho"))
                record["files"][0]["sha256"]="0"*64
                with self.assertRaisesRegex(ValidationError,"摘要"):
                    node_execution.Transfer(worker,route).build()

    def test_busy_worker_preflight_checks_without_reserving(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(client.node,"hello",return_value={}):
            parent=Path(tmp)
            work=parent/"worker"
            work.mkdir()
            ch=SimpleNamespace(put=lambda **kw:None,get=lambda:dict(event="check"))
            lockfile=parent/".pwb-node.lock"
            client.node.serve(ch,work,"test",None,False)
            self.assertFalse(lockfile.exists())
            with lockfile.open("a+b") as held:
                client.node.claim(held)
                with self.assertRaisesRegex(ValidationError,"另一项"):
                    client.node.serve(ch,work,"test",None,False)
            client.node.serve(ch,work,"test",None,False)
            with lockfile.open("a+b") as held:
                client.node.claim(held)

    def test_repeated_content_only_transfers_once_and_restores_private_copies(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            original=root/"input-0000.tif"
            original.write_bytes(b"II*\x00123")
            first=stream.describe(original,original.name)
            items=[first,dict(first,name="input-0001.tif"),dict(first,name="input-0002.tif")]
            self.assertEqual(stream.wire_size(items),(1,7))
            self.assertEqual(stream.wire_size([first,dict(first,name="preview.png")]),(2,14))
            self.assertEqual(stream.origins(items),[0,0,0])
            with self.assertRaises(ValidationError):
                stream.check_catalog(items,[v["name"] for v in items],20)
            stream.restore(root,items,lambda:None)
            copies=[root/v["name"] for v in items]
            self.assertEqual(len({f.stat().st_ino for f in copies}),3)
            for f in copies:
                self.assertEqual(stream.hash_file(f),first["sha256"])
            original.write_bytes(b"II*\x00456")
            with self.assertRaisesRegex(ValidationError,"摘要"):
                stream.restore(root,[first,dict(first,name="extra.tif")],lambda:None)
            with self.assertRaises(ValidationError):
                stream.restore(root,[first,dict(first,name="../unexpected.tif")],lambda:None)

    def test_repeated_result_retains_approved_role_names(self):
        from planetary_workbench.node_execution import Transfer
        with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
            root=Path(tmp)
            data=stream.encode(dict(width=2,height=2,area_pixels=4,valid_pixels=4))
            report=root/"upstream"
            report.write_bytes(data)
            header=stream.describe(report,"validated.json")
            raster=root/"layer"
            raster.write_bytes(b"II*\x00example")
            names=["contributors.tif","count.tif","product.tif"]
            first=stream.describe(raster,names[0])
            files=[header,*(dict(first,name=name) for name in names)]
            worker=SimpleNamespace(work=root,save=lambda **kw:None,poll=lambda _:None)
            transfer=Transfer(worker,dict(identity="test"))
            r,w=(stack.enter_context(os.fdopen(fd,mode,buffering=0)) for fd,mode in zip(os.pipe(),("rb","wb")))
            ch=stream.Channel(r,w,timeout=1.)
            ch.send(data+raster.read_bytes())
            msg=dict(event="results",transaction="test",files=files)
            with self.assertRaises(ValidationError):
                transfer.receive(ch,dict(msg,files=[header,*files[2:]]),"test","mosaic",dict(grid=dict(width=2,height=2)))
            received,total=transfer.receive(ch,msg,"test","mosaic",dict(grid=dict(width=2,height=2)))
            self.assertEqual(ch.get(),dict(event="receive",files=stream.stamp(files)))
            self.assertEqual(total,len(data)+len(names)*first["size"])
            stream.restore(root,received,transfer.poll)
            self.assertEqual(len({(root/n).stat().st_ino for n in names}),len(names))
            for name in names:
                self.assertEqual((root/name).read_bytes(),raster.read_bytes())

    def test_ssh_failure_categories_and_bounded_preflight_retry(self):
        for text,detail in ((b"Host key verification failed","主机身份"),
                            (b"Permission denied (publickey). Connection refused","登录权限"),
                            (b"certificate invalid","证书"),
                            (b"planetary-workbench-node: command not found","非交互 PATH"),
                            (b"Could not resolve hostname","解析")):
            with self.subTest(detail=detail),tempfile.TemporaryFile() as err:
                err.write(b"/private/internal "+text)
                err.flush()
                error=client._ssh_failure(err)
                self.assertNotIsInstance(error,client._RetryHandshake)
                self.assertIn(detail,str(error))
                self.assertNotIn("/private",str(error))
        with tempfile.TemporaryFile() as err:
            err.write(b"ssh: connect to host test port 22: Connection timed out")
            err.flush()
            retry=client._ssh_failure(err)
        self.assertIsInstance(retry,client._RetryHandshake)

        @contextmanager
        def ready():
            yield "hello"
        with patch.object(client.time,"sleep"),patch.object(client,"_session") as session:
            session.side_effect=[retry,ready()]
            with client.connection("ssh","test",None,None) as state:
                self.assertEqual(state,"hello")
            self.assertEqual(session.call_count,2)
            session.reset_mock()
            session.side_effect=[retry,retry]
            with self.assertRaisesRegex(ValidationError,"重试 1 次"):
                with client.connection("ssh","test",None,None):
                    self.fail("网络不可用")
            self.assertEqual(session.call_count,2)
            session.reset_mock()
            session.side_effect=[ready()]
            with self.assertRaises(stream.Disconnected):
                with client.connection("ssh","test",None,None):
                    raise stream.Disconnected("已发送")
            self.assertEqual(session.call_count,1)
            session.reset_mock()
            session.side_effect=[ValidationError("主机身份")]
            with self.assertRaisesRegex(ValidationError,"主机身份"):
                with client.connection("ssh","test",None,None):
                    self.fail("主机未核实")
            self.assertEqual(session.call_count,1)

    def test_version_and_old_route_need_confirmation(self):
        spec=dict(protocol=contract.PROTOCOL,algorithm="hash",runtime=dict(gdal="v1",proj="v1"))
        with self.assertRaisesRegex(ValidationError,"GDAL、PROJ"):
            client._compatible(spec|dict(runtime=dict(gdal="v2",proj="v2")),spec)
        with self.assertRaisesRegex(ValidationError,"协议"):
            client._compatible(spec|dict(protocol=1),spec)
        old=dict(id="a"*32,remote={"identity":"old"})
        with self.assertRaisesRegex(ConflictError,"计算位置"):
            compute_queue.approved(old,compute_queue.public(old)["node_approval"])

    def test_scope_includes_solar_and_optional_layers_before_any_transfer(self):
        opts=dict(mode="dom_fusion",source_review=True,transition=True,seam_tone=True,sun_guided=True)
        grid=dict(width=192,height=192)
        file=dict(size=42,sha256="a"*64)
        snap=dict(grids=dict(output=grid),options=opts,scenes=[dict(product="A"),dict(product="B")],
                  images=[],upstream=dict(files=[file,file]),steps=[dict(id="display",kind="dom_fusion")],
                  environment=dict(prefix="/unconnected"))
        plan=dict(hash="hash",snapshot=snap,runnable=True)
        job=dict(engine="production",payload=dict(options=opts,hash="hash"),
                 info=dict(node=True,token="hash"),task_id="local",id="queue")
        q=SimpleNamespace(svc=SimpleNamespace(production=SimpleNamespace(plan=lambda *_:plan)))
        @contextmanager
        def mock_connection(*_):
            yield SimpleNamespace(put=lambda **kw:self.assertEqual(kw,dict(event="check")),reuse_limit=limit),dict(
                protocol=contract.PROTOCOL,id="lunar",runtime={}),2**40
        with tempfile.TemporaryDirectory() as tmp,patch.object(client,"connection",mock_connection):
            q.root=Path(tmp)
            limit=0
            view=client.inspect(q,job,"ssh","test")
            route=view["route"]
            self.assertNotIn("retry_scope",route)
            with self.assertRaisesRegex(ValidationError,"未开启"):
                client.inspect(q,job,"ssh","test",reuse=True)
            limit=1024**2
            with self.assertRaisesRegex(ValidationError,"仅远程"):
                client.inspect(q,job,"isolated","",reuse=True)
            retry=client.inspect(q,job,"ssh","test",reuse=True)
            self.assertNotEqual(retry["approval"],view["approval"])
            self.assertNotEqual(retry["route"]["retry_scope"],
                                client.inspect(q,dict(job,id="another"),"ssh","test",reuse=True)["route"]["retry_scope"])
            self.assertEqual((route["wire_files"],route["wire_bytes"],route["volume"]),(1,42,84))
            self.assertIn("光照",view["layers"])
            req=dict(grid=grid,scenes=snap["scenes"],options=opts)
            self.assertEqual(view["required"],client.node.scratch_required(req,"dom_fusion",84))
            previous=dict(scope=retry["route"]["retry_scope"],catalogue="e"*64,volume=84)
            resumed=dict(job,remote=retry["route"],run_id="1"*32)
            @contextmanager
            def mock_space(*_):
                yield SimpleNamespace(put=lambda **kw:self.assertEqual(kw,dict(event="space",catalogue="e"*64)),
                    reuse_limit=limit,space_report=True,
                    get=lambda:dict(event="space",free=view["required"]-42,credit=42)),dict(
                    protocol=contract.PROTOCOL,id="lunar",runtime={}),0
            with patch.object(client,"connection",mock_space),patch("planetary_workbench.compute_engine._bound_state",
                        return_value=(None,dict(node_retry=previous))):
                again=client.inspect(q,resumed,"ssh","test",reuse=True)
                self.assertEqual(again["required"],view["required"]-42)
                self.assertEqual(again["approval"],retry["approval"])
            @contextmanager
            def no_credit(*_):
                yield SimpleNamespace(put=lambda **kw:self.assertEqual(kw,dict(event="space",catalogue=None)),
                    reuse_limit=limit,space_report=True,
                    get=lambda:dict(event="space",free=view["required"],credit=0)),dict(
                    protocol=contract.PROTOCOL,id="lunar",runtime={}),0
            for damaged in (["old"],dict(previous,catalogue="x"*64),dict(previous,volume=42)):
                with self.subTest(receipt=damaged),patch.object(client,"connection",no_credit),\
                        patch("planetary_workbench.compute_engine._bound_state",return_value=(None,dict(node_retry=damaged))):
                    fresh=client.inspect(q,resumed,"ssh","test",reuse=True)
                    self.assertEqual(fresh["required"],view["required"])
                    self.assertEqual(fresh["approval"],retry["approval"])
            self.assertEqual(view["receiving_limit"],contract.limit("dom_fusion",req))
            self.assertGreater(view["receiving_limit"],contract.limit("dom_fusion",req|dict(options={})))
            file["size"]=stream.MAX_FILE+1
            with self.assertRaisesRegex(ValidationError,"24 GiB"):
                client.scope(snap)

    def test_missing_or_changed_mosaic_source_stops_before_node_check(self):
        from planetary_workbench.archive_files import attrs
        with tempfile.TemporaryDirectory() as tmp,patch.object(client,"connection") as connection:
            root=Path(tmp)
            src=root/"原始正射.tif"
            src.write_bytes(b"II*\x00tiny")
            image=dict(path=str(src),size=src.stat().st_size,attrs=attrs(src.stat()))
            snap=dict(grids=dict(output=dict(width=2,height=2)),options=dict(mode="mosaic"),images=[image],
                      steps=[dict(id="mix",kind="mosaic")],environment=dict(prefix="/not-run"))
            plan=dict(hash="frozen",snapshot=snap,runnable=True)
            job=dict(engine="production",payload=dict(options=snap["options"],hash="frozen"),
                     info=dict(node=True,token="frozen"),task_id="local",id="queue")
            q=SimpleNamespace(root=root,svc=SimpleNamespace(production=SimpleNamespace(plan=lambda *_:plan)))
            src.unlink()
            with self.assertRaisesRegex(ValidationError,"冻结输入"):
                client.inspect(q,job,"isolated","")
            src.write_bytes(b"II*\x00replaced")
            with self.assertRaisesRegex(ValidationError,"冻结输入"):
                client.inspect(q,job,"isolated","")
            connection.assert_not_called()

    def test_fixed_application_and_explicit_node_name(self):
        with patch("subprocess.Popen") as p:
            for alias in ("","-T","lab extra","a/b","u@host",123):
                with self.assertRaises(ValidationError):
                    client.command("ssh",alias,None,None)
            with self.assertRaises(ValidationError):
                client.command("other","valid",None,None)
            with patch.object(Path,"is_file",return_value=True):
                cmd,env=client.command("ssh","lunar-1",None,None)
            self.assertIn("-oStrictHostKeyChecking=yes",cmd)
            self.assertIn("-oBatchMode=yes",cmd)
            self.assertEqual(cmd[-2:],["lunar-1","planetary-workbench-node"])
            self.assertNotIn("PYTHONPATH",env)
            p.assert_not_called()

    def test_only_declared_inputs_and_supported_operations(self):
        grid=dict(width=13,height=11,mask=dict(type="MultiPolygon"),resolution_m=2,radius_m=1737400,
                  wkt="Moon",extent=[1,2,3,4])
        req=dict(kind="mosaic",grid=grid,run_id="0"*32,blend="mean",unit="radiance",
                 surface="declared_ortho",sources=["input-0000.tif"])
        self.assertEqual(contract.safe_request("mosaic",req),req["sources"])
        for change in (dict(sources=["other.tif"]),dict(sources=["input-0000.tif"]*2),
                       dict(argv=["custom"]),dict(grid=dict(grid,radius_m=6371000))):
            with self.assertRaises(ValidationError):
                contract.safe_request("mosaic",dict(req,**change))
        for mode in ("command","camera","final_ortho","dem","height_check"):
            self.assertIsNone(contract.available(dict(options=dict(mode=mode))))
        self.assertIsNone(contract.available(dict(options=dict(mode="terrain_fusion"),rematch=True)))

    def test_bounds_wrong_file_and_short_transfer(self):
        with tempfile.TemporaryDirectory() as d,ExitStack() as stack:
            target=Path(d)/"copy.tif"
            sha="0"*64
            header=dict(name="a.tif",size=4,sha256=sha)
            self.assertEqual(stream.check_catalog([header],["a.tif"]),4)
            for info in (dict(name="b.tif"),dict(sha256="h"),dict(size=True),dict(size=5)):
                with self.assertRaises(ValidationError):
                    stream.check_catalog([header|info],["a.tif"],cap=4)
            r,w=(stack.enter_context(os.fdopen(fd,mode,buffering=0)) for fd,mode in zip(os.pipe(),("rb","wb")))
            ch=stream.Channel(r,w,timeout=.15)
            ch.send(b"1234")
            with self.assertRaisesRegex(ValidationError,"校验"):
                ch.download(target,header,lambda _:None)
            ch.send((stream.LIMIT+1).to_bytes(4,"big"))
            with self.assertRaisesRegex(ValidationError,"协议"):
                ch.get()
            ch.send(b"short")
            w.close()
            with self.assertRaisesRegex(ValidationError,"断开"):
                ch.receive(6)

    def test_wrong_result_roles_and_data_type(self):
        req=dict(grid=dict(width=4,height=5),scenes=[dict(series="nac-iof")])
        roles=contract.expected("dom_fusion",req,False)
        record=dict(raster=dict(width=4,height=5,valid_pixels=12,area_pixels=15),unit="display",
                    files=[[v,k] for k,v in roles.items()])
        self.assertEqual(contract.results("dom_fusion",req,record),roles)
        for change in (dict(unit="m"),dict(files=record["files"][:-1]),
                       dict(files=record["files"]+record["files"])):
            with self.assertRaises(ValidationError):
                contract.results("dom_fusion",req,record|change)


@unittest.skipUnless(PREFIX and AVAILABLE,"requires GDAL")
class NodeRoundTrip(base.QueueBase):
    setUp=base.RasterQueue.setUp
    payload=base.RasterQueue.payload

    def test_isolated_duplicate_raster_keeps_each_logical_slot(self):
        src=Path(self.svc.production.plan(self.tid,self.payload()["options"])["snapshot"]["images"][0]["path"])
        duplicate=src.with_name("duplicate.tif")
        shutil.copyfile(src,duplicate)
        self.svc.catalog.import_path(self.tid,str(duplicate))
        self.ids=[p["id"] for p in self.svc.catalog.references(self.tid)]
        self.assertEqual(len(self.ids),3)
        item=self.add("production",self.payload())
        args=dict(id=item["id"],transport="isolated",alias="")
        view=self.q.request(self.tid,"node_check",args)
        self.assertEqual(view["route"]["wire_files"],2)
        bound=self.q.request(self.tid,"node_set",dict(args,approval=view["approval"]))
        self.update(item,"start",node_approval=bound["node_approval"])
        state=self.wait_status(item,"succeeded","failed","interrupted")
        self.drained()
        self.assertEqual(state["status"],"succeeded",state["message"])
        run=self.svc.production.detail(self.tid,state["run_id"])
        self.assertFalse(run["invalid_steps"])
        trace=run["completed"][-1]["node"]
        self.assertEqual((trace["sent_files"],trace["input_files"]),(2,3))
        self.assertEqual(trace["input_bytes"]-trace["sent_bytes"],src.stat().st_size)
        self.assertTrue(trace["checked"])

    def test_confirmed_isolated_route_and_revalidation(self):
        item=self.add("production",self.payload())
        q,tid=self.q,self.tid
        args=dict(id=item["id"],transport="isolated",alias="")
        review=q.request(tid,"node_check",args)
        self.assertEqual(set(review["names"]),{"left.tif","right.tif"})
        self.assertFalse(q.status(tid)["items"][0].get("remote"))
        with self.assertRaises(ValidationError):
            q.request(tid,"node_set",dict(args,approval="old"))
        bound=q.request(tid,"node_set",dict(args,approval=review["approval"]))
        self.assertEqual(bound["status"],"held")
        self.assertEqual(q.badge(tid),dict(count=1,active=False,attention=0))
        with self.assertRaises(ConflictError):
            self.update(item,"start")
        with self.assertRaises(ConflictError):
            q.batch(tid,dict(ids=[item["id"]],action="start",nodes={item["id"]:"changed"}))
        q.request(tid,"node_clear",dict(id=item["id"]))
        with self.assertRaises(ConflictError):
            self.update(item,"start",node_approval=bound["node_approval"])
        bound=q.request(tid,"node_set",dict(args,approval=review["approval"]))
        self.update(item,"start",node_approval=bound["node_approval"])
        state=self.wait_status(item,"succeeded","failed","interrupted",timeout=60)
        self.drained()
        self.assertEqual(state["status"],"succeeded",state["message"])
        run=self.svc.production.detail(tid,state["run_id"])
        self.assertFalse(run["invalid_steps"])
        report=run["completed"][-1]["node"]
        self.assertTrue(report["checked"])
        self.assertEqual(report["sent_bytes"],review["route"]["volume"])
        self.assertEqual(report["sent_files"],2)
        self.assertFalse(q.badge(tid)["count"])
        self.assertFalse(list(Path(run["directory"]).glob("working-*")))

    def test_no_transfer_if_runtime_version_differs(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(client.node,"versions",return_value={"wrong":1}):
                with self.assertRaisesRegex(ValidationError,"未传输"):
                    with client.connection("isolated","",Path(PREFIX),Path(tmp)):
                        self.fail("版本不符")
            self.assertEqual(list(Path(tmp).iterdir()),[])

    def test_deployed_worker_entrypoint_stdio_only(self):
        launcher=Path(__file__).resolve().parents[1]/"scripts"/"planetary-workbench-node"
        if not (launcher.parents[1]/".venv/bin/python").is_file():
            self.skipTest("需要工作台本地虚拟环境")
        with tempfile.TemporaryDirectory() as tmp:
            env=dict(PATH="/bin:/usr/bin",PLANETARY_NODE_SCRATCH=tmp,PLANETARY_NODE_PREFIX=str(PREFIX),
                     PLANETARY_NODE_ID="lunar-lab")
            with subprocess.Popen([str(launcher)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0,
                                  cwd=tmp,env=env) as proc:
                ch=stream.Channel(proc.stdout,proc.stdin,timeout=15)
                hello=ch.get()
                self.assertEqual(hello["spec"]["id"],"lunar-lab")
                ch.put(event="check")
                self.assertEqual(ch.get(),dict(event="done"))
                self.assertEqual(proc.wait(timeout=5),0)
            self.assertFalse(list(Path(tmp).iterdir()))

