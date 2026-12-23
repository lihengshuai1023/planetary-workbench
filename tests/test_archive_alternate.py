"""NAC 同卷容灾。只在临时任务和受控响应中模拟断线。"""
import hashlib
import json
import urllib.error
from unittest.mock import patch

from planetary_workbench import archive_alternate, online_search
from planetary_workbench.domain import ValidationError
from test_transfers import Body, TransferFixture, FIXTURES


def fault(url, code=404, headers=None):
    return urllib.error.HTTPError(url, code, "test", headers or {}, None)


def nasa(calibrated=False):
    data, product, volume, level = (("3-CDR", "M117027072RC", "1002", "CDR") if calibrated
                                    else ("2-EDR", "M117027072RE", "0002", "EDR"))
    img = (f"PDS_VERSION_ID = PDS3\nPRODUCT_ID = {product}\nDATA_SET_ID = LRO-L-LROC-{data}-V1.0\n"
           "INSTRUMENT_ID = LROC\nPRODUCT_VERSION_ID = v1.8\nRECORD_BYTES = 256\nFILE_RECORDS = 3\nEND\n").encode().ljust(768)
    checksum = hashlib.md5(img, usedforsecurity=False).hexdigest()
    xml = f"""<Product_Observational xmlns="http://pds.nasa.gov/pds4/pds/v1">
        <Identification_Area><logical_identifier>urn:nasa:pds:lro-l-lroc-{data.lower()}:lrolrc_{volume}_data:nac.{product.lower()}</logical_identifier>
        <version_id>2.0</version_id></Identification_Area>
        <LRO_Parameters><product_type>{level}</product_type><product_version_id>v1.8</product_version_id></LRO_Parameters>
        <File_Area_Observational><File><file_name>{product}.IMG</file_name>
        <file_size unit="byte">{len(img)}</file_size><md5_checksum>{checksum}</md5_checksum>
        </File></File_Area_Observational></Product_Observational>""".encode()
    return xml, img


def full(url, **kwargs):
    if url.startswith("https://pds.lroc.im-ldi.com/"):
        raise fault(url)
    assert url.startswith("https://pds.mcp.nasa.gov/data/store/img/lunar_reconnaissance_orbiter/pds4/lroc/")
    xml, img = nasa("RC." in url)
    return Body(url, xml if url.endswith(".xml") else img)


