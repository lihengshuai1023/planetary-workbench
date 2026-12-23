"""Survey controls are distinct from camera links and from validation points."""
from copy import deepcopy
import unittest
from planetary_workbench import control_import,control_measurements as cm,control_reference as ref
from planetary_workbench import control_network,joint_model,height_solution
from planetary_workbench.domain import ValidationError
from test_control_measurements import network,draft,row

try:
    import numpy as np
    from planetary_workbench import height_ground as geo,height_solver as ls
except ImportError:
    np=None


def ground(kind="xyz",code="G1",lon=179.999):
    g=dict(kind=kind,id=code,source="External study 4",frame=ref.FRAME)
    if kind!="height":
        g.update(lon_deg=lon,lat_deg=-86.,sigma_xy_m=.4)
    if kind!="horizontal":
        g.update(height_m=-1432.,sigma_h_m=.8)
    return g


class Records(unittest.TestCase):
    def test_schema_and_duplicate_points_across_check_groups(self):
        d=ground()
        self.assertEqual(ref.normalize(d),d)
        for change in [dict(lon_deg=230),dict(frame=""),dict(height_m=float("nan")),dict(id="=bad"),
                       dict(height_m=1737600),dict(source=""),dict(sigma_xy_m=True),dict(kind="horizontal"),
                       dict(kind="other"),dict(unknown=1)]:
            with self.assertRaises(ValidationError):
                ref.normalize(d|change)
        t={"ground":d,"purpose":"fit"}
        for d2 in [ground(code="G2"),d|dict(lon_deg=90),d|dict(id="g1",source="external STUDY 4")]:
            with self.assertRaisesRegex(ValidationError,"同一地控"):
                ref.verify_unique({"A":t,"B":{"ground":d2,"purpose":"check"}})
        for a,b in [[ground(lon=180),ground(code="G2",lon=-180)],
                    [d|dict(lat_deg=90),ground(code="G2",lon=100)|dict(lat_deg=90)]]:
            with self.assertRaises(ValidationError):
                ref.verify_unique({"A":{"ground":a},"B":{"ground":b}})

    def test_immutable_single_view_no_spurious_edges_and_full_csv_roundtrip(self):
        _,_,net=network()
        for i,v in enumerate(net["images"]):
            v.update(product="img"+str(i),path="/x/"+v["name"])
        single=draft(cm.record(net,None))
        single["measures"]=[row(1,17,55)]
        for k in ["height","horizontal"]:
            with self.assertRaisesRegex(ValidationError,"至少两幅"):
                cm.revise(net,single|dict(ground=ground(k)))
        patched=cm.revise(net,single|dict(ground=ground(),locked=True))
        code=single["track_id"]
        self.assertEqual(patched["summary"]["kept"],net["summary"]["kept"])
        self.assertEqual(patched["summary"]["ground"],{"fit":{"xyz":1}})
        self.assertEqual(cm.record(patched,code)["kind"],"xyz")
        locked=draft(cm.record(patched,code))
        with self.assertRaisesRegex(ValidationError,"锁定"):
            cm.revise(patched,locked|dict(ground=ground(lon=2)))
        key=net["points"][0]["id"]
        hold=draft(cm.record(patched,key))
        held=cm.revise(patched,hold|dict(purpose="check",ground=ground("height","G2")))
        csv=control_network._csv(held).decode("utf-8-sig")
        _,r=control_import.parse(csv,net["images"],"test")
        self.assertEqual(r[code]["ground"],ground())
        self.assertEqual(r[key]["purpose"],"check")
        self.assertEqual(r[key]["ground"],ground("height","G2"))
        self.assertFalse(r[code]["links"])
        with self.assertRaisesRegex(ValidationError,"不一致"):
            control_import.parse(csv.replace("G2","changed",1),net["images"],"test")
        tr=joint_model.tracks(held)
        o=joint_model.options({"height":{"controls":"external","frame_confirmed":True}},3)
        with self.assertRaisesRegex(ValidationError,"外部地控"):
            joint_model.partition(tr,net["images"],joint_model.options({},3))
        group=joint_model.partition(tr,net["images"],o)[0][0]
        req,test=height_solution.group_request(group,tr,dict(options=o))
        self.assertEqual([p["id"] for p in test],[key])
        self.assertNotIn(key,group["tracks"])
        self.assertEqual(group["tracks"][code],[1])
        self.assertEqual(next(p for p in req["fit"] if p["id"]==code)["ground"],ground())
        self.assertIsNone(req["proj"])
        o["height"]["apply"]="unconstrained"
        with self.assertRaisesRegex(ValidationError,"单景"):
            height_solution.group_request(group,tr,dict(options=o))


@unittest.skipIf(np is None,"需要 NumPy")
class Survey(unittest.TestCase):
    def test_spherical_log_map_jacobian_on_both_poles_and_longitude_seam(self):
        for lat in (0.,-90.,90.,89.5):
            d=ground()|dict(lat_deg=lat)
            s=geo.Survey([dict(ground=d)])
            target=geo.xyz(d)
            for delta in [np.zeros(3),np.array([110.,-55.,70.])]:
                pos=(target+delta)[None,:]
                e,J=s.error(pos)
                numeric=np.stack([(s.error(pos+axis*.05)[0]-s.error(pos-axis*.05)[0])/.1
                                  for axis in np.eye(3)],axis=-1)
                np.testing.assert_allclose(J,numeric,atol=1.e-7)
                if not delta.any():np.testing.assert_allclose(e,0.,atol=1.e-8)
        near=geo.xyz(ground(lon=-179.999))
        e=geo.Survey([dict(ground=ground())]).error(near[None,:])[0]
        self.assertGreater(e[0,0],0)
        self.assertLess(e[0,0],6)

    def test_no_accidental_axis_constraint_and_outlier_downweight(self):
        q=geo.xyz(ground())
        Q=q[None,:]
        unit=q/np.linalg.norm(q)
        for k in ["horizontal","height","xyz"]:
            s=geo.Survey([dict(ground=ground(k))])
            normal=[np.zeros((1,3,3)),None,None,np.zeros((1,3))]
            error=s.accumulate(Q,normal,2.,ls.robust)
            self.assertLess(error,1.e-14)
            self.assertEqual(np.linalg.matrix_rank(normal[0][0]),{"height":1,"horizontal":2,"xyz":3}[k])
            if k=="horizontal":
                self.assertLess(s.accumulate(Q+unit*123,None,2.,ls.robust),1.e-12)
            else:
                self.assertAlmostEqual(s.accumulate(Q+unit*80,None,2.,ls.robust),198.,places=6)

    def test_no_information_from_lone_view_in_free_comparison(self):
        layout=ls.Layout(np.array([0,0,1]),np.array([0,1,1]),2,0,[1])
        class Camera:
            def evaluate(self,kind,scene,P,step):
                return np.ones((len(scene),8))
        ctrl=geo.Survey([{},{"ground":ground()}])
        b=ls.Bundle(Camera(),layout,np.zeros((3,2)),np.array([[1.,1.,0.]]*3),
                    geo.NoTerrain(2),dict(huber=2.,ground_huber=2.,height_huber=2.),ctrl)
        P=np.tile(geo.xyz(ground()),(2,1))
        free=b.linearize(P,np.zeros((2,3)),False,.1)
        fixed=b.linearize(P,np.zeros((2,3)),True,.1)
        self.assertAlmostEqual(free[0],2.)
        self.assertAlmostEqual(fixed[0],3.)
        np.testing.assert_array_equal(free[1][2][-1],0.)
        self.assertEqual(np.linalg.matrix_rank(fixed[1][0][1]),3)

