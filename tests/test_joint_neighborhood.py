"""A fit must be measured on this pair, near the two actual, distinct samples."""
from copy import deepcopy
import csv
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import math
import random
import unittest
from unittest.mock import patch

from planetary_workbench import joint_neighborhood as local, joint_support, joint_transfer
from planetary_workbench.domain import ValidationError


def fixture(radius=5, group="all"):
    # The replay uses scene B first. Source fit indices are A, B, C.
    points = [
        dict(id="fit1", measures=[[0, 3, 4], [1, 9, 10]]),
        dict(id="fit2", measures=[[0, 4, 0], [1, 9, 14]]),
        dict(id="via", measures=[[0, 40, 31], [1, 21, 44], [2, 6, 7]]),
    ]
    return dict(images=["A","B","C"], index=[1,0,2],
                settings=dict(radius=radius,group=group), origin={"run_id":"source"},
                net=dict(images=[dict(width=100,height=90) for _ in range(3)], points=points),
                links={(0,1):["fit2","fit1"], (0,2):["via"], (1,2):["via"]})


def candidate(key, first=(9,10), second=(0,0), used=True):
    return dict(track=key, edge=(0,1), original_pixels=[first,second], used=used,
                adjusted=(3.,4.) if used else None, extents=[dict(position="within")]*2)


