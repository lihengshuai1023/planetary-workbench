"""Geodetic gradients, sparse Schur algebra, weights, camera-version handoff."""
from pathlib import Path
from types import SimpleNamespace
import math
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import joint_diagnostics as jd,joint_model,production_cameras as pc
from planetary_workbench.height_solution import parameters,verify_adjustment,evidence
from planetary_workbench.domain import ValidationError
from planetary_workbench.production import digest
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import fingerprint

try:
    import numpy as np
    from planetary_workbench import height_solver as ls,height_surface as surface
except ImportError:
    np=None


class Binding(unittest.TestCase):
    def test_reject_ambiguous_frames_weights_and_support(self):
        with self.assertRaisesRegex(ValidationError,"框架"):
            parameters({})
        for c in (dict(sigma_px=0),dict(neighbors=4),dict(neighbors=7,min_points=9),
                  dict(radius_m=float("nan")),dict(apply="unknown"),dict(omit_roots=1),
                  dict(seed="corrected"),dict(motion="range_only")):
            with self.assertRaises(ValidationError):
                parameters(dict(c,frame_confirmed=True))
        options=parameters(dict(frame_confirmed=True))
        self.assertEqual(options["apply"],"constrained")
        self.assertEqual((options["motion"],options["seed"]),("xyz","rays"))
        reduced=parameters(dict(frame_confirmed=True,motion="transverse",seed="shape"))
        self.assertEqual((reduced["motion"],reduced["seed"]),("transverse","shape"))
        with self.assertRaisesRegex(ValidationError,"扭转"):
            joint_model.options(dict(twist=True,height=options),4)
        m=dict(area=dict(radius_m=1737400),frame="MOON_ME",region_hash=fingerprint({}))
        with self.assertRaisesRegex(ValidationError,"范围"):
            evidence(m,{},None,options)
        with self.assertRaisesRegex(ValidationError,"控制轨道"):
            evidence(m,dict(summary={"control":dict(orbits=1,points=700)}),{},options)
        for frame,r in [("MOON_ME",1737.4),("unverified",1737400)]:
            with self.assertRaisesRegex(ValidationError,"基准球"):
                evidence(dict(m,frame=frame,area=dict(radius_m=r)),{},None,options)

    def test_adjustment_identity_rotation_and_scale(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp).resolve()/"corrected-0.adjust"
            def write(content):
                path.write_text(content)
                return dict(sha256=digest(path),attrs=attrs(path.stat()),translation_m=[1,2,3])
            for content in ("1 2 3 1 0 0 0","1 2 3 1 0 0 0 0 0 1"):
                ref=write(content)
                pc.check(path,ref)
                self.assertEqual(path,verify_adjustment(path,dict(adjustment=ref)))
            for content in ("1 2 3 1 0 0 0 0 0 2","1 2 3 0 0 0 1","1 2 4 1 0 0 0","nan 2 3 1 0 0 0","2"):
                with self.assertRaises(ValidationError):
                    pc.check(path,write(content))
            with self.assertRaisesRegex(ValidationError,"变化"):
                verify_adjustment(path,dict(adjustment=ref))

    def test_duplicate_or_mixed_corrections(self):
        s=dict(correction="asp_translation")
        ctx=SimpleNamespace(opts={},plan=dict(camera_solution=dict(updated=[s,s])))
        self.assertTrue(pc.active(ctx))
        ctx.opts["bundle"]=True
        with self.assertRaises(ValidationError):
            pc.active(ctx)
        ctx.opts={}
        ctx.plan["camera_solution"]["updated"][0]=dict(correction="embedded_jigsaw")
        with self.assertRaises(ValidationError):
            pc.active(ctx)

    def test_start_at_two_poles_and_local_projection_without_holding_xy(self):
        for mode,xyz in [("north",(18300.,24234.,1737400.)),("south",(-30000.,-400.,-1737300.)),
                         ("local",(-1737000.,-400.,2000.))]:
            r=math.hypot(*xyz)
            a=[17.,24.,*xyz]
            info,project=jd.projection([a],mode)
            self.assertLess(math.dist(xyz,jd.unproject(info,project(a),r)),1e-7)
            # The anchor has shift zero. Move the other intersection to it.
            x,y=project(a)
            raw={("k",1):a,("k",3):a,("check",1):None}
            group=dict(ids=[1,3],tracks={"k":[1,3]})
            maps={("k",1):(x,y),("k",3):(x+48,y-50)}
            offsets={1:(0.,0.),3:(-48.,50.)}
            ans=jd.shape_seeds(group,raw,maps,info,dict(balanced=dict(offsets=offsets)))
            self.assertEqual(set(ans),{"k"})
            self.assertLess(math.dist(ans["k"],xyz),1e-7)
            offsets.pop(1)
            with self.assertRaisesRegex(ValidationError,"连接"):
                jd.shape_seeds(group,raw,maps,info,dict(balanced=dict(offsets=offsets)))


