"""只用合成月球 TIFF 和内存响应，检查分段预算、跨缝采样、掩膜与整景复用。"""
import http.client
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import coverage_grid as cg, coverage_cog as cog, download_manifest as archive
from planetary_workbench import effective_partitions as ep, production_grid as pg
from planetary_workbench.domain import ValidationError
from test_production_rasters import PREFIX, run_gdal
from test_scene_rate import area
from test_shapefiles import AVAILABLE


PRODUCT = dict(instrument="ShadowCam",product_id="M013049982SE")
URL = "https://pds.shadowcam.im-ldi.com/observation/2023/003/M013049982S/M013049982S_map_raw.tif"


def response(data, start=0, end=9, size=100, tag="stable"):
    out=io.BytesIO(data)
    out.status=206
    out.headers={"Content-Range":f"bytes {start}-{end}/{size}","ETag":tag}
    return out


class BudgetTests(unittest.TestCase):
    def test_retries_debit_partial_bytes_and_bind_version(self):
        for limit, allowed, calls, used in ((10,56,1,9),(19,1,1,9),(19,56,2,19)):
            with self.subTest(limit=limit, allowed=allowed):
                first=response(b"")
                first.read=lambda n: self.interrupt()
                other=response(b"1234567890")
                reader=cog.Ranges(PRODUCT,URL,limit=limit)
                with patch.object(cog,"REQUEST_LIMIT",allowed), patch.object(
                        archive,"request",side_effect=[first,other]) as read:
                    if calls==1:
                        with self.assertRaisesRegex(ValidationError,"预算"):
                            reader.read(0,10)
                    else:
                        self.assertEqual(reader.read(0,10),b"1234567890")
                        self.assertEqual(read.call_args.kwargs["headers"]["If-Range"],"stable")
                self.assertEqual((read.call_count,reader.requests,reader.bytes),(calls,calls,used))

    @staticmethod
    def interrupt():
        raise http.client.IncompleteRead(b"123456789",1)

    def test_short_response_rejects_new_version(self):
        reader=cog.Ranges(PRODUCT,URL)
        with patch.object(archive,"request",side_effect=[response(b"123"),response(b"0"*10,tag="new")]):
            with self.assertRaisesRegex(ValidationError,"版本变化"):
                reader.read(0,10)
        self.assertEqual(reader.bytes,3)

    def test_budget_can_skip_optional_gaps_between_blocks(self):
        # 两个条带各 16 字节，各自可装入预算，但合并间隙后会超额。
        import struct
        header=b"II"+struct.pack("<HIH",42,8,2)
        for key,start in ((273,38),(279,46)):
            header+=struct.pack("<HHII",key,4,2,start)
        header+=struct.pack("<IIIII",0,100,200,16,16)
        data=header.ljust(300,b"A")
        with tempfile.TemporaryDirectory() as directory, patch.object(
                archive,"request",side_effect=memory_request(data)):
            reader=cog.Ranges(PRODUCT,URL,limit=len(header)+32)
            tiff=cog.SparseTIFF(reader,Path(directory)/"sparse.tif")
            self.assertTrue(tiff.load({"ifd":8},[0,1]))
            self.assertEqual(reader.bytes,len(header)+32)
            count=reader.requests
            self.assertTrue(tiff.load({"ifd":8},[0,1]))
            self.assertEqual(reader.requests,count)


def memory_request(data):
    def mock(url,headers,**kwargs):
        lo,hi=map(int,headers["Range"][6:].split("-"))
        hi=min(hi,len(data)-1)
        return response(data[lo:hi+1],lo,hi,len(data))
    return mock


