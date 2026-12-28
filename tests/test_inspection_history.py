"""Isolated damage in a task's planar history must not mask its DEM checks."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase

from planetary_workbench import planar_check, result_review
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ValidationError
from test_height_presentation import fixture


class InspectionHistory(TestCase):
    def setUp(self):
        root=TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.book,check=fixture(Path(root.name),dict(n=20,orbits=1,comparison_only=True))
        self.views=NS(books=NS(get=lambda *_:check))
        self.layer="image/product"
        self.book.layers[self.layer]=dict(self.book.layers["final/product"],id=self.layer,step="image",
            step_title="DOM",kind="mosaic",type="image")
        self.book.steps["image"]=dict(id="image",kind="mosaic")
        self.book.layer=self.book.layers.__getitem__
        self.basis=planar_check._basis(self.book,self.layer)

    def add(self,name,*,damage=None):
        report=dict(schema=planar_check.SCHEMA,basis=self.basis,evidence="tune",created="2026-12-28",source=name,
                    purpose="tune",stats=dict(n=4,total=4,radial={"rmse":1.2}))
        ident=fingerprint(report)
        header=dict(id=ident,run=self.book.rid,layer=self.layer,n=4,total=4,kind="tune",created=report["created"],
                    evidence="tune",rmse=1.2)
        if damage=="body":
            report["stats"]["radial"]["rmse"]=0
        if damage=="id":
            header["id"]=self.healthy
        with planar_check._connect(self.book,True) as db:
            db.execute("INSERT INTO reports VALUES(?,?,?,?,?)",(ident,name,fingerprint(self.basis),
                       "{" if damage=="header" else json.dumps(header),json.dumps(report)))
        return ident

    def test_bad_newest_report_or_header_does_not_hide_healthy_rows(self):
        self.healthy=self.add("good")
        invalid=self.add("wrong digest",damage="body")
        self.add("malformed header",damage="header")
        self.add("wrong pointer",damage="id")
        binary=self.add("invalid text")
        with planar_check._connect(self.book,True) as db:
            db.execute("UPDATE reports SET header=CAST(X'FF' AS TEXT) WHERE id=?",(binary,))
        path=self.book.path.parent/"horizontal.sqlite"
        before=path.read_bytes()
        for steps in ({"final","image"},None):
            q=result_review.quality(self.views,self.book,steps)
            self.assertEqual(len(q["vertical"]),1)
            self.assertEqual([r["id"] for r in q["planar"]],[self.healthy])
            if steps is None:
                self.assertEqual(q["unavailable_planar"],[dict(step="image",label="DOM",count=4)])
            else:
                self.assertEqual(q["incomplete"],["image"])
        self.assertEqual([r["id"] for r in planar_check.history(self.book)],[invalid,self.healthy])
        with self.assertRaises(ValidationError):
            planar_check.get(self.book,self.layer,invalid)
        self.assertEqual(before,path.read_bytes())

    def test_unreadable_index_marks_only_image_without_guessing_count(self):
        (self.book.path.parent/"horizontal.sqlite").write_bytes(b"broken database"*100)
        details=result_review.quality(self.views,self.book)
        self.assertEqual(details["unavailable_planar"],[dict(step="image",label="DOM",count=None)])
        self.assertEqual(len(details["vertical"]),1)
        self.assertEqual(details["planar"],[])
        self.assertEqual(result_review.quality(self.views,self.book,{"final"})["incomplete"],[])
