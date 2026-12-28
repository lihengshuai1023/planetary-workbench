import base64
import copy
import importlib.util
import io
import http.client
import json
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

from planetary_workbench.domain import MOON_CRS, ValidationError,validate_region
from planetary_workbench.shapefiles import import_shape,inspect
from planetary_workbench.store import TaskStore

AVAILABLE=all(importlib.util.find_spec(name) for name in ('shapefile','pyproj'))
WKT='GEOGCS["GCS_Moon_2000",DATUM["D_Moon_2000",SPHEROID["Moon_2000",1737400,0]],PRIMEM["Reference_Meridian",0],UNIT["Degree",0.0174532925199433]]'
TRIANGLE=[[10,-85],[20,-85],[15,-80],[10,-85]]


def fixture(polygons=None,wkt=WKT):
    import shapefile
    streams={ext:io.BytesIO() for ext in ('shp','shx','dbf')}
    with shapefile.Writer(**streams,shapeType=shapefile.POLYGON,encoding='utf-8') as writer:
        writer.field('NAME','C',size=40)
        for i,parts in enumerate(polygons or [[TRIANGLE]]):writer.poly(parts);writer.record(f'区域 {i+1}')
    data={f'area.{ext}':stream.getvalue() for ext,stream in streams.items()}
    data['area.prj']=wkt.encode();data['area.cpg']=b'UTF-8'
    return [{'name':name,'data':base64.b64encode(body).decode()} for name,body in data.items()]


def mutate(files,suffix,change):
    result=copy.deepcopy(files)
    for item in result:
        if item['name'].endswith(suffix):item['data']=base64.b64encode(change(base64.b64decode(item['data']))).decode()
    return result


