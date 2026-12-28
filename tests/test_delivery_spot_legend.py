"""高差交付图例。只在临时目录创建小样，版式检查使用内存画布。"""
import importlib.util
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import planetary_workbench as package
from planetary_workbench import delivery_pdf,delivery_present as present
from planetary_workbench.result_issues import PRIMARY
from test_delivery_pdf import Canvas


class Legend(unittest.TestCase):
    def test_no_value_is_not_evidence_of_no_samples(self):
        note=present.gap_dimensions(dict(scope="sampled",sample_issues=[]))["note"]
        self.assertIn("无样本",note)
        self.assertIn("取值失败",note)
        self.assertIn("原因",note)
        self.assertNotIn("仅表示缺少样本",note)
        self.assertNotIn("取值失败",present.gap_dimensions(dict(scope="area",sample_issues=[]))["note"])

    def test_current_and_legacy_legends_agree_and_fit(self):
        for current in (False,True):
            # 比例尺 500 m，占宽 22.98%，接近绘制上限 23%。
            shape=dict(width=544,height=8,m_per_px=4,step=2,north_deg=0,valid=0,area=512)
            if current:
                shape["sample_legend"]="separate_unknown"
            issue=dict(missing=512,valid_risk=0,gap=dict(count=1,interior=0))
            doc=dict(scope="sampled",map=shape,issues=issue,sample_issues=[],limitations=[],repeat_note="")
            facts=dict(meta="",tag="",title="",grid="",cards=[],limits=[])
            with self.subTest(current=current),tempfile.TemporaryDirectory() as tmp, \
                    patch.object(present,"facts",return_value=facts),patch.object(present,"details",return_value=[]):
                folder=Path(tmp)
                present.html_report(folder,doc)
                html=(folder/"report.html").read_text("utf8")
                canvas=Canvas()
                canvas.image=lambda *_:None
                boxes=[]
                canvas.box=lambda *args:boxes.append(args)
                page=delivery_pdf.Layout(folder,doc,canvas)
                page.start()
                page.figure(True)
                labels=[text for _,text in canvas.pages[-1]]
                swatches=[color for _,_,w,h,color in boxes if w==h==9]
                self.assertEqual(len(swatches),6 if current else 5)
                for color in swatches:
                    self.assertIn(color,html)
                for text in ("有检核值","取值失败","高差超限","区外",*(("原因待核","无样本") if current else ("无检核值",))):
                    self.assertIn(text,html)
                    self.assertIn(text,labels)
                self.assertNotIn("未抽样",html)
                if not current:
                    self.assertIn("旧图",html)
                    self.assertNotIn("无样本",labels)
                else:
                    self.assertIn("记录不足或矛盾",html)
                    self.assertIn("有检核点但取值失败",html)
                # 最宽图上，最后一个色块及其标签也不能与比例尺相交。
                scale_left=min(x for x,y,w,h,color in boxes if h==1 and color==delivery_pdf.INK)
                last=max(x for x,y,w,h,color in boxes if w==h==9)
                self.assertLess(last+14+canvas.measure("区外",8),scale_left)


@unittest.skipUnless(importlib.util.find_spec("osgeo") and importlib.util.find_spec("numpy"),"需要 GDAL 与 NumPy")
class Preview(unittest.TestCase):
    def render(self,states,width,*,reason=PRIMARY,kind="height_check",diagnosis=True):
        from osgeo import gdal
        import numpy as np
        from planetary_workbench import result_raster as rr
        # 提供已生成的按格诊断位。按奇数宽度切片，以覆盖跨读取块的缩略格。
        def windows(extent):
            for col in range(0,width,11):
                w=min(11,width-col)
                yield (col,0,w,1),np.s_[:,col:col+w]
        spec=importlib.util.spec_from_file_location("planetary_workbench._legend_preview",
            Path(package.__file__).with_name("delivery_raster.py"))
        raster=importlib.util.module_from_spec(spec)
        with patch.object(package,"result_diagnostics",SimpleNamespace(windows=windows),create=True):
            spec.loader.exec_module(raster)
        grid=dict(width=width,height=1,resolution_m=1,extent=[0,0,width,1],name="Polar")
        entry=dict(grid=grid,layer=dict(kind=kind))
        inside=np.zeros((1,width),bool)
        valid=inside.copy()
        flags=np.zeros_like(inside,dtype="u4")
        for i,(state,bit) in enumerate(states):
            inside[0,i]=state!="out"
            valid[0,i]=state=="ok"
            flags[0,i]=bit
        def read(_,win):
            x,_,w,_=win
            return np.zeros((1,w)),valid[:,x:x+w].copy()
        info=dict(palette="grey",range=[-1,1],colors=[])
        with tempfile.TemporaryDirectory() as tmp,patch.object(rr,"read",side_effect=read), \
                patch.object(rr,"inspect",return_value=info),patch.object(rr,"geographic",return_value=(0,90)), \
                patch.object(rr,"area_for",return_value=inside):
            work=Path(tmp)
            inside.tofile(work/"inside")
            flags.tofile(work/"bits")
            result=raster.preview(entry,work,work if diagnosis else None,reasons=reason)
            def pixels(name):
                ds=gdal.Open(str(work/(name+".png")))
                return ["#%02x%02x%02x"%tuple(rgb) for rgb in ds.ReadAsArray()[:3,0].T[:len(states)]]
            return result,pixels("overview"),pixels("issues") if diagnosis else None

    def test_missing_evidence_is_not_empty_support(self):
        u,f,k,over=(PRIMARY[n] for n in ("untested","spot_failed","unknown","over"))
        states=[("ok",0),("ok",over),("void",u),("void",f),("void",k),("void",0),("void",u|f),("out",f)]
        result,overview,pixels=self.render(states,8)
        self.assertEqual(pixels,["#2d928a","#c34743","#c5d1e1","#f6b93e"]+["#9163af"]*3+["#eef2f7"])
        self.assertEqual(overview[2:],["#283346"]*5+["#eef2f7"])
        self.assertEqual((result["area"],result["valid"],result["sample_legend"]),(7,2,"separate_unknown"))
        self.assertEqual(self.render([("ok",0),("void",0)],2,reason=None)[2],["#2d928a","#9163af"])
        self.assertEqual(self.render([("ok",0),("void",u)],2,reason={})[2],["#2d928a","#9163af"])

    def test_priority_after_reduction_and_non_spot_maps(self):
        u,f,k,over=(PRIMARY[n] for n in ("untested","spot_failed","unknown","over"))
        ok,bad,blank,unknown=("ok",0),("void",f),("void",u),("void",k)
        states=[blank,unknown,unknown,ok,ok,bad,bad,("ok",over),blank,blank,unknown,bad]
        info,_,issue=self.render(states,1101)
        self.assertEqual(info["step"],2)
        self.assertEqual(issue[:6],["#9163af","#2d928a","#f6b93e","#c34743","#c5d1e1","#f6b93e"])
        ordinary,_,issue=self.render([ok,unknown,("ok",k)],3,kind="dem")
        self.assertNotIn("sample_legend",ordinary)
        self.assertEqual(issue,["#2d928a","#c34743","#f6b93e"])
        off,_,issue=self.render([ok,blank],2,diagnosis=False)
        self.assertIsNone(issue)
        self.assertNotIn("sample_legend",off)
