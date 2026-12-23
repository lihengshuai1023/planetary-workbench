"""Source diagnostics must be transparent and independent of scientific masks."""
from pathlib import Path
import os
import tempfile
import unittest

from planetary_workbench import dom_fusion
from planetary_workbench.domain import ValidationError
from test_production_rasters import run_gdal

PREFIX = os.environ.get("PLANETARY_TEST_GDAL_PREFIX")
SCIENCE = Path(__file__).resolve().parents[1] / "planetary_workbench"


class SourceReviewOptions(unittest.TestCase):
    def test_old_options_preserved_and_only_boolean_accepted(self):
        options = dict(mode="dom_fusion", parent_id="f"*32, ortho_ids=["ortho-1"])
        self.assertNotIn("source_review", dom_fusion.settings(dict(options, source_review=False)))
        self.assertTrue(dom_fusion.settings(dict(options, source_review=True))["source_review"])
        with self.assertRaises(ValidationError):
            dom_fusion.settings(dict(options, source_review=1))


CHECK = r"""
import sys
from types import SimpleNamespace
import numpy as np
sys.path.insert(0,sys.argv[1])
import dom_review as dr
import dom_model as model

nac=SimpleNamespace(meta={"sensor":"nac"},stats=dict(median=.5,high=10,low=-10,noise=1.))
sc=SimpleNamespace(meta={"sensor":"shadowcam"})
valid=np.ones((17,27),bool)
z=np.full(valid.shape,-3.25,"f4")
flags=np.zeros_like(z,dtype="u4")
all_pixels=np.s_[:,:]
signal=dr.signal(nac,z,valid,flags,all_pixels)
assert signal[6,6]==3.25  # negative signed radiance is still an observation
assert signal[0,0]<0
valid[2:13,2:13]=False
valid[2:7,2:13]=True
valid[7,2:8]=True
# The centre is usable and exactly 61 of 121 samples contribute.
assert dr.signal(nac,z,valid,flags,all_pixels)[7,7]==3.25
flags[2,2]=model.BLOCKED
assert dr.signal(nac,z,valid,flags,all_pixels)[7,7]<0
flags[:]=0
flags[11,19]=model.BLOCKED
assert dr.signal(nac,z,valid,flags,all_pixels)[11,19]<0
nac.stats["noise"]=20*1.e-6
assert (dr.signal(nac,z,valid,flags,all_pixels)<0).all()

def chip(signal, texture, light):
    m = np.array([signal], "f4")
    return dict(signal=m, texture=np.array([texture],"f4"),
                good=np.ones_like(m,bool), light=np.full(m.shape,light))
a=chip([1,5,4,6,6,6,2,5,3],[1,.1,.24,.2,.2,1,.9,1,.25], 1)
b=chip([4,6,2,-1,3,9,2,8,3],[.3,.7,1,1,1,.15,1,1,.25],2)
c=chip([5,7,2,1,5,-1,4,3,4],[1,.7,.2,1,.7,.3,1,1,.35],2)
b["good"][0,4]=c["good"][0,4]=False
valid=np.ones_like(a["good"])
valid[0,7]=False
selected=np.array([[0,0,0,0,0,1,2,0,0]])
result=dr.review([nac,sc,sc],[a,b,c],selected,valid)
bits,ok=result["source_review"]
np.testing.assert_array_equal(ok,valid)
assert bits[0,7]==0 and bits[0,8]==0
def indices(key):
    return np.flatnonzero(bits&dr.FLAGS[key]).tolist()
assert indices("low_signal")==[0]
assert indices("both_weak")==[2]  # unknown, excluded and missing do not count
assert indices("alternative")==[0,1,5]
assert indices("light_texture")==[1,5]
assert result["alternative_source"][0].tolist()==[[3,2,0,0,0,1,0,0,0]]
# No source or cross-camera evidence may be inferred if only one sensor exists.
a.pop("light")
a["signal"][0,1]=-1
single=dr.review([nac],[a],selected*0,valid)
s=single["source_review"][0]
assert s[0,1]&dr.FLAGS["unknown_signal"] and not single["source_signal"][1][0,1]
assert not (s&(dr.FLAGS["both_weak"]|dr.FLAGS["light_texture"]|dr.FLAGS["alternative"])).any()
assert not single["alternative_source"][1].any()
"""


@unittest.skipUnless(PREFIX,"需要可用的 GDAL 科研环境")
class ReviewDiagnostics(unittest.TestCase):
    def test_signal_ambiguity_competitors_and_manual_masks(self):
        with tempfile.TemporaryDirectory() as root:
            run_gdal(Path(root), PREFIX, CHECK, SCIENCE)
