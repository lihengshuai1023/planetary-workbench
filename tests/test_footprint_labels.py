"""离线核验 ShadowCam 的 SER → PDS4 投影标签路径、协议和坐标约定。"""

import io
import json
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import footprint_labels as labels
from planetary_workbench.domain import ValidationError

FIXTURES = Path(__file__).parent / "fixtures"
ROW = json.loads((FIXTURES / "ser_shadowcam.json").read_text())[0]["data"][0]
URL = "https://pds.shadowcam.im-ldi.com/observation/2023/003/M013049982S/M013049982S_map_raw.xml"
# 模拟官方字段结构。数值用于测试跨缝、环极与单位，不是该观测的实测范围。
XML = """<?xml version="1.0" encoding="UTF-8"?>
<Product_Browse xmlns="http://pds.nasa.gov/pds4/pds/v1" xmlns:c="http://pds.nasa.gov/pds4/cart/v1">
 <Identification_Area>
  <logical_identifier>urn:nasa:pds:kplo-shadowcam:browse-calibrated-map:m013049982s_map_raw</logical_identifier>
  <version_id>1.1</version_id>
 </Identification_Area>
 <c:Cartography>
  <c:Bounding_Coordinates>
   <c:west_bounding_coordinate unit="deg">178</c:west_bounding_coordinate>
   <c:east_bounding_coordinate unit="deg">181.75</c:east_bounding_coordinate>
   <c:south_bounding_coordinate unit="deg">-90</c:south_bounding_coordinate>
   <c:north_bounding_coordinate unit="deg">-86.1</c:north_bounding_coordinate>
  </c:Bounding_Coordinates>
  <c:Horizontal_Coordinate_System_Definition>
   <c:Geodetic_Model>
    <c:latitude_type>Planetocentric</c:latitude_type>
    <c:a_axis_radius unit="m">1737400</c:a_axis_radius>
    <c:b_axis_radius unit="m">1737400</c:b_axis_radius>
    <c:c_axis_radius unit="m">1737400</c:c_axis_radius>
    <c:longitude_direction>Positive East</c:longitude_direction>
   </c:Geodetic_Model>
  </c:Horizontal_Coordinate_System_Definition>
 </c:Cartography>
</Product_Browse>"""


