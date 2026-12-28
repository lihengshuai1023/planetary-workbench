"""Bounded auto-comparison uses the same registered spot rows as the map."""
import csv
import hashlib
import math
import statistics
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.height_pair import paired
from planetary_workbench.height_orbits import MAX_BYTES

from planetary_workbench.result_spots import IDENTITY


class Relative(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.registry = {}
        self.views = NS(books=NS(get=lambda t,r:self.registry[(t,r)]))
        self.a,self.first,self.left = self.record("a",[-3,4,None,1,None])
        self.b,self.second,self.right = self.record("b",[1,None,0,2,None])
        self.lookup = patch("planetary_workbench.result_review.quality",
                            side_effect=lambda view,book,steps:self.first if book is self.a else self.second)
        self.query = self.lookup.start()
        self.addCleanup(self.lookup.stop)

    def record(self,key,values,move=False,single=False):
        rid = key*32
        ident = str("abcd".index(key)+1)*32
        source = dict(kind="dem",id="dem",label=rid,result={"raster":{"valid_pixels":13}})
        parent = NS(rid=rid,tid="t",state=dict(hash=key*64),steps={"dem":source},
                    layer=lambda _:dict(sha256=key*64),verify=Mock())
        raw = self.root/ident/"results"/"residuals"/"spot-residuals.csv"
        raw.parent.mkdir(parents=True,exist_ok=True)
        with raw.open("w",encoding="utf-8-sig",newline="") as f:
            w=csv.writer(f)
            w.writerow([*IDENTITY,"source","product_status","product_height_m","product_dem_minus_lola_m"])
            for i,z in enumerate(values):
                utc=f"2011-09-24T14:10:0{i}.81"
                w.writerow([f"LOLA:{utc}:2",15 if i<3 or single else 21,"laser",1,2,utc,0,2,-10,
                            200+i+(1 if move and i==1 else 0),30,22,3,"",0,2,3,
                            * (["","edge","",""] if z is None else ["stereo","valid",22+z,z])])
        vals=[v for v in values if v is not None]
        n=len(values)
        m=len(vals)
        orbits = [15] if single else [15,21]
        stats=dict(n=m,bias=statistics.mean(vals),rmse=math.sqrt(sum(v*v for v in vals)/m),
                   minimum=min(vals),maximum=max(vals),orbits=len(orbits))
        layer=dict(valid=m,count=n,stats=stats,role="product",sha256=key*64,
                   reasons=dict(valid=m,edge=n-m,outside=0,missing_neighbour=0,missing_cell=0))
        report=dict(status="tuning",purpose="tune",diameter_m=0,quadrature=1,layers=[layer])
        meta=dict(role="spots",name=raw.name,sha256=hashlib.sha256(raw.read_bytes()).hexdigest(),
                  size=raw.stat().st_size,attrs=attrs(raw.stat()))
        check=dict(kind="height_check",id="residuals",files=[meta],result=dict(validation=report))
        snap=dict(algorithm={"height_residuals.py":"v1"},layers=[dict(role="product",sha256=key*64)],
                  laser=dict(kind="csv",purpose="tune",comparison_only=True,n=n,orbits=len(orbits),
                             collection="c",reviewed="r",source="s",sha256="d"*64,
                             frame="MOON_ME",orbit_version=fingerprint(orbits)),
                  upstream=dict(id=rid,hash=key*64,reports={"dem":fingerprint(source)}),
                  options=dict(mode="height_check",parent_id=rid,step_id="dem",purpose="tune",
                               collection="c",diameter_m=0))
        state=dict(status="succeeded",completed=[check],hash=fingerprint(snap))
        b=NS(snap=snap,version=key*64,tid="t",rid=ident,state=state,invalid=[],layers={"r":dict(kind="height_check",role="product")},
             steps={"residuals":check},path=raw.parents[2],spot_table=Mock(return_value=dict(path=str(raw))),verify=Mock())
        self.registry["t",ident]=b
        summary=dict(step="dem",id=ident,version=state["hash"],record=fingerprint(state["completed"]),
                     status="tuning",purpose="tune",comparison_only=True,parent=rid,n=m,total=n,orbits=len(orbits),
                     sampling_source="matched",diameter_m=0,rmse=stats["rmse"])
        return parent,dict(vertical=[summary],incomplete=[]),b

    def read(self,reverse=False):
        a,b,p=(self.b,self.a,self.second) if reverse else (self.a,self.b,self.first)
        return paired(self.views,a,b,"dem",p,reverse)

    def test_first_verified_shots_else_first_geometry(self):
        from planetary_workbench import stereo_geometry as geo
        from test_stereo_geometry import sample
        self.lookup.stop()  # Exercise the real quality checks for each peer.
        def source(parent,child,proof,adjusted):
            book=sample(adjusted)
            book.rid=book.state["id"]=parent.rid
            book.state["hash"]=parent.state["hash"]
            book.version=book.state["hash"]
            book.steps["dem"]["result"]["raster"]["valid_pixels"]=13
            book.layer=parent.layer
            book.layers={}
            child.snap["upstream"]["reports"]["dem"]=fingerprint(book.steps["dem"])
            child.state["hash"]=fingerprint(child.snap)
            proof["vertical"][0]["version"]=child.state["hash"]
            self.registry[book.tid,book.rid]=book
            return book
        a=source(self.a,self.left,self.first,False)
        b=source(self.b,self.right,self.second,True)
        c,third,last=self.record("c",[8,None,0,9,None])
        c=source(c,last,third,True)
        c.steps["stereo"]["result"]["cloud"]["intersection_m"].update(median=2,mean=2,p95=4)
        def inspect(rows):
            summaries=[{k:v for k,v in row.items() if k not in ("n","total","orbits","rmse")} for row in rows]
            with patch("planetary_workbench.delivery_plan.checks",return_value=summaries) as scan:
                reply=geo.inspect(self.views,a,a.steps["dem"],[c.rid,b.rid],evidence=self.first)
            scan.assert_called_once_with(self.views,[c,b])
            return reply
        reply=inspect(self.second["vertical"])
        self.assertEqual(reply["peer"]["id"],b.rid)
        self.assertEqual(reply["peer"]["median_m"],.1)
        self.assertEqual(reply["heights"]["after"]["id"],self.right.rid)
        rows=self.second["vertical"]+third["vertical"]
        reply=inspect(rows)
        self.assertEqual(reply["peer"]["id"],c.rid)
        self.assertEqual(reply["peer"]["median_m"],2)
        self.assertEqual(reply["heights"]["after"]["id"],last.rid)
        self.assertGreater(reply["heights"]["after_m"],reply["heights"]["before_m"])
        last.spot_table.reset_mock()
        with patch.dict(last.snap["laser"],source="different"):
            self.assertEqual(inspect(rows)["peer"]["id"],b.rid)
        last.spot_table.assert_not_called()
        other=dict(third["vertical"][0],id="4"*32)
        self.assertEqual(inspect(rows+[other])["peer"]["id"],b.rid)
        reply=inspect(third["vertical"]+[other])
        self.assertEqual(reply["peer"]["id"],c.rid)
        self.assertNotIn("heights",reply)
        with patch.object(c,"verify",side_effect=[None,ValueError("changed during review")]):
            reply=inspect([])
            self.assertEqual(reply["peer"]["id"],b.rid)
            self.assertNotIn("heights",reply)
        for invalid in (dict(vertical=self.first["vertical"]*2,incomplete=[]),
                        dict(vertical=self.first["vertical"],incomplete=["dem"])):
            with patch("planetary_workbench.delivery_plan.checks") as scan:
                reply=geo.inspect(self.views,a,a.steps["dem"],[c.rid,b.rid],evidence=invalid)
            scan.assert_not_called()
            self.assertEqual(reply["peer"]["id"],c.rid)
            self.assertNotIn("heights",reply)

    def test_compare_intersection_and_hold_direction(self):
        reply=self.read()
        self.assertEqual(reply,self.read(True))
        self.assertEqual(reply["before"]["id"],self.left.rid)
        self.assertEqual(reply["after"]["id"],self.right.rid)
        self.assertEqual((reply["common"],reply["count"],reply["orbits"]),(2,5,2))
        self.assertEqual((reply["better"],reply["worse"]),(1,1))
        self.assertAlmostEqual(reply["before_m"],math.sqrt(5))
        self.assertAlmostEqual(reply["after_m"],math.sqrt(2.5))
        self.assertNotEqual(self.first["vertical"][0]["rmse"],reply["before_m"])

    def test_no_choice_or_extra_lookup_for_ambiguous_records(self):
        for key,value in (("comparison_only",False),("total",4097),("external",True),("status","held_out")):
            with self.subTest(key=key),patch.dict(self.first["vertical"][0],{key:value}):
                self.assertIsNone(self.read())
        with patch.dict(self.first,{"incomplete":["dem"]}):
            self.assertIsNone(self.read())
        self.first["vertical"].append(deepcopy(self.first["vertical"][0]))
        self.assertIsNone(self.read())
        self.query.assert_not_called()
        self.assertIsNone(self.read(True))
        self.left.spot_table.assert_not_called()

    def test_incompatible_editions_registered_files_and_provenance(self):
        b=self.right
        s=b.snap
        reg=b.steps["residuals"]
        for target,values in (
                (s["options"],dict(parent_id=self.a.rid)),(s["laser"],dict(source="other")),
                (s["laser"],dict(comparison_only=False)),(s["algorithm"],{"height_residuals.py":"v2"}),
                (s["upstream"],dict(hash="wrong")),(s["layers"][0],dict(sha256="wrong")),
                (s["upstream"]["reports"],dict(dem="wrong")),
                (self.second["vertical"][0],dict(version="wrong")),
                (b.state,dict(status="paused"))):
            with self.subTest(values=values),patch.dict(target,values):
                self.assertIsNone(self.read())
        b.spot_table.assert_not_called()
        for target,values in ((reg["files"][0],dict(size=MAX_BYTES+1)),
                              (reg["files"][0],dict(sha256="0"*64)),
                              (reg["result"]["validation"],dict(quadrature=36))):
            with patch.dict(target,values),patch.dict(self.second["vertical"][0],dict(record=fingerprint([reg]))):
                self.assertIsNone(self.read())
        b.spot_table.assert_not_called()
        b.verify.side_effect=ValueError("changed")
        self.assertIsNone(self.read())

    def test_changed_positions_even_if_the_digest_was_renewed(self):
        self.b,self.second,self.right=self.record("b",[1,None,0,2,None],move=True)
        self.assertIsNone(self.read())

    def test_single_orbit_keeps_descriptive_comparison(self):
        self.a,self.first,self.left=self.record("a",[-3,4,None,1,None],single=True)
        self.b,self.second,self.right=self.record("b",[1,None,0,2,None],single=True)
        self.assertEqual((self.read()["orbits"],self.read()["common"]),(1,2))
        self.assertEqual(self.read(),self.read(True))

    def test_only_one_shared_orbit_in_two_multi_track_reports(self):
        self.a,self.first,self.left=self.record("a",[-3,4,None,1,None])
        self.b,self.second,self.right=self.record("b",[1,0,2,None,2])
        self.assertEqual((self.read()["orbits"],self.read()["common"]),(1,2))

    def test_empty_dem_on_either_side_invalidates_height_data_only(self):
        for parent,child in ((self.a,self.left),(self.b,self.right)):
            raster=parent.steps["dem"]["result"]["raster"]
            with patch.dict(raster,valid_pixels=0):
                with patch.dict(child.snap["upstream"]["reports"],dem=fingerprint(parent.steps["dem"])):
                    self.assertIsNone(self.read())
                    self.assertIsNone(self.read(True))

    def test_insufficient_or_zero_intersection(self):
        self.b,self.second,self.right=self.record("b",[None,None,3,2,1])
        self.assertIsNone(self.read())
        self.b,self.second,self.right=self.record("b",[None,None,4,None,9])
        self.assertIsNone(self.read())
