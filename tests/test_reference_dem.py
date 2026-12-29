import copy
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from planetary_workbench.domain import ValidationError,validate_task
from planetary_workbench.jobs import snapshot_for,equivalent_snapshot
from planetary_workbench.raster_metadata import assess_header,probe_raster,reference_status
from planetary_workbench.service import WorkbenchService
from planetary_workbench.store import TaskStore
from test_shapefiles import AVAILABLE,WKT

HEADER={'driver':'GTiff','width':3,'height':2,'band_count':1,'bands':[{'index':1,'type':'Float32','unit':'','nodata':-9999,'scale':None,'offset':None}],
        'geotransform':[10,.01,0,-80,0,-.01],'wkt':WKT,'gdal_version':'fixture'}


@unittest.skipUnless(AVAILABLE,'参考 DEM 的 CRS 检查需可选区域依赖')
class ReferenceDemTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.service=WorkbenchService(self.root/'state');self.catalog=self.service.catalog
        self.task=self.service.store.create_task({'name':'参考 DEM','goal':'dom'})
        self.dem=self.root/'dem.tif';self.dem.write_bytes(b'tiny mock raster; not a science image')
        self.image=self.root/'camera.img';self.image.write_bytes(b'file audit fixture')
        for path in (self.dem,self.image):self.catalog.import_path(self.task['id'],str(path))
        self.catalog.select_all(self.task['id'],True)
        self.product=next(p for p in self.catalog.list(self.task['id']) if p['path']==str(self.dem))

    def inspect(self,header=None):
        with patch('planetary_workbench.raster_metadata.probe_raster',return_value=copy.deepcopy(header or HEADER)):
            return self.catalog.inspect_raster(self.task['id'],self.product['id'],'/fixture/prefix')

    def bind(self,declared=True):
        config={'product_id':self.product['id'],'height_units':'m' if declared else 'unknown','height_reference':'sphere_1737400' if declared else 'unknown'}
        current=self.service.store.get_task(self.task['id'])
        return self.service.store.update_task(self.task['id'],{'revision':current['revision'],'task':{'name':'参考 DEM','goal':'dom','reference_dem':config},'region':None})

    def test_only_verified_height_layers_suggest_terrain_after_delivery(self):
        from planetary_workbench.raster_metadata import height_conflict, needs_role_check
        plain = dict(HEADER, workbench_product="")
        old = dict(plain, workbench_role="product")
        height = dict(old, height_reference="sphere_1737400", bands=[dict(HEADER["bands"][0], unit="m")])
        for head in (plain, height, dict(height, workbench_product="dem"),
                     dict(height, workbench_product="reference", workbench_role="interpolation")):
            with self.subTest(head=head):
                self.assertTrue(assess_header(head)["candidate"])
        for head in (old, dict(old, bands=height["bands"]), dict(old, height_reference="sphere_1737400"),
                     dict(height, workbench_role="count"), dict(height, workbench_product="mosaic"),
                     dict(height, workbench_product="dem", workbench_role="issue_bits"),
                     dict(old, workbench_role="gap_id"), dict(old, workbench_product="ortho")):
            with self.subTest(head=head):
                check = assess_header(head)
                self.assertFalse(check["candidate"])
                self.assertEqual([c["id"] for c in check["checks"] if c["status"]=="blocked"], ["terrain_kind"])
                self.assertTrue(assess_header(head, terrain=False)["candidate"])
        cached = dict(plain, file_version="before-role")
        self.assertTrue(needs_role_check(cached))
        self.assertIn("重新检查", height_conflict(cached))
        for head in (plain, dict(cached, workbench_role=""), dict(cached, workbench_product="dem"),
                     dict(cached, height_reference="sphere_1737400")):
            self.assertFalse(needs_role_check(head))
            self.assertIsNone(height_conflict(head))

    def test_header_check_binds_reference_and_dom_does_not_generate_new_dem(self):
        product=self.inspect();self.assertTrue(product['metadata']['raster_metadata']['candidate'])
        task=self.bind();plan=self.service.workflow(task['id'])
        ids=[n['id'] for n in plan['nodes']]
        self.assertIn('external_dem',ids);self.assertIn('external_dom',ids)
        self.assertNotIn('stereo',ids);self.assertNotIn('dem',ids)
        self.assertEqual(plan['selected_inputs'],1)
        self.assertTrue(plan['reference_dem']['metadata_ready']);self.assertFalse(plan['runnable'])

    def test_remove_task_link_only_and_protect_bound_dem(self):
        self.inspect()
        self.bind()
        tid=self.task["id"]
        other=self.service.store.create_task({"name":"其他"})["id"]
        self.catalog.import_path(other,str(self.image))
        image=self.catalog.list(other)[0]["id"]
        with self.assertRaisesRegex(ValidationError, "绑定"):
            self.catalog.unlink(tid,[image,self.product["id"]])
        with self.assertRaisesRegex(ValidationError, "未移除"):
            self.catalog.unlink(tid,[image,"missing"])
        self.assertEqual(len(self.catalog.list(tid)),2)
        self.assertEqual(self.catalog.unlink(tid,[image]),dict(removed=1))
        self.assertEqual([p["id"] for p in self.catalog.list(tid)],[self.product["id"]])
        self.assertEqual(self.catalog.detail(other,image)["path"],str(self.image))
        self.assertTrue(self.image.is_file())
        self.catalog.import_path(tid,str(self.image))
        self.assertEqual(len(self.catalog.list(tid)),2)

    def test_height_declaration_is_required_even_for_metre_band_unit(self):
        header=copy.deepcopy(HEADER);header['bands'][0]['unit']='m';self.inspect(header)
        self.bind(False);report=self.service.workflow(self.task['id'])['reference_dem']
        self.assertFalse(report['metadata_ready']);self.assertTrue(any('高程' in s for s in report['blockers']))

    def test_earth_multiband_invalid_grid_scale_and_complex_types_fail(self):
        from pyproj import CRS
        cases=[HEADER|{'wkt':CRS.from_epsg(4326).to_wkt()},HEADER|{'band_count':3},HEADER|{'geotransform':None},HEADER|{'geotransform':[0,1,1,0,0,-1]}]
        for kind in ('CFloat32','RGB'):
            h=copy.deepcopy(HEADER);h['bands'][0]['type']=kind;cases.append(h)
        h=copy.deepcopy(HEADER);h['bands'][0]['scale']=2;cases.append(h)
        for h in cases:
            with self.subTest(header=h):self.assertFalse(assess_header(h)['candidate'])

    def test_changed_dem_blocks_use_and_reimport_discards_old_header(self):
        self.inspect();self.bind();self.dem.write_bytes(b'changed input')
        self.assertFalse(self.service.workflow(self.task['id'])['reference_dem']['metadata_ready'])
        self.catalog.import_path(self.task['id'],str(self.dem))
        self.assertNotIn('raster_metadata',self.catalog.detail(self.task['id'],self.product['id'])['metadata'])
        self.assertTrue(any('尚未读取' in s for s in self.service.workflow(self.task['id'])['reference_dem']['blockers']))

    def replace_preserving_size_and_time(self):
        before=self.dem.stat()
        other=self.root/'other.tif'
        other.write_bytes(b'x'*before.st_size)
        os.utime(other,ns=(before.st_atime_ns,before.st_mtime_ns))
        other.replace(self.dem)
        self.assertEqual((self.dem.stat().st_size,self.dem.stat().st_mtime_ns),(before.st_size,before.st_mtime_ns))

    def test_replaced_raster_cannot_reuse_a_checked_header_after_restart(self):
        from planetary_workbench.filechecks import inspect_reference
        before=self.inspect()
        task=self.bind()
        tid=task['id']
        self.assertTrue(reference_status(task,before)['metadata_ready'])
        inputs=snapshot_for(task,self.catalog.references(tid))
        self.assertEqual(inputs,snapshot_for(task,self.catalog.list(tid)))
        frozen=next(p for p in inputs['inputs'] if p['id']==before['id'])
        self.replace_preserving_size_and_time()
        reopened=WorkbenchService(self.root/'state').catalog
        after=reopened.detail(tid,before['id'])
        self.assertFalse(reference_status(task,after)['metadata_ready'])
        self.assertEqual(inspect_reference(frozen)['status'],'changed')
        self.assertEqual(reopened.check(tid,[before['id']])['results'][0]['status'],'changed')
        self.assertEqual(reopened.import_path(tid,str(self.dem))['updated'],1)
        after=reopened.detail(tid,before['id'])
        self.assertNotIn('raster_metadata',after['metadata'])
        self.assertTrue(after['selected'])
        self.assertNotEqual(self.inspect()['metadata']['raster_metadata']['file_version'],
                            before['metadata']['raster_metadata']['file_version'])

    def test_replacement_during_first_header_probe_does_not_publish_stale_header(self):
        def swap(*args,**kwargs):
            self.replace_preserving_size_and_time()
            return copy.deepcopy(HEADER)
        tid,key=self.task['id'],self.product['id']
        with patch('planetary_workbench.raster_metadata.probe_raster',side_effect=swap):
            with self.assertRaisesRegex(ValidationError,'发生变化'):
                self.catalog.inspect_raster(tid,key,'/prefix')
        self.assertNotIn('raster_metadata',self.catalog.detail(tid,key)['metadata'])

    def test_failed_probe_or_concurrent_change_preserves_original_index(self):
        before=self.catalog.detail(self.task['id'],self.product['id'])
        with patch('planetary_workbench.raster_metadata.probe_raster',side_effect=ValidationError('unavailable')),self.assertRaises(ValidationError):
            self.catalog.inspect_raster(self.task['id'],self.product['id'],'/fixture')
        after=self.catalog.detail(self.task['id'],self.product['id'])
        issue=after['metadata'].pop('raster_failure')
        self.assertFalse(issue['read_error'])
        self.assertEqual(issue['detail'],'unavailable')
        self.assertEqual(before,after)
        def change(*args,**kwargs):self.dem.write_bytes(b'concurrent new input');return HEADER
        with patch('planetary_workbench.raster_metadata.probe_raster',side_effect=change),self.assertRaises(ValidationError):
            self.catalog.inspect_raster(self.task['id'],self.product['id'],'/fixture')
        self.assertEqual(self.catalog.detail(self.task['id'],self.product['id'])['metadata']['raster_failure'],issue)

    def test_concurrent_replacement_cannot_persist_old_header_failure(self):
        from planetary_workbench.raster_metadata import RasterReadError
        task,key=self.task['id'],self.product['id']
        def replace(*args,**kwargs):
            self.dem.write_bytes(b'newly replaced')
            raise RasterReadError("previous file")
        with patch('planetary_workbench.raster_metadata.probe_raster',side_effect=replace),self.assertRaisesRegex(ValidationError,"发生变化"):
            self.catalog.inspect_raster(task,key,'/fixture')
        item=self.catalog.detail(task,key)
        self.assertNotIn('raster_failure',item['metadata'])
        self.assertEqual(item['availability'],'changed')
        self.catalog.import_path(task,str(self.dem))
        self.assertIn('raster_metadata',self.inspect()['metadata'])

    def test_unavailable_checker_does_not_clear_prior_read_failure(self):
        from planetary_workbench.raster_metadata import RasterReadError
        task,key=self.task['id'],self.product['id']
        for issue in (RasterReadError("invalid TIFF"),ValidationError("missing GDAL")):
            with patch('planetary_workbench.raster_metadata.probe_raster',side_effect=issue),self.assertRaises(ValidationError):
                self.catalog.inspect_raster(task,key,'/fixture')
        failure=self.catalog.detail(task,key)['metadata']['raster_failure']
        self.assertTrue(failure['read_error'] and failure['check_incomplete'])
        self.assertNotIn('raster_failure',self.inspect()['metadata'])

    def test_reference_ownership_history_clear_and_legacy_update_preservation(self):
        self.inspect();bound=self.bind();ref=bound['reference_dem']
        updated=self.service.store.update_task(bound['id'],{'revision':bound['revision'],'task':{'name':'legacy update'},'region':None})
        self.assertEqual(updated['reference_dem'],ref)
        self.assertEqual(self.service.store.history(bound['id'])[1]['reference_dem'],ref)
        invalid=ref|{'product_id':'not-this-task'}
        with self.assertRaises(ValidationError):self.service.store.update_task(updated['id'],{'revision':updated['revision'],'task':{'name':'bad','reference_dem':invalid},'region':None})
        cleared=self.service.store.update_task(updated['id'],{'revision':updated['revision'],'task':{'name':'clear','reference_dem':None},'region':None})
        self.assertIsNone(cleared['reference_dem'])

    def test_branch_retains_only_unselected_dem_reference_not_photo_selection(self):
        self.inspect();task=self.bind()
        branch=self.service.store.branch(task['id'],task['revision'],'参考地形分支')
        self.assertEqual(branch['reference_dem'],task['reference_dem'])
        products=self.catalog.list(branch['id']);self.assertEqual(len(products),1)
        self.assertEqual(products[0]['id'],self.product['id']);self.assertFalse(products[0]['selected'])

    def test_probe_invocation_is_fixed_readonly_bounded_and_uses_temporary_home(self):
        prefix=self.root/'prefix';(prefix/'bin').mkdir(parents=True);(prefix/'bin/python').write_text('fixture')
        before=dict(os.environ)
        def execute(arguments,**kwargs):
            self.assertIn('-B',arguments);self.assertEqual(arguments[-2:],['--path',str(self.dem)])
            self.assertEqual(kwargs['env']['GDAL_PAM_ENABLED'],'NO');self.assertNotEqual(kwargs['env']['HOME'],os.environ['HOME'])
            kwargs['stdout'].write(json.dumps({'ok':True,'raster':HEADER}).encode());return SimpleNamespace(returncode=0)
        with patch('planetary_workbench.raster_metadata.subprocess.run',side_effect=execute):self.assertEqual(probe_raster(self.dem,prefix),HEADER)
        self.assertEqual(dict(os.environ),before)


