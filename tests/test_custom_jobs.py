"""命令接口到后台作业的完整往返，所有自定义定义和工具均使用本地夹具。"""
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import Mock, patch
import zlib

from planetary_workbench import command_api, command_jobs
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.command_jobs import CommandJobs
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.production import digest, document, locked
from test_command_jobs import CommandFixture


def tiny_tiff():
    """1×1 8 位灰度，最后一个字节是唯一像元。"""
    tags = [(256,1), (257,1), (258,8), (259,1), (262,1), (273,8+2+9*12+4),
            (277,1), (278,1), (279,1)]
    return (struct.pack("<2sHIH",b"II",42,8,len(tags))+
            b"".join(struct.pack("<HHII",key,4 if key==273 else 3,1,n) for key,n in tags)+
            struct.pack("<IB",0,42))


def tiled_bigtiff():
    """16×16、三波段分平面、Deflate 压缩、BigTIFF 大端序。"""
    blocks = [zlib.compress(bytes([n])*256) for n in (11,22,33)]
    offsets = 16+8+11*20+8
    counts = offsets+24
    pixels = counts+12
    def short(n):
        return n << 48
    tags = [(256,3,1,short(16)),(257,3,1,short(16)),(258,3,3,0x0008000800080000),
            (259,3,1,short(8)),(262,3,1,short(2)),(277,3,1,short(3)),(284,3,1,short(2)),
            (322,3,1,short(16)),(323,3,1,short(16)),(324,16,3,offsets),(325,4,3,counts)]
    return (struct.pack(">2sHHHQQ",b"MM",43,8,0,16,len(tags))+
            b"".join(struct.pack(">HHQQ",*tag) for tag in tags)+
            struct.pack(">Q3Q3I",0,pixels,pixels+len(blocks[0]),pixels+len(blocks[0])+len(blocks[1]),*map(len,blocks))+
            b"".join(blocks))


@unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
class CustomJobs(CommandFixture):
    def setUp(self):
        super().setUp()
        self.service.environment = lambda: {"selected_prefix": None}
        self.script = self.root / "测试 统计.py"
        self.script.write_text("""import sys
from pathlib import Path
a, b, flag, aux, gain, value, out = sys.argv[1:]
assert flag == "--aux" and gain == "--gain"
assert Path(a).read_text() == 'second' and Path(b).read_text() == 'first'
Path(aux).write_text(Path(aux).read_text()+' 已使用')
Path(out).write_text('序号,信息,倍数\\n'+''.join(f'{i},{Path(aux).read_text()},{value}\\n' for i in range(101)), encoding="utf-8-sig")
print('完成统计')
""")
        self.aux = self.root / "地形 参数.csv"
        self.aux.write_text("原值")
        self.spec = dict(id="stats", title="填表", python=sys.executable, program=str(self.script),
                         parameters=[dict(type="input", name="IMAGES", multiple=True, required=True),
                                     dict(type="file", name="AUX", flag="--aux", suffixes=[".csv"], required=True),
                                     dict(type="double", name="GAIN", flag="--gain", minimum=0, preset="1.5"),
                                     dict(type="output", name="OUT", required=True, suffixes=[".csv"])])
        self.name = self.call(["custom"], dict(spec=self.spec, replace=False))["name"]
        ids = []
        for label in ("second", "first"):
            path = self.root / (label+".tif")
            path.write_text(label)
            self.service.catalog.import_path(self.tid, str(path))
            ids.append(next(r["id"] for r in self.service.catalog.references(self.tid) if r["path"]==str(path)))
        self.params = dict(IMAGES=ids, AUX=str(self.aux), OUT="results")
        self.body = dict(name=self.name, params=self.params)

    def call(self, parts, body=None, *, task=None):
        return command_api.dispatch(self.service, task or self.tid, parts, "POST" if body is not None else "GET", lambda:body)

    def test_preview_run_table_and_remove_preserves_records(self):
        self.assertIn(self.name, [c["name"] for c in self.call([])["items"] if c["engine"]=="custom"])
        self.assertEqual(self.call(["detail", self.name])["spec"], self.spec)
        preview = self.call(["preview"], self.body)
        self.assertEqual(preview["argv"], [sys.executable, "-B", str(self.script), "input-001.tif", "input-002.tif",
                                           "--aux", "input-003.csv", "--gain", "1.5", "results.csv"])
        self.assertFalse(self.call(["history"]))
        row = self.wait(self.call(["start"], dict(self.body, token=preview["token"])))
        self.assertEqual(row["status"], "succeeded", row["log"])
        self.assertIn("完成统计", row["log"])
        self.assertEqual(self.aux.read_text(), "原值")
        self.assertEqual([o["name"] for o in row["outputs"]], ["results.csv"])
        action = [row["id"], "table", "results.csv"]
        other = self.service.store.create_task({"name":"其他任务"})["id"]
        with self.assertRaises(KeyError):
            self.call(action, task=other)
        for bad in ("not-listed.csv", "../results.csv", "commands.log"):
            with self.assertRaises(ValidationError):
                self.call([row["id"],"table",bad])
        self.call(["remove-custom"], dict(name=self.name))
        self.assertTrue(self.script.exists())
        table = self.call(action)
        self.assertEqual(table["headers"], ["序号","信息","倍数"])
        self.assertEqual(len(table["rows"]), 100)
        self.assertTrue(table["truncated"])
        self.assertEqual(table["rows"][0], ["0","原值 已使用","1.5"])
        Path(row["outputs"][0]["path"]).write_text("changed")
        with self.assertRaises(ValidationError):
            self.call(action)

    def test_preview_binds_script_attachment_program_and_definition(self):
        for update in (lambda:self.script.write_text("print('changed')"),
                       lambda:self.aux.write_text("变化"),
                       lambda:self.call(["custom"],dict(spec=dict(self.spec, title="新版本"),replace=True))):
            preview = self.call(["preview"], self.body)
            update()
            with self.assertRaises(ConflictError):
                self.call(["start"], dict(self.body,token=preview["token"]))
        self.assertFalse(self.call(["history"]))

    def test_native_copy_without_science_environment_and_register(self):
        native = dict(id="copy", title="复制影像", program="/usr/bin/cp",
                      parameters=[dict(name="IMAGE",type="input", required=True),
                                  dict(name="RESULT",type="output", required=True,suffixes=[".tif"])])
        entry = self.call(["custom"],dict(spec=native,replace=False))
        image = self.root/"source.tif"
        image.write_bytes(tiny_tiff())
        self.service.catalog.import_path(self.tid, str(image))
        record = next(r for r in self.service.catalog.references(self.tid) if r["path"]==str(image))
        state = self.execute(entry["name"], IMAGE=record["id"], RESULT="out.tif")
        self.register(state)
        self.assertEqual(Path(state["outputs"][0]["path"]).read_bytes(), image.read_bytes())

    def test_truncated_custom_images_are_not_published_even_if_program_exits_zero(self):
        spec = dict(id="tile",title="分块",program=str(self.script),python=sys.executable,
                    parameters=[dict(name="OUT",type="output",required=True,suffixes=[".tif"])])
        name = self.call(["custom"],dict(spec=spec,replace=False))["name"]
        for data,valid in [(tiny_tiff()[:8],False),(tiny_tiff()[:-1],False),
                           (tiled_bigtiff()[:-1],False),(tiled_bigtiff(),True)]:
            with self.subTest(length=len(data)):
                self.script.write_text("import sys,pathlib\npathlib.Path(sys.argv[1]).write_bytes("+repr(data)+")\n")
                row = self.wait(self.start(name,OUT="scene.tif"))
                self.assertEqual(row["returncode"],0)
                if valid:
                    self.assertEqual(row["status"],"succeeded",row["message"])
                    self.register(row)
                else:
                    self.assertEqual((row["status"],row["outputs"]),("failed",[]))
                    self.assertIn("scene.tif",row["message"])
                    self.assertFalse((self.jobs._run(self.tid,row["id"])/"results").exists())

    def test_replaced_definition_cannot_reinterpret_open_form_or_change_presets(self):
        detail = self.call(["detail",self.name])
        old = detail["definition_revision"]
        preview = self.call(["preview"],self.body)
        state = self.wait(self.call(["start"],dict(self.body,token=preview["token"])))
        self.assertEqual(state["status"],"succeeded")
        key = dict(name=self.name,title="常用")
        self.call(["presets"],dict(key,params={"GAIN":"2"}))
        params = list(self.spec["parameters"])
        params[2] = dict(params[2],flag="--offset")
        self.call(["custom"],dict(spec=dict(self.spec,parameters=params),replace=True,expected_revision=old))
        new = self.call(["detail",self.name])
        for action,body in [("preview",self.body),("presets",dict(key,params={"GAIN":"3"})),("remove-preset",key)]:
            with self.subTest(action=action),self.assertRaises(ConflictError):
                self.call([action],dict(body,expected_revision=old))
        self.assertEqual(self.call(["presets"])[0]["params"],{"GAIN":"2"})
        refreshed = dict(self.body,expected_revision=new["definition_revision"])
        self.assertIn("--offset",self.call(["preview"],refreshed)["argv"])
        self.assertEqual(self.call(["history"])[0]["command_schema"],detail["command_schema"])
        self.assertNotEqual(new["command_schema"],detail["command_schema"])

    def test_bigtiff_offsets_over_four_gib_do_not_read_pixels(self):
        # Sparse in-memory layout, never create or read the simulated 8 GiB raster.
        header = bytearray(tiled_bigtiff())
        index = 16+8+11*20+8
        gap = 1<<33
        offsets = struct.unpack_from(">3Q",header,index)
        struct.pack_into(">3Q",header,index,*(n+gap for n in offsets))
        with patch.object(command_jobs,"os") as host:
            host.fstat.return_value.st_size = gap+len(header)
            host.pread.side_effect = lambda fd,n,start: header[start:start+n]
            stream = Mock()
            self.assertTrue(command_jobs._custom_tiff(stream,header[:16],lambda:None))
            self.assertLessEqual(max(c.args[1]+c.args[2] for c in host.pread.call_args_list),offsets[0])
            host.fstat.return_value.st_size -= 1
            self.assertFalse(command_jobs._custom_tiff(stream,header[:16],lambda:None))

    def test_reopen_blocks_incomplete_image_from_an_older_success_record(self):
        key = "b"*32
        run = self.jobs._folder(self.tid,True)/key
        folder = run/"results"
        folder.mkdir(parents=True)
        image = folder/"broken.tif"
        image.write_bytes(tiny_tiff()[:8])
        saved = dict(name=image.name,path=str(image),importable=True,attrs=attrs(image.stat()),sha256=digest(image))
        atomic_json(run/"state.json",dict(id=key,task_id=self.tid,name=self.name,engine="custom",created_at="2026-12-26",
                                         status="succeeded",outputs=[saved]))
        reopened = CommandJobs(self.service)
        with self.assertRaisesRegex(ValidationError,"不完整"):
            reopened.register(self.tid,key,dict(name=image.name))
        self.assertNotIn(str(image),[r["path"] for r in self.service.catalog.references(self.tid)])

    def test_interrupted_custom_run_keeps_log_and_retries_in_a_fresh_folder(self):
        original = self.script.read_text()
        self.script.write_text("import sys,pathlib\npathlib.Path(sys.argv[-1]).write_text('部分输出')\n"
                               "print('处理中断')\nsys.exit(7)\n")
        before = self.call(["preview"],self.body)
        failed = self.wait(self.call(["start"],dict(self.body,token=before["token"])))
        self.assertEqual((failed["status"],failed["returncode"],failed["outputs"]),("failed",7,[]))
        run = self.jobs._run(self.tid,failed["id"])
        self.assertFalse((run/"results").exists())
        # Simulate loss of the worker before its final status was written.
        with locked(run/"worker.lock",grace=3):
            atomic_json(run/"state.json",dict(document(run/"state.json"),status="running"))
        reopened = CommandJobs(self.service)
        previous, = reopened.history(self.tid)
        self.assertEqual(previous["status"],"interrupted")
        self.assertIn("重新预览",previous["message"])
        self.script.write_text(original)
        with self.assertRaises(ConflictError):
            reopened.start(self.tid,dict(self.body,token=before["token"]))
        retried = self.execute(self.name,**self.params)
        self.assertNotEqual(retried["id"],failed["id"])
        self.assertIn("处理中断",reopened.history(self.tid)[1]["log"])
        self.assertEqual(reopened.table(self.tid,retried["id"],"results.csv")["headers"],["序号","信息","倍数"])

    def test_presets_exclude_paths_and_bad_values(self):
        preset = dict(name=self.name,title="试用")
        self.assertEqual(self.call(["presets"],dict(preset,params={"GAIN":"2"}))[0]["params"], {"GAIN":"2"})
        for params in (self.params, {"AUX":str(self.aux)}, {"GAIN":"-2"}, {"OUT":"out.csv"}):
            with self.assertRaises(ValidationError):
                self.call(["presets"],dict(preset,params=params))
        self.call(["remove-custom"],dict(name=self.name))
        self.assertEqual(self.call(["presets"]), [])

    def test_missing_or_invalid_auxiliary_files_and_bad_results(self):
        for path in (self.root/"none.csv", self.root/"image.tif", self.root):
            with self.assertRaises(ValidationError):
                self.jobs.preview(self.tid,dict(self.body,params=dict(self.params,AUX=str(path))))
        self.script.write_text("print('no outputs')")
        row = self.wait(self.start(self.name,**self.params))
        self.assertEqual(row["status"], "failed")
        self.assertFalse(row["outputs"])
        self.assertIn("results.csv",row["message"])
