import copy
import unittest

from planetary_workbench.dem_coverage import boundary_coverage, interpolation_warning
from planetary_workbench.domain import rectangle,MOON_CRS
from planetary_workbench.importers import import_geojson
from test_shapefiles import AVAILABLE,WKT
from test_projected_regions import polar_crs
from test_reference_dem import HEADER


@unittest.skipUnless(AVAILABLE,'覆盖检查需要 PyProj')
class DemCoverageTests(unittest.TestCase):
    def test_geographic_inside_margin_and_nodata_remains_unverified(self):
        region=rectangle(dict(west=10.005,east=10.025,south=-80.015,north=-80.005))
        result=boundary_coverage(region,HEADER)
        self.assertEqual(result['status'],'boundary_samples_inside')
        self.assertAlmostEqual(result['minimum_sampled_margin_pixels'],.5,places=8)
        hint=interpolation_warning(result, HEADER)
        self.assertIn('0.50 格',hint)
        self.assertIn('边缘可能缺值',hint)
        wider=HEADER|dict(geotransform=[9.9,.01,0,-79.9,0,-.01],width=23,height=22)
        self.assertEqual(interpolation_warning(boundary_coverage(region,wider),wider),'')
        self.assertGreater(result['sample_count'],4);self.assertIn('NoData',result['notice'])

    def test_geographic_outside_has_witness_and_never_claims_area_percentage(self):
        result=boundary_coverage(rectangle(dict(west=9,east=10.01,south=-80.01,north=-80.005)),HEADER)
        self.assertEqual(result['status'],'boundary_samples_outside')
        self.assertLess(result['minimum_sampled_margin_pixels'],0);self.assertIn('first_outside',result)
        self.assertNotIn('coverage_percent',result)
        self.assertEqual(interpolation_warning(result,HEADER),'')

    def test_zero_to_360_dem_handles_negative_study_longitudes(self):
        header=HEADER|{'width':360,'height':180,'geotransform':[0,1,0,90,0,-1]}
        result=boundary_coverage(rectangle(dict(west=-20,east=-10,south=-85,north=-80)),header)
        self.assertEqual(result['status'],'boundary_samples_inside')

    def test_prime_meridian_crosses_seam_only_in_the_dem_grid(self):
        region=rectangle(dict(west=-2,east=2,south=-2,north=3))
        header=HEADER|{'width':360,'height':180,'geotransform':[0,1,0,90,0,-1]}
        self.assertEqual(boundary_coverage(region,header)['status'],'boundary_samples_inside')
        self.assertEqual(interpolation_warning(boundary_coverage(region,header),header),'')
        for clipped in ({'width':359},{'height':91}):
            self.assertEqual(boundary_coverage(region,header|clipped)['status'],'boundary_samples_outside')

    def test_projected_curved_edge_outside_is_detected_even_with_corners_inside(self):
        from pyproj import Transformer
        crs=polar_crs();header=HEADER|{'width':3,'height':1,'geotransform':[-140000,100000,0,100000,0,-100000],'wkt':crs.to_wkt()}
        region=rectangle(dict(west=-60,east=60,south=-86,north=-85))
        project=Transformer.from_crs(crs.geodetic_crs,crs,always_xy=True)
        for point in region['geometry']['coordinates'][0]:
            x,y=project.transform(*point);self.assertTrue(-140000<=x<=160000 and 0<=y<=100000)
        result=boundary_coverage(region,header)
        self.assertEqual(result['status'],'boundary_samples_outside')
        self.assertLess(result['first_outside']['row'],0)

    def test_projected_inside_edges_are_adaptively_sampled(self):
        crs=polar_crs();header=HEADER|{'width':400,'height':400,'geotransform':[-200000,1000,0,200000,0,-1000],'wkt':crs.to_wkt()}
        result=boundary_coverage(rectangle(dict(west=-30,east=30,south=-86,north=-85)),header)
        self.assertEqual(result['status'],'boundary_samples_inside')
        self.assertGreater(result['sample_count'],100)
        self.assertLessEqual(result['max_accepted_sample_deviation_pixels'],.05)

    def test_missing_region_invalid_grid_poles_seam_and_budget_are_not_success(self):
        inside=rectangle(dict(west=10.005,east=10.025,south=-80.015,north=-80.005))
        cases=[(None,HEADER,20000),(inside,HEADER|{'geotransform':None},20000),(inside,HEADER,3),
               (rectangle(dict(west=-179,east=179,south=-85,north=-80)),HEADER|{'width':360,'height':180,'geotransform':[-180,1,0,90,0,-1]},20000)]
        for region,header,budget in cases:
            with self.subTest(region=region):self.assertEqual(boundary_coverage(region,header,budget)['status'],'not_checked')


if __name__=='__main__':unittest.main()