class ReferenceMigrationTests(unittest.TestCase):
    def test_schema4_migration_preserves_tasks_and_old_empty_reference_snapshots(self):
        with tempfile.TemporaryDirectory() as scratch:
            path=Path(scratch)/'workbench.sqlite3'
            with closing(sqlite3.connect(path)) as db,db:
                db.execute('CREATE TABLE tasks(id TEXT PRIMARY KEY,name TEXT,goal TEXT,notes TEXT,region TEXT,revision INTEGER,created_at TEXT,updated_at TEXT)')
                db.execute("INSERT INTO tasks VALUES ('old','old','catalog','',NULL,8,'time','time')")
                db.execute('PRAGMA user_version=4')
            store=TaskStore(scratch);task=store.get_task('old')
            self.assertEqual(task['revision'],8);self.assertIsNone(task['reference_dem'])
            current=snapshot_for(task,[]);legacy=copy.deepcopy(current);legacy['task'].pop('reference_dem')
            self.assertTrue(equivalent_snapshot(legacy,current))
            current['task']['reference_dem']={'product_id':'changed'}
            self.assertFalse(equivalent_snapshot(legacy,current))

    def test_invalid_height_configuration_is_rejected(self):
        for value in [{'product_id':'id','height_units':'km','height_reference':'sphere_1737400'},'path',{'product_id':'id'}]:
            with self.assertRaises(ValidationError):validate_task({'name':'x','reference_dem':value})


