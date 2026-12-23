"""Camera reuse is diagnostic, tune-only and specific to the two footprints."""
import math
import unittest

from planetary_workbench import control_partition as cp, joint_diagnostics as jd, joint_replay as replay
from planetary_workbench.domain import ValidationError


def grid(size=8,left=-5240,top=6904,width=3408):
    return dict(proj="lunar",extent=[left,top-width*size,left+width*size,top],
                resolution_m=size,width=width,height=width)


def split(mode="tune",seed=0):
    return cp.describe(grid(),dict(block=384,stride=4,seed=seed,holdout=mode))


class PartitionTests(unittest.TestCase):
    def test_two_grids_and_point_on_different_sides_of_boundary(self):
        old=split()
        result=cp.rescale(old,grid(3,-5241,6900,9087))
        self.assertEqual(result["options"],dict(block=1024,stride=4,holdout="tune",seed=0))
        self.assertEqual(result["shift_m"],[-3.5,-1.5])
        g=result["grid"]
        self.assertEqual((g["fit"],g["tune"],g["check"]),(58,23,0))
        point=(-2165,6290)
        self.assertEqual(cp.locate(old,point),"tune")
        self.assertEqual(cp.locate(g,point),"fit")
        training=replay.FitLocations(256)
        locations=[(-4021,6231),point]
        self.assertEqual(replay.eligible(locations,[old,g],training,0),"other_group")
        self.assertEqual(replay.eligible(locations,[old,g],training,16),"boundary")
        for target in (grid(5),grid(left=-3500),grid(width=1000),dict(grid(),proj="other")):
            with self.subTest(target=target),self.assertRaises(ValidationError):
                cp.rescale(old,target)

    def test_legacy_split_never_silently_becomes_a_tuning_set(self):
        g=cp.describe(grid(),dict(block=384,stride=4,seed=0))
        self.assertEqual(g["holdout"],"check")
        self.assertEqual(g["tune"],0)
        self.assertEqual(g["check"],23)

    def test_cross_network_region_control_roles_and_final_partition_are_frozen(self):
        old = dict(grid=grid(), region_sha256="with_hole",
                   options=dict(block=384, stride=4, seed=0, holdout="both"))
        self.assertEqual(cp.compatible(old, old)[2], [0, 0])
        shifted = dict(old, grid=grid(3,-5241,6900,9087), options=dict(old["options"], block=1024))
        for target, why in [(shifted, "终检"), (dict(old, previous={"id":"used"}),"重复"),
                             (dict(old,region_sha256="no_hole"),"内环"),
                             (dict(old,options=dict(old["options"],seed=1)),"调参分区")]:
            with self.subTest(why), self.assertRaisesRegex(ValidationError, why):
                cp.compatible(old, target)
        for item in (old, shifted):
            item["options"]["holdout"]="tune"
        self.assertEqual(cp.compatible(old, shifted)[2], [-3.5,-1.5])
        old["options"].pop("holdout")
        with self.assertRaisesRegex(ValidationError, "未留调参"):
            cp.compatible(old,old)

    def test_assignment_in_row_order_for_reserved_tune_and_check(self):
        for seed in range(8):
            g=split("both",seed)
            cells=[cp.role(g,i,j) for j in range(g["rows"]) for i in range(g["cols"])]
            held=[r for r in cells if r!="fit"]
            self.assertEqual(held,["tune" if i%2==0 else "check" for i in range(len(held))])
            self.assertEqual([cells.count(k) for k in ("fit","tune","check")],
                             [g["fit"],g["tune"],g["check"]])

    def test_index_on_negative_boundaries_and_no_check_access(self):
        train=replay.FitLocations(8)
        train.read(b"purpose,stage,valid,lon_deg,lat_deg\ncheck,before,True,do,notread\n"
                   b"fit,adjusted,True,ignored,ignored\nfit,before,True,-4016,6200\n",
                   lambda a,b:(a,b))
        self.assertEqual(train.size,1)
        self.assertTrue(train.near((-4024,6200)))
        self.assertFalse(train.near((-4024.01,6200)))
        self.assertEqual(replay.eligible([(-4200,6100),(-4020,6200)],[split()],train,1),"near_fit")
        self.assertEqual(replay.eligible([(-4200,6100),None],[split()],train,1),"missing_nominal")
        self.assertEqual(cp.locate(split(),(29000,30000)),"outside")


class ReplayTests(unittest.TestCase):
    def test_invalid_rays_and_projection(self):
        for lon,lat,mode in [(0,-90,"south"),(0,90,"north"),(179.5,-30,"local")]:
            origin=dict(lon=lon,lat=lat,radius=jd.RADIUS,mode=mode)
            project=replay.projector(origin)
            ray=(3.,17.,*jd.unproject(origin,(4711,100),jd.RADIUS),1,2,3,4,lon,lat,.03)
            self.assertLess(math.dist(project(ray),(4711,100)),1.e-6)
            self.assertTrue(replay.valid_ray((3,17),ray,.05))
            self.assertFalse(replay.valid_ray((17,3),ray,.05))
            self.assertFalse(replay.valid_ray((3,17),ray,.02))
            self.assertFalse(replay.valid_ray((3,17),ray[:-1]+(math.nan,),.05))
        for purpose in ["fit","check"]:
            with self.subTest(purpose=purpose),self.assertRaises(ValidationError):
                replay.reproject(None,{"point":{"purpose":purpose}},[],[],{},.1,None)

    def test_measurements_stay_distinct_on_reordered_shared_exposures(self):
        origin=dict(lon=0,lat=-90,radius=jd.RADIUS,mode="south")
        def ray(x):
            return (1,2,*jd.unproject(origin,(x,0),jd.RADIUS),5,6,7,8,-4000+x,6200,.01)
        def rays(*xs):
            return {("T",i):ray(x) for i,x in enumerate(xs)}
        # Scene order B,A,C in the new control network.
        cameras={0:dict(sensor="nac",index=1),1:dict(sensor="shadowcam",index=0),
                 2:dict(sensor="nac",index=2)}
        track={"T":dict(purpose="tune",sl={i:(i+1,2) for i in range(3)},edges=[(0,1),(0,2)])}
        shifts=dict(offsets={"0":[-8,0],"1":[0,0],"2":[-3,0]})
        solution=dict(region=None,diagnostics=dict(projection=origin),
                      benchmark=[dict(shift=shifts,balanced=shifts)])
        def evaluate(train):
            return replay.assess(track,cameras,solution,rays(0,10,4),rays(1,4),[split()],
                                 train,lambda x,y:(x,y),16)
        train=replay.FitLocations(2)
        r=evaluate(train)
        self.assertEqual(r["track_status"],{"used":1})
        group=r["screened"]["groups"]["all"]
        self.assertEqual((group["total"],group["complete"],group["points"]),(2,1,1))
        for method,expected in (("before",10),("adjusted",3),("balanced",2)):
            self.assertAlmostEqual(group["common"][method]["rmse"],expected)
        train.add((-3996,6200))
        r=evaluate(train)
        self.assertEqual(r["track_status"],{"near_fit":1})
        self.assertFalse(r["screened"]["groups"])


if __name__=="__main__":
    unittest.main()
