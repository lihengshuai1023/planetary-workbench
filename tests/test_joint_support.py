"""Control measurements are observations, not a guarantee for an entire map."""
import base64
import csv
from io import BytesIO,StringIO
import json
import unittest
from unittest.mock import patch

from planetary_workbench import joint_support as support
from planetary_workbench.domain import ConflictError,ValidationError,validate_region
from planetary_workbench.polar_rectangle import lonlat


CAMERAS=[{"product_id":key} for key in "ABCD"]
TOKEN="1"*64


def row(key,start,end=None,cameras="AB",rejected=False,missing=None,purpose="check"):
    xa,ya=start
    xb,yb=end if end is not None else start
    fields=dict(point_id=key,purpose=purpose,scene_a=cameras[0],scene_b=cameras[1],
                sensor="cross",zone="unknown",rejected=rejected,lon_a_deg=xa,lat_a_deg=ya,lon_b_deg=xb,lat_b_deg=yb)
    for method in support.joint_diagnostics.METHODS:
        for direction,value in zip(("dx","dy"),(3.,4.)):
            fields[method+"_"+direction+"_m"]=value if method!=missing else ""
    return fields


def encoded(records):
    f=StringIO()
    out=csv.DictWriter(f,fieldnames=list(records[0]))
    out.writeheader()
    out.writerows(records)
    return f.getvalue().encode("utf-8-sig")


def options(**kw):
    return support.choices(dict(solution_sha256=TOKEN,purpose="check",**kw),TOKEN,len(CAMERAS))


def evaluate(records,area=None,**kw):
    counts=dict(total=sum(r["purpose"]=="check" for r in records),
                complete=sum(r["purpose"]=="check" and all(r[m+"_dx_m"]!="" for m in support.joint_diagnostics.METHODS) for r in records))
    result=support.summarize(encoded(records),CAMERAS,area,options(**kw),counts)
    json.dumps(result,allow_nan=False)
    return result


