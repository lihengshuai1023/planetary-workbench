"""真实 GDAL、OpenCV 子进程在独立目录运行，输入为带已知变换、空值和遮挡的合成图。"""

import json
import os
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from planetary_workbench.dependencies import child_environment

PREFIX = os.environ.get("PLANETARY_TEST_GDAL_PREFIX") or os.environ.get("PLANETARY_TEST_ISIS_PREFIX")
SCRIPT = Path(__file__).resolve().parents[1] / "planetary_workbench" / "control_match.py"
BUILD = """
from osgeo import gdal
import numpy as np, cv2 as cv
from pathlib import Path
gdal.UseExceptions()
rng = np.random.default_rng(14)
w,h = 512,384
base = cv.GaussianBlur(rng.normal(0,1,(h,w)).astype(np.float32),(0,0),1.4)

def save(name, data, bands=1):
    height, width = data.shape
    driver = "ISIS3" if name.endswith(".cub") else "GTiff"
    ds = gdal.GetDriverByName(driver).Create(name,width,height,bands,gdal.GDT_Float32)
    b = ds.GetRasterBand(1)
    if driver == "GTiff":
        b.SetNoDataValue(-9999)
    b.WriteArray(data)
    b=None
    ds=None

a = base.copy()
a[:45,:] = -9999
save("原图.tif", a)
b = np.roll(base, (7, 13), axis=(0,1)) * .00002 + .01
b[:, :130] = -3.4028227e38
save("dark.cub", b)
c = np.roll(base, (14,26), axis=(0,1))
pds = f'''PDS_VERSION_ID = PDS3
RECORD_TYPE = FIXED_LENGTH
RECORD_BYTES = {w}
FILE_RECORDS = {h+2}
^IMAGE = 3
OBJECT = IMAGE
  LINES = {h}
  LINE_SAMPLES = {w}
  SAMPLE_BITS = 8
  SAMPLE_TYPE = UNSIGNED_INTEGER
  BANDS = 1
END_OBJECT = IMAGE
END
'''
Path("nac.img").write_bytes(pds.encode("ascii").ljust(w*2,b' ') + np.clip(128+c*175,0,255).astype("uint8").tobytes())
save("flat.tif",np.full_like(a,33))
save("rgb.tif",a,3)
save("nothing.tif",np.full_like(a,-9999))
save("strip.tif",cv.GaussianBlur(rng.normal(0,1,(3072,280)).astype(np.float32),(0,0),1.2))
Path("bad.img").write_bytes(b"not a PDS")
"""


