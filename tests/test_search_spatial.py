import copy
import csv
import io
import importlib.util
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import online_search,search_spatial
from planetary_workbench.domain import rectangle
from planetary_workbench.service import WorkbenchService


def box(w,s,e,n):
    return {'type':'Polygon','coordinates':[[[w,s],[e,s],[e,n],[w,n],[w,s]]]}


@unittest.skipUnless(importlib.util.find_spec('shapely'),'轮廓关系检查需要可选 Shapely')
class SpatialTests(unittest.TestCase):
    def test_ordinary_area_holes_latitude_zero_and_unknown(self):
        # 按纬度带独立核对面积。30–60°不应刚好等于0–60°的一半。
        target=box(0,0,4,60)
        target["coordinates"].extend(box(1,10,3,20)["coordinates"])
        source=[box(0,0,4,30),box(0,30,4,60),box(-1,-1,5,62),
                box(1,11,2,12),box(4,30,5,31),None]
        checked,summary=search_spatial.review([dict(footprint=g) for g in source],dict(geometry=target))
        def band(degrees,low,high):
            return 1737400**2*math.radians(degrees)*(math.sin(math.radians(high))-math.sin(math.radians(low)))
        total=band(4,0,60)-band(2,10,20)
        self.assertAlmostEqual(summary["study_area_m2"]/total,1,places=12)
        north=band(4,30,60)/total
        for row,ratio in zip(checked,[1-north,north,1,0,0]):
            rel=row["region_relation"]
            self.assertAlmostEqual(rel["overlap_m2"]/total,ratio,places=12)
            self.assertAlmostEqual(rel["coverage_percent"],ratio*100,places=9)
        self.assertNotIn("coverage_percent",checked[-1]["region_relation"])

    def test_holes_multipart_boundary_and_missing_geometry_remain_distinct(self):
        geometry={'type':'MultiPolygon','coordinates':[
            box(0,0,10,10)['coordinates']+box(3,3,7,7)['coordinates'],
            box(20,0,22,2)['coordinates']]}
        region={'geometry':geometry}
        outlines=[box(1,1,2,2),box(4,4,6,6),box(10,1,11,2),box(20.2,.2,21,1),box(15,1,16,2),None]
        items=[{'id':str(i),'footprint':g} for i,g in enumerate(outlines)];before=copy.deepcopy(items)
        reviewed,summary=search_spatial.review(items,region)
        self.assertEqual([v['region_relation']['status'] for v in reviewed],['intersects','disjoint','touches','intersects','disjoint','not_checked'])
        self.assertEqual(summary['counts'],dict(intersects=2,touches=1,disjoint=2,not_checked=1))
        self.assertEqual(items,before);self.assertEqual(region['geometry'],geometry)
        self.assertTrue(search_spatial.matches(reviewed[2],'intersects'))
        self.assertFalse(search_spatial.matches(reviewed[-1],'intersects'))
        self.assertTrue(search_spatial.matches(reviewed[-1],'all'))
        self.assertNotIn('coverage_percent',summary)

    def test_seam_pole_invalid_topology_and_unclosed_rings_are_not_disjoint(self):
        invalid=[box(170,0,-170,1),box(1,89,2,90),{'type':'Polygon','coordinates':[[[0,0],[2,2],[0,2],[2,0],[0,0]]]},
                 {'type':'Polygon','coordinates':[[[0,0],[1,0],[1,1],[0,1]]]},
                 box(1,1,float('nan'),2)]
        for geometry in invalid:
            with self.subTest(geometry=geometry):
                results,summary=search_spatial.review([{'footprint':geometry}],{'geometry':box(0,0,5,5)})
                self.assertEqual(results[0]['region_relation']['status'],'not_checked')
                self.assertEqual(summary['counts']['disjoint'],0)
        results,_=search_spatial.review([{'footprint':box(0,0,1,1)}],{'geometry':invalid[-1]})
        self.assertEqual(results[0]['region_relation']['status'],'not_checked')

    def test_budget_missing_region_and_missing_dependency_keep_unknown(self):
        items=[{'footprint':box(1,1,2,2)}]
        for options in ({'max_vertices':0},{'max_seconds':0,'clock':iter([0,1]).__next__}):
            result,_=search_spatial.review(items,{'geometry':box(0,0,5,5)},**options)
            self.assertEqual(result[0]['region_relation']['status'],'not_checked')
        result,_=search_spatial.review(items,None)
        self.assertIn('没有保存研究区',result[0]['region_relation']['detail'])
        with patch.dict(sys.modules,{'shapely':None}):result,_=search_spatial.review(items,{'geometry':box(0,0,5,5)})
        self.assertIn('Shapely',result[0]['region_relation']['detail'])

    def test_frozen_geometry_hash_identifies_comparison_region(self):
        _,a=search_spatial.review([],{'geometry':box(0,0,2,2)})
        _,b=search_spatial.review([],{'geometry':box(0,0,3,3)})
        self.assertNotEqual(a['region_geometry_sha256'],b['region_geometry_sha256'])
        self.assertEqual(a['method'],'stored_moon_lonlat_linear_rings_v1')


