"""自定义程序注册、取值、预设与命令行测试，不启动用户程序。"""
from pathlib import Path
import sys
import tempfile
import unittest

from planetary_workbench import custom_library as library
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.store import TaskStore


class CustomRegistryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = TaskStore(self.root / "state")
        self.script = self.root / "普通 观测.py"
        self.marker = self.root / "unexpected"
        self.script.write_text(f"from pathlib import Path\nPath({str(self.marker)!r}).touch()\n")
        self.spec = {
            "id": "scale_pair", "title": "像对试验", "brief": "缩放比试验",
            "program": str(self.script), "python": sys.executable, "prefix": str(self.root),
            "parameters": [
                dict(name="IMAGES", type="input", multiple=True, required=True, suffixes=[".tif"]),
                dict(name="MASK", type="file", flag="-m", suffixes=[".csv"], brief="配套表"),
                dict(name="GAIN", type="double", flag="--gain", preset="1.25", minimum=0, maximum=10),
                dict(name="COUNT", type="integer", flag="-n", minimum=1),
                dict(name="METHOD", type="string", flag="--method", options=["first", "mean"]),
                dict(name="LABEL", type="string", flag="--title"),
                dict(name="DEBUG", type="boolean", flag="--debug", preset="false"),
                dict(name="OUT", type="output", required=True, suffixes=[".txt"]),
            ],
        }

    def save(self, *, replace=False, **changes):
        return library.save(self.store, {"spec": {**self.spec, **changes}, "replace": replace})

    def test_roundtrip_edit_remove_and_unavailable(self):
        self.assertEqual(library.commands(self.store), [])
        entry = self.save()
        self.assertEqual(entry["engine"], "custom")
        self.assertEqual(entry["name"], "custom_scale_pair")
        self.assertEqual(entry["spec"], self.spec)
        self.assertEqual(entry["argv_prefix"], [sys.executable, "-B", str(self.script)])
        self.assertEqual(entry["prefix"], str(self.root))
        self.assertEqual(entry, library.detail(TaskStore(self.store.data_dir), entry["name"]))
        self.assertTrue(library.commands(self.store)[0]["runnable"])
        with self.assertRaises(ConflictError):
            self.save(title="改名")
        self.assertEqual(library.detail(self.store, entry["name"])["title"], "像对试验")
        self.save(title="改名", replace=True)
        self.script.rename(self.root / "moved.py")
        unavailable = library.detail(self.store, entry["name"])
        self.assertFalse(unavailable["runnable"])
        self.assertTrue(unavailable["reason"])
        self.assertEqual(unavailable["title"], "改名")
        self.assertEqual(library.remove(self.store, {"name": entry["name"]}), {})
        self.assertFalse(self.marker.exists())
        self.assertEqual(library.commands(self.store), [])
        with self.assertRaises(ValidationError):
            library.detail(self.store, entry["name"])

    def test_unreadable_previous_definition_does_not_block_other_commands(self):
        valid = self.save()
        with self.store.connection() as db:
            db.execute("INSERT INTO custom_commands VALUES (?,?)", ("custom_broken", "{"))
        rows = {item["name"]:item for item in library.commands(self.store)}
        self.assertTrue(rows[valid["name"]]["runnable"])
        self.assertFalse(rows["custom_broken"]["runnable"])
        with self.assertRaisesRegex(ValidationError, "原记录已保留"):
            library.detail(self.store, "custom_broken")
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT spec FROM custom_commands WHERE name='custom_broken'").fetchone()[0], "{")

    def test_minimal_native_program_and_preset_removal(self):
        spec = {"program": "/usr/bin/true", "title": "无参数命令", "id": "test_noop"}
        entry = library.save(self.store, {"spec": spec, "replace": False})
        self.assertEqual(entry["parameters"], [])
        self.assertEqual(entry["argv_prefix"], ["/usr/bin/true"])
        self.assertEqual(entry["prefix"], "")
        self.assertEqual(library.compile_args(entry, library.validate(entry, {})), [])
        with self.store.connection() as db:
            db.execute("CREATE TABLE command_presets (name TEXT, title TEXT, params TEXT)")
            db.executemany("INSERT INTO command_presets VALUES (?, '测试', '{}')", [(entry["name"],), ("crop",)])
        library.remove(self.store, {"name": entry["name"]})
        with self.assertRaises(ValidationError):
            library.remove(self.store, {"name": "crop"})
        with self.store.connection() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT name FROM command_presets")], ["crop"])
        self.assertTrue(Path(spec["program"]).is_file())

    def test_other_window_cannot_replace_or_remove_changed_definition(self):
        from types import SimpleNamespace
        from planetary_workbench import command_api
        from planetary_workbench.command_jobs import CommandJobs

        first = self.save()
        service = SimpleNamespace(store=self.store, commands=CommandJobs, environment=lambda: {})
        task = self.store.create_task({"name": "核对定义"})["id"]
        def read():
            return command_api.dispatch(service, task, ["detail", first["name"]], "GET", None)

        seen = read()
        self.assertNotIn("definition_revision", seen["spec"])
        self.assertNotIn("definition_revision", library.detail(self.store, first["name"]))
        edit = dict(spec=seen["spec"] | dict(title="新标题"), replace=True,
                    expected_revision=seen["definition_revision"])
        remove = dict(name=first["name"], expected_revision=seen["definition_revision"])
        library.save(self.store, edit)
        current = read()
        self.assertNotEqual(seen["definition_revision"], current["definition_revision"])
        with self.assertRaises(ConflictError):
            library.remove(self.store, remove)
        with self.assertRaises(ConflictError):
            library.save(self.store, edit | dict(spec=seen["spec"]))
        self.assertEqual(read()["title"], "新标题")
        library.remove(self.store, dict(name=first["name"], expected_revision=current["definition_revision"]))
        with self.assertRaises(ConflictError):
            library.save(self.store, edit | dict(expected_revision=current["definition_revision"]))
        self.assertFalse(library.commands(self.store))

    def test_declared_order_flags_and_presets(self):
        entry = self.save()
        images, mask, *_, out = entry["parameters"]
        self.assertEqual((images["mode"], mask["mode"], out["mode"]), ("input", "file", "output"))
        self.assertEqual(mask["type"], "filename")
        params = dict(IMAGES=["a", "b"], MASK="/data/样例 表.CSV", METHOD="first", COUNT="8",
                      LABEL="南极 小区一", OUT="points.txt")
        values = library.validate(entry, params)
        self.assertEqual(values["DEBUG"], "false")
        values.update(IMAGES=["input-001.tif", "input-002.tif"], MASK="input-003.csv")
        args = library.compile_args(entry, values)
        self.assertEqual(args, ["input-001.tif", "input-002.tif", "-m", "input-003.csv",
                                "--gain", "1.25", "-n", "8", "--method", "first",
                                "--title", "南极 小区一", "points.txt"])
        self.assertEqual(library.compile_args(entry, {**values, "DEBUG": "true"})[-2:], ["--debug", "points.txt"])
        self.assertEqual(library.validate(entry, {"METHOD": "first"}, partial=True), {"METHOD": "first"})
        for name in ("IMAGES", "MASK", "OUT"):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                library.validate(entry, {name: params[name]}, partial=True)

    def test_refuse_shells_untrusted_fields_and_bad_definitions(self):
        for changes in (
            dict(program="program.py"), dict(program="/no/such/file"), dict(python="python3"),
            dict(program="/bin/sh", python=""), dict(program="/bin/sh -c echo", python=""),
            dict(python="/bin/sh"), dict(program=sys.executable, python=""), dict(prefix="/missing/path"),
            dict(id="matchcrater"), dict(id="../crop"), dict(id="0tool"), dict(unknown=True),
            dict(argv_prefix=["/bin/sh"]), dict(title=""), dict(parameters="wrong"),
            dict(parameters=[{"name": "X", "type": "string"}] * 2),
            dict(parameters=[dict(name=k, type="integer", flag="--n") for k in ("A","B")]),
        ):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                self.save(**changes)
        for param in (
            dict(type="boolean"), dict(type="boolean", flag="--yes", required=True), dict(type="other"),
            dict(type="string", flag="-s value"), dict(type="string", flag="--test;echo"),
            dict(type="string", options=["one", "one"]), dict(type="string", preset="/tmp/file"),
            dict(type="string", preset="missing", options=["first","last"]),
            dict(type="integer", preset="3.5"), dict(type="integer", minimum=True),
            dict(type="integer", minimum=10,maximum=1), dict(type="double", maximum=float("nan")),
            dict(type="double", preset="2", maximum=1), dict(type="output", multiple=True),
            dict(type="file", preset="/tmp/test.csv"), dict(type="input", suffixes=[".csv"]),
            dict(type="output", suffixes=[".txt/../bad"]), dict(type="integer", required=1),
            dict(type="input", blocked=False), dict(type="input", name="wrong key"),
        ):
            with self.subTest(param=param), self.assertRaises(ValidationError):
                self.save(parameters=[{"name": "A", **param}])
        self.assertEqual(library.commands(self.store), [])

    def test_reject_bad_values_and_positional_gaps(self):
        entry = self.save()
        base = {"IMAGES": ["a"], "OUT": "out.txt"}
        for invalid in (
            dict(IMAGES=[]), dict(IMAGES=["a", "a"]), dict(IMAGES=["/tmp/image.tif"]),
            dict(MASK="relative.csv"), dict(MASK="/data/file.jpg"), dict(OUT="../bad.txt"),
            dict(COUNT="-1"), dict(COUNT="1.1"), dict(GAIN="NaN"), dict(GAIN="10.1"),
            dict(METHOD="unknown"), dict(DEBUG="maybe"), dict(LABEL="--other"),
            dict(LABEL="x\ny"), dict(LABEL="X;rm"), dict(UNKNOWN="foo"),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                library.validate(entry, {**base, **invalid})
        positional = self.save(id="positional", parameters=[dict(name=k, type="integer") for k in ("A", "B")])
        with self.assertRaises(ValidationError):
            library.compile_args(positional, {"B": "2"})
        self.assertEqual(library.compile_args(positional, {"A": "1"}), ["1"])
