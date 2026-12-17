import base64
import copy
import importlib.util
import io
import json
import math
import unittest
import zipfile

from planetary_workbench.complex_regions import complex_region
from planetary_workbench.domain import MOON_CRS,MOON_PROJECTED_INPUT,ValidationError,validate_region
from planetary_workbench.importers import import_geojson
from planetary_workbench.region_export import export_region
from planetary_workbench.shapefiles import inspect,import_shape
from test_shapefiles import AVAILABLE,fixture
from test_projected_regions import polar_crs

READY=AVAILABLE and importlib.util.find_spec('shapely') is not None
OUTER=[[10,-85],[20,-85],[20,-80],[10,-80],[10,-85]]
HOLE=[[12,-84],[13,-84],[13,-83],[12,-83],[12,-84]]
OTHER=[[25,-85],[28,-85],[28,-82],[25,-82],[25,-85]]


@unittest.skipUnless(READY,'复杂区域需要 Shapely')
class ComplexRegionTests(unittest.TestCase):
    def document(self):return {'type':'MultiPolygon','coordinates':[[OUTER,HOLE],[OTHER]]}

    def test_geojson_preserves_all_parts_and_holes_without_mutating_source(self):
        source=self.document();before=copy.deepcopy(source);region=import_geojson(source,MOON_CRS)
        self.assertEqual(region['kind'],'multipolygon');self.assertEqual(region['geometry']['coordinates'],source['coordinates'])
        self.assertEqual(region['bounds'],dict(west=10,east=28,south=-85,north=-80));self.assertEqual(source,before)
        draft={'kind':'multipolygon','parts':[{'vertices':OUTER[:-1],'holes':[HOLE[:-1]]},{'vertices':OTHER[:-1],'holes':[]}]}
        self.assertEqual(validate_region(draft)['geometry'],region['geometry'])

    def test_single_polygon_holes_and_360_normalization(self):
        geometry={'type':'Polygon','coordinates':[[[x+330,y] for x,y in ring] for ring in [OUTER,HOLE]]}
        result=import_geojson(geometry,MOON_CRS|{'longitude_range':[0,360]})
        self.assertEqual(result['geometry']['coordinates'][0][0],[-20,-85])
        self.assertEqual(len(result['geometry']['coordinates']),2)

    def test_overlaps_outside_holes_and_touching_or_self_crossing_rings_fail(self):
        cases=[{'kind':'multipolygon','parts':[{'vertices':OUTER},{'vertices':OUTER}]},
               {'kind':'polygon','vertices':OUTER,'holes':[OTHER]},
               {'kind':'polygon','vertices':OUTER,'holes':[[[10,-84],[11,-84],[11,-83],[10,-83],[10,-84]]]},
               {'kind':'polygon','vertices':OUTER,'holes':[[[12,-84],[13,-83],[12,-83],[13,-84],[12,-84]]]}]
        for case in cases:
            with self.subTest(case=case),self.assertRaises(ValidationError):validate_region(case)

    def test_shapefile_all_parts_holes_and_export_round_trip(self):
        files=fixture([[list(reversed(OUTER)),HOLE,list(reversed(OTHER))]])
        self.assertTrue(inspect(files)['features'][0]['eligible'])
        region=import_shape(files,0,MOON_CRS)
        self.assertEqual(region['kind'],'multipolygon')
        self.assertEqual([len(rings) for rings in region['geometry']['coordinates']],[2,1])
        task={'id':'test-id','name':'完整区域','revision':1,'region':region}
        document=json.loads(export_region(task,'json'));back=import_geojson(document,MOON_CRS)
        self.assertEqual(back['geometry'],region['geometry'])
        with zipfile.ZipFile(io.BytesIO(export_region(task,'shp'))) as archive:
            files=[{'name':name,'data':base64.b64encode(archive.read(name)).decode()} for name in archive.namelist()]
        second=import_shape(files,0,MOON_CRS)
        from shapely.geometry import shape
        self.assertTrue(shape(second['geometry']).equals(shape(region['geometry'])))

    def test_wrong_shapefile_ring_direction_is_not_repaired_or_reinterpreted(self):
        files=fixture([[OUTER,HOLE]])
        self.assertFalse(inspect(files)['features'][0]['eligible'])
        with self.assertRaises(ValidationError):import_shape(files,0,MOON_CRS)

    def test_nested_island_in_hole_preserved_as_separate_polygon(self):
        outer=[[0,0],[10,0],[10,10],[0,10],[0,0]]
        hole=[[1,1],[9,1],[9,9],[1,9],[1,1]]
        island=[[3,3],[4,3],[4,4],[3,4],[3,3]]
        region=import_shape(fixture([[outer[::-1],hole,island[::-1]]]),0,MOON_CRS)
        self.assertEqual(region['geometry']['type'],'MultiPolygon')
        self.assertEqual([len(rings) for rings in region['geometry']['coordinates']],[2,1])

    def test_projected_multi_ring_conversion_aggregates_provenance(self):
        crs=polar_crs();outer=[[10000,100000],[20000,100000],[20000,110000],[10000,110000],[10000,100000]]
        hole=[[12000,102000],[14000,102000],[14000,104000],[12000,104000],[12000,102000]]
        other=[[30000,100000],[31000,100000],[31000,101000],[30000,101000],[30000,100000]]
        result=import_shape(fixture([[outer[::-1],hole,other[::-1]]],crs.to_wkt()),0,MOON_PROJECTED_INPUT)
        self.assertEqual([len(rings) for rings in result['geometry']['coordinates']],[2,1])
        record=result['import_provenance']['conversion'];self.assertEqual(record['input_vertices'],12)
        count=sum(len(ring)-1 for poly in result['geometry']['coordinates'] for ring in poly)
        self.assertEqual(record['output_vertices'],count)

    def test_zero_length_shapefile_closures_are_recorded_without_simplification(self):
        ring=OUTER[::-1];ring=ring+[ring[-1]]
        result=import_shape(fixture([[ring]]),0,MOON_CRS)
        self.assertEqual(result['import_provenance']['normalization']['removed_zero_length_vertices'],1)
        self.assertEqual(len(result['geometry']['coordinates'][0]),5)

    def test_global_vertex_and_ring_limits_and_seam_rejection(self):
        ring=[[math.cos(i*2*math.pi/1100),math.sin(i*2*math.pi/1100)] for i in range(1100)]
        with self.assertRaises(ValidationError):complex_region([{'vertices':ring},{'vertices':[[x+10,y] for x,y in ring]}])
        with self.assertRaises(ValidationError):complex_region([{'vertices':OUTER}]*33)
        with self.assertRaises(ValidationError):complex_region([{'vertices':[[170,0],[-170,0],[170,1]]}])

    def test_513_unclosed_vertices_use_extended_topology_path(self):
        ring=[[math.cos(i*2*math.pi/513),math.sin(i*2*math.pi/513)] for i in range(513)]
        region=validate_region({'kind':'polygon','vertices':ring})
        self.assertEqual(len(region['geometry']['coordinates'][0]),514)


if __name__=='__main__':unittest.main()