@unittest.skipUnless(AVAILABLE,"需要月球投影依赖")
class GridTests(unittest.TestCase):
    def test_sites_for_large_supported_grid(self):
        from planetary_workbench.coverage_metrics import largest_components
        region=area(-.008,.008)
        self.assertNotEqual(cg.key(region,.45),cg.key(region,.45,version=2))
        grid=cg.Grid(region,.45)
        mask=grid.expand(7)
        self.assertGreater(mask.size,1024**2)
        count,sites=largest_components(mask)
        self.assertEqual(count,1)
        self.assertTrue((sites[0]==mask).all())

    def test_constant_tile_clears_risks(self):
        import numpy as np
        from planetary_workbench.coverage_quality import diagnose
        risks=dict(noisy=True,directional=True)
        pixels=np.ones((8,8),np.float32)
        diagnose(pixels,np.ones_like(pixels,bool),risks=risks)
        for field in ("noisy","directional"):
            self.assertEqual(risks[field].shape,pixels.shape)
            self.assertFalse(risks[field].any())


BUILD = """from osgeo import gdal
import numpy as np,json,sys,math
gdal.UseExceptions()
gdal.SetConfigOption("GDAL_TIFF_INTERNAL_MASK","NO")
for name,xc,opts in [
 ("seam",math.pi*1737400,["BIGTIFF=YES","ENDIANNESS=BIG"]),
 ("partial",math.pi*1737400,["SPARSE_OK=YES"]),("clipped",math.pi*1737400-1024,[]),
 ("seamneg",-math.pi*1737400,[]),("embedded",0,[]),
 ("mask",0,[]),("plain",0,["BIGTIFF=YES","ENDIANNESS=BIG"]),("small",0,["COMPRESS=DEFLATE"])]:
 n=512
 ds=gdal.GetDriverByName("GTiff").Create(name+".tif",n,n,1,gdal.GDT_Float32,["TILED=YES","BLOCKXSIZE=128","BLOCKYSIZE=128"]+opts)
 ds.SetGeoTransform([xc-1024,4,0,1024,0,-4])
 ds.SetProjection(json.loads(sys.argv[1]))
 ds.SetMetadataItem("WORKBENCH_PRODUCT","ortho")
 ds.SetMetadataItem("SOURCE_PRODUCT_ID","M013049982SE")
 b=ds.GetRasterBand(1);b.SetNoDataValue(-9999)
 a=np.ones((n,n),dtype=np.float32)
 if name=="partial":
  a[:,n//4:n//2]=0
  a[:,n//2:]=-9999
 b.WriteArray(a)
 if name in ("embedded","mask"):
  gdal.SetConfigOption("GDAL_TIFF_INTERNAL_MASK","NO" if name=="mask" else "YES")
  b.CreateMaskBand(gdal.GMF_PER_DATASET)
  m=np.full((n,n),255,"u1");m[:,n//2:]=0
  b.GetMaskBand().WriteArray(m)
 ds.BuildOverviews("NEAREST",[2,4])
 b=ds=None"""


def footprint(w,e):
    return dict(type="Polygon",coordinates=[[[w,-.008],[e,-.008],[e,.008],[w,.008],[w,-.008]]])