@unittest.skipUnless(AVAILABLE,'SHP 可选依赖尚未安装')
class ShapefileTests(unittest.TestCase):
    def test_preview_selects_one_of_many_without_discarding_others(self):
        files=fixture([[TRIANGLE],[[[30,-85],[40,-85],[35,-80],[30,-85]]]])
        preview=inspect(files)
        self.assertEqual(len(preview['features']),2);self.assertTrue(preview['features'][0]['eligible'])
        self.assertEqual(preview['features'][0]['attributes']['NAME'],'区域 1')
        region=import_shape(files,1,MOON_CRS)
        self.assertEqual(region['bounds']['west'],30)
        self.assertEqual(region['source'],'import_shapefile_explicit_crs')
        self.assertEqual(region['import_provenance']['feature_index'],1)
        self.assertEqual(region['import_provenance']['prj_wkt'],WKT)

    def test_zip_and_loose_components_produce_same_geometry(self):
        files=fixture();stream=io.BytesIO()
        with zipfile.ZipFile(stream,'w',zipfile.ZIP_DEFLATED) as archive:
            for item in files:archive.writestr(item['name'],base64.b64decode(item['data']))
        zipped=[{'name':'area.zip','data':base64.b64encode(stream.getvalue()).decode()}]
        self.assertEqual(import_shape(zipped,0,MOON_CRS)['geometry'],import_shape(files,0,MOON_CRS)['geometry'])

    def test_bad_attributes_and_geometry_do_not_hide_valid_neighbours(self):
        crossed=[[0,1],[1,0],[0,0],[1,1],[0,1]]
        last=[[30,-85],[40,-85],[35,-80],[30,-85]]
        files=fixture([[TRIANGLE],[crossed],[last]])
        def corrupt_first(data):
            raw=bytearray(data)
            raw[struct.unpack_from("<H",raw,8)[0]+1]=255
            return bytes(raw)
        files=mutate(files,".dbf",corrupt_first)
        preview=inspect(files)["features"]
        self.assertEqual([row["eligible"] for row in preview],[False,False,True])
        self.assertIn("CPG",preview[0]["reason"])
        self.assertIn("自相交",preview[1]["reason"])
        for index in (0,1):
            with self.assertRaises(ValidationError):
                import_shape(files,index,MOON_CRS)
        result=import_shape(files,2,MOON_CRS)
        self.assertEqual(result["bounds"]["west"],30)
        self.assertEqual(result["import_provenance"]["attributes"]["NAME"],"区域 3")
        self.assertEqual(result["import_provenance"]["feature_index"],2)

    def test_chinese_code_pages_and_byte_order_mark(self):
        for cpg,encoding in [("UTF-8","utf-8"),("CP936","gbk"),("windows-936","gbk"),("GB18030","gb18030")]:
            with self.subTest(cpg=cpg):
                label="南极·西部"
                files=mutate(fixture(),".cpg",lambda _:("\ufeff"+cpg+"\r\n").encode())
                files=mutate(files,".dbf",lambda data:data.replace("区域 1".encode().ljust(40),label.encode(encoding).ljust(40)))
                self.assertEqual(inspect(files)["features"][0]["attributes"]["NAME"],label)
                result=import_shape(files,0,MOON_CRS)
                self.assertEqual(validate_region(result)["import_provenance"]["attributes"]["NAME"],label)

    def test_different_zip_directories_and_inconsistent_record_width_rejected(self):
        stream=io.BytesIO()
        with zipfile.ZipFile(stream,'w') as archive:
            for item in fixture():
                parent="A/" if item["name"].endswith(".shp") else "a/"
                archive.writestr(parent+item["name"],base64.b64decode(item["data"]))
        zipped=[{"name":"区域.zip","data":base64.b64encode(stream.getvalue()).decode()}]
        with self.assertRaisesRegex(ValidationError,"同目录"):
            inspect(zipped)
        with self.assertRaisesRegex(ValidationError,"字段宽度"):
            inspect(mutate(fixture(),".dbf",lambda data:data[:10]+struct.pack("<H",40)+data[12:]))

    def test_360_coordinates_are_normalized_with_source_preserved(self):
        files=fixture([[[[340,-85],[350,-85],[345,-80],[340,-85]]]])
        self.assertEqual(inspect(files)["features"][0]["longitude_range_end"],360)
        region=import_shape(files,0,MOON_CRS|{'longitude_range':[0,360]})
        self.assertEqual(region['geometry']['coordinates'][0][0],[-20,-85])
        self.assertEqual(region['source_coordinate_system']['longitude_range'],[0,360])

    def test_missing_mismatched_duplicate_and_bad_base64_components_fail(self):
        files=fixture()
        cases=[files[:-2],files+[files[0]]]
        changed=copy.deepcopy(files);changed[0]['name']='other.shp';cases.append(changed)
        changed=copy.deepcopy(files);changed[0]['data']='not base64';cases.append(changed)
        for data in cases:
            with self.subTest(data=str(data)[:20]),self.assertRaises(ValidationError):inspect(data)

    def test_earth_wrong_radius_unknown_body_and_projected_crs_are_rejected(self):
        from pyproj import CRS
        definitions=['invalid WKT',CRS.from_epsg(4326).to_wkt(),WKT.replace('1737400','1738000'),WKT.replace('Moon','Unknown'),CRS.from_proj4('+proj=stere +lat_0=-90 +lon_0=0 +R=1737400 +units=m').to_wkt()]
        for wkt in definitions:
            with self.subTest(wkt=wkt[:30]),self.assertRaises(ValidationError):inspect(fixture(wkt=wkt))

    def test_axis_units_and_meridian_are_checked(self):
        for wkt in [WKT.replace('Reference_Meridian",0','Reference_Meridian",10'),WKT.replace('Degree",0.0174532925199433','radian",1')]:
            with self.assertRaises(ValidationError):inspect(fixture(wkt=wkt))

    def test_invalid_shapefile_ring_orientation_is_not_silently_repaired(self):
        files=fixture([[TRIANGLE,[[12,-84],[13,-84],[12.5,-83],[12,-84]]]])
        self.assertFalse(inspect(files)['features'][0]['eligible'])
        with self.assertRaises(ValidationError):import_shape(files,0,MOON_CRS)

    def test_bad_indices_and_missing_explicit_coordinate_confirmation_are_rejected(self):
        for index,crs in [(True,MOON_CRS),(-1,MOON_CRS),(1,MOON_CRS),(0,None),(0,{'body':'Earth'})]:
            with self.assertRaises(ValidationError):import_shape(fixture(),index,crs)

    def test_binary_record_and_index_corruption_rejected_before_reader_allocation(self):
        for suffix,change in [('.shx',lambda b:b[:100]+b'\x00'*8),('.shp',lambda b:b[:148]+struct.pack('<i',2**30)+b[152:]),('.dbf',lambda b:b[:4]+struct.pack('<I',100000000)+b[8:])]:
            with self.subTest(suffix=suffix),self.assertRaises(ValidationError):inspect(mutate(fixture(),suffix,change))

    def test_zip_traversal_and_bomb_sizes_rejected_without_extraction(self):
        for name,body in [('../area.shp',b'bad'),('area.shp',b'0'*(2*1024**2+1))]:
            stream=io.BytesIO()
            with zipfile.ZipFile(stream,'w',zipfile.ZIP_DEFLATED) as archive:archive.writestr(name,body)
            with self.assertRaises(ValidationError):inspect([{'name':'area.zip','data':base64.b64encode(stream.getvalue()).decode()}])

    def test_domain_and_history_preserve_provenance_and_track_edits(self):
        region=import_shape(fixture(),0,MOON_CRS)
        draft={'kind':'polygon','vertices':region['geometry']['coordinates'][0][:-1],
               'source':region['source'],'source_coordinate_system':region['source_coordinate_system'],'import_provenance':region['import_provenance']}
        self.assertFalse(validate_region(draft)['import_provenance']['geometry_edited'])
        with tempfile.TemporaryDirectory() as scratch:
            store=TaskStore(scratch);task=store.create_task({'name':'SHP task'})
            saved=store.update_task(task['id'],{'revision':1,'task':{'name':'SHP task'},'region':draft})
            self.assertEqual(store.get_task(task['id'])['region']['import_provenance'],region['import_provenance'])
            draft['vertices'][0][0]=11
            edited=validate_region(draft)
            self.assertTrue(edited['import_provenance']['geometry_edited'])
            self.assertEqual(store.history(task['id'])[0]['region']['geometry'],saved['region']['geometry'])

    def test_malformed_provenance_is_rejected(self):
        region=import_shape(fixture(),0,MOON_CRS)
        draft={'kind':'polygon','vertices':region['geometry']['coordinates'][0][:-1],'source':region['source'],'import_provenance':region['import_provenance']|{'feature_index':'bad'}}
        with self.assertRaises(ValidationError):validate_region(draft)

    def test_authenticated_api_preview_import_and_task_save_round_trip(self):
        from planetary_workbench.service import WorkbenchService
        from planetary_workbench.server import LocalServer
        with tempfile.TemporaryDirectory() as scratch:
            server=LocalServer(WorkbenchService(scratch));server.start()
            def request(path,payload,method='POST',auth=True):
                connection=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
                try:
                    headers={'Content-Type':'application/json'}
                    if auth:headers['Authorization']='Bearer '+server.token
                    connection.request(method,path,json.dumps(payload),headers)
                    response=connection.getresponse();return response.status,json.loads(response.read())
                finally:connection.close()
            try:
                files=fixture()
                self.assertEqual(request('/api/regions/shapefile/inspect',{'files':files},auth=False)[0],401)
                self.assertEqual(request('/api/regions/shapefile/inspect',{'files':files,'path':'/etc/passwd'})[0],400)
                self.assertEqual(request('/api/regions/shapefile/inspect',{'files':files})[0],200)
                code,region=request('/api/regions/shapefile/import',{'files':files,'feature_index':0,'coordinate_system':MOON_CRS})
                self.assertEqual(code,200)
                code,task=request('/api/tasks',{'name':'SHP 接口'})
                self.assertEqual(code,201)
                draft={'kind':'polygon','vertices':region['geometry']['coordinates'][0][:-1],'source':region['source'],'source_coordinate_system':region['source_coordinate_system'],'import_provenance':region['import_provenance']}
                code,saved=request('/api/tasks/'+task['id'],{'revision':1,'task':{'name':'SHP 接口'},'region':draft},'PUT')
                self.assertEqual(code,200);self.assertEqual(saved['region']['import_provenance'],region['import_provenance'])
            finally:server.shutdown();server.server_close()


if __name__=='__main__':unittest.main()