class Support(unittest.TestCase):
    def test_sample_isolation_oriented_offsets_and_unique_tracks(self):
        records=[row("a",(3,1),(5,2),"BA"),row("a",(5,2),cameras="AC"),
                 row("tune1",(2,1),purpose="tune"),row("fit1",(3,3),purpose="fit"),
                 row("b",(1,1),rejected=True),row("c",(2,2),missing="balanced"),
                 row("d",(3,3),missing="adjusted")]
        r=evaluate(records)
        s=r["summary"]
        self.assertEqual((s["total"],s["used"],s["points"],s["rejected"],s["missing"],s["unknown"]),(5,2,1,1,1,2))
        self.assertEqual(s["adjusted"]["rmse"],5)
        self.assertEqual(s["adjusted"]["bias"],[0.,0.])
        self.assertEqual(r["by_scene"][1]["adjusted"]["bias"],[3,4])
        self.assertIsNone(r["spatial"])
        self.assertEqual(r["markers"][0]["coords"],((5,2),(3,1)))
        self.assertEqual(r["markers"][0]["adjusted"],(-3,-4))
        self.assertEqual(r["by_scene"][3]["used"],0)
        self.assertEqual(evaluate(records,scope="all")["summary"]["used"],3)
        self.assertEqual(evaluate(records,focus=[1,0])["summary"]["used"],1)
        self.assertEqual(evaluate(records,focus=[3])["markers"],[])

    def test_polar_hole_both_endpoints_and_both_poles(self):
        import numpy as np
        from PIL import Image
        for pole in ("north","south"):
            region=validate_region(dict(kind="polar_polygon",pole=pole,parts=[
                dict(vertices=[[-400,-300],[400,-300],[400,300],[-400,300]],
                     holes=[[[-50,-50],[50,-50],[50,50],[-50,50]]])]))
            inside=lonlat(137,136,pole)
            hole=lonlat(8,8,pole)
            q=evaluate([row("a",inside,lonlat(138,135,pole)),row("b",hole),
                        row("c",hole,inside),row("d",inside,lonlat(-137,136,pole))],region)
            s,g=q["summary"],q["spatial"]
            self.assertEqual((s["inside"],s["outside"],s["boundary"],s["straddling"]),(2,1,1,1))
            self.assertEqual(g["tested"],1)
            def mask(name):
                return np.asarray(Image.open(BytesIO(base64.b64decode(g[name]))))[:,:,3]>0
            present,absent=mask("sampled"),mask("untested")
            self.assertEqual(int(np.sum(present|absent)),g["grid"]["cells"])
            self.assertFalse(np.any(present&absent))
            self.assertFalse((present|absent)[tuple(n//2 for n in present.shape)])
            self.assertTrue(g["lines"])
            # Only draw lines shared by two AOI samples. A polar hole may
            # split a grid line into several disjoint visible runs.
            mask_all=present|absent
            for a,b,c,d in g["lines"]:
                if a==c:
                    self.assertTrue(mask_all[b:d,a-1:a+1].all())
                else:
                    self.assertEqual(b,d)
                    self.assertTrue(mask_all[b-1:b+1,a:c].all())
            selected=evaluate(records=[row("a",inside)],area=region,cell=q["markers"][0]["block"])
            encoded_mask=selected["spatial"]["selection"]
            cell=np.asarray(Image.open(BytesIO(base64.b64decode(encoded_mask))))[:,:,3]>0
            self.assertTrue(np.array_equal(present,cell))

    def test_cell_drilldown_keeps_full_counts_and_includes_markers_below_global_limit(self):
        area=validate_region(dict(kind="rectangle",bounds=dict(west=179,east=-178,south=-1,north=1)))
        first=(180.3,.2)
        other=(179.2,.35)
        rows=[row("same",first,cameras="AB"),row("same",first,cameras="BC"),
              row("z",other),row("cross",first,other),row("bad",first,rejected=True)]
        overview=evaluate(rows,area)
        by_track={m["track"]:m["block"] for m in overview["markers"]}
        self.assertIsNone(by_track["cross"])
        data={r["id"]:r for r in overview["spatial"]["metrics"]}
        p=data[by_track["same"]]
        self.assertEqual((p["used"],p["points"],p["edges"],p["scenes"],p["rmse"]),(2,1,2,3,5.))
        self.assertEqual(len(data),overview["spatial"]["cells"])
        self.assertEqual(overview["spatial"]["tested"],2)
        with patch.object(support,"SHOW_LIMIT",1):
            self.assertNotEqual(evaluate(rows,area)["markers"][0]["track"],"z")
            narrow=evaluate(rows,area,cell=by_track["z"])
        self.assertEqual(narrow["summary"],overview["summary"])
        self.assertEqual([v["track"] for v in narrow["markers"]],["z"])
        self.assertEqual(narrow["spatial"]["metrics"],overview["spatial"]["metrics"])
        self.assertTrue(narrow["spatial"]["selection"])
        missing=next(e for e in data.values() if not e["used"])
        self.assertNotIn("rmse",missing)
        self.assertEqual(evaluate(rows,area,cell=missing["id"])["markers"],[])
        with self.assertRaises(ValidationError):
            evaluate(rows,area,cell=255)
        with self.assertRaises(ValidationError):
            evaluate(rows,cell=0)

    def test_longitude_wrap_and_not_mistaking_missing_for_a_sample(self):
        box=validate_region(dict(kind="rectangle",bounds=dict(west=179,east=-178,south=-1,north=1)))
        rows=[row("m",(180.3,.2),(-179.7,.2)),row("n",(0.,.1)),row("x",(178,.2),missing="adjusted")]
        q=evaluate(rows,box)
        self.assertEqual((q["summary"]["inside"],q["summary"]["outside"],q["spatial"]["tested"]),(1,1,1))
        q=evaluate(rows[1:],box)
        self.assertEqual(q["spatial"]["tested"],0)

    def test_refuse_stale_or_impossible_filters_and_changed_records(self):
        with self.assertRaises(ConflictError):support.choices({},"other",4)
        for fields in (dict(cell=True),dict(cell=-1),dict(cell=64,divisions=8),dict(cell=1.5),
                       dict(divisions=0),dict(focus=[0,0]),dict(focus=[-1]),dict(area="current"),
                       dict(area="current",revision=False),dict(focus=[True]),dict(path="not-a-filter")):
            with self.subTest(fields=fields),self.assertRaises(ValidationError):
                options(**fields)
        for invalid in (row("a",(1,2),cameras="AE"),row("b",(1,2),cameras="CC"),row("c",(0,91))):
            with self.assertRaises(ValidationError):evaluate([invalid])
        with self.assertRaises(ValidationError):
            support.summarize(encoded([row("e",(0,0))]),CAMERAS,None,options(),dict(total=2,complete=1))

