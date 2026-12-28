"""Exercise direct edges, group reservations and versioned CSV using synthetic scenes."""
import csv
from copy import deepcopy
import io
import unittest

from planetary_workbench import control_connectivity as cc, control_import as ci
from planetary_workbench import control_measurements as cm, control_network as cn
from planetary_workbench.domain import ValidationError
from test_control_measurements import draft,network


def csv_text(rows):
    out=io.StringIO()
    writer=csv.DictWriter(out,fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


class RoundTrip(unittest.TestCase):
    def setUp(self):
        self.net=network(chain=True)[2]
        for i,image in enumerate(self.net["images"]):
            image.update(name=f"view{i}.img",product=f"image{i}",path=f"view{i}.img")
        self.images=self.net["images"]

    def test_reordered_csv_preserves_reference_chain_weights_and_holdouts(self):
        edited=self.net
        for point,purpose in zip(self.net["points"],("check","tune","fit")):
            item=draft(cm.record(edited,point["id"]))
            item.update(purpose=purpose)
            item["measures"][0].update(sigma_x=.4,sigma_y=1.3,rho=-.3)
            edited=cm.revise(edited,item)
        edited["version"]="3"*32
        rows=list(csv.DictReader(io.StringIO(cn._csv(edited).decode("utf-8-sig"))))
        self.assertEqual(len(rows),18)
        rows.reverse()
        schedule,records=ci.parse(csv_text(rows),self.images,"reimported")
        self.assertEqual(schedule["tracks"],dict(fit=4,tune=1,check=1))
        self.assertEqual([(p["left"],p["right"],p["measurements"]) for p in schedule["pairs"]],[(0,1,4),(1,2,4)])
        for code,track in records.items():
            self.assertEqual(track["links"],[[0,1],[1,2]])
            self.assertEqual(track["reference"],0)
            if code in edited["overrides"]:
                m=track["measures"][0]
                self.assertEqual((m["sigma_x"],m["sigma_y"],m["rho"]),(.4,1.3,-.3))
                self.assertEqual(track["purpose"],edited["overrides"][code]["purpose"])
        fresh=deepcopy(self.net)
        fresh.update(pairs=[],points=[])
        restored=cm._overlay(fresh,records)
        self.assertEqual(cc.direct_links(restored),cc.direct_links(edited))
        self.assertEqual(restored["summary"]["measures"],12)

    def test_template_needs_real_coordinates(self):
        rows=[dict(point_id="P001",file=f["name"],image_id=f["id"],
                   sample_1based="",line_1based="",purpose="fit") for f in self.images]
        with self.assertRaisesRegex(ValidationError,"第 2 行.*P001.*实测坐标"):
            ci.parse(csv_text(rows),self.images,None)
        for i,row in enumerate(rows):
            row.update(sample_1based=21+i,line_1based=58+i)
        schedule,records=ci.parse(csv_text(rows),self.images,None)
        self.assertEqual(schedule["rows"],3)
        self.assertEqual(records["P001"]["links"],[[0,1],[0,2]])

    def test_no_silent_edges_from_partial_or_mixed_exports(self):
        rows=list(csv.DictReader(io.StringIO(cn._csv(self.net).decode("utf-8-sig"))))
        for key,val in (("task_id","other"),("run_id","other"),("version","other"),("view_count","22"),
                        ("direct_image_ids",""),("direct_image_ids","1;1"),("direct_image_ids","0"),
                        ("direct_image_ids","9"),("reference_image_id","2")):
            with self.subTest(key=key,value=val),self.assertRaises(ValidationError):
                ci.parse(csv_text([dict(rows[0],**{key:val}),*rows[1:]]),self.images,"new")
        with self.assertRaisesRegex(ValidationError,"view_count"):
            ci.parse(csv_text(rows[1:]),self.images,"new")
        no_links=[{k:v for k,v in row.items() if k!="direct_image_ids"} for row in rows]
        with self.assertRaisesRegex(ValidationError,"direct_image_ids"):
            ci.parse(csv_text(no_links),self.images,"new")

    def test_reordered_images_use_stable_ids_and_keep_measured_edges_only(self):
        images=[self.images[i] for i in (2,0,1)]
        text=cn._csv(self.net).decode("utf-8-sig")
        _,records=ci.parse(text,images,"other")
        for track in records.values():
            self.assertEqual(track["reference"],1)
            self.assertEqual(track["links"],[[0,2],[1,2]])

    def test_legacy_star_and_shared_check_edit_are_independent_of_track_order(self):
        header="point_id,image_id,sample_1based,line_1based,purpose\n"
        fit="F,2,60,4,fit\nF,0,4,80,fit\nF,1,5,5,fit\n"
        first="H1,0,25,25,check\nH1,1,38,38,check\n"
        second="H2,0,25,25,check\nH2,2,46,46,check\n"
        for held in (first+second,second+first):
            _,tracks=ci.parse(header+fit+held,self.images,"imported")
            self.assertEqual(tracks["F"]["links"],[[0,2],[1,2]])
            self.assertEqual(tracks["F"]["reference"],2)
            net=cm._overlay(dict(self.net,points=[],pairs=[]),tracks)
            for key in ("H1","H2"):
                edited=draft(cm.record(net,key))
                edited["measures"][0]["sample"]+=1
                updated=cm.revise(net,edited)
                self.assertEqual(updated["summary"]["reviewed"],{"fit":1,"check":2})
                other=draft(cm.record(updated,"H2" if key=="H1" else "H1"))
                other["measures"][0]["sample"]+=1
                with self.assertRaisesRegex(ValidationError,"已由"):
                    cm.revise(updated,other)