@unittest.skipUnless(os.environ.get('PLANETARY_TEST_GDAL_PREFIX') and AVAILABLE,'需要显式提供已安装 GDAL 的测试环境')
class RealGdalHeaderTests(unittest.TestCase):
    def test_real_gdal_reads_only_header_and_does_not_create_sidecars(self):
        from planetary_workbench.dependencies import child_environment
        prefix=os.environ['PLANETARY_TEST_GDAL_PREFIX']
        with tempfile.TemporaryDirectory() as scratch:
            path=Path(scratch)/'tiny.tif'
            script='''from osgeo import gdal
import sys
gdal.UseExceptions()
ds=gdal.GetDriverByName('GTiff').Create(sys.argv[1],3,2,1,gdal.GDT_Float32)
ds.SetGeoTransform([10,.01,0,-80,0,-.01])
ds.SetProjection(sys.argv[2])
ds.GetRasterBand(1).SetNoDataValue(-9999)
ds.GetRasterBand(1).SetUnitType("m")
ds.SetMetadataItem("HEIGHT_REFERENCE","sphere_1737400")
ds=None
'''
            env=child_environment(prefix);env.update(HOME=scratch,PYTHONDONTWRITEBYTECODE='1')
            subprocess.run([str(Path(prefix)/'bin/python'),'-B','-c',script,str(path),WKT],env=env,cwd=scratch,check=True,timeout=10)
            before=path.read_bytes();stamp=path.stat().st_mtime_ns
            result=probe_raster(path,prefix)
            self.assertEqual(result['width'],3);self.assertTrue(assess_header(result)['candidate'])
            self.assertEqual(result['bands'][0]['unit'],'m')
            self.assertEqual(result['height_reference'],'sphere_1737400')
            self.assertEqual(before,path.read_bytes());self.assertEqual(stamp,path.stat().st_mtime_ns)
            self.assertEqual(sorted(p.name for p in Path(scratch).iterdir()),['tiny.tif'])