class AlternateTests(TransferFixture):
    def prepare(self, both=False):
        with patch.object(online_search, "fetch", return_value=(json.loads((FIXTURES/"ser_lroc.json").read_text()),"fixture")):
            self.search = self.service.searches.search(self.tid, {"source":"lroc_nac", "use_region":False, "text":"M117027072"})
        self.sid = self.search["id"]
        self.search["items"] = [item for item in self.search["items"] if item["product_id"].endswith(("RE","RC"))]
        self.plan(("M117027072RE.IMG","M117027072RC.IMG") if both else ("M117027072RE.IMG",))

    def test_download_two_levels_recheck_and_reuse_with_proof(self):
        self.prepare(True)
        job = self.run_transfer(full)
        self.assertEqual(job["status"], "completed",job["files"])
        self.assertEqual(self.http.call_count,6)
        self.assertEqual({f["alternate"]["level"] for f in job["files"]}, {"EDR","CDR"})
        for f in job["files"]:
            self.assertEqual(f["verification"],"pds4_md5")
            self.assertEqual(f["alternate"]["url"], f["resolved_url"])
            self.assertEqual(f["alternate"]["bytes"], f["total_bytes"])
            self.assertEqual(f["alternate"]["product_version"], "v1.8")
        offline = self.run_transfer(AssertionError("离线复核不查网络"), job, "verify")
        self.assertEqual(offline["status"],"completed")
        self.prepare(True)
        reused = self.run_transfer(AssertionError("复用不查网络"))
        self.assertEqual(reused["reused_count"], 2)
        self.assertEqual(reused["files"][0]["alternate"], job["files"][0]["alternate"])

    def test_declines_untrusted_urls_other_roles_and_access_or_integrity_failure(self):
        self.prepare()
        file = self.file
        for token, replacement in [("0002","1002"),("NAC/","NAC/../"),("im-ldi.com","im-ldi.com.example"),("2-EDR","3-CDR")]:
            self.assertIsNone(archive_alternate.candidate(dict(file,url=file["url"].replace(token,replacement))))
        self.assertIsNone(archive_alternate.candidate(dict(file,role="browse")))
        for exc in [fault(file["url"],429), fault(file["url"],503,{"Retry-After":"30"}),
                    fault(file["url"],403),PermissionError(),ValidationError("摘要错误")]:
            self.assertFalse(archive_alternate.unreachable(exc))
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
        job=self.run_transfer(fault(file["url"],429))
        self.assertEqual(job["status"], "failed")
        self.assertEqual(self.http.call_count,1)
        self.assertFalse(self.output.exists())

    def test_repeated_disconnect_only_restarts_on_verified_mirror(self):
        self.prepare()
        sources=[]
        class Broken(Body):
            def read1(self,count):
                if self.tell():raise TimeoutError()
                return self.read(99)
        def respond(url,headers,**kw):
            if "pds.lroc." in url:
                sources.append(headers.get("Range"))
                if len(sources)==2:raise ConnectionResetError()
                return Broken(url,nasa()[1])
            self.assertNotIn("Range",headers)
            return full(url)
        result=self.run_transfer(respond)
        self.assertEqual(result["status"],"completed",result["files"])
        self.assertEqual(sources,[None,"bytes=99-"])
        self.assertEqual(result["files"][0]["resumed_bytes"],0)
        self.assertEqual(self.output.read_bytes(),nasa()[1])

    def test_wrong_volume_product_version_size_and_content_never_published(self):
        self.prepare()
        xml,img=nasa()
        for a,b in [(b"0002_data",b"0099_data"),(b"072re",b"072le"),(b"EDR",b"CDR"),(b"768",b"0"),
                    (b"2.0",b"unknown"),(b"<File>",b"<File><file_name>other</file_name>")]:
            with self.assertRaises(ValidationError):
                archive_alternate.parse(self.file,xml.replace(a,b))
        for i,(label,content,reason) in enumerate([(xml.replace(b"v1.8",b"v1.9"),img,"版本"),(xml,img[:-1]+b"x","MD5")]):
            def respond(url, **kw):
                if "pds.lroc." in url:raise fault(url)
                return Body(url,label if url.endswith(".xml") else content)
            job=self.run_transfer(respond,payload=self.payload | {"target_directory":str(self.target/str(i))})
            self.assertEqual(job["status"],"failed")
            self.assertIn(reason,job["files"][0]["error"])
            self.assertFalse((self.target/str(i)/self.file["relative_path"]).exists())

    def test_alternate_resume_declines_changed_version_then_resumes_same_release(self):
        self.prepare()
        xml,img=nasa()
        def cut(url,**kw):
            if url.endswith(".xml") or "pds.lroc." in url:return full(url)
            return Body(url,img[:201],total=len(img))
        failed=self.run_transfer(cut)
        self.assertEqual(failed["status"],"failed")
        self.assertEqual(failed["files"][0]["downloaded_bytes"],201)
        bad=self.run_transfer(lambda url,**kw:Body(url,xml.replace(b"2.0",b"3.0")),failed,"retry")
        self.assertIn("版本",bad["files"][0]["error"])
        self.assertEqual(self.http.call_count,1)
        def resume(url,headers,**kw):
            if url.endswith(".xml"):return full(url)
            self.assertEqual(headers["Range"],"bytes=201-")
            return Body(url,img[201:],offset=201)
        result=self.run_transfer(resume,bad,"retry")
        self.assertEqual(result["files"][0]["resumed_bytes"],201)
        self.assertEqual(result["status"],"completed")
        self.assertEqual(self.output.read_bytes(),img)
