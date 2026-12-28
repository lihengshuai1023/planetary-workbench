"""跨经度编辑、环极拓扑与区域任务链的离线回归。"""

import json
import importlib.util
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch

from planetary_workbench import online_search
from planetary_workbench.dem_coverage import boundary_coverage
from planetary_workbench.domain import MOON_CRS, MOON_PROJECTED_INPUT, ValidationError, validate_region
from planetary_workbench.importers import import_geojson
from planetary_workbench.production_grid import make_grid
from planetary_workbench.region_export import export_region
from planetary_workbench.search_spatial import review
from planetary_workbench.shapefiles import import_shape, inspect
from planetary_workbench.stereo_windows import ground_points
from planetary_workbench.store import TaskStore
from test_search_batches import Portal, shadowcam_rows
from test_polar_export import encoded
from test_shapefiles import AVAILABLE, fixture

BOX = {"kind":"rectangle", "bounds":dict(west=179,east=-178,south=-1,north=1)}
POLY = {"kind":"polygon", "vertices":[[179,-1],[-178,-1],[-178,1],[179,1]],
        "holes":[[[179.5,-.5],[-179.5,-.5],[-179.5,.5],[179.5,.5]]]}
OUTER = [[-300,-100],[250,-100],[350,220],[-400,220]]
INNER = [[-50,-50],[50,-50],[50,50],[-50,50]]


def polar(pole, *, hole=False):
    return {"kind":"polar_polygon","pole":pole,"parts":[{"vertices":OUTER,"holes":[INNER] if hole else []}]}


def outline(vertices):
    return {"footprint":{"type":"Polygon","coordinates":[vertices+vertices[:1]]}}