@unittest.skipUnless(PREFIX, "设置 PLANETARY_TEST_GDAL_PREFIX 以运行科学环境匹配测试")
class ControlMatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = child_environment(PREFIX)
        self.env.update(HOME=temp.name, TMPDIR=temp.name, GDAL_PAM_ENABLED="NO", PROJ_NETWORK="OFF")
        self.cmd = [str(Path(PREFIX) / "bin/python"), "-I", "-B"]

    def invoke(self, *args, work=None, success=True):
        proc = subprocess.run(
            [*self.cmd, *args], cwd=work or self.root, env=self.env, capture_output=True,
            text=True, timeout=60,
        )
        if success:
            self.assertEqual(proc.returncode, 0, proc.stderr[-900:])
        else:
            self.assertNotEqual(proc.returncode, 0)
        return proc

    def job(self, folder, names, model="affine", success=True):
        work = self.root / folder
        work.mkdir()
        before = {p.name: p.stat().st_mtime_ns for p in self.root.iterdir() if p.is_file()}
        images = [{"path": str(self.root / name), "name": name, "id": str(i)} for i, name in enumerate(names)]
        opts = {"features": 800, "model": model, "tolerance": 2}
        (work / "request.json").write_text(json.dumps({"images": images, "options": opts}))
        proc = self.invoke(str(SCRIPT), work=work, success=success)
        self.assertEqual(before, {p.name:p.stat().st_mtime_ns for p in self.root.iterdir() if p.is_file()})
        if not success:
            self.assertFalse((work / "matches.json").exists())
            return proc.stderr
        result = json.loads((work / "matches.json").read_text())
        progress = json.loads((work / "progress.json").read_text())
        self.assertEqual(progress["total"], len(names) * (len(names)+1) // 2)
        self.assertEqual(progress["completed"], progress["total"])
        for i, info in enumerate(result["images"]):
            self.assertLessEqual(info["features"], opts["features"])
            raw = (work / f"{i}.png").read_bytes()
            self.assertTrue(raw.startswith(b"\x89PNG"))
            w, h = struct.unpack(">II", raw[16:24])
            self.assertEqual(raw[25], 0)  # PNG 灰度
            self.assertEqual(max(w,h), min(2048, max(info["width"],info["height"])))
        return result

    def test_three_drivers_consistent_feature_ids_and_blank_image(self):
        self.invoke("-c", BUILD)
        result = self.job("run", ["原图.tif","dark.cub","nac.img","flat.tif"])
        self.assertEqual([i["driver"] for i in result["images"]], ["GTiff","ISIS3","PDS","GTiff"])
        self.assertEqual(result["images"][-1]["features"], 0)
        self.assertEqual(len(result["pairs"]), 6)
        coordinate = {}
        observed = []
        for pair in result["pairs"]:
            left,right = pair["left"], pair["right"]
            if right == 3:
                self.assertIsNone(pair["matrix"])
                self.assertTrue(pair["note"])
                self.assertFalse(pair["matches"])
                continue
            self.assertEqual(pair["model"], "affine")
            self.assertAlmostEqual(pair["matrix"][0][2], 13*(right-left), delta=.3)
            self.assertAlmostEqual(pair["matrix"][1][2], 7*(right-left), delta=.3)
            good, rejected = 0, 0
            used = set()
            for i,j,x,y,u,v,ratio,error in pair["matches"]:
                self.assertTrue(0 <= ratio <= 1)
                for scene,k,col,row in [(left,i,x,y),(right,j,u,v)]:
                    self.assertTrue(0 <= k < result["images"][scene]["features"])
                    self.assertTrue(0 <= col <= 511 and 0 <= row <= 383)
                    if scene == 0:
                        self.assertGreater(row, 45)
                    if scene == 1:
                        self.assertGreater(col, 130)
                    self.assertEqual(coordinate.setdefault((scene,k),(col,row)), (col,row))
                    self.assertNotIn((scene,k),used)
                    used.add((scene,k))
                if error is not None and ratio < .78 and error < 2:
                    good += 1
                else:
                    rejected += 1
            self.assertGreater(good,80)
            self.assertGreater(rejected,0)  # 筛选前仍保留低置信与几何粗差候选。
            observed.append(used)
        self.assertGreater(len(observed[0] & observed[1]), 40)

    def test_homography_long_strip_preview_and_invalid_data(self):
        self.invoke("-c", BUILD)
        result = self.job("homography", ["原图.tif","dark.cub","strip.tif","nothing.tif"], "homography")
        pair = result["pairs"][0]
        self.assertEqual(pair["model"], "homography")
        self.assertAlmostEqual(pair["matrix"][0][2],13,delta=.6)
        self.assertAlmostEqual(pair["matrix"][1][2],7,delta=.6)
        self.assertGreater(result["images"][2]["features"],40)
        self.assertEqual(result["images"][3]["features"],0)
        self.assertIn("单波段", self.job("rgb", ["rgb.tif","原图.tif"], success=False))
        self.assertIn("先处理", self.job("bad", ["bad.img","原图.tif"], success=False))

    def test_exact_mutual_neighbours_and_degenerate_geometry(self):
        # 跨 512 行分块的次近邻、并列项与模型退化在同一科学解释器内复核。
        self.invoke("-c", """
import sys,numpy as np
sys.path.insert(0,sys.argv[1])
import control_match as cm
rng=np.random.default_rng(15)
a=rng.integers(0,170,(1025,128)).astype(np.float32)
b=rng.integers(0,170,(331,128)).astype(np.float32)
a[1] = a[1024] = b[0]
b[1] = b[0]
x,y,r=cm.mutual(a,b)
d=np.sum(a*a,axis=1)[:,None]+np.sum(b*b,axis=1)[None,:]-2*(a@b.T)
left=np.argmin(d,axis=1)
right=np.argmin(d,axis=0)
i=np.flatnonzero(right[left] == np.arange(len(a)))
j=left[i]
second=np.minimum(np.partition(d,1,axis=1)[i,1],np.partition(d,1,axis=0)[1,j])
ratio=np.sqrt(np.divide(d[i,j],second,out=np.ones_like(second),where=second>0))
order=np.argsort(ratio,kind="stable")
np.testing.assert_array_equal(x,i[order])
np.testing.assert_array_equal(y,j[order])
np.testing.assert_allclose(r,ratio[order])
for model in ("affine","homography"):
    p=np.column_stack((np.arange(20),np.arange(20))).astype(float)
    mat,err,note=cm.geometry(p,p+8,np.full(20,.1),model,3)
    assert mat is None and np.isnan(err).all() and note
    a=rng.uniform(10,500,(100,2))
    b=a+[18.,-4.]
    b[90:]+=55
    mat,err,note=cm.geometry(a,b,np.full(100,.4),model,2)
    assert mat and err[:90].max()<.001 and err[90:].min()>50 and not note
""",str(SCRIPT.parent))

    def test_reduced_images_recover_original_centres_and_offsets(self):
        self.invoke("-c", """
import sys, numpy as np, cv2 as cv
sys.path.insert(0,sys.argv[1])
import control_match as cm
from osgeo import gdal
gdal.UseExceptions()
cv.setNumThreads(1)
rng=np.random.default_rng(34)
image=cv.GaussianBlur(rng.normal(size=(1502,754)).astype(np.float32),(0,0),2.4)
cm.MAX_LEVEL_PIXELS=150000
features=[]
for i in range(2):
    data=np.roll(image,(9*i,12*i),axis=(0,1))
    ds=gdal.GetDriverByName("MEM").Create("",754,1502,1,gdal.GDT_Float32)
    ds.GetRasterBand(1).WriteArray(data)
    level, factor=cm.read_level(ds)
    assert factor==3
    xy, desc=cm.detect(level, factor, 700)
    features.append((xy,desc))
    if i==0:
        xy1,_=cm.detect(level, 1, 700)
        np.testing.assert_allclose(xy,(xy1+.5)*3-.5)
pair=cm.match(features,0,1,"affine",2)
assert pair["matrix"] is not None and len(pair["matches"])>100
np.testing.assert_allclose(np.array(pair["matrix"])[:2,2],[12,9],atol=.2)
""",str(SCRIPT.parent))


if __name__ == "__main__":
    unittest.main()
