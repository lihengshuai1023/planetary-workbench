"""A height check counts points and sampled cells separately from the source DEM."""
import copy
import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from planetary_workbench import delivery_pdf, delivery_plan, delivery_present as present, result_report
from test_delivery_pdf import Canvas
from test_height_presentation import fixture


def report(folder):
    parent,child=fixture(folder,{"comparison_only":True})
    parent.rid="a"*32
    parent.state.update(id=parent.rid,hash="c"*64)
    child.snap["upstream"].update(id=parent.rid,hash=parent.state["hash"])
    child.layer("").update(role="product")
    for book in (parent,child):
        book.grids["output"].update(width=220,height=198,resolution_m=4)
    rec=parent.steps["final"]
    rec["files"]=[dict(role="product",sha256="b"*64)]
    rec["result"]["raster"]=dict(area_pixels=43560,valid_pixels=39204,coverage_percent=90.,resolution_m=4)
    data=child.steps["residuals"]["result"]
    data["raster"]=dict(area_pixels=43560,valid_pixels=194,coverage_percent=.44536,resolution_m=4)
    check=data["validation"]
    check.update(n_common=195)
    layer=check["layers"][0]
    layer.update(count=196,valid=195)
    layer["stats"]["n"]=195
    counts=dict.fromkeys(result_report.REASONS,0)
    counts.update(untested=43365,spot_failed=1)
    diagnosis=dict(missing=43366,valid_risk=0,totals=counts,
                   gap=dict(count=1,interior=0))
    shape=dict(width=220,height=198,step=1,m_per_px=4,valid=194,area=43560,north_deg=0,
               range=[-4,4],colors=[],sample_legend="separate_unknown")
    largest=[dict(gap_id=1,edge=True,pixels=43366,area_m2=693856,row0=0,col0=1,reasons="untested|spot_failed")]
    return result_report.make([child,parent],"residuals/product",delivery_plan.BASE_OPTS,[],
                              dict(diagnostic=diagnosis,map=shape,largest=largest),[])


