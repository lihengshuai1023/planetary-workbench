import base64
import copy
import io
import json
import unittest
import zipfile
from unittest.mock import patch

from planetary_workbench.domain import MOON_CRS,ValidationError,rectangle,polygon
from planetary_workbench.importers import import_geojson
from planetary_workbench.region_export import export_region
from planetary_workbench.shapefiles import import_shape,inspect
from test_shapefiles import AVAILABLE


class RegionExportTests(unittest.TestCase):
    def task(self,region=None):
        return {'id':'00000000-0000-0000-0000-000000000000','name':'月球导出测试'*20,'revision':3,
                'region':region or rectangle(dict(west=10,east=20,south=-85,north=-80))}

    def test_json_round_trip_explicit_moon_and_task_revision(self):
        task=self.task();before=copy.deepcopy(task)
        document=json.loads(export_region(task,'json'))
        self.assertEqual(document['properties']['coordinate_system'],MOON_CRS)
        self.assertEqual(document['properties']['revision'],3)
        result=import_geojson(document,MOON_CRS)
        self.assertEqual(result['bounds'],task['region']['bounds'])
        self.assertEqual(result['geometry'],task['region']['geometry'])
        self.assertEqual(task,before)

    def test_json_retains_source_record_without_claiming_earth_geojson(self):
        task=self.task(polygon([[10,-85],[20,-85],[15,-80]]))
        task['region']['import_provenance']={'source':'retained test provenance'}
        document=json.loads(export_region(task,'json'))
        self.assertEqual(document['properties']['import_provenance'],task['region']['import_provenance'])
        self.assertIn('不是默认 WGS84',document['notice'])

    def test_missing_region_unroundtrippable_world_and_unknown_format_fail(self):
        for task,kind in [(self.task()|{'region':None},'json'),(self.task(rectangle(dict(west=-180,east=180,south=-90,north=90))),'shp'),(self.task(),'unknown')]:
            with self.assertRaises(ValidationError):export_region(task,kind)

    def test_json_export_does_not_need_optional_shapefile_dependencies(self):
        with patch('planetary_workbench.region_export.dependencies',side_effect=ValidationError('missing')):
            self.assertTrue(export_region(self.task(),'json'))
            with self.assertRaises(ValidationError):export_region(self.task(),'shp')

    @unittest.skipUnless(AVAILABLE,'SHP 可选依赖尚未安装')
    def test_shapefile_zip_round_trip_components_encoding_and_coordinates(self):
        task=self.task();payload=export_region(task,'shp')
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertEqual(set(archive.namelist()),{'moon-region.'+ext for ext in ('shp','shx','dbf','prj','cpg')})
            self.assertIsNone(archive.testzip())
            files=[{'name':name,'data':base64.b64encode(archive.read(name)).decode()} for name in archive.namelist()]
        preview=inspect(files)
        self.assertTrue(preview['features'][0]['eligible'])
        self.assertEqual(preview['features'][0]['attributes']['REVISION'],'3')
        imported=import_shape(files,0,MOON_CRS)
        self.assertEqual(imported['bounds'],task['region']['bounds'])
        self.assertEqual({tuple(p) for p in imported['geometry']['coordinates'][0]},
                         {tuple(p) for p in task['region']['geometry']['coordinates'][0]})


if __name__=='__main__':unittest.main()
