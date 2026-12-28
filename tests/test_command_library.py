"""ISIS 参数表从隔离安装目录读取，测试不执行系统命令。"""

import json
import tempfile
import unittest
from pathlib import Path

from planetary_workbench.command_library import commands, detail, validate
from planetary_workbench.domain import ValidationError


def parameter(key, kind, data=""):
    return f'<parameter name="{key}"><type>{kind}</type><brief>{key} field</brief>{data}</parameter>'


def schema(name, params):
    return f'''<application name="{name}">
      <brief>Summarize <strong>some</strong> pixels</brief>
      <description><p>First paragraph.</p> <p>Second paragraph.</p></description>
      <category><categoryItem>Filters</categoryItem><missionItem>Apollo</missionItem></category>
      <groups><group name="Files">{params}</group></groups>
      <examples><example><terminalInterface><commandLine>from=a.cub
      to=b.cub</commandLine></terminalInterface></example></examples>
    </application>'''


SOURCE = parameter("from", "cube", "<fileMode>input</fileMode>")
DEST = parameter("to", "cube", "<fileMode>output</fileMode><pixelType>real</pixelType>")
RULES = (SOURCE + DEST +
         parameter("SAMPLES", "integer", """
          <minimum inclusive="yes">1</minimum><maximum inclusive="no">10</maximum><odd/>""") +
         parameter("mode", "string", """
          <default><item>Auto</item></default>
          <list>
            <option value="AUTO"><brief>Automatic</brief>
             <exclusions><item>Scale</item></exclusions></option>
            <option value="SCALE"><inclusions><item>Scale</item></inclusions></option>
          </list>""") +
         parameter("Scale", "double", '<minimum inclusive="false">0</minimum>') +
         parameter("LIMIT", "boolean", """
          <default><item>NO</item></default>
          <inclusions><item>low</item><item>high</item></inclusions>""") +
         parameter("LOW", "double", "<lessThan><item>high</item></lessThan>") +
         parameter("HIGH", "double") +
         parameter("NOTE", "string", "<internalDefault>Not specified</internalDefault>"))