class HeightSummary(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder=Path(self.tmp.name)
        self.doc=report(self.folder)
        self.child,self.parent=self.doc["executions"]
        self.check=self.child["history"][0]["results"]["validation"]
        self.layer=self.check["layers"][0]

    def test_first_page_and_spatial_terms_in_both_formats(self):
        doc=self.doc
        original=copy.deepcopy(doc)
        present.html_report(self.folder,doc)
        html=(self.folder/"report.html").read_text("utf8")
        canvas=Canvas()
        canvas.end=lambda:None
        canvas.image=lambda *_:None
        delivery_pdf.Layout(self.folder,doc,canvas).draw()
        first="".join(text for _,text in canvas.pages[0])
        for text in (first,html.split("<figure>")[0]):
            for value in ("有效点 / 候选点","195 / 196","检核格占比","0.45%","高差 RMSE","仅作高程对照",
                          "被检 DEM","aaaaaaaa","完整率 90%","194 格","43,560 格"):
                self.assertIn(value,text)
        for text in (html,"".join(t for page in canvas.pages for _,t in page)):
            for label in ("无检核值区域","43,365","取值失败","原因待核","检核点分布与风险"):
                self.assertIn(label,text)
            for label in ("缺口形状与范围","空间缺口与风险","共同有效点数","共同 · 立体 DEM"):
                self.assertNotIn(label,text)
        (self.folder/"quality").mkdir()
        present.csv_report(self.folder,doc)
        with (self.folder/"height.csv").open(encoding="utf-8-sig") as stream:
            rows=list(csv.DictReader(stream))
        self.assertEqual([r["subset"] for r in rows[:2]],["stats","all_common"])
        self.assertEqual(doc,original)

    def test_single_layer_needs_exact_parent_and_file(self):
        for case in ("no_parent","id","hash","revision","step","not_dem","role","file","double","duplicate",
                     "ambiguous","collision","wrong_check","mismatch","missing_files","missing_digest"):
            with self.subTest(case=case):
                doc=copy.deepcopy(self.doc)
                child,parent=doc["executions"]
                dem=parent["history"][0]
                if case=="no_parent":doc["executions"].pop()
                elif case in ("id","hash","revision"):child["upstream"][case]="x"
                elif case=="step":child["parameters"].pop("step_id")
                elif case=="not_dem":dem["kind"]="ortho"
                elif case=="role":dem["files"][0]["role"]="stereo"
                elif case=="file":dem["files"][0]["sha256"]="f"*64
                elif case=="double":dem["files"]*=2
                elif case=="duplicate":parent["history"]*=2
                elif case=="ambiguous":doc["executions"].append(parent)
                elif case=="collision":doc["executions"].append(dict(parent,id="a"*8+"f"*24))
                elif case=="wrong_check":doc["primary"]["role"]="samples"
                elif case=="mismatch":child["parameters"]["parent_id"]="f"*32
                elif case=="missing_files":dem.pop("files")
                elif case=="missing_digest":child["history"][0]["results"]["validation"]["layers"][0].pop("sha256")
                slot=present.facts(doc)["limits"][2]
                self.assertNotIn("aaaaaaaa",str(slot))
                self.assertNotIn("90%",str(slot))
                self.assertNotIn("共同",str(slot))
        self.parent["history"][0]["results"]["raster"]["coverage_percent"]=98.
        slot=present.facts(self.doc)["limits"][2]
        self.assertIn("aaaaaaaa",str(slot))
        self.assertNotIn("98%",str(slot))

    def test_points_missing_unknown_conflict_large_or_multiple_layers(self):
        def points():
            return present.facts(self.doc)["cards"][0][1]
        self.layer.pop("count")
        self.assertEqual(points(),"195 / —")
        self.layer["count"]=194
        self.assertIn("待核对",points())
        self.layer.update(valid=0,count=196,stats=None,all_common=None)
        self.check.update(n_common=0)
        self.assertEqual(points(),"0 / 196")
        self.layer.update(valid=123456789,count=987654321)
        self.check.update(n_common=123456789)
        canvas=Canvas()
        canvas.image=lambda *_:None
        texts=[]
        canvas.text=lambda x,y,s,size,*_:texts.append((x,y,s,size))
        delivery_pdf.Layout(self.folder,self.doc,canvas).overview()
        values=[(s,size) for x,y,s,size in texts if "123,456,789" in s or "987,654,321" in s]
        self.assertTrue(values)
        for text,size in values:
            self.assertGreaterEqual(size,9)
            self.assertLess(canvas.measure(text,size),(delivery_pdf.BODY-16)/3-20)
        self.check["layers"].append(dict(self.layer,role="stereo",label="纯立体融合"))
        self.assertEqual(present.facts(self.doc)["limits"][2],("共同有效点数","123,456,789"))
        self.assertIn("共同 · 立体 DEM",str(present.details(self.doc)))

    def test_sparse_samples_are_distinguished_from_empty(self):
        self.doc["map"].update(area=1000000)
        for count,want in ((1,"<0.01%"),(0,"0%"),(999999,">99.99%"),(1000000,"100%")):
            with self.subTest(count=count):
                self.doc["map"]["valid"]=count
                self.assertEqual(present.facts(self.doc)["cards"][1],("检核格占比",want))

    def test_area_primary_keeps_its_coverage(self):
        self.doc["executions"].reverse()
        self.doc.update(scope="area",primary=dict(kind="dem",step="final",unit="m",grid="output",title="DEM"),
                        map=dict(valid=39204,area=43560))
        facts=present.facts(self.doc)
        self.assertEqual(facts["cards"][0],("有值完整率","90%"))
        self.assertNotIn("被检 DEM",str(facts))
        self.assertEqual(present.gap_dimensions(self.doc)["title"],"缺口形状与复核范围")