@unittest.skipIf(np is None,"需 NumPy")
class Solver(unittest.TestCase):
    def test_real_sphere_derivatives_and_seam(self):
        R=surface.R
        for projection,lat,lon in [
                ("+proj=stere +lat_0=-90 +k=1 +lon_0=0",-90.,.5),
                ("+proj=stere +lat_0=90 +k=1 +lon_0=0",88.,-179.98),
                ("+proj=eqc +lat_ts=26 +lon_0=179",27.,-179.98)]:
            proj=projection+" +R=1737400 +units=m"
            u,v=np.radians([lon,lat])
            p=(R+1)*np.array([[np.cos(u)*np.cos(v),np.sin(u)*np.cos(v),np.sin(v)]])
            xy=surface.mapping(p,proj)[0]
            self.assertLess(abs(xy[0,0]),40000.)
            gradient=np.array([[.38,-.53]])
            def plane(points):return (points*gradient).sum(axis=1),gradient
            _,analytic=surface.residual(p,proj,plane)
            numeric=[]
            for axis in np.eye(3):
                a,b=(surface.residual(p+sign*.02*axis,proj,plane)[0] for sign in (1,-1))
                numeric.append((a-b)/.04)
            np.testing.assert_allclose(analytic[0],np.array(numeric).ravel(),atol=1.e-7)

    def test_sparse_anchored_schur_matches_dense_step(self):
        rng=np.random.default_rng(494)
        points=np.array([0,0,0,1,1,2,2,2,2,3,3,4,4,5,5,5,6,6,6])
        scene=np.array([0,2,1,3,1,0,1,2,3,0,2,2,3,3,0,2,0,2,1])
        layout=ls.Layout(points,scene,4,2)
        m,n=len(points),layout.n
        jac=rng.normal(size=(m,2,3))
        vh=rng.normal(size=(n,3))
        r=rng.normal(size=(m,2))
        h=rng.normal(size=n)
        full=np.zeros((2*m+n,3*(n+3)))
        for i,(a,c) in enumerate(zip(points,scene)):
            full[2*i:2*i+2,3*a:3*a+3]=jac[i]
            if c!=2:
                k=n+int(np.where(layout.free==c)[0][0])
                full[2*i:2*i+2,3*k:3*k+3]=-jac[i]
        for i in range(n):
            full[2*m+i,3*i:3*i+3]=vh[i]
        M=full.T@full
        for lam in [0.,.01,10.]:
            x=np.linalg.solve(M+lam*np.diag(M.diagonal()),-full.T@np.r_[r.ravel(),h])
            dc,dp=layout.step(layout.normal(jac,r,vh,h),lam)
            np.testing.assert_allclose(np.r_[dp.ravel(),dc.ravel()],x,rtol=1.e-8,atol=1.e-9)
        rays=rng.normal(size=(m,6))
        rays[:,3:]/=ls.norm(rays[:,3:])[:,None]
        layout.use_transverse(rays)
        normal=layout.normal(jac,r,vh,h)
        d=layout.diagnostics(normal)
        self.assertEqual((d["rank"],d["columns"],d["xyz"]["columns"]),(6,6,9))
        T=np.zeros((3*n+9,3*n+6))
        T[:3*n,:3*n]=np.eye(3*n)
        T[3*n:,3*n:]=layout.basis
        np.testing.assert_allclose(T.T@T,np.eye(T.shape[1]),atol=1.e-10)
        for lam in [0.,.01,10.]:
            x=T@np.linalg.solve(T.T@(M+lam*np.diag(M.diagonal()))@T,-T.T@full.T@np.r_[r.ravel(),h])
            dc,dp=layout.step(normal,lam)
            np.testing.assert_allclose(np.r_[dp.ravel(),dc.ravel()],x,rtol=1.e-8,atol=1.e-9)
            np.testing.assert_allclose((dc*layout.directions[layout.free]).sum(axis=1),0,atol=1.e-12)

    def test_ground_start_retains_anchor_and_detects_over_limit(self):
        p=np.array([surface.R,0.,0.])
        rays=np.array([[surface.R+8e4,0.,0.,-1.,0.,0.],[surface.R+7e4,-8.,-3.,-1.,0.,0.]])
        L=ls.Layout(np.array([0,0]),np.array([0,1]),2,0)
        L.use_transverse(rays)
        opts=parameters(dict(frame_confirmed=True,motion="transverse",seed="shape"))
        fit=[dict(start_xyz=p,id="A")]
        nominal=np.array([p+[70.,5.,6.]])
        start,t=ls.initialization(fit,nominal,rays,L,opts)
        np.testing.assert_allclose(start,[p])
        np.testing.assert_allclose(t,[[0.,0.,0.],[0.,8.,3.]])
        self.assertEqual(nominal[0,1],5.)
        with self.assertRaisesRegex(ValueError,"第 2 景"):
            ls.initialization(fit,nominal,rays,L,dict(opts,camera_limit_m=5.))
        over=ls.displacement_limits(t,start-nominal,dict(opts,camera_limit_m=5.,point_limit_m=40.))
        self.assertEqual([r["kind"] for r in over],["camera","point"])
        note=ls.explain(dict(status="blocked",last_rejection=dict(reason="displacement_limit",iteration=8,violations=over)),
                        dict(fit=fit,params={},labels=["NAC1","NAC2"]))
        self.assertIn("NAC2",note)
        self.assertIn("地物 A",note)
        self.assertNotIn("增加迭代",note)
        self.assertIn("5 米",note)

    def test_covariance_weights(self):
        v=np.array([[3.,.8,-.4],[1.5,1.5,.95]])
        W=ls.whitening(v)
        for i,(a,b,rho) in enumerate(v):
            sigma=np.array([[a*a,a*b*rho],[a*b*rho,b*b]])
            np.testing.assert_allclose(W[i]@sigma@W[i].T,np.eye(2),atol=1.e-12)
        with self.assertRaisesRegex(ValueError,"协方差"):
            ls.whitening(np.array([[1.,1.,1.]]))

    def test_parallel_rays_and_backward_intersection(self):
        rays=np.array([[1.8e6,0,0,-1,0,0],[1.8e6,300,0,-1,0,0]])
        track=np.array([0,0])
        with self.assertRaisesRegex(ValueError,"交会"):
            ls.triangulate(rays,track,1)
        p=np.array([surface.R,0,0])
        rays[:,3:]=p-rays[:,:3]
        rays[:,3:]/=ls.norm(rays[:,3:])[:,None]
        got=ls.triangulate(rays,track,1)[0]
        np.testing.assert_allclose(got[0],p,atol=1.e-5)
        rays[0,3:]*=-1
        self.assertTrue(np.isnan(ls.triangulate(rays,track,1,False)[0]).all())

    def test_local_footprint_rejects_one_track_extrapolation_and_holes(self):
        try:
            import scipy
        except ImportError:
            self.skipTest("局部曲面在科研环境中测试")
        opts=parameters(dict(frame_confirmed=True))
        v=np.arange(-50,51,20)
        x,y=np.meshgrid(v,v)
        spots=np.column_stack([q.ravel() for q in (x,y,4+.12*x+.16*y,x+60,np.ones_like(x),np.full_like(x,2))])
        xy=np.zeros(2)
        result=surface.fit_patch(xy,spots,opts)
        np.testing.assert_allclose(result["beta"],[4,.12,.16],atol=1.e-7)
        self.assertGreater(result["sigma"],opts["floor_m"])
        self.assertEqual(surface.fit_patch(xy,spots[spots[:,0]>0],opts),"exterior")
        self.assertEqual(surface.fit_patch(xy+200,spots,opts),"gap")
        spots[:,3]=1
        self.assertEqual(surface.fit_patch(xy,spots,opts),"one_track")


if __name__=="__main__":unittest.main()