@unittest.skipUnless(PREFIX and AVAILABLE,"需要科研 GDAL 和月球投影依赖")
class CutoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder=tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.root=Path(folder.name)
        run_gdal(cls.root,PREFIX,BUILD,json.dumps(pg._projection(0,0)[2]))

    def remote(self,grid,path,outline):
        data=path.read_bytes()
        with patch.object(archive,"request",side_effect=memory_request(data)) as read:
            meta,bits,_=cg.remote_sample(grid,dict(PRODUCT,footprint=outline),URL,PREFIX)
        spans=sorted(tuple(map(int,c.kwargs["headers"]["Range"][6:].split("-"))) for c in read.call_args_list)
        self.assertTrue(all(a[1]<b[0] for a,b in zip(spans,spans[1:])))
        self.assertEqual(meta["ranges"],len(spans))
        self.assertEqual(meta["bytes"],sum(hi-lo+1 for lo,hi in spans))
        self.assertLess(meta["bytes"],len(data))
        return meta,bits

    def test_seam_preserves_west_east_zeroes_and_real_clips(self):
        w,e=179.99,-179.99
        outline=footprint(w,e)
        grid=cg.Grid(area(w,e),8)
        for name,expected in (("seam",100),("seamneg",100),("partial",50),("clipped",50)):
            with self.subTest(name=name):
                path=self.root/(name+".tif")
                local,valid,_=cg.sample(grid,path,self.root,PREFIX,outline=outline)
                remote,bits=self.remote(grid,path,outline)
                self.assertEqual(bits,valid)
                for meta in (local,remote):
                    self.assertEqual(meta["coverage"],expected)
                    info=meta["scene_rate_info"]
                    if name=="clipped":
                        self.assertIsNone(meta.get("scene_rate"))
                        self.assertIn("足迹",info["reason"])
                    else:
                        self.assertAlmostEqual(meta["scene_rate"],expected,delta=.2)
                        self.assertAlmostEqual(meta["scene_rate"],100*info["valid_area_m2"]/info["area_m2"])
                if name=="partial":
                    plan=ep.make(area(w,e),dict(mode="grid",rows=2,cols=2,sample_m=8))
                    plan.grid.partition=ep.Session(plan,[],lambda:None,lambda **_:None)
                    plan.grid.partition.begin(None,False)
                    _,part,_=cg.sample(plan.grid,path,self.root,PREFIX,planes={},outline=outline)
                    self.assertEqual(part,valid)

    def test_small_compressed_tiff(self):
        path=self.root/"small.tif"
        self.assertLess(path.stat().st_size,16384)
        meta,_=self.remote(cg.Grid(area(-.01,.01),8),path,footprint(-.01,.01))
        self.assertEqual((meta["coverage"],meta["scene_rate"]),(100,100))

    def test_big_endian_bigtiff_near_budget_does_not_charge_repeated_bytes(self):
        data=(self.root/"plain.tif").read_bytes()
        with patch.object(archive,"request",side_effect=memory_request(data)):
            reader=cog.Ranges(PRODUCT,URL,limit=280000)
            tiff=cog.SparseTIFF(reader,self.root/"sparse.tif")
            levels=cg._gdal(self.root,PREFIX,path=str(tiff.path))["levels"]
            self.assertTrue(tiff.load(levels[1],[0,1,2,3]))
            self.assertLessEqual(reader.bytes,reader.limit)

    def test_external_mask_rejected_and_internal_mask_respected(self):
        grid=cg.Grid(area(-.01,.01),8)
        outline=footprint(-.01,.01)
        with self.assertRaisesRegex(ValidationError,"内嵌掩膜"):
            cg.sample(grid,self.root/"mask.tif",self.root,PREFIX,outline=outline)
        path=self.root/"embedded.tif"
        local,_,_=cg.sample(grid,path,self.root,PREFIX,outline=outline)
        self.assertEqual(local["coverage"],50)
        with self.assertRaisesRegex(ValidationError,"独立掩膜"):
            self.remote(grid,path,outline)

    def test_stale_rate_recomputed_without_discarding_study_area(self):
        grid=cg.Grid(area(-.01,.01),8)
        outline=footprint(-.01,.01)
        def sample():
            return cg.sample(grid,self.root/"plain.tif",self.root,PREFIX,outline=outline)[0]
        meta=sample()
        bad_area=dict(meta["scene_rate_info"],valid_area_m2=0)
        for changed in (dict(scene_rate=200),dict(scene_rate=1),dict(scene_rate_info=None),
                        dict(scene_rate_info=bad_area),{}):
            grid.prior_scene_rate=dict(meta,scene_footprint_key=cg.fingerprint(outline),**changed)
            again=sample()
            self.assertEqual((again["scene_rate"],again["coverage"]),(100,100))
            self.assertEqual(bool(again.get("scene_rate_reused")),not changed)

    def test_truncated_samples_cannot_broadcast_to_whole_area(self):
        import numpy as np
        grid=cg.Grid(area(-.01,.01),8)
        path=self.root/"plain.tif"
        info=cg._gdal(self.root,PREFIX,path=str(path))
        np.savez(self.root/"pixels.npz",values=np.ones(1,np.float32),valid=np.ones(1,bool))
        with patch.object(cg,"_gdal",return_value=info):
            with self.assertRaisesRegex(ValidationError,"采样结果不完整"):
                cg.sample(grid,path,self.root,PREFIX)

