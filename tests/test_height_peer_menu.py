"""只用临时运行记录测试同点对照提示，不读取高差表或启动检验。"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from planetary_workbench import production
from planetary_workbench.auditstate import atomic_json, fingerprint


class PeerMenu(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        store=SimpleNamespace(data_dir=self.root,get_task=lambda k:dict(id=k,revision=1))
        self.manager=production.Production(SimpleNamespace(store=store),None)
        mock=patch("planetary_workbench.workflow_product.describe",return_value={"version":0})
        mock.start()
        self.addCleanup(mock.stop)
        self.task="a"*32

    def add(self,key,*,task=None,diameter=0,script="v1",external=False,survey="ext",
            use="tune",source="set",tag=True,confirmed=True,large=False):
        task=task or self.task
        parent=dict(id="1"*32,hash="1"*64)
        run=self.root/"production"/task/(key*32)
        run.mkdir(parents=True)
        purpose="check" if external else "tune"
        ref=dict(kind="external" if external else "csv",collection="private",reviewed="partition",
                 source=source,sha256="content",orbit_version="version",purpose=purpose,frame="ME",n=12,orbits=2)
        if use=="only":
            ref["comparison_only"]=True
        options=dict(mode="height_check",diameter_m=diameter,parent_id=parent["id"],purpose=purpose,external=external)
        step=dict(id="residuals",kind="height_check")
        snap=dict(steps=[step],task_id=task,revision=1,upstream=parent,options=options,laser=ref,
                  algorithm={"height_residuals.py":script,"height_external.py":survey})
        if large:
            snap["pad"]="x"*131072
        tags=dict(height_parent=parent,**production._height_sample(snap)) if tag else {}
        state=dict(**tags,id=run.name,task_id=task,revision=1,count=1,completed=[step],hash=fingerprint(snap),
                   title="DEM 高程检验 · "+use,status="succeeded" if confirmed else "failed",created_at="2026-12-28")
        atomic_json(run/"snapshot.json",snap)
        atomic_json(run/"state.json",state)
        return run

    def rows(self,task=None):
        return {row["id"][0]:row for row in self.manager.list(task or self.task)["items"]}

    def test_mixed_tags_and_algorithms_share_no_private_data_or_authority(self):
        paths=[self.add("a"),self.add("b",script="v2",tag=False),self.add("c",diameter=5),
               self.add("d",use="only"),self.add("e",source="different"),
               self.add("f",external=True),self.add("2",external=True,survey="newer")]
        frozen={p:p.read_bytes() for path in paths for p in path.iterdir()}
        with patch.object(production,"snapshot_for",wraps=production.snapshot_for) as read:
            rows=self.rows()
            self.assertEqual(self.rows(),rows)
            self.assertEqual(read.call_count,len(paths))
        tags={k:v["height_basis"] for k,v in rows.items()}
        self.assertEqual({k for k in tags["a"] if tags["a"][k]!=tags["b"][k]},{"algorithm"})
        self.assertEqual(tags["a"],tags["c"])
        self.assertEqual({k for k in tags["a"] if tags["a"][k]!=tags["d"][k]},{"use"})
        self.assertEqual({k for k in tags["a"] if tags["a"][k]!=tags["e"][k]},{"points"})
        self.assertNotEqual(tags["f"]["algorithm"],tags["2"]["algorithm"])
        self.assertNotIn("private",json.dumps(tags))
        self.assertEqual(frozen,{p:p.read_bytes() for path in paths for p in path.iterdir()})
        self.assertEqual(rows["a"]["height_sampling"],production._height_sample(
            production.document(paths[0]/"snapshot.json"))["height_sampling"])

    def test_menu_checks_quadrature_with_or_without_reported_diameter(self):
        cases=[("a",0,dict(diameter_m=0,quadrature=1),"matched"),
               ("b",5,dict(quadrature=36),"snapshot"),
               ("c",0,dict(quadrature=36),"conflict"),
               ("d",0,dict(diameter_m=0,quadrature=36),"conflict"),
               ("e",5,dict(diameter_m=5,quadrature=1),"conflict"),
               ("f",0,dict(diameter_m=0),"matched")]
        for key,diameter,report,_ in cases:
            file=self.add(key,diameter=diameter,tag=key!="c")/"state.json"
            state=production.document(file)
            state["completed"][0]["result"]=dict(validation=report)
            atomic_json(file,state)
        rows=self.rows()
        for key,diameter,_,source in cases:
            with self.subTest(key=key):
                row=rows[key]
                self.assertEqual(row["height_sampling_source"],source)
                self.assertEqual("height_sampling" in row,source!="conflict")
                self.assertEqual(row.get("height_diameter"),None if source=="conflict" else diameter)

    def test_no_expensive_or_unverified_reason_in_menu(self):
        a=self.add("a")
        self.add("b")
        self.add("c",script="failed",confirmed=False)
        with patch.object(production,"snapshot_for",side_effect=AssertionError("无需读取同一条件的快照")):
            self.assertEqual(len(self.rows()),3)
        huge=self.add("d",script="v2",large=True)
        with patch.object(production,"snapshot_for",wraps=production.snapshot_for) as read:
            rows=self.rows()
            self.assertNotIn(huge,[call.args[0] for call in read.call_args_list])
            self.assertNotIn("height_basis",rows["d"])
            self.assertNotIn("height_basis",rows["c"])
            self.assertIn("height_basis",rows["a"])
        # 同路径、大小和修改时间，但文件身份和核验结果已变化。
        path=a/"snapshot.json"
        stamp=path.stat()
        temp=a/"copy"
        temp.write_bytes(path.read_bytes().replace(b"v1",b"vx"))
        os.utime(temp,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
        temp.replace(path)
        self.assertNotIn("height_basis",self.rows()["a"])
        other="b"*32
        self.add("a",task=other,script="v3")
        self.add("b",task=other,script="v4")
        self.assertNotEqual(self.rows(other)["a"]["height_basis"],rows["a"]["height_basis"])

    @unittest.skipUnless(shutil.which("node"),"需要 Node 运行菜单交互夹具")
    def test_filter_and_explanation(self):
        subprocess.run(["node",str(Path(__file__).with_suffix(".cjs"))],check=True,timeout=10)
