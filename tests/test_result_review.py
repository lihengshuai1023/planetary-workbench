"""Small in-memory version graph and two 3×3 synthetic comparison windows."""
from collections import OrderedDict
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from types import SimpleNamespace as Namespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
import csv
import importlib.util
import json
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ValidationError
from planetary_workbench import result_review


class _ReviewFixture(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"task"/"run"
        self.path.mkdir(parents=True)
        self.grid=dict(proj="polar",width=3,height=3,extent=[0.,0.,3.,3.],mask={},resolution_m=1,radius_m=1737400)
        self.books={}
        self.views=Namespace(books=Namespace(get=self.resolve),prefix=lambda:"",analysis=Mock(),production=Mock(),
                             guard=Lock(),comparison_results=OrderedDict())
        self.A=self.book("a")
        self.A.snap["upstream"]={"id":"source"}
        self.B=self.book("b")
        self.C=self.book("c")

    def book(self,rid):
        snap=dict(options={"mode":"terrain_fusion"},groups=[{"id":"pair"}],upstream={"id":"source"})
        layer=dict(id="merged/product",sha256=rid,type="elevation",unit="m",kind="dem",role="product")
        info=dict(hash=rid,status="succeeded")
        book=Namespace(rid=rid,tid="task",version=rid,path=self.path,invalid={},state=info,snap=snap,
            verify=Mock(),file=Mock(),steps={"merged":{"file":rid},"review-pair":{}},
            entry=lambda key,band,mask:dict(grid=self.grid,layer=layer,band=band),layers={layer["id"]:layer})
        self.books[rid]=book
        return book

    def resolve(self,tid,rid,version=None):
        b=self.books[rid]
        if tid!=b.tid or version and version!=b.version:
            raise ValidationError("different task or version")
        return b

    def request(self,action,**args):
        body=dict(layer="merged/product",version="a",band=1)
        return result_review.request(self.views,"task","a","series_"+action,body|args)


class ReviewTest(_ReviewFixture):
    def test_two_matches_keep_saved_identity_and_explain_missing_fill_evidence(self):
        from planetary_workbench import delivery_present
        for source,method in ((self.A,"asp_mgm"),(self.B,"asp_bm")):
            source.snap["options"]=dict(mode="stereo_dom",matching=method)
        peer=dict(run="b",version="b",sha256="b",layer="merged/product",band=1)
        series=result_review.Series(self.views,self.A,self.A.entry("merged/product",1,None),[peer])
        before=series.identity()
        stats=dict(area=5,common=4,results=[dict(common=4,bias=1.,rmse=2.,mae=1.)],
                   weights=dict(cells=0,contributions=[None,None]))
        group=series.report(stats)
        self.assertEqual([v["matching"] for v in group["versions"]],["asp_mgm","asp_bm"])
        self.assertEqual(before,series.identity())
        self.assertNotIn("matching",series.versions[0])
        evidence=dict(unknown=4,unfilled=0,lola=0,interpolation=0,reviewed=0,reference=0,mixed=0)
        group.update(anchor_area=5,pairs=[dict(stats["results"][0],lost=1,gained=0,neither=0,
            outside_b=0,unsupported=0,unfilled={"common":0},sources={"b":evidence})])
        for v in group["versions"]:
            v["fill_record"]="unknown"
        sections=list(delivery_present.comparison_sections(group))
        self.assertEqual([row[2] for row in sections[0]["rows"]],["MGM","BM"])
        self.assertEqual(len(sections),2)
        self.assertIn("不能单列未补缺高差",sections[1]["note"])
        group["versions"][0]["fill_record"]="mask"
        group["pairs"][0]["unfilled"]={"common":2}
        self.assertEqual(len(list(delivery_present.comparison_sections(group))),4)

    def test_bundle_sources_survive_restore_without_changing_saved_identity(self):
        from planetary_workbench import delivery_present, result_report
        opts=dict(mode="stereo_dom",matching="asp_mgm",bundle=True)
        ref=dict(run_id="control",version="version1")
        frozen=dict(ref,sha256="d"*64)
        files=[dict(role="left_adjust",sha256="a"*64),dict(role="right_adjust",sha256="b"*64)]
        for book in (self.A,self.B):
            book.snap["options"]=dict(opts)
            book.state["completed"]=[dict(id="bundle",kind="bundle",files=files,result={})]
        self.A.snap["options"]["control_network"]=ref
        self.A.snap["control_network"]=dict(frozen,matches=[[1,2,3,4]])
        used=self.A.state["completed"][0]["result"]
        used["control_network"]=dict(frozen)
        peer=dict(run="b",version="b",sha256="b",layer="merged/product",band=1)
        series=result_review.Series(self.views,self.A,self.A.entry("merged/product",1,None),[peer])
        original=series.identity()
        stats=dict(area=5,common=4,results=[dict(common=4,bias=1.,rmse=2.,mae=1.)],
                   weights=dict(cells=0,contributions=[None,None]))
        self.views.analysis.run.return_value=stats
        first=self.request("compare",peers=[peer])
        self.request("save",peers=[peer])
        self.views.comparison_results.clear()
        restored=self.request("read")["result"]
        self.assertEqual(restored["versions"],first["versions"])
        self.views.analysis.run.assert_called_once()
        report=series.report(stats)
        self.assertEqual(report["versions"],first["versions"])
        a,b=[v["cameras"][0] for v in report["versions"]]
        self.assertEqual(a["basis"],"run_bundle")
        self.assertEqual(a["network_sha256"],frozen["sha256"])
        self.assertNotIn("matches",a)
        self.assertNotIn("id",a)
        self.assertNotIn("solution_sha256",a)
        self.assertEqual(b,dict(basis="run_bundle",left_adjust_sha256="a"*64,right_adjust_sha256="b"*64))
        self.assertEqual(series.identity(),original)
        self.assertFalse(series.versions[0]["cameras"][0].get("network_sha256"))
        text=str(list(delivery_present.comparison_sections(report)))
        self.assertIn("本次平差",text)
        self.assertIn("自动匹配",text)
        for key in ("run_id","version","sha256"):
            used["control_network"]=dict(frozen,**{key:"0"*64})
            self.assertIsNone(result_report.run_adjustment(self.A))
        used["control_network"]=dict(frozen)
        self.A.invalid={"bundle":"outdated"}
        self.assertIsNone(result_report.run_adjustment(self.A))
        self.A.invalid={}
        self.A.snap["camera_solution"]={"binding":dict(id="existing")}
        self.assertIsNone(result_report.run_adjustment(self.A))
        files.pop()
        self.assertIsNone(result_report.run_adjustment(self.B))

    def test_pins_survive_reopen_without_recomputing_or_allowing_unregistered_data(self):
        peers=[dict(run=rid,version=rid,sha256=rid,layer="merged/product",band=1) for rid in "bc"]
        self.assertEqual(self.request("read")["peers"],[])
        self.request("save",peers=peers)
        self.assertEqual(self.request("read")["peers"],peers)
        self.views.analysis.run.assert_not_called()
        for invalid in (peers*2,[dict(peers[0],path="wrong")],[dict(peers[0],sha256="changed")],
                        [dict(peers[0],run="a",version="a",sha256="a")]):
            with self.assertRaises(ValidationError):
                self.request("save",peers=invalid)
        self.C.version="d"
        with self.assertRaises(ValidationError):
            self.request("compare",peers=peers)
        self.assertEqual(self.request("read")["peers"],peers)
        self.request("save",peers=[])
        self.assertEqual(self.request("read")["peers"],[])

    def test_multi_group_provenance_and_changed_step(self):
        from planetary_workbench import delivery_plan, delivery_present
        def parent(book):
            book.snap.pop("upstream")
            item=dict(id="stereo",file=book.rid)
            book.state["completed"]=[item]
            return dict(id=book.rid,hash=book.rid,reports={"stereo":fingerprint(item)})
        self.A.snap.update(upstream=parent(self.B),additional_parents=[parent(self.C)])
        self.assertEqual([b.rid for b in delivery_plan.associated(self.views,self.A)],list("abc"))
        self.C.state["completed"][0]["file"]="changed"
        with self.assertRaises(ValidationError):
            delivery_plan.associated(self.views,self.A)
        component=dict(binding=dict(id="cam",solution_sha256="1"*64,version="control"),network_sha256="2"*64)
        group=dict(number=4,source_run="original",source_number=1,source_pair="pair",camera_id="cam")
        run=dict(id="a"*32,evaluation=[],history=[dict(id="merged",kind="dem",results={})],
                 plan_sha256="c"*64,camera_components=[component],
                 group_sources=[group])
        doc=dict(primary=dict(step="merged"),executions=[run],repeat_note="",files=[])
        rows=next(x["rows"] for x in delivery_present.details(doc) if x["title"].startswith("跨组像对来源"))
        self.assertEqual(rows,[["4","original","1","pair","cam"]])
        group["products"]=[None,"right"]
        section=next(x for x in delivery_present.details(doc) if x["title"].startswith("跨组像对来源"))
        self.assertEqual(section["rows"][0][-1],delivery_present.NA+" ＋ right")
        self.assertEqual(len(section["head"]),len(section["weights"]))
        run.pop("camera_components")
        section=next(x for x in delivery_present.details(doc) if x["title"].startswith("像对来源"))
        self.assertEqual(section["rows"][0][1],"original")
        self.assertEqual(len(section["head"]),len(section["rows"][0]))
        run["group_sources"].append(dict(group,source_run="second"))
        self.assertTrue(any(x["title"].startswith("跨组像对来源") for x in delivery_present.details(doc)))

    def test_second_camera_contributes_to_height_and_external_evidence(self):
        from planetary_workbench import control_network as cn, height_check, joint_adjustment as joint, planar_check
        state=dict(network_sha256="hash",solution_sha256="solution",version="v")
        refs=[dict(binding=dict(id=k,run_id="net",**state),network_sha256="hash") for k in "ab"]
        snap=dict(task_id="task",camera_solution=dict(components=refs),options={})
        proof=dict(collection="a",reviewed="rev",source="src",sha256="txt",kind="spot",declared=False,unflagged=False)
        second=dict(laser=proof.copy())
        with (patch.object(joint,"_run"),patch.object(joint,"_work",side_effect=lambda run,k:k),
              patch.object(joint,"_read",side_effect=lambda k:(state,second if k=="b" else {})),
              patch.object(cn,"_run"),patch.object(cn,"_state"),patch.object(cn,"_version",return_value=({},"hash"))):
            self.assertTrue(height_check._lineage(self.path,snap,proof))
            audit,issues=planar_check.network_history(self.path,"task",snap,"test",[],vertical=True)
            self.assertEqual(len(audit["components"]),2)
            self.assertIn("激光控制面",issues[0])
            second["laser"]["collection"]="other"
            with self.assertRaisesRegex(ValidationError,"避免控制轨道"):
                height_check._lineage(self.path,snap,proof)

    def test_two_repairs_stop_at_measured_parent_and_check_hash_and_grid(self):
        for item,parent in ((self.A,self.B),(self.B,self.C)):
            item.snap["rework"]=dict(source=dict(id=parent.rid,hash=parent.state["hash"],
                reports={"merged":fingerprint(parent.steps["merged"])}))
        info=result_review.rematch_origin(self.views,self.A)
        self.assertEqual((info["run"],info["edits"]),("c",2))
        self.C.snap["grids"]={"output":"other"}
        with self.assertRaises(ValidationError):
            result_review.rematch_origin(self.views,self.A)
        del self.C.snap["grids"]
        self.C.steps["merged"]["file"]="changed"
        with self.assertRaises(ValidationError):
            result_review.rematch_origin(self.views,self.A)

    def test_camera_versions_and_no_whole_area_weight_fallback(self):
        ref=dict(id="camera",run_id="network",version="net-v",solution_sha256="sha")
        self.A.snap.update(camera_solution=dict(components=[dict(binding=ref,network_sha256="frozen")]),
                           groups=[dict(id="pair",sensor="nac")])
        self.A.steps["merged"]["result"]=dict(fusion=dict(weighting=dict(mode="local",enabled=False),
            pairs=[dict(id="pair",band=1,weight=999)]))
        layer=dict(self.A.layers["merged/product"],step="merged",grid="output")
        metadata,stack=result_review._basis(self.A,layer,False)
        self.assertIsNone(stack)
        self.assertEqual(metadata["cameras"],[dict(ref,network_sha256="frozen")])
        self.assertFalse(metadata["weighting"]["enabled"])
        self.assertNotIn("999",str(metadata))
        self.A.layers["merged/weights"]=dict(bands=1,grid="output",sha256="weights")
        self.A.entry=Mock(return_value={"layer":self.A.layers["merged/weights"]})
        self.assertIsNone(result_review._basis(self.A,layer,True)[1])
        self.assertEqual(result_review._basis(self.A,layer,False)[1]["sensors"],["nac"])

    @skipUnless(importlib.util.find_spec("osgeo"),"needs GDAL")
    def test_fixed_intersection_disjoint_missing_pixels_and_hole(self):
        import numpy as np
        from planetary_workbench import result_raster as rr
        a=np.full((3,3),-10.)
        b=a+3
        c=a-4
        b[0,0]=np.nan
        c[0,1]=np.nan
        b[0,1]=999.
        c[0,0]=-999.
        area=np.ones_like(a,dtype=bool)
        area[1,1]=False
        def chunk(z,win):
            x,y,w,h=win
            return z[y:y+h,x:x+w]
        def read(e,win):
            z=chunk(e["data"] if "band" not in e else e["data"][e["band"]-1],win)
            return z,np.isfinite(z)
        req=dict(entry=dict(grid=self.grid,data=a),groups=[dict(peer=dict(data=arr)) for arr in (b,c)])
        with patch.object(rr,"read",read),patch.object(rr,"area_for",lambda g,w:chunk(area,w)),patch.object(rr,"LIMIT",2):
            q=rr.series(req)
            self.assertEqual(q["area"],8)
            self.assertEqual(q["common"],6)
            self.assertEqual([t["bias"] for t in q["results"]],[3,-4])
            self.assertEqual([(t["common"],t["lost"]) for t in q["pairs"]],[(7,1),(7,1)])
            self.assertEqual([t["peak"]["delta"] for t in q["pairs"]],[1009,-989])
            wa=np.stack([np.full(a.shape,.25),np.full(a.shape,.75)])
            wb=wa[::-1].copy()
            wb[:,2,2]=0 # filled
            wa[:,2,2]=[1,0]
            wb[:,0,0]=[1,0] # outside joint support
            weighted=rr.series(dict(req,weights=[dict(entry=dict(data=z),sensors=["nac","shadowcam"])
                                                 for z in (wa,wb)]+[None]))["weights"]
            self.assertEqual(weighted["cells"],5)
            av,bv,cv=weighted["contributions"]
            self.assertEqual((av["nac"],bv["nac_delta_vs_a"],cv),(.25,.5,None))
            c[:]=np.nan
            empty=rr.series(req)
            self.assertEqual(empty["common"],0)
            self.assertNotIn("rmse",empty["results"][0])
            self.assertEqual(empty["pairs"][0]["common"],7)
            self.assertNotIn("rmse",empty["pairs"][1])


@skipUnless(importlib.util.find_spec("osgeo"),"needs GDAL")
class PairChanges(_ReviewFixture):
    # Exercise the registered-layer path and GDAL on a tiny synthetic lunar
    # grid. Reuse the in-memory Book builder, not any workspace artifacts.
    def setUp(self):
        super().setUp()
        from osgeo import gdal,ogr,osr
        for mod in (gdal,ogr,osr):
            if hasattr(mod,"ExceptionMgr"):
                self.enterContext(mod.ExceptionMgr())

    def add(self,book,z,fill=None,*,resolution=1,hole=False):
        import numpy as np
        from osgeo import gdal
        from planetary_workbench import production,production_grid,result_raster as rr
        from planetary_workbench.archive_files import attrs
        name,proj,wkt,_=production_grid.polar_projection("south")
        h,w=len(z),len(z[0])
        right,top=w*resolution,h*resolution
        rings=[[[0,0],[right,0],[right,top],[0,top],[0,0]]]
        if hole:
            rings.append([[1,1],[1,2],[2,2],[2,1],[1,1]])
        grid=dict(width=w,height=h,extent=[0,0,right,top],proj=proj,wkt=wkt,name=name,
                  resolution_m=resolution,radius_m=1737400,mask=dict(type="Polygon",coordinates=rings))
        entries={}
        for role,values in (("product",z),("fill",fill)):
            if values is None:
                continue
            f=self.path/(book.rid+"-"+role+".tif")
            ds=gdal.GetDriverByName("GTiff").Create(str(f),w,h,1,gdal.GDT_Float32)
            ds.SetGeoTransform((0,resolution,0,top,0,-resolution))
            ds.SetProjection(wkt)
            ds.SetMetadataItem("HEIGHT_REFERENCE","sphere_1737400")
            band=ds.GetRasterBand(1)
            band.SetUnitType("m")
            band.SetNoDataValue(-9999.)
            band.WriteArray(np.asarray(values,"f4"))
            band=ds=None
            key="merged/"+role
            layer=book.layers[key]=dict(id=key,step="merged",grid="output",role=role,kind="dem",bands=1,
                type="elevation" if role=="product" else "category",unit="m" if role=="product" else "code",
                sha256=production.digest(f))
            identity=attrs(f.stat())
            entries[key]=dict(grid=grid,band=1,path=str(f),layer=layer,attrs=identity)
            self.addCleanup(rr._data.pop,(str(f),layer["sha256"],tuple(identity)),None)
        book.entry=lambda key,band=1,mask=False:entries[key]
        return dict(run=book.rid,version=book.version,band=1,layer="merged/product",
                    sha256=book.layers["merged/product"]["sha256"])

    def test_native_holes_mask_and_clipped_peer_reopen_export(self):
        from planetary_workbench import result_raster as rr,delivery_present,production_delivery
        no=-9999
        self.add(self.A,[[no,no,10],[5,55,9],[1,4,9]],[[0,0,0],[0,2,0],[1,0,0]],hole=True)
        b=self.add(self.B,[[8,no,no],[6,17,no],[1,4,11]],[[2,0,0],[0,2,0],[0,4,0]],hole=True)
        c=self.add(self.C,[[8,no],[no,11],[no,no]])
        self.request("save",peers=[b,c])
        peers=self.request("read")["peers"]
        self.views.analysis.run.side_effect=lambda prefix,req,seconds:rr.series(req)
        with patch.object(rr,"LIMIT",2):
            result=self.request("compare",peers=peers)
        a,bx=result["pairs"]
        self.assertEqual((result["anchor_area"],result["area"],result["common"]),(8,5,0))
        self.assertEqual((a["common"],a["gained"],a["lost"],a["neither"],a["unassessed"]),(4,1,2,1,0))
        self.assertEqual((a["bias"],a["unfilled"]["common"],a["unfilled"]["bias"]),(.75,2,1.5))
        self.assertEqual((a["sites"]["gained"]["point"],a["peak"]["point"]),([.5,2.5],[2.5,.5]))
        self.assertEqual(a["sources"]["gained"]["lola"],1)
        self.assertEqual(a["sources"]["b"]["reviewed"],1)
        self.assertEqual(a["sources"]["a"]["lola"],0,"内环无论有无值都应排除")
        self.assertEqual((bx["outside_b"],bx["unassessed"],bx["lost"],bx["neither"]),(3,3,3,1))
        self.assertEqual(bx["sources"]["b"]["unknown"],1)
        self.assertEqual(result["versions"][1]["fill_sha256"],self.B.layers["merged/fill"]["sha256"])
        self.B.file.assert_any_call("merged/fill")
        with self.assertRaises(ValidationError):
            self.request("save",peers=peers,stats=result)
        self.assertTrue(self.request("save",peers=peers)["calculated"])
        self.views.comparison_results.clear()
        saved=self.request("read")
        self.views.analysis.run.assert_called_once()
        self.assertEqual(saved["result"]["pairs"],result["pairs"])
        self.assertEqual(saved["calculated"],result["calculated"])
        self.B.state["status"]="running"
        self.assertTrue(self.request("read")["stale"])
        self.B.state["status"]="succeeded"
        self.C.version="changed"
        self.assertNotIn("result",self.request("read"))
        self.C.version="c"
        record=next(self.path.glob("comparison-*.json"))
        raw=record.read_text()
        self.assertNotIn(str(self.path),raw)
        modified=json.loads(raw)
        modified["sample"]["stats"]["pairs"][0]["bias"]=12345
        record.write_text(json.dumps(modified))
        self.assertEqual(self.request("read"),dict(peers=peers,stale=True))
        self.views.analysis.run.assert_called_once()
        record.write_text(raw)
        series=result_review.Series(self.views,self.A,self.A.entry("merged/product"),peers)
        data=series.report(result)
        doc=dict(executions=[],primary=dict(run="a"),inputs_included=[],files=[],issues=None,
                 comparison=data,output=dict(gpkg=False,pdf=False,qgis=False))
        root=self.path/"delivery"
        (root/"quality").mkdir(parents=True)
        for k in ("report.json","report.html","quality/overview.png"):
            (root/k).write_bytes(b"test")
        delivery_present.csv_report(root,doc)
        production_delivery.manifest(root,doc,lambda:None)
        def table(name):
            self.assertIn(name,(root/"SHA256SUMS").read_text())
            with (root/name).open(encoding="utf-8-sig") as stream:
                return list(csv.DictReader(stream))
        rows=table("comparison-pairs.csv")
        self.assertEqual((rows[0]["common_cells"],rows[0]["gained_lola_cells"],rows[1]["rmse"]),("4","1",""))
        self.assertEqual(table("comparison.csv")[1]["common_cells"],"0")
        peak=next(r for r in table("comparison-sites.csv") if r["class"]=="peak")
        self.assertEqual((peak["a_column0"],peak["a_row0"],peak["b_minus_a"]),("2","2","2.0"))
        sections=list(delivery_present.comparison_sections(data))
        self.assertIn("不可评估",sections[1]["note"])
        self.assertIn("未补缺",sections[2]["note"])
        a["lost"]+=1
        with self.assertRaisesRegex(ValidationError,"格数"):
            series.report(result)

    def test_resampling_distinguishes_incomplete_from_absent_and_retains_fill_flags(self):
        from planetary_workbench import result_raster as rr
        no=-9999
        self.add(self.A,[[10,10],[10,no]],[[0,0],[0,0]],resolution=2)
        b=self.add(self.B,[[10,12,10,no],[12,14,10,10],[no,no,0,0],[no,no,0,0]],
                          [[0,1,0,0],[2,4,0,0],[0,0,0,0],[0,0,0,0]])
        setup=result_review.Series(self.views,self.A,self.A.entry("merged/product"),[b])
        whole=rr.series(setup.inputs)
        with patch.object(rr,"LIMIT",1):
            self.assertEqual(rr.series(setup.inputs),whole)
        self.assertEqual((whole["area"],whole["common"]),(4,1))
        item=whole["pairs"][0]
        self.assertEqual((item["area"],item["gained"],item["lost"],item["unsupported"]),(3,1,1,1))
        self.assertEqual(item["sites"]["unassessed"]["point"],[3.,3.])
        self.assertEqual(item["unfilled"]["common"],0)
        self.assertEqual(item["bias"],2.)
        self.assertEqual([item["sources"]["b"][k] for k in ("lola","interpolation","reviewed","mixed")],[1]*4)