class LabelTests(unittest.TestCase):
    def setUp(self):
        opener = patch("urllib.request.build_opener")
        self.opener = opener.start()
        self.addCleanup(opener.stop)
        self.request = self.opener.return_value.open

    def respond(self, xml=XML, *, url=URL, status=200, headers=None):
        response = io.BytesIO(xml.encode() if isinstance(xml, str) else xml)
        response.geturl = lambda: url
        response.status = status
        response.headers = headers or {"Content-Type": "text/xml; charset=UTF-8"}
        self.request.return_value = response
        return response

    def test_explicit_observation_vertices_only_and_bounded_fallback(self):
        pixels = "".join(f'<g:Pixel_Intercept><g:pixel_longitude unit="deg">{x}</g:pixel_longitude>'
                         f'<g:pixel_latitude unit="deg">{y}</g:pixel_latitude></g:Pixel_Intercept>'
                         for x,y in [(178,-87),(182,-87),(182,-86),(178,-86)])
        xml = f"""<Product_Observational xmlns="http://pds.nasa.gov/pds4/pds/v1"
                   xmlns:g="http://pds.nasa.gov/pds4/geom/v1">
          <Identification_Area>
            <logical_identifier>urn:nasa:pds:kplo-shadowcam:data-raw:m013049982se</logical_identifier>
            <version_id>6.0</version_id>
          </Identification_Area>
          <Observation_Area>
            <Target_Identification><name>MOON</name></Target_Identification>
            <Time_Coordinates><start_date_time>2023-01-03T00:07:43.027224Z</start_date_time></Time_Coordinates>
            <Discipline_Area><g:Geometry>
              <g:coordinate_system_type>Planetocentric</g:coordinate_system_type>
              <g:Footprint_Vertices>{pixels}</g:Footprint_Vertices>
            </g:Geometry></Discipline_Area>
          </Observation_Area></Product_Observational>"""
        url = URL.replace("_map_raw.xml","E.xml")
        self.respond(xml,url=url)
        result = labels.lookup(ROW)
        self.assertEqual(self.request.call_args.args[0].full_url,url)
        self.assertEqual(result["geometry"]["coordinates"][0][1],[-178,-87])
        self.assertNotIn("bounds",result)
        both = xml.replace("</Target_Identification>", "</Target_Identification>"
                           "<Target_Identification><name>Earth</name></Target_Identification>")
        with patch.object(labels, "_read", return_value=both.encode()) as read:
            with self.assertRaisesRegex(labels.MultipleTargets, "月球和地球"):
                labels.lookup(ROW)
            read.assert_called_once_with(url)
        for before,after in (("MOON","EARTH"), ("07:43","09:43"), ("m013049982se","m013049999se")):
            with self.subTest(change=before), self.assertRaises(ValidationError):
                self.respond(xml.replace(before,after),url=url)
                labels.lookup(ROW)
        for change in (xml.replace("Footprint_Vertices","Other"),xml.replace("Planetocentric","Planetographic"),
                       xml.replace("182","178")):
            with patch.object(labels,"_read",side_effect=[change.encode(),XML.encode()]) as read:
                result = labels.lookup(ROW)
                self.assertEqual([c.args[0] for c in read.call_args_list],[url,URL])
                self.assertIn("bounds",result)
                self.assertNotIn("geometry",result)

    def test_ser_source_uses_only_fixed_archive_xml_and_no_redirect(self):
        self.assertIn(URL, (FIXTURES / "file_links_shadowcam.html").read_text())
        self.respond()
        result = labels._map_label(ROW | {"url": "https://example.invalid/test.tif"})
        self.assertEqual(result, dict(url=URL, version="1.1",
                                      bounds=dict(west=178, east=-178.25, south=-90, north=-86.1)))
        self.request.assert_called_once()
        self.assertEqual(self.request.call_args.args[0].full_url, URL)
        self.assertEqual(self.request.call_args.kwargs["timeout"], 8)
        with self.assertRaises(ValidationError):
            self.opener.call_args.args[0].redirect_request(None, None, 301, None, None, URL)

    def test_utc_day_product_level_and_full_longitude(self):
        self.respond(XML.replace(">178<", ">0<").replace(">181.75<", ">360<"))
        result = labels._map_label(ROW | {"identifier": "M013049982SC", "start_time": "2023-01-04T01:00:00+08:00"})
        self.assertEqual(result["url"], URL)
        self.assertEqual(result["bounds"], dict(west=-180, east=180, south=-90, north=-86.1))
        self.assertNotIn("geometry", result)

    def test_archive_day_of_year_and_observation_identity(self):
        for date, index, scene in (("2023-02-25", "056", "M017677937S"), ("2023-08-13", "225", "M032312050S")):
            with self.subTest(scene=scene):
                url = f"https://pds.shadowcam.im-ldi.com/observation/2023/{index}/{scene}/{scene}_map_raw.xml"
                self.respond(XML.replace("m013049982s", scene.lower()), url=url)
                result = labels._map_label(dict(identifier=scene + "E", start_time=date + "T00:00:00Z"))
                self.assertEqual(result["url"], url)

    def test_wrong_id_or_missing_utc_never_contacts_archive(self):
        for change in ({"identifier": value} for value in ("M013049982S", "M013049982RE", "M013049982SE/..", None)):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                labels._map_label(ROW | change)
        for change in ({"image_name": "M999999999S"}, {"start_time": "2023-01-03T12:00:00"},
                       {"start_time": "2023-02-29T22:10:30Z"}, {"start_time": None}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                labels._map_label(ROW | change)
        self.request.assert_not_called()

    def test_wrong_identity_coordinate_convention_and_ambiguous_values_rejected(self):
        for old, new in (
            ("Product_Browse", "Product_Observational"), ("m013049982s", "m999999999s"), ("map_raw", "map_stretched"),
            ("/cart/v1", "/cart/fake"), ("Positive East", "Positive West"), ("Planetocentric", "Planetographic"),
            ('unit="m"', 'unit="km"'), ('unit="deg"', 'unit="rad"'), ("1737400", "1737500"),
            ("-90", "-90.01"), ("-86.1", "-90"), ("181.75", "NaN"), ("181.75", "1e999"),
            ("181.75", "361"), ("181.75", "178"), ("1.1", "unknown"),
            ("</Identification_Area>", "<version_id>2.0</version_id></Identification_Area>"),
            ("<c:Cartography>", "<Target_Identification><name>Earth</name></Target_Identification><c:Cartography>"),
        ):
            with self.subTest(old=old, new=new), self.assertRaises(ValidationError):
                self.respond(XML.replace(old, new))
                labels._map_label(ROW)

    def test_untrusted_xml_or_abnormal_response_is_not_used(self):
        for xml in (XML.encode("utf-16"), XML.replace("UTF-8", "ISO-8859-1"), XML[:-1],
                    XML.replace("<Product_Browse ", '<!DOCTYPE x [<!ENTITY y "abc">]><Product_Browse '),
                    XML.replace("<c:Cartography>", "<x>"*40 + "</x>"*40 + "<c:Cartography>"),
                    XML + " " * labels.LIMIT):
            with self.subTest(length=len(xml)), self.assertRaises(ValidationError):
                self.respond(xml)
                labels._map_label(ROW)
        for options in (dict(url=URL.replace("xml", "tif")), dict(status=206),
                        dict(headers={"Content-Type": "image/tiff"}), dict(headers={"Content-Encoding": "gzip"}),
                        dict(headers={"Content-Length": str(labels.LIMIT + 1)})):
            with self.subTest(options=options), self.assertRaises(ValidationError):
                self.respond(**options).read = lambda *args: self.fail("异常响应不应读取正文")
                labels._map_label(ROW)

    def test_transient_archive_errors_can_stop_a_batch_but_missing_label_is_local(self):
        def error(status):
            return urllib.error.HTTPError(URL, status, "", {}, None)

        self.respond(headers={"Content-Length": str(len(XML.encode()) + 1)})
        with self.assertRaises(labels.SourceUnavailable):
            labels._map_label(ROW)
        for problem in (TimeoutError(), urllib.error.URLError("offline"), error(408), error(429), error(503)):
            with self.subTest(problem=problem), self.assertRaises(labels.SourceUnavailable):
                self.request.side_effect = problem
                labels._map_label(ROW)
        self.request.side_effect = error(404)
        with self.assertRaisesRegex(ValidationError, "HTTP 404") as caught:
            labels._map_label(ROW)
        self.assertNotIsInstance(caught.exception, labels.SourceUnavailable)
