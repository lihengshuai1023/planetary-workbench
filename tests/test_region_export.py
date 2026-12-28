import base64
import copy
import io
import json
import unittest
import zipfile
from unittest.mock import patch

from planetary_workbench.domain import MOON_CRS,ValidationError,rectangle,polygon,validate_region
from planetary_workbench.importers import import_geojson
from planetary_workbench.region_export import export_region
from planetary_workbench.shapefiles import import_shape,inspect
from test_shapefiles import AVAILABLE,fixture
from test_wide_polar_grid import sector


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
        self.assertEqual(result["kind"],"rectangle")
        self.assertEqual(result['bounds'],task['region']['bounds'])
        self.assertEqual(result['geometry'],task['region']['geometry'])
        self.assertEqual(task,before)

    def test_rectangle_metadata_must_match_without_reclassifying_external_polygons(self):
        feature=json.loads(export_region(self.task(),"json"))
        for changed in ({"pwb_rectangle":dict(feature["properties"]["pwb_rectangle"],west=9)},
                        {"geometry_sha256":"f"*64},{"polar_polygon":{}}):
            with self.subTest(changed=changed),self.assertRaises(ValidationError):
                import_geojson(dict(feature,properties=feature["properties"]|changed),MOON_CRS)
        feature["properties"]["name"]="另存的名称"
        self.assertEqual(import_geojson(feature,MOON_CRS)["kind"],"rectangle")
        del feature["properties"]["pwb_rectangle"]
        self.assertEqual(import_geojson(feature,MOON_CRS)["kind"],"polygon")
        feature["properties"]={"name":"外部属性","pwb_rectangle":False}
        self.assertEqual(import_geojson(feature,MOON_CRS)["kind"],"polygon")

    def test_signed_zero_bounds_survive_browser_number_serialization(self):
        region=rectangle(dict(west=-0.0,east=1,south=4,north=5))
        feature=json.loads(export_region(self.task(region),"json"),parse_float=lambda n:float(n) or 0)
        self.assertEqual(import_geojson(feature,MOON_CRS)["bounds"],region["bounds"])

    @unittest.skipUnless(AVAILABLE,"需要 SHP 依赖")
    def test_small_off_origin_hole_keeps_its_orientation(self):
        x,y,d=179.1,84.1,1.01e-6
        hole=[[x,y],[x+d,y],[x+d,y+d],[x,y+d]]
        region=validate_region(dict(kind="polygon",holes=[hole],vertices=[
            [x-.1,y-.1],[x+.1,y-.1],[x+.1,y+.1],[x-.1,y+.1]]))
        encoded=base64.b64encode(export_region(self.task(region),"shp")).decode()
        restored=import_shape([dict(name="tiny.zip",data=encoded)],0,MOON_CRS)
        self.assertEqual(restored["geometry"]["coordinates"][1],hole+hole[:1])

    @unittest.skipUnless(AVAILABLE,"需要 SHP 依赖")
    def test_ordinary_shp_rejects_mixed_export_files_and_preserves_editable_kind(self):
        def components(region):
            with zipfile.ZipFile(io.BytesIO(export_region(self.task(region),"shp"))) as archive:
                return {name:archive.read(name) for name in archive.namelist()}
        def upload(pieces):
            return [dict(name=k,data=base64.b64encode(v).decode()) for k,v in pieces.items()]
        one=rectangle(dict(west=10,east=11,south=4,north=5))
        two=rectangle(dict(west=110,east=111,south=4,north=5))
        for kind in ("rectangle","polygon"):
            with self.subTest(kind=kind):
                first,second=[components(r if kind=="rectangle" else polygon(r["geometry"]["coordinates"][0])) for r in (one,two)]
                good=upload(first)
                self.assertEqual(import_shape(good,0,MOON_CRS)["kind"],kind)
                with self.assertRaisesRegex(ValidationError,"经度范围"):
                    import_shape(good,0,MOON_CRS|{"longitude_range":[0,360]})
                mixed=upload(first|{"moon-region.dbf":second["moon-region.dbf"]})
                self.assertFalse(inspect(mixed)["features"][0]["eligible"])
                with self.assertRaisesRegex(ValidationError,"摘要"):
                    import_shape(mixed,0,MOON_CRS)
        third_party=fixture([one["geometry"]["coordinates"]])
        self.assertEqual(import_shape(third_party,0,MOON_CRS)["kind"],"polygon")

    def test_json_retains_source_record_without_claiming_earth_geojson(self):
        task=self.task(polygon([[10,-85],[20,-85],[15,-80]]))
        task['region']['import_provenance']={'source':'retained test provenance'}
        document=json.loads(export_region(task,'json'))
        self.assertEqual(document['properties']['import_provenance'],task['region']['import_provenance'])
        self.assertIn('不是默认 WGS84',document['notice'])

    def test_missing_region_unroundtrippable_world_and_unknown_format_fail(self):
        for task,kind in [(self.task()|{'region':None},'json'),(self.task(rectangle(dict(west=-180,east=180,south=-90,north=90))),'shp'),(self.task(),'unknown')]:
            with self.assertRaises(ValidationError):export_region(task,kind)

    def test_wide_geographic_bounds_are_preserved_and_checked(self):
        for sign in (-1,1):
            for west,east in [(-180,15),(-180,180),(-10,-30),(25,-120),(50,20)]:
                with self.subTest(sign=sign,west=west,east=east):
                    original=sector(sign,west,east)
                    item=json.loads(export_region(self.task(original),"json"))
                    restored=import_geojson(item,MOON_CRS)
                    for key in ("kind","bounds","geometry","unwrapped"):
                        self.assertEqual(restored.get(key),original.get(key))
                    self.assertEqual(validate_region(restored),restored)
                    altered=copy.deepcopy(item)
                    altered["properties"]["geometry_sha256"]="0"*64
                    with self.assertRaises(ValidationError):import_geojson(altered,MOON_CRS)
                    if not original.get("wraps"):
                        item["properties"]["wide_rectangle"]["west"]+=1
                        with self.assertRaises(ValidationError):import_geojson(item,MOON_CRS)

    @unittest.skipUnless(AVAILABLE,"SHP 可选依赖尚未安装")
    def test_wide_shp_keeps_long_arc_and_rejects_mismatched_components(self):
        from planetary_workbench.production_grid import make_grid
        from planetary_workbench.shapefiles import _native_region,WRAPPED_RECT,geometry_hash
        from pyproj import CRS
        from planetary_workbench.region_export import MOON_WKT
        previous=None
        for sign in (-1,1):
            for west,east,inner in [(-180,15,90),(-180,180,85),(-10,-30,90),(25,-120,85),(50,20,90)]:
                with self.subTest(sign=sign,west=west,east=east):
                    original=sector(sign,west,east,inner=inner)
                    payload=export_region(self.task(original),"shp")
                    files=[dict(name="high.zip",data=base64.b64encode(payload).decode())]
                    preview=inspect(files)["features"][0]
                    self.assertTrue(preview["eligible"])
                    self.assertEqual(preview["parts"],2 if original.get("wraps") else 1)
                    restored=import_shape(files,0,MOON_CRS)
                    self.assertEqual(restored["bounds"],original["bounds"])
                    self.assertEqual(make_grid(restored,1000)["mask"],make_grid(original,1000)["mask"])
                    self.assertEqual(validate_region(restored),restored)
                    if original.get("wraps"):
                        # 兼容既有连续东经 SHP。用旧版实际环方向和原始摘要核验。
                        rings=[original["unwrapped"]["coordinates"][0][::-1]]
                        attrs=dict(PW_KIND=WRAPPED_RECT,GEOM_SHA=geometry_hash(rings))
                        legacy=_native_region(rings,attrs,CRS.from_wkt(MOON_WKT))
                        self.assertEqual(legacy["geometry"],original["geometry"])
                    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                        parts={name:archive.read(name) for name in archive.namelist()}
                    if previous:
                        mixed=parts|{"moon-region.dbf":previous}
                        files=[dict(name=k,data=base64.b64encode(v).decode()) for k,v in mixed.items()]
                        self.assertFalse(inspect(files)["features"][0]["eligible"])
                        with self.assertRaises(ValidationError):import_shape(files,0,MOON_CRS)
                    previous=parts["moon-region.dbf"]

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
