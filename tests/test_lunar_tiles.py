import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from planetary_workbench.domain import ValidationError
from planetary_workbench.lunar_tiles import LunarTiles


class Response(io.BytesIO):
    def __init__(self,data,url):super().__init__(data);self.url=url
    def geturl(self):return self.url


class LunarTileTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.manager=LunarTiles(self.root)
        image=Image.new('RGB',(256,256),(30,60,90));stream=io.BytesIO();image.save(stream,format='PNG');image.close();self.body=stream.getvalue()
    def response(self,request,**kwargs):return Response(self.body,request.full_url)

    def test_fixed_grid_definitions_and_pixel_resolution(self):
        self.assertEqual(self.manager.layers['wac']['projection'],'MOON:GEO')
        self.assertAlmostEqual(self.manager.layers['wac']['grids'][0]['resolution'],360/512)
        for pole in ('south','north'):
            self.assertEqual(self.manager.layers[pole+'_nac']['projection'],'MOON:'+pole)
            self.assertAlmostEqual(self.manager.layers[pole+'_nac']['grids'][-1]['resolution'],4.1806411743164)

    def test_download_decode_and_offline_cache_hit(self):
        with patch('planetary_workbench.lunar_tiles.urllib.request.urlopen',side_effect=self.response) as fetch:
            first=self.manager.tile('wac',0,0,0);second=self.manager.tile('wac',0,0,0)
        self.assertEqual(first,second);self.assertEqual(fetch.call_count,1)
        with Image.open(io.BytesIO(first)) as image:self.assertEqual(image.size,(256,256))
        record=json.loads((self.root/'wac/0/0/0.json').read_text());self.assertIn('trek.nasa.gov',record['source_url'])

    def test_concurrent_requests_share_one_fetch_and_bad_cache_is_repaired(self):
        with patch('planetary_workbench.lunar_tiles.urllib.request.urlopen',side_effect=self.response) as fetch:
            with ThreadPoolExecutor(4) as pool:results=list(pool.map(lambda _:self.manager.tile('wac',0,0,0),range(4)))
            self.assertEqual(fetch.call_count,1);self.assertTrue(all(data==results[0] for data in results))
            (self.root/'wac/0/0/0.png').write_bytes(b'corrupt')
            self.manager.tile('wac',0,0,0);self.assertEqual(fetch.call_count,2)

    def test_nac_nodata_is_transparent_and_valid_data_is_retained(self):
        image=Image.new('RGB',(256,256),(0,0,0));image.putpixel((10,10),(100,100,100));stream=io.BytesIO();image.save(stream,format='PNG');image.close();self.body=stream.getvalue()
        with patch('planetary_workbench.lunar_tiles.urllib.request.urlopen',side_effect=self.response):data=self.manager.tile('south_nac',0,0,0)
        with Image.open(io.BytesIO(data)) as image:
            self.assertEqual(image.getpixel((0,0))[3],0);self.assertEqual(image.getpixel((10,10))[3],255)

    def test_invalid_coordinates_or_untrusted_source_are_never_requested(self):
        with patch('planetary_workbench.lunar_tiles.urllib.request.urlopen',side_effect=AssertionError('不能请求未验证地址')):
            for coordinates in [('unknown',0,0,0),('wac',100,0,0),('wac',0,1,0),('wac',0,-1,0)]:
                with self.subTest(coordinates=coordinates),self.assertRaises(ValidationError):self.manager.tile(*coordinates)
            self.manager.layers['wac']['template']='https://unknown.invalid/{TileMatrix}'
            with self.assertRaises(ValidationError):self.manager.tile('wac',0,0,0)


if __name__=='__main__':unittest.main()