@unittest.skipUnless(importlib.util.find_spec('shapely'),'轮廓关系检查需要可选 Shapely')
class SavedSpatialTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.service=WorkbenchService(Path(self.tmp.name));self.task=self.service.store.create_task({'name':'spatial search'})
        self.task=self.service.store.update_task(self.task['id'],{'revision':self.task['revision'],'task':{'name':'spatial search','goal':'catalog','notes':''},'region':{'kind':'rectangle','bounds':{'west':0,'south':0,'east':10,'north':10}}})
        self.client=self.service.searches
        self.items=[{'id':'source:'+str(i),'product_id':f'M{i:04d}','footprint':g,'raw_metadata':{'unchanged':True}} for i,g in enumerate([box(1,1,2,2),box(20,1,21,2),None])]

    def create(self):
        with patch.object(online_search,'fetch',return_value=([],'sha')),patch.object(online_search,'normalize',return_value=(copy.deepcopy(self.items),3,3,False)):
            return self.client.search(self.task['id'],{'use_region':True})

    def test_spatial_filter_paging_selection_and_export_do_not_change_each_other(self):
        page=self.create();sid=page['id']
        self.assertEqual(self.client.page(self.task['id'],sid,min_coverage=0)['matched'],2)
        self.assertEqual(self.client.page(self.task['id'],sid,min_coverage=.1)['matched'],1)
        self.client.select(self.task['id'],sid,{'ids':['source:0','source:1'],'selected':True})
        for kind,count in (('all',3),('intersects',1),('disjoint',1),('not_checked',1)):
            filtered=self.client.page(self.task['id'],sid,relation=kind)
            self.assertEqual(filtered['matched'],count);self.assertEqual(filtered['selected_count'],2)
        rows=list(csv.DictReader(io.StringIO(self.client.export(self.task['id'],sid).lstrip('\ufeff'))))
        self.assertEqual([v['region_relation'] for v in rows],['intersects','disjoint'])
        self.assertTrue(rows[0]['region_geometry_sha256'])
        self.assertGreater(float(rows[0]["estimated_study_coverage_percent"]),0)
        self.assertEqual(float(rows[1]["estimated_study_coverage_percent"]),0)
        with self.assertRaises(online_search.ValidationError):self.client.page(self.task['id'],sid,relation='anything')

    def test_review_uses_saved_region_preserves_selection_and_survives_reopen(self):
        page=self.create();sid=page['id']
        self.client.select(self.task['id'],sid,{'ids':['source:0'],'selected':True})
        self.service.store.update_task(self.task['id'],{'revision':self.task['revision'],'task':{'name':'new region','goal':'catalog','notes':''},'region':{'kind':'rectangle','bounds':{'west':20,'south':0,'east':30,'north':10}}})
        with patch.object(online_search,'fetch',side_effect=AssertionError('轮廓检查不能联网')):
            self.client.review_region(self.task['id'],sid)
            restored=online_search.OnlineSearch(self.service.store).page(self.task['id'],sid)
        self.assertEqual(restored['items'][0]['region_relation']['status'],'intersects')
        self.assertEqual(restored['items'][1]['region_relation']['status'],'disjoint')
        self.assertEqual(restored['selected_count'],1)
        self.assertNotEqual(restored['revision'],restored['current_revision'])

    def test_legacy_record_remains_unknown_until_explicit_review(self):
        page=self.create();sid=page['id']
        with self.client.connection() as db:
            document=json.loads(db.execute('SELECT document FROM searches WHERE id=?',(sid,)).fetchone()[0])
            document.pop('spatial_review')
            for item in document['items']:item.pop('region_relation')
            db.execute('UPDATE searches SET document=? WHERE id=?',(json.dumps(document),sid))
        self.assertEqual(self.client.page(self.task['id'],sid,relation='not_checked')['matched'],3)
        self.assertEqual(self.client.page(self.task['id'],sid,min_coverage=0)['matched'],0)
        self.client.review_region(self.task['id'],sid)
        self.assertEqual(self.client.page(self.task['id'],sid,relation='intersects')['matched'],1)
        self.assertEqual(self.client.page(self.task['id'],sid,min_coverage=0)['matched'],2)

    def test_concurrent_selection_is_preserved_and_concurrent_document_changes_are_rejected(self):
        page=self.create();sid=page['id'];original=search_spatial.review
        def select_during_review(*args,**kwargs):
            self.client.select(self.task['id'],sid,{'ids':['source:1'],'selected':True})
            return original(*args,**kwargs)
        with patch.object(search_spatial,'review',side_effect=select_during_review):self.client.review_region(self.task['id'],sid)
        self.assertTrue(self.client.page(self.task['id'],sid)['items'][1]['selected'])
        def change_during_review(*args,**kwargs):
            with self.client.connection() as db:
                document=json.loads(db.execute('SELECT document FROM searches WHERE id=?',(sid,)).fetchone()[0])
                document['response_sha256']='newer-document'
                db.execute('UPDATE searches SET document=? WHERE id=?',(json.dumps(document),sid))
            return original(*args,**kwargs)
        with patch.object(search_spatial,'review',side_effect=change_during_review),self.assertRaises(online_search.ConflictError):self.client.review_region(self.task['id'],sid)
        self.assertEqual(self.client.page(self.task['id'],sid)['response_sha256'],'newer-document')


if __name__=='__main__':unittest.main()
