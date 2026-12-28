import math
import unittest

from test_shapefiles import AVAILABLE,WKT,fixture
from planetary_workbench.domain import ValidationError,MOON_CRS,MOON_PROJECTED_INPUT,validate_region
from planetary_workbench.shapefiles import inspect,import_shape


def polar_crs(sign=-1,variant='A',offset=0):
    from pyproj import CRS
    from pyproj.crs import ProjectedCRS
    from pyproj.crs.coordinate_system import Cartesian2DCS
    from pyproj.crs.coordinate_operation import PolarStereographicAConversion,PolarStereographicBConversion
    conversion=(PolarStereographicAConversion(latitude_natural_origin=sign*90,longitude_natural_origin=0,scale_factor_natural_origin=1,false_easting=offset,false_northing=offset)
        if variant=='A' else PolarStereographicBConversion(latitude_standard_parallel=sign*71,longitude_origin=0,false_easting=offset,false_northing=offset))
    return ProjectedCRS(name='Moon polar',conversion=conversion,geodetic_crs=CRS.from_wkt(WKT),cartesian_cs=Cartesian2DCS())


@unittest.skipUnless(AVAILABLE,'SHP 可选依赖尚未安装')
class ProjectedTests(unittest.TestCase):
    def test_north_south_polar_variants_known_sphere_formula_and_false_origins(self):
        for sign in (-1,1):
            for variant in ('A','B'):
                from pyproj import Transformer
                crs=polar_crs(sign,variant,100000)
                projected=[[110000,200000],[111000,200000],[110500,201000],[110000,200000]]
                files=fixture([[projected]],crs.to_wkt())
                self.assertEqual(inspect(files)['input_kind'],'projected')
                result=import_shape(files,0,MOON_PROJECTED_INPUT)
                point=result['geometry']['coordinates'][0][0]
                if variant=='A':
                    expected_lat=sign*(90-math.degrees(2*math.atan(math.hypot(10000,100000)/(2*1737400))))
                    expected_lon=math.degrees(math.atan2(10000,-sign*100000))
                    self.assertAlmostEqual(point[0],expected_lon,places=8);self.assertAlmostEqual(point[1],expected_lat,places=8)
                xy=Transformer.from_crs(crs.geodetic_crs,crs,always_xy=True).transform(*point)
                self.assertLess(math.dist(xy,projected[0]),.001)
                self.assertEqual(result['source_coordinate_system'],MOON_PROJECTED_INPUT)
                record=result['import_provenance']['conversion']
                self.assertLessEqual(record['max_roundtrip_error_m'],.001)
                self.assertLessEqual(record['max_sampled_edge_error_m'],1)

    def test_curved_boundary_is_densified_and_independent_samples_close_to_source_line(self):
        from pyproj import Transformer
        crs=polar_crs();source=[[10000,100000],[50000,100000],[50000,130000],[10000,130000],[10000,100000]]
        region=import_shape(fixture([[source]],crs.to_wkt()),0,MOON_PROJECTED_INPUT)
        ring=region['geometry']['coordinates'][0]
        self.assertGreater(len(ring),5);self.assertLessEqual(len(ring)-1,512)
        forward=Transformer.from_crs(crs.geodetic_crs,crs,always_xy=True)
        # 额外的非采样分数点也必须靠近原文件边界，防止只满足实现自己的采样位置。
        for a,b in zip(ring,ring[1:]):
            for t in (.13,.37,.61,.89):
                xy=forward.transform(*(a[i]+(b[i]-a[i])*t for i in (0,1)))
                distances=[abs(xy[0]-10000),abs(xy[0]-50000),abs(xy[1]-100000),abs(xy[1]-130000)]
                self.assertLess(min(distances),1.05)

    def test_equal_distance_cylindrical_moon_projection(self):
        from pyproj import CRS,Transformer
        from pyproj.crs import ProjectedCRS
        from pyproj.crs.coordinate_operation import EquidistantCylindricalConversion
        crs=ProjectedCRS(name='Moon eqc',conversion=EquidistantCylindricalConversion(),geodetic_crs=CRS.from_wkt(WKT))
        points=[[1000,-1000],[2000,-1000],[2000,-2000],[1000,-1000]]
        region=import_shape(fixture([[points]],crs.to_wkt()),0,MOON_PROJECTED_INPUT)
        first=region['geometry']['coordinates'][0][0]
        self.assertAlmostEqual(first[0],math.degrees(1000/1737400),places=9)
        self.assertAlmostEqual(first[1],math.degrees(-1000/1737400),places=9)

    def test_pole_touch_enclosing_seam_and_nonfinite_coordinates_rejected(self):
        crs=polar_crs()
        cases=[[[0,0],[100,100],[200,100],[0,0]],
               [[-100,-100],[100,-100],[100,100],[-100,100],[-100,-100]],
               [[-100,-100000],[100,-100000],[0,-101000],[-100,-100000]],
               [[float('nan'),100],[200,100],[200,200],[float('nan'),100]]]
        for ring in cases:
            with self.subTest(ring=ring):
                valid=[[10000,100000],[11000,100000],[10500,101000],[10000,100000]]
                files=fixture([[ring],[valid]],crs.to_wkt())
                self.assertEqual([r["eligible"] for r in inspect(files)["features"]],[False,True])
                with self.assertRaises(ValidationError):import_shape(files,0,MOON_PROJECTED_INPUT)
                region=import_shape(files,1,MOON_PROJECTED_INPUT)
                self.assertEqual(validate_region(region)["import_provenance"]["feature_index"],1)

    def test_explicit_projected_confirmation_required_and_unknown_projection_refused(self):
        from pyproj import CRS
        crs=polar_crs();files=fixture([[[[10000,100000],[11000,100000],[10500,101000],[10000,100000]]]],crs.to_wkt())
        with self.assertRaises(ValidationError):import_shape(files,0,MOON_CRS)
        # 带 Moon 名称也不能把非支持的投影自动当作极区立体投影。
        other=crs.to_wkt().replace('Polar Stereographic (variant A)','Mercator (variant A)').replace('9810','9804')
        with self.assertRaises(ValidationError):inspect(fixture(wkt=other))

    def test_vertex_limit_no_silent_decimation_and_provenance_round_trip(self):
        crs=polar_crs()
        large=[[1000,1000],[8000000,1000],[8000000,8000000],[1000,8000000],[1000,1000]]
        with self.assertRaises(ValidationError):import_shape(fixture([[large]],crs.to_wkt()),0,MOON_PROJECTED_INPUT)
        small=[[10000,100000],[11000,100000],[10500,101000],[10000,100000]]
        region=import_shape(fixture([[small]],crs.to_wkt()),0,MOON_PROJECTED_INPUT)
        draft={'kind':'polygon','vertices':region['geometry']['coordinates'][0][:-1],'source':region['source'],
               'source_coordinate_system':region['source_coordinate_system'],'import_provenance':region['import_provenance']}
        self.assertFalse(validate_region(draft)['import_provenance']['geometry_edited'])
        self.assertEqual(validate_region(draft)['import_provenance']['conversion'],region['import_provenance']['conversion'])


if __name__=='__main__':unittest.main()
