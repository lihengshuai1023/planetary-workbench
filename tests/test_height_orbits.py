"""By-orbit hints must not change the recorded height statistics or their meaning."""
import csv
import hashlib
import math
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.height_orbits import breakdown, MAX_ROWS, MAX_BYTES


class Breakdown(TestCase):
    def setUp(self):
        work=TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.home=Path(work.name).resolve()
        self.file=self.home/"results"/"residuals"/"spot-residuals.csv"
        self.file.parent.mkdir(parents=True)
        self.fields=["id","orbit","utc","channel","quality","height","product_status",
                     "product_height_m","product_dem_minus_lola_m"]
        self.snap=dict(options=dict(mode="height_check",purpose="tune",collection="set",diameter_m=0),
                       laser=dict(kind="csv",purpose="tune",collection="set",n=7,orbits=4))
        self.rows=[]
        for i,(orbit,error) in enumerate([(15,-3),(15,-1),(15,-2),(21,2),(21,1),(26,-1),(35,None)]):
            instant=f"2011-09-24T14:10:0{i}.81"
            self.rows.append(["LOLA:"+instant+":2",orbit,instant+"00",2,0,7,
                              "edge" if error is None else "valid",
                              "" if error is None else 7+error,error])
        self.main=dict(role="product",count=7,valid=6,reasons=dict(valid=6,outside=0,edge=1,
                       missing_cell=0,missing_neighbour=0),
                       stats=dict(n=6,bias=-4/6,rmse=math.sqrt(20/6),minimum=-3,maximum=2,orbits=3))
        self.step=dict(kind="height_check",id="residuals",
                       result=dict(validation=dict(layers=[self.main],purpose="tune",diameter_m=0)))
        self.write()

    def write(self):
        with self.file.open("w",encoding="utf-8-sig",newline="") as f:
            writer=csv.writer(f)
            writer.writerow(self.fields)
            writer.writerows(self.rows)
        self.step["files"]=[dict(role="spots",name=self.file.name,attrs=attrs(self.file.stat()),
                                 sha256=hashlib.sha256(self.file.read_bytes()).hexdigest(),
                                 size=self.file.stat().st_size)]

    def test_point_weights_and_empty_track(self):
        before=deepcopy([self.snap,self.step])
        for kind in ("csv","ode"):
            self.snap["laser"]["kind"]=kind
            result=breakdown(self.home,self.snap,self.step)
            self.assertEqual((result["valid"],result["count"],result["used"]),(6,7,3))
            self.assertIn("2 轨为负",result["note"])
            self.assertIn("仅 1 个有效点",result["note"])
            one,_,_,empty=result["rows"]
            self.assertEqual((one["orbit"],one["valid"],one["bias_m"],one["peak_m"]),(15,3,-2,3))
            self.assertAlmostEqual(one["rmse_m"],math.sqrt(14/3))
            self.assertEqual(empty,dict(orbit=35,count=1,valid=0,bias_m=None,peak_m=None,rmse_m=None))
        self.snap["laser"]["kind"]="csv"
        self.assertEqual(before,[self.snap,self.step])

    def test_registered_table_needs_same_frozen_orbits_assessment_and_dem(self):
        self.snap["laser"]["orbit_version"]=fingerprint([15,21,26,35])
        self.snap["validation"]={"assessment":"b"*64}
        self.step["result"]["validation"]["assessment"]="b"*64
        self.main["sha256"]="d"*64
        self.snap["layers"]=[{"role":"product","sha256":"d"*64}]
        self.assertEqual(breakdown(self.home,self.snap,self.step)["used"],3)
        for name in ("orbit","edge","assessment","dem"):
            with self.subTest(name=name):
                old=deepcopy(self.rows)
                snap=deepcopy(self.snap)
                if name=="orbit": self.rows[3][1]=self.rows[4][1]=22
                if name=="edge": self.rows[-1][1]=33
                if name=="assessment": snap["validation"]["assessment"]="c"*64
                if name=="dem": snap["layers"][0]["sha256"]="e"*64
                self.write()
                self.assertIsNone(breakdown(self.home,snap,self.step))
                self.rows=old

    def test_orbit_table_needs_consistent_quadrature(self):
        report=self.step["result"]["validation"]
        for diameter,points in ((0,1),(5,36)):
            self.snap["options"]["diameter_m"]=diameter
            report["diameter_m"]=diameter
            for recorded in (True,False):
                if not recorded:
                    del report["diameter_m"]
                for n in (1,36,True,None,"1",0,1.5):
                    with self.subTest(diameter=diameter,recorded=recorded,quadrature=n):
                        report["quadrature"]=n
                        result=breakdown(self.home,self.snap,self.step)
                        self.assertEqual(result is not None,type(n) is int and n==points)

    def test_metadata_and_sampling_disagreements(self):
        for change in ("external","single","version","too many","bad stats","diameter","reasons",
                       "count","valid","orbits","swapped","digest","unrecorded","huge","not primary"):
            with self.subTest(change=change):
                snap,step=deepcopy([self.snap,self.step])
                layer=step["result"]["validation"]["layers"][0]
                if change=="external": snap["options"]["external"]=True
                if change=="single": snap["laser"]["orbits"]=1
                if change=="version": snap["laser"]["collection"]="other"
                if change=="too many": snap["laser"]["n"]=layer["count"]=MAX_ROWS+1
                if change=="bad stats": layer["stats"]["rmse"]=1
                if change=="diameter": snap["options"]["diameter_m"]=5
                if change=="reasons": layer["reasons"].update(edge=0,missing_cell=1)
                if change=="count": layer["count"]=6
                if change=="valid": layer["stats"]["n"]=5
                if change=="orbits": layer["stats"]["orbits"]=2
                if change=="swapped": step["files"][0]["name"]="other.csv"
                if change=="digest": step["files"][0]["sha256"]="0"*64
                if change=="unrecorded": step["files"]=[]
                if change=="huge": step["files"][0]["size"]=MAX_BYTES+1
                if change=="not primary": layer["role"]="stereo"
                self.assertIsNone(breakdown(self.home,snap,step))

    def test_rejects_bad_point_or_track_even_in_a_registered_table(self):
        original=deepcopy(self.rows)
        for index,value in ((0,"id"),(1,0),(2,"time"),(3,4),(4,1),(5,9),(6,"other"),(7,13),(8,"nan")):
            with self.subTest(index=index):
                self.rows=deepcopy(original)
                self.rows[1][index]=value
                self.write()
                self.assertIsNone(breakdown(self.home,self.snap,self.step))
        self.rows=deepcopy(original)
        self.rows[1][0]=self.rows[0][0]
        self.rows[1][2]=self.rows[0][2]
        self.write()
        self.assertIsNone(breakdown(self.home,self.snap,self.step))
        self.file.unlink()
        self.assertIsNone(breakdown(self.home,self.snap,self.step))

