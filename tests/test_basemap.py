import hashlib
import io
import json
import tempfile
import unittest
import threading
import subprocess
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from planetary_workbench.auditstate import atomic_json
from planetary_workbench.basemap import BASE,REGISTRY,BasemapManager
from planetary_workbench.domain import ValidationError


class Response(io.BytesIO):
    def __init__(self,body,url,headers=None,status=200):
        super().__init__(body);self.url=url;self.status=status
        self.headers={"Content-Length":str(len(body)),"ETag":'"fixture-v1"',**(headers or {})}
    def geturl(self):return self.url


class BasemapTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.manager=BasemapManager(self.tmp.name)
        image=Image.new("RGB",(8,4),(90,100,110));stream=io.BytesIO();image.save(stream,format="TIFF");image.close()
        self.body=stream.getvalue()
        self.spec={"filename":"fixture.tif","dimensions":[8,4],"max_bytes":1024**2,
                   "estimated_bytes":len(self.body),"expected_sha256":None}
        self.patcher=patch.dict(REGISTRY,{"4k":self.spec});self.patcher.start();self.addCleanup(self.patcher.stop)
        self.url=BASE+"fixture.tif"

    def prepare(self,body=None,headers=None,status=200):
        with patch("planetary_workbench.basemap.urllib.request.urlopen",return_value=Response(self.body if body is None else body,self.url,headers,status)) as request:
            result=self.manager.prepare("4k")
            return result,request.call_args[0][0]

    def test_download_conversion_hash_and_offline_reuse(self):
        result,_=self.prepare();self.assertTrue(result["available"])
        metadata=result["metadata"]
        self.assertEqual(metadata["source_sha256"],hashlib.sha256(self.body).hexdigest())
        self.assertEqual([metadata["width"],metadata["height"]],[8,4])
        with patch("planetary_workbench.basemap.urllib.request.urlopen",side_effect=AssertionError("已缓存资源不能联网")):
            self.assertTrue(self.manager.prepare("4k")["available"])
        with Image.open(Path(self.tmp.name)/"4k"/"display.jpg") as image:self.assertEqual(image.size,(8,4))

    def test_etag_bound_partial_download_is_resumed(self):
        directory=self.manager.directory("4k");directory.mkdir()
        offset=64;(directory/"source.part").write_bytes(self.body[:offset])
        atomic_json(directory/"state.json",{"state":"failed","etag":'"fixture-v1"',"source_url":self.url,"total_bytes":len(self.body)})
        result,request=self.prepare(self.body[offset:],{"Content-Range":f"bytes {offset}-{len(self.body)-1}/{len(self.body)}"},206)
        self.assertEqual(request.get_header("Range"),f"bytes={offset}-")
        self.assertEqual(result["metadata"]["resumed_bytes"],offset)
        self.assertEqual((directory/"source.original").read_bytes(),self.body)

    def test_server_ignoring_range_restarts_instead_of_appending(self):
        directory=self.manager.directory("4k");directory.mkdir();(directory/"source.part").write_bytes(self.body[:50])
        atomic_json(directory/"state.json",{"etag":'"fixture-v1"',"source_url":self.url})
        result,_=self.prepare()
        self.assertEqual(result["metadata"]["resumed_bytes"],0)
        self.assertEqual((directory/"source.original").read_bytes(),self.body)

    def test_old_source_does_not_authorize_splicing_after_migration(self):
        directory=self.manager.directory("4k");directory.mkdir()
        (directory/"source.part").write_bytes(self.body[:50])
        atomic_json(directory/"state.json",{"etag":'"fixture-v1"',"source_url":"https://svs.gsfc.nasa.gov/old.tif"})
        result,request=self.prepare()
        self.assertIsNone(request.get_header("Range"))
        self.assertEqual(result["metadata"]["source_url"],self.url)
        self.assertEqual(result["metadata"]["resumed_bytes"],0)
        self.assertTrue(result["metadata"]["source_page"].startswith("https://science.nasa.gov/"))

    def test_inconsistent_lengths_and_unrequested_partial_content_are_not_written(self):
        directory=self.manager.directory("4k");directory.mkdir()
        n=len(self.body)
        with self.assertRaises(ValidationError):self.prepare(self.body,{"Content-Range":f"bytes 0-{n-1}/{n}"},206)
        self.assertFalse((directory/"source.part").exists())
        partial=self.body[:32]
        (directory/"source.part").write_bytes(partial)
        for extra in ({"Content-Range":f"bytes 32-{n-2}/{n}"},
                      {"Content-Range":f"bytes 32-{n-1}/{n}","Content-Length":"1"},
                      {"Content-Range":f"bytes 32-{n}/{n+1}","Content-Length":str(n-31)},
                      {"Content-Range":f"bytes 32-{n-1}/{n}","ETag":'"v2"'}):
            with self.subTest(extra=extra):
                atomic_json(directory/"state.json",{"etag":'"fixture-v1"',"source_url":self.url,"total_bytes":n})
                with self.assertRaises(ValidationError):self.prepare(self.body[32:],extra,206)
                self.assertEqual((directory/"source.part").read_bytes(),partial)
                self.assertFalse(self.manager.status("4k")["available"])

    def test_redirect_is_still_rejected_before_writing(self):
        reply=Response(self.body,"https://other.invalid/image.tif")
        with patch("planetary_workbench.basemap.urllib.request.urlopen",return_value=reply):
            with self.assertRaisesRegex(ValidationError,"重定向"):
                self.manager.prepare("4k")
        self.assertFalse((self.manager.directory("4k")/"source.part").exists())

    def test_bad_range_or_changed_etag_never_joins_partial_data(self):
        directory=self.manager.directory("4k");directory.mkdir();(directory/"source.part").write_bytes(self.body[:50])
        atomic_json(directory/"state.json",{"etag":'"fixture-v1"',"source_url":self.url})
        with self.assertRaises(ValidationError):self.prepare(self.body[50:],{"Content-Range":f"bytes 1-{len(self.body)-1}/{len(self.body)}"},206)
        self.assertFalse(self.manager.status("4k")["available"])
        self.assertEqual((directory/"source.part").read_bytes(),self.body[:50])

    def test_incomplete_invalid_image_and_oversized_download_fail_clearly(self):
        for body,headers in [(self.body[:40],{"Content-Length":str(len(self.body))}),(b"not an image",{}),(self.body,{"Content-Length":str(2*1024**2)})]:
            with self.subTest(headers=headers),self.assertRaises(Exception):self.prepare(body,headers)
            self.assertFalse(self.manager.status("4k")["available"])
            self.assertEqual(self.manager.status("4k")["state"],"failed")

    def test_modified_display_and_forged_ready_state_are_not_available(self):
        self.prepare();directory=self.manager.directory("4k")
        (directory/"display.jpg").write_bytes(b"changed")
        self.assertFalse(self.manager.status("4k")["available"])
        self.assertEqual(self.manager.status("4k")["state"],"invalid")
        (directory/"metadata.json").unlink()
        atomic_json(directory/"state.json",{"state":"ready","available":True,"metadata":{"url":"/wrong"}})
        self.assertFalse(self.manager.status("4k")["available"])

    def test_bundled_map_does_not_start_download_and_preferences_persist(self):
        with patch("planetary_workbench.basemap.subprocess.Popen",side_effect=AssertionError("不能重复启动下载")):
            self.assertTrue(self.manager.start("2k")["available"])
        value={"source":"none","opacity":.4,"show_grid":False}
        self.manager.save_preferences(value)
        self.assertEqual(BasemapManager(self.tmp.name).preferences(),value)
        for invalid in [value|{"source":"https://unknown"},value|{"opacity":float("nan")},value|{"show_grid":1}]:
            with self.assertRaises(ValidationError):self.manager.save_preferences(invalid)
        with self.assertRaises(ValidationError):self.manager.start("../../other")

    def test_background_process_keeps_lock_and_rejects_duplicate_start(self):
        release=threading.Event();body=self.body
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                release.wait(4);self.send_response(200);self.send_header("Content-Length",str(len(body)))
                self.send_header("ETag",'"fixture-v1"');self.end_headers();self.wfile.write(body)
            def log_message(self,*_):pass
        http=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        thread=threading.Thread(target=http.serve_forever,daemon=True);thread.start()
        processes=[];original=subprocess.Popen
        code=f"from planetary_workbench import basemap;basemap.BASE='http://127.0.0.1:{http.server_port}/';basemap.REGISTRY['4k']={self.spec!r};raise SystemExit(basemap.main())"
        def launch(arguments,**kwargs):
            process=original([arguments[0],"-c",code,*arguments[3:]],**kwargs);processes.append(process);return process
        try:
            with patch("planetary_workbench.basemap.subprocess.Popen",side_effect=launch) as spawn:
                self.manager.start("4k")
                self.assertTrue(self.manager.busy("4k"))
                self.manager.start("4k")
                self.assertEqual(spawn.call_count,1)
            release.set()
            for process in processes:self.assertEqual(process.wait(timeout=8),0)
            self.assertTrue(self.manager.status("4k")["available"])
            self.assertFalse(self.manager.busy("4k"))
        finally:
            release.set();http.shutdown();http.server_close();thread.join()

    def test_concurrent_preferences_are_atomic_and_always_valid(self):
        from concurrent.futures import ThreadPoolExecutor
        values=[{"source":"none" if index%2 else "2k","opacity":index/20,"show_grid":bool(index%2)} for index in range(20)]
        with ThreadPoolExecutor(max_workers=6) as pool:list(pool.map(self.manager.save_preferences,values))
        self.assertIn(self.manager.preferences(),values)
        self.assertEqual(list(Path(self.tmp.name).glob("*.tmp")),[])

    def test_invalid_json_shapes_do_not_block_loading_the_catalog(self):
        directory = self.manager.directory("4k")
        directory.mkdir()
        default = self.manager.preferences()
        for value in (None, [], "旧记录"):
            with self.subTest(value=value):
                atomic_json(Path(self.tmp.name)/"preferences.json", value)
                atomic_json(directory/"state.json", value)
                self.assertEqual(self.manager.preferences(), default)
                record = next(item for item in self.manager.catalog() if item["key"] == "4k")
                self.assertEqual(record["state"], "invalid")
                self.assertFalse(record["available"])


if __name__=="__main__":unittest.main()