class CommandLibrary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.prefix = Path(tmp.name) / "isolated"
        self.folder = self.prefix / "bin" / "xml"
        self.folder.mkdir(parents=True)
        self.add("lowpass", RULES)
        self.definition = detail(self.prefix, "lowpass")
        self.valid = {"FROM": "product-id", "TO": "out.cub", "SAMPLES": "3"}

    def add(self, name, params):
        xml = self.folder / (name + ".xml")
        xml.write_text(schema(name, params))
        exe = self.folder.parent / name
        exe.write_text("DUMMY FILE. DO NOT RUN.")
        exe.chmod(0o700)
        return xml, exe

    def test_local_installation_and_detail(self):
        entries = commands(self.prefix)
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["name"], "lowpass")
        self.assertEqual(entry["category"], "滤波与增强")
        self.assertTrue(entry["runnable"])
        self.assertNotIn("parameters", entry)
        record = self.definition
        self.assertIn("平滑", entry["brief"])
        self.assertEqual(record["original_brief"], "Summarize some pixels")
        self.assertEqual(record["examples"], ["lowpass from=a.cub to=b.cub"])
        self.assertEqual(record["missions"], ["Apollo"])
        self.assertIn("Second paragraph.", record["description"])
        self.assertEqual(json.loads(json.dumps(record)), record)
        params = {p["name"]:p for p in record["parameters"]}
        self.assertTrue(params["SAMPLES"]["odd"])
        self.assertFalse(params["SAMPLES"]["maximum_inclusive"])
        self.assertEqual(params["MODE"]["options"], ["AUTO", "SCALE"])
        self.assertEqual(params["MODE"]["default"], "AUTO")
        self.assertEqual(params["LIMIT"]["default"], "false")
        self.assertFalse(params["LOW"]["required"])
        self.assertTrue(params["TO"]["required"])
        self.assertEqual(params["TO"]["mode"], "output")
        self.assertEqual(params["TO"]["brief"], "输出文件")
        self.assertEqual(params["TO"]["original_brief"], "to field")
        self.assertEqual(params["TO"]["group"], "文件")
        self.assertEqual(params["NOTE"]["internal_default"], "Not specified")

    def test_defaults_flags_enums_and_mutual_exclusion(self):
        values = self.valid
        self.assertEqual(validate(self.definition, values | {"MODE":"", "NOTE":""}), values)
        full = values | {"LIMIT":"true","LOW":"-2e-2","HIGH":"1","MODE":"SCALE","SCALE":"2.75"}
        self.assertEqual(validate(self.definition,full | {"LIMIT":"YES","MODE":"scale"}), full)
        for change in ({"MODE":"no"}, {"LIMIT":"yes"}, {"LIMIT":"1","LOW":"1","HIGH":"1"},
                       {"LIMIT":"1","LOW":"2","HIGH":"1"}, {"LIMIT":"2"}, {"HIGH":"12"},
                       {"MODE":"scale"}, {"SCALE":"1.5"}, {"MODE":"SCALE","SCALE":"0"},
                       {"MODE":"SCALE","SCALE":"-1"}, {"MODE":"SCALE","SCALE":"nan"},
                       {"MODE":"SCALE","SCALE":"1e999"}, {"SAMPLES":"10"}, {"SAMPLES":"0"},
                       {"SAMPLES":"2.5"}, {"SAMPLES":"2"}, {"SAMPLES":"-1"}, {"FROM":""}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                validate(self.definition,values | change)

    def test_input_and_output_values_stay_inside_form(self):
        self.assertEqual(validate(self.definition, self.valid | {"TO":"a"})["TO"], "a")
        for change in ({"EXTRA":"1"}, {"TO":"../x"}, {"TO":"nested/a"}, {"TO":"-x"},
                       {"TO":"x."}, {"TO":".hidden"}, {"FROM":"~/a.cub"}, {"FROM":["a"]},
                       {"NOTE":"-help"}, {"NOTE":"a\nhello"}, {"NOTE":"abc;exit"},
                       {"NOTE":"$ISISDATA"}, {"NOTE":"https://example.org"},
                       {"NOTE":"a/b"}, {"SAMPLES":4}, {"SAMPLES":False}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                validate(self.definition,self.valid | change)
        self.add("spiceinit", SOURCE + parameter("WEB","boolean","<default><item>FALSE</item></default>")
                 + parameter("URL","string","<internalDefault>local</internalDefault>"))
        spice = detail(self.prefix,"spiceinit")
        self.assertEqual(validate(spice,{"FROM":"abc"}), {"FROM":"abc"})
        self.assertTrue(spice["parameters"][1]["blocked"])
        for key in ("WEB", "URL"):
            with self.assertRaises(ValidationError):
                validate(spice,{"FROM":"abc",key:"true"})

    def test_local_paths_never_resolve_to_trimmed_siblings(self):
        self.add("cnetbin2pvl", parameter("FROM", "filename", "<fileMode>input</fileMode>")
                 + parameter("TO", "filename", "<fileMode>output</fileMode>"))
        cnet = detail(self.prefix, "cnetbin2pvl")
        selected = str(self.prefix / "控制网 " / "A.net")
        params = {"FROM": selected, "TO": "out.pvl"}
        self.assertEqual(validate(cnet, params), params)
        for invalid in (" " + selected, selected + " ", selected + "\n", selected + ".txt"):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                validate(cnet, dict(params, FROM=invalid))

    def test_input_lists_and_expressions(self):
        self.add("fx", parameter("FROMLIST","filename","<fileMode>input</fileMode>") +
                 DEST + parameter("EQUATION","string"))
        fx = detail(self.prefix,"fx")
        params = {"FROMLIST":["id-a","id-b"],"EQUATION":"(f1 - f2) / (f1 + f2)","TO":"test.cub"}
        self.assertTrue(fx["parameters"][0]["multiple"])
        self.assertEqual(validate(fx,params), params)
        for change in ({"FROMLIST":[]}, {"FROMLIST":"a.lis"}, {"FROMLIST":["path/x"]},
                       {"EQUATION":"f1; print"}, {"EQUATION":"../file"}):
            with self.assertRaises(ValidationError):
                validate(fx,params | change)

    def test_only_known_noninteractive_applications_with_trusted_sources(self):
        for name in ("qview","isisui","spiceserver","jigsaw","newapp"):
            self.add(name,SOURCE)
            definition = detail(self.prefix,name)
            self.assertFalse(definition["runnable"])
            self.assertTrue(definition["reason"])
            with self.assertRaises(ValidationError):
                validate(definition,{"FROM":"a"})
        xml,exe = self.add("stats",SOURCE)
        exe.chmod(0o600)
        self.assertFalse(detail(self.prefix,"stats")["runnable"])
        exe.chmod(0o700)
        self.assertTrue(detail(self.prefix,"stats")["runnable"])
        exe.unlink()
        exe.symlink_to(self.folder.parent/"lowpass")
        self.assertFalse(detail(self.prefix,"stats")["runnable"])
        xml.unlink()
        xml.symlink_to(self.folder/"qview.xml")
        with self.assertRaises(ValidationError):
            detail(self.prefix,"stats")
        for name in ("/bin/sh","../qview","command;exit","-help","stats.xml",None):
            with self.assertRaises(ValidationError):
                detail(self.prefix,name)

    def test_xml_replaced_or_missing_does_not_return_stale_schema(self):
        self.definition["parameters"].clear()
        self.assertTrue(detail(self.prefix,"lowpass")["parameters"])
        xml = self.folder/"lowpass.xml"
        xml.write_text(schema("lowpass",SOURCE))
        self.assertEqual(len(detail(self.prefix,"lowpass")["parameters"]),1)
        xml.write_text(schema("other", SOURCE))
        self.assertFalse(detail(self.prefix,"lowpass")["runnable"])
        xml.write_text(schema("lowpass", parameter("X","unsupported")))
        self.assertFalse(detail(self.prefix,"lowpass")["runnable"])
        for doc in ("<broken>",'<!DOCTYPE x>'+schema("lowpass",SOURCE)," "*(1024*1024+1)):
            xml.write_text(doc)
            with self.assertRaises(ValidationError):
                detail(self.prefix,"lowpass")
        self.assertTrue(commands(None))
        self.assertTrue(all(not c["runnable"] for c in commands(None)))
        self.assertFalse(detail(None,"stats")["runnable"])


if __name__ == "__main__":
    unittest.main()
