"""Extrapolation is diagnosed on the accepted original-image controls only."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from planetary_workbench import joint_envelope as je, joint_support, joint_transfer as transfer
from planetary_workbench.domain import ValidationError


class EnvelopeTests(unittest.TestCase):
    def test_singleton_rejected_and_held_out_measurements_do_not_expand_hull(self):
        measures=[[0,1,1],[1,3,4]]
        net=dict(images=[{},{}],overrides={"third":{"status":"tune"}},
                 points=[dict(id=k,measures=measures) for k in ("first","second","third")],
                 pairs=[dict(left=0,right=1,matches=[[0]*6+[k,False] for k in ("first","second","third")])])
        solved=dict(groups=[dict(anchor=0,ids=[0,1])],
                    residuals={(code,i):(i==1 and code=="second",None)
                               for code in ("first","second","third") for i in range(2)})
        self.assertEqual(je.retained(net,solved),[[(1,1)],[(3,4)]])

    def test_line_end_and_lateral_distance_relative_to_native_pixel_centres(self):
        triangle=[(0,0),(4,0),(0,4)]
        rows=je.locate(triangle,{"edge":(1.5,2.5),"lateral":(3,3),"end":(0,6.125)})
        self.assertEqual(rows["edge"],dict(position="within",outside_px=0.,line_gap_px=1.5))
        self.assertEqual(rows["lateral"]["position"],"lateral")
        self.assertAlmostEqual(rows["lateral"]["outside_px"],2**.5)
        self.assertEqual(rows["end"],dict(position="line_end",outside_px=2.125,line_gap_px=2.125))
        self.assertEqual(je.locate(triangle,{}),{})
        for controls in ([],[(1,2)],[(1,1),(2,2),(3,3)]):
            self.assertEqual(je.locate(controls,{"p":(1,1)})["p"]["position"],"unknown")
        with self.assertRaisesRegex(ValidationError,"坐标"):
            je.locate(triangle,{"bad":(float("nan"),0.)})

    def test_reverse_order_shared_track_excluded_point_and_csv_map(self):
        report=dict(screened=dict(groups=dict(all=dict(total=2))),pairs=[])
        track={"one":dict(sl={0:(0.,0.),1:(0.,10.),2:(3.,2.)})}
        row=dict(point="one",purpose="tune",eligibility="used",sensor="cross",
                 a=0,b=1,zone="inside",coords=[(45,-84),(45.01,-84)],
                 before=(2,2),shift=(1,1),balanced=(0,1),adjusted=(0,0))
        report["pairs"].extend([row,dict(row,b=2),dict(row,eligibility="near_fit")])
        triangle=[(0,0),(4,0),(0,4)]
        cameras={0:dict(index=2),1:dict(index=0),2:dict(index=1)}
        je.annotate(report,track,cameras,[triangle,[],triangle])
        self.assertEqual(row["envelope"],"one_beyond")
        self.assertEqual(report["pairs"][1]["envelope"],"no_envelope")
        self.assertNotIn("envelope",report["pairs"][2])
        self.assertEqual(report["envelopes"][0]["tune"],1)
        self.assertEqual(report["screened"]["groups"]["cross_one_beyond"]["complete"],1)
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"tune.csv"
            transfer.export_rows(path,report["pairs"],track,[dict(product=k) for k in "ABC"],lambda:None)
            opts=joint_support.choices(dict(group="cross_one_beyond",purpose="tune",solution_sha256="test"),"test",3)
            data=joint_support.summarize(path.read_bytes(),[dict(product_id=k) for k in "ABC"],None,
                                         opts,dict(total=1,complete=1),replay=True)
            point,=data["markers"]
            self.assertEqual(point["extents"][1]["position"],"line_end")
            self.assertEqual(point["extents"][1]["outside_px"],6.)
        report["pairs"][0]["purpose"]="check"
        with self.assertRaisesRegex(ValidationError,"调参"):
            je.annotate(report,track,cameras,[triangle,[],triangle])

