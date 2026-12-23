"""Trusted compute contract, opt-in routing and no-network round trip."""
from contextlib import ExitStack
from pathlib import Path
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import node_contract as contract, node_client as client, node_stream as stream
from planetary_workbench.domain import ConflictError,ValidationError
import test_compute_queue as base
from test_production_rasters import AVAILABLE,PREFIX


class Limits(unittest.TestCase):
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
        self.assertEqual(q.badge(tid),dict(count=1,active=False))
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