class Neighborhood(unittest.TestCase):
    def test_distinct_endpoint_distances_and_same_track_only(self):
        rows = [candidate("t1"), candidate("t2",(21,44),(40,31)),
                candidate("t3",(20,43),(81,80)), candidate("t4",(56,48),(67,35)),
                candidate("t5",used=False)]
        result, report=local.analyze(rows,fixture())
        self.assertEqual([r["nearby"]["group"] for r in result[:4]],list(local.CLASSES))
        first=result[0]["nearby"]
        self.assertEqual(first["scene_px"],[0.,4.])
        self.assertEqual(first["nearest_px"],[4.,4.])
        self.assertEqual((first["track"],first["edge"],first["count"]),("fit2",(0,1),2))
        # "via" has accepted links to C but no actual A-B link.
        self.assertEqual(result[1]["nearby"]["scene_px"],[0.,0.])
        self.assertEqual(result[1]["nearby"]["count"],0)
        self.assertEqual(report["summary"]["all"]["pairs"],4)
        for k in local.CLASSES:
            record=report["summary"][k]
            self.assertEqual((record["pairs"],record["inside_hulls"],record["adjusted"]["rmse"]),(1,1,5))

    def test_no_direct_link_and_no_fit_are_not_zero_distance(self):
        ctx=fixture(group="separate")
        del ctx["links"][0,1]
        rows,stats=local.analyze([candidate("p",(21,44),(40,31)),candidate("q")],ctx)
        self.assertEqual(len(rows),1)
        self.assertIsNone(rows[0]["nearby"]["nearest_px"])
        self.assertEqual(stats["summary"]["all"]["no_link"],2)
        self.assertEqual(stats["summary"]["direct"]["adjusted"],dict(n=0))
        ctx["links"]={}
        data,stats=local.analyze([candidate("p")],ctx)
        self.assertEqual(data,[])
        self.assertEqual(stats["summary"]["empty"]["pairs"],1)
        self.assertEqual(local._scene_distances([],[(0,0)]),[None])

    def test_direct_distances_match_exhaustive_minimax(self):
        rng=random.Random(35)
        def sample():
            return [(rng.random()*500,rng.random()*900) for _ in range(2)]
        refs,queries=[sample() for _ in range(613)], [sample() for _ in range(271)]
        expected=[]
        for q in queries:
            ranked=[tuple(math.dist(q[i],p[i]) for i in range(2)) for p in refs]
            index=min(range(len(refs)),key=lambda i:max(ranked[i]))
            expected.append((sum(max(d)<=128 for d in ranked),index,ranked[index]))
        for actual,wanted in zip(local._paired_distances(refs,queries,128),expected,strict=True):
            self.assertEqual((len(actual[0]),actual[1]),wanted[:2])
            for gap,w in zip(actual[2],wanted[2],strict=True):
                self.assertAlmostEqual(gap,w)
        # Identical maximum gaps break ties by track order.
        best=list(local._paired_distances([[(3,4),(0,5)],[(0,5),(3,4)]],[[(0,0),(0,0)]],5))
        self.assertEqual(best,[([0,1],0,[5.,5.])])

    def test_cannot_use_stale_or_reordered_plan(self):
        ctx=fixture()
        source=dict(id="job",run_id="run",version="v",solution_sha256="sha")
        mapping=[dict(target=i,prior=j,product=ctx["images"][j],original=str(j))
                 for i,j in enumerate(ctx["index"])]
        plan=dict(task_id="task",source=source,source_plan="plan",prior_sha256="net",scene_map=mapping)
        cameras=[dict(product_id=item,index=i,input_sha256=str(i)) for i,item in enumerate(ctx["images"])]
        sol=dict(plan_sha256="plan",network_sha256="net",cameras=cameras,exports={})
        for i,r in enumerate(ctx["net"]["images"]):
            r["sha256"]=str(i)
        with (patch.object(local,"_run"), patch.object(local,"_state"),
              patch.object(local,"_version",return_value=(ctx["net"],"net")),
              patch.object(local.joint_adjustment,"_work"),
              patch.object(local.joint_adjustment,"_read",return_value=(source,sol)),
              patch.object(local.joint_envelope,"verified_fit"),
              patch.object(local.control_connectivity,"direct_links",return_value=({},ctx["links"]))):
            active=local.load(None,dict(plan=plan),ctx["settings"])
            self.assertEqual(active["index"],[1,0,2])
            for key,value in (("source_plan","bad"),("prior_sha256","bad"),
                              ("scene_map",mapping[::-1]),("source",dict(source,solution_sha256="changed"))):
                with self.assertRaises(ValidationError):
                    local.load(None,dict(plan={**plan,key:value}),ctx["settings"])
            changed=deepcopy(mapping)
            changed[0]["original"]="wrong"
            with self.assertRaises(ValidationError):
                local.load(None,dict(plan=dict(plan,scene_map=changed)),ctx["settings"])

    def test_only_tune_checked_before_map_limit_and_cell(self):
        sources=[dict(product_id=i) for i in "BAC"]
        opts=joint_support.choices(dict(solution_sha256="s",purpose="tune"),"s",3)
        with TemporaryDirectory() as temp:
            path=Path(temp)/"tune.csv"
            template=dict(sensor="cross",zone="inside",eligibility="used",a=0,b=1,
                          coords=[(310,-89.),(311,-89.1)],before=(3,4),adjusted=(1,2),
                          shift=(1,1),balanced=(.5,.5))
            tracks={"d":dict(sl={0:(9,10),1:(0,0)}),"s":dict(sl={0:(21,44),1:(40,31)}),
                    "u":dict(sl={0:(52,55),1:(40,31)})}
            items=[dict(template,point=k) for k in tracks]+[dict(template,point="s",eligibility="near_fit")]
            joint_transfer.export_rows(path,items,tracks,[dict(product=s) for s in "BAC"],lambda:None)
            raw=path.read_bytes()
        args=(raw,sources,None,opts,dict(total=3,complete=3))
        with patch.object(joint_support,"SHOW_LIMIT",1):
            info=joint_support.summarize(*args,replay=True,nearby=fixture(group="separate"))
            self.assertEqual(info["summary"]["used"],1)
            self.assertEqual(info["nearby"]["summary"]["all"]["pairs"],3)
            self.assertEqual(info["markers"][0]["track"],"s")
            self.assertEqual(info["markers"][0]["nearby"]["scene_px"],[0.,0.])
            self.assertEqual(joint_support.summarize(*args,replay=True)["summary"]["used"],3)
        for purpose in ("fit","check"):
            with self.assertRaisesRegex(ValidationError,"调参"):
                joint_support.summarize(raw,sources,None,dict(opts,purpose=purpose),{},replay=True,nearby=fixture())
        with self.assertRaises(ValidationError):
            joint_support.summarize(*args,nearby=fixture())

    def test_median_fit_only_no_rejection_and_reversed_sign(self):
        content = ("point_id,purpose,scene_a,scene_b,fit_submitted,rejected,adjusted_dx_m,adjusted_dy_m,adjusted_length_m\n"
                   "fit1,fit,B,A,True,False,3,4,5\n"
                   "fit2,fit,A,B,True,False,-3,-4,5\n"
                   "fit3,fit,A,B,True,False,-12,-5,13\n"
                   "skip1,check,A,B,True,False,0,0,0\n"
                   "skip2,tune,A,B,True,False,0,0,0\n"
                   "skip3,fit,A,B,True,True,0,0,0\n"
                   "skip4,fit,A,B,False,False,0,0,0\n").encode()
        ctx=fixture()
        ctx["net"]["points"].append(dict(id="fit3",measures=[[0,2,1],[1,8,11]]))
        ctx["links"][0,1].append("fit3")
        all_links={(0,1):["fit1","fit2","fit3","skip1","skip2","skip3","skip4"]}
        vectors=local._fit_vectors(content,ctx["images"],all_links)
        self.assertEqual(len(vectors),3)
        rows,_=local.analyze([dict(candidate("p"),adjusted=(-3,-4))], dict(ctx,vectors=vectors))
        info=rows[0]["nearby"]
        self.assertEqual(info["center_m"],(3,4))
        self.assertEqual((info["dispersion_m"],info["departure_m"]),(0,10))
        self.assertTrue(rows[0]["used"])
        self.assertIsNone(local.relative_offset((0,0),[(0,1),(0,2)])["center_m"])
        self.assertIsNone(local.relative_offset(None,[(0,1),(0,2),(0,3)])["departure_m"])
        with self.assertRaises(ValidationError):
            local._fit_vectors(content.replace(b"3,4,5",b"3,4,NaN"),ctx["images"],all_links)

    def test_export_keeps_nonrendered_rows_and_rejects_wrong_scope(self):
        ctx=fixture()
        data=dict(state=dict(result_sha256="sha"),
                  plan=dict(network_sha256="net",prior_sha256="prior",source=dict(solution_sha256="source"),
                            scene_map=[dict(product=v) for v in ["B","A","C"]]),
                  result=dict(projection=dict(mode="north",radius=1737400)))
        opts=joint_support.choices(dict(solution_sha256="s",purpose="tune"),"s",3)
        row=dict(point="p",sensor="cross",zone="inside",eligibility="used",a=0,b=1,
                 coords=[(20,88.),(21,88.1)],before=(0,0),adjusted=(3,4),shift=(9,0),balanced=(1,1))
        ids=("=test","p1","p2")
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"table.csv"
            joint_transfer.export_rows(path,[dict(row,point=k) for k in ids],
                {k:dict(sl={0:(9,10),1:(0,0)}) for k in ids},data["plan"]["scene_map"],lambda:None)
            raw=path.read_bytes()
        args=(raw,[dict(product_id=s) for s in "BAC"],None,opts,dict(total=3,complete=3))
        with patch.object(joint_support,"SHOW_LIMIT",1):
            blob=joint_support.summarize(*args,replay=True,nearby=ctx,export=data)
        items=list(csv.DictReader(io.StringIO(blob.decode("utf-8-sig"))))
        self.assertEqual(len(items),3)
        self.assertTrue(all(None not in r and r["direct_within_radius"]=="2" and
                            r["absolute_accuracy"]=="not_evaluated" and not r["tune_distance_to_center_m"]
                            for r in items))
        self.assertEqual(items[0]["track"],"'=test")
        self.assertEqual(items[1]["sample_b_1based"],"1.0")
        with self.assertRaises(ValidationError):
            joint_support.summarize(*args,replay=True,export=data)

    def test_invalid_radius_group_and_pixels(self):
        for body in (None,{},dict(radius=True,group="all"),dict(radius=0,group="direct"),
                     dict(radius=2,group="fit"),dict(radius=65537,group="empty"),
                     dict(radius=1,group="single",path="X")):
            with self.assertRaises(ValidationError):
                local.options(body)
        for p in ((100,1),(math.inf,3),(0,-.1),(math.nan,2)):
            with self.assertRaises(ValidationError):
                local.analyze([candidate("bad",first=p)],fixture())