@skipUnless(AVAILABLE and importlib.util.find_spec("shapely"), "需要区域依赖")
class MeridianTests(TestCase):
    def test_shp_hole_and_island_use_the_same_continuous_longitudes_as_the_grid(self):
        from shapely.geometry import shape
        for start,end,system in [(179,-179,MOON_CRS),(359,1,MOON_CRS|{"longitude_range":[0,360]})]:
            with self.subTest(start=start):
                outer=[[start,-2],[start,2],[end,2],[end,-2],[start,-2]]
                hole=[[start+.1,-1],[start+.8,-1],[start+.8,1],[start+.1,1],[start+.1,-1]]
                island=[[start+.25,-.4],[start+.25,.4],[start+.55,.4],[start+.55,-.4],[start+.25,-.4]]
                # 破坏顺序以确保按真实包含关系归组，不依赖“外环后紧跟洞”的排列。
                files=fixture([[hole,outer,island]])
                self.assertTrue(inspect(files)["features"][0]["eligible"])
                imported=import_shape(files,0,system)
                expected=import_geojson(dict(type="MultiPolygon",coordinates=[[outer,hole],[island]]),system)
                self.assertEqual(imported["source_coordinate_system"],system)
                self.assertEqual(imported["geometry"],expected["geometry"])
                self.assertEqual(validate_region(imported),imported)
                mask=shape(make_grid(imported,100)["mask"])
                self.assertEqual([len(p.interiors) for p in mask.geoms],[1,0])
                task=dict(name="缝边与洞中岛",id="demo",revision=1,region=imported)
                for restored in (import_geojson(json.loads(export_region(task,"json")),MOON_CRS),
                                 import_shape(encoded({"a.zip":export_region(task,"shp")}),0,MOON_CRS)):
                    self.assertTrue(mask.equals(shape(make_grid(restored,100)["mask"])))
                bad=fixture([[outer,hole[::-1],island]])
                self.assertFalse(inspect(bad)["features"][0]["eligible"])
                with self.assertRaises(ValidationError):
                    import_shape(bad,0,system)

    def test_continuous_grid_has_correct_center_and_no_false_world_segment(self):
        from shapely.geometry import shape
        from pyproj import CRS, Transformer
        for draft in (BOX,POLY):
            r=validate_region(draft)
            self.assertEqual(r["bounds"],BOX["bounds"])
            self.assertTrue(r["wraps"])
            self.assertTrue(shape(r["geometry"]).is_valid)
            self.assertEqual(r,validate_region(r))
            grid=make_grid(r,100)
            self.assertEqual(grid["center_lonlat"],[-179.5,0])
            self.assertLess(grid["width"],920)
            crs=CRS.from_wkt(grid["wkt"])
            project=Transformer.from_crs(crs.geodetic_crs,crs,always_xy=True)
            self.assertAlmostEqual(project.transform(179,1)[0],grid["mask"]["coordinates"][0][0][0][0])
            self.assertTrue(all(179<=lon<=182 for lat,lon in ground_points(r)))
            self.assertEqual(len(grid["mask"]["coordinates"][0]),1+len(draft.get("holes",[])))
            for w in (-180,0):
                from planetary_workbench.region_export import MOON_WKT
                h={"wkt":MOON_WKT,"geotransform":[w,1,0,90,0,-1],"width":360,"height":180}
                self.assertEqual(boundary_coverage(r,h)["status"],"boundary_samples_inside")

    def test_search_expands_two_ranges_and_batches_each_independently(self):
        with tempfile.TemporaryDirectory() as folder:
            store=TaskStore(folder)
            tid=store.create_task({"name":"跨缝"})["id"]
            search=online_search.OnlineSearch(store)
            portal=Portal(shadowcam_rows()[:13],limit=5)
            with patch.object(online_search,"fetch",side_effect=portal):
                result=search.search(tid,{"source":"shadowcam","use_region":True,"region":POLY})
            self.assertFalse(result["truncated"])
            self.assertEqual((result["total_reported"],result["total_loaded"],result["matched"]),(13,13,13))
            self.assertGreater(len(portal.queries),4)
            bounds={tuple(map(float,q["common-geography-pgg_search"].split(","))) for q in portal.queries}
            self.assertEqual(bounds,{(179,180,-1,1),(-180,-178,-1,1)})

    def test_crossing_outline_and_hole_use_same_meridian(self):
        candidates=[outline([[179.8,-.1],[-179.8,-.1],[-179.8,.1],[179.8,.1]]),
                    outline([[-.2,-.1],[.2,-.1],[.2,.1],[-.2,.1]]),
                    outline([[-179.2,.6],[-178.1,.6],[-178.6,.8]])]
        for draft,expected in [(POLY,"disjoint"),(BOX,"intersects")]:
            results,_=review(candidates,validate_region(draft))
            self.assertEqual([item["region_relation"]["status"] for item in results],[expected,"disjoint","intersects"])
        half=outline([[179,-1],[-179.5,-1],[-179.5,1],[179,1]])
        result,_=review([half],validate_region(BOX))
        self.assertAlmostEqual(result[0]["region_relation"]["coverage_percent"],50)

    def test_pole_is_preserved_in_native_mask_and_removed_by_hole(self):
        from shapely.geometry import Point, shape
        for pole,sign in [("north",1),("south",-1)]:
            for hole in (True,False):
                r=validate_region(polar(pole,hole=hole))
                self.assertEqual(r,validate_region(r))
                self.assertTrue(shape(r["geometry"]).is_valid)
                grid=make_grid(r,1)
                self.assertEqual(grid["extent"],[-400,-100,350,220])
                self.assertEqual(grid["mask"]["coordinates"][0][0],OUTER+OUTER[:1])
                self.assertEqual(shape(grid["mask"]).contains(Point(0,0)),not hole)
                if hole:self.assertLess(abs(r["bounds"][pole]),90)
                else:self.assertEqual(r["bounds"][pole],sign*90)
                header={"wkt":grid["wkt"],"geotransform":[-400,1,0,220,0,-1],"width":750,"height":320}
                self.assertEqual(boundary_coverage(r,header)["status"],"boundary_samples_inside")
                items,stats=review([outline([[i,sign*89.9999] for i in (-135,-45,45,135)])],r)
                self.assertEqual(stats["study_edges"],"polar_stereographic_linear_m")
                result=items[0]["region_relation"]
                self.assertEqual(result["status"],"disjoint" if hole else "intersects")
                self.assertEqual(result["coverage_percent"]>0,not hole)

    def test_imported_longitude_winding_in_one_hemisphere(self):
        for sign,pole in ((1,"north"),(-1,"south")):
            vertices=[[lon,sign*89] for lon in (-135,-45,45,135)]
            r=import_geojson(outline(vertices)["footprint"],MOON_CRS)
            self.assertEqual((r["kind"],r["pole"]),("polar_polygon",pole))
            self.assertEqual(r["bounds"][pole],sign*90)
            outer=vertices[::-1] if sign==1 else vertices
            inner=[[lon,sign*89.5] for lon,lat in outer[::-1]]
            files=fixture([[outer+outer[:1],inner+inner[:1]]])
            self.assertTrue(inspect(files)["features"][0]["eligible"])
            imported=import_shape(files,0,MOON_CRS)
            self.assertEqual((imported["kind"],imported["pole"]),("polar_polygon",pole))
            self.assertEqual(len(imported["parts"][0]["holes"]),1)
            self.assertLess(abs(imported["bounds"][pole]),90)
        converted=import_geojson(outline([[179,1],[181,1],[181,2],[179,2]])["footprint"],
                                 MOON_CRS|{"longitude_range":[0,360]})
        self.assertTrue(converted["wraps"])
        self.assertEqual(converted["bounds"]["east"],-179)

    def test_json_and_shp_roundtrip_keep_original_edges_and_reject_tampering(self):
        from shapely.geometry import shape
        for draft in (BOX,POLY,polar("south"),polar("north",hole=True)):
            r=validate_region(draft)
            task={"name":"研究区","id":"demo","revision":1,"region":r}
            obj=json.loads(export_region(task,"json"))
            imported=import_geojson(obj,MOON_CRS)
            for key in ("kind","pole","parts","bounds","geometry"):
                self.assertEqual(imported.get(key),r.get(key))
            obj["properties"]["geometry_sha256"]="0"*64
            with self.assertRaises(ValidationError):import_geojson(obj,MOON_CRS)
            files=encoded({"selection.zip":export_region(task,"shp")})
            self.assertTrue(inspect(files)["features"][0]["eligible"])
            restored=import_shape(files,0,MOON_PROJECTED_INPUT if r.get("pole") else MOON_CRS)
            self.assertEqual(restored["kind"],r["kind"])
            self.assertTrue(shape(make_grid(restored,100)["mask"]).equals(shape(make_grid(r,100)["mask"])))
            self.assertEqual(validate_region(restored),restored)

    def test_external_seam_slices_and_projected_box_use_short_bounds(self):
        from planetary_workbench.meridian_regions import search_bounds
        from shapely.geometry import shape
        original=validate_region(POLY)
        plain=import_geojson(original["geometry"],MOON_CRS)
        self.assertTrue(shape(plain["unwrapped"]).equals(shape(original["unwrapped"])))
        for pole,y in (("south",-10000),("north",10000)):
            box=validate_region({"kind":"polar_rectangle","pole":pole,"extent":[-100,y-100,100,y+100]})
            self.assertGreater(search_bounds(box)["west"],179)
            self.assertLess(search_bounds(box)["east"],-179)

    def test_bad_shapes_not_silently_repaired(self):
        for draft in (
            BOX|{"bounds":BOX["bounds"]|{"west":10,"east":0}},
            POLY|{"vertices":[[179,-1],[-178,1],[179,1],[-178,-1]]},
            polar("north")|{"parts":[{"vertices":[[0,0],[4000000,0],[0,1]]}]},
            polar("south")|{"parts":[{"vertices":OUTER,"holes":[OUTER]}]},
            polar("north")|{"parts":[{"vertices":OUTER},{"vertices":INNER}]},
            {"kind":"polygon","vertices":[[-135,-10],[-45,10],[45,10],[135,-10]]},
        ):
            with self.subTest(draft=draft),self.assertRaises(ValidationError):validate_region(draft)
