"""全程临时环境，补齐流程不访问个人程序或网络。"""
import hashlib
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import basic_setup as setup
from planetary_workbench.dependencies import DependencyManager
from planetary_workbench.domain import ValidationError
from test_environment import populate


def science(root):
    populate(root)
    for item in (*setup.ISIS,*setup.ASP,*setup.SCIENCE):
        path = root/"bin"/item
        if not path.exists():
            path.write_text("mock tool")
            path.chmod(0o755)
    for mod in ("numpy", "cv2", "osgeo"):
        dest = root/"lib/python3.13/site-packages"/mod
        dest.mkdir(parents=True)
        (dest/"__init__.py").touch()
    (root/"lib/libcspice.so").touch()


class BasicTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ,{"HOME":str(self.root),"PATH":"/usr/bin:/bin"},clear=True))
        self.resources = self.root/"components"
        self.resources.mkdir()
        self.enterContext(patch.object(setup,"COMPONENTS",self.resources))
        self.files = {"base/kernels/lsk/naif0012.tls":b"clock",
                      "base/kernels/pck/pck00009.tpc":b"moon",
                      "lro/calibration/NACL_MaskedPixels.0002.pvl":b"file"}
        self.index = {k:{"bytes":len(v),"sha256":hashlib.sha256(v).hexdigest()} for k,v in self.files.items()}
        self.enterContext(patch.object(setup,"moon_files",return_value=self.index))
        self.state = self.root/"state"
        self.state.mkdir()
        self.manager = DependencyManager(self.state)
        self.prefix = self.root/".local/share/mamba/envs/survey"
        self.data = self.root/"ISIS_DATA"
        self.service = SimpleNamespace(dependencies=self.manager)
        self.enterContext(patch("urllib.request.urlopen",side_effect=AssertionError("不得联网")))

    def write_data(self,root):
        for rel, content in self.files.items():
            (root/rel).parent.mkdir(parents=True, exist_ok=True)
            (root/rel).write_bytes(content)

    def execute(self,plan,ok=True):
        def run(command,**kwargs):
            if "stdout" in kwargs:
                kwargs["stdout"].write(b"fixture version")
            return SimpleNamespace(returncode=0,stdout=b"ok" if ok else b"bad")
        with (self.manager.root/"prepare.lock").open("a") as lock, patch("subprocess.run",side_effect=run):
            return self.manager.execute(plan["id"],os.dup(lock.fileno()))

    def test_clean_home_is_read_only_and_does_not_include_extensions(self):
        with patch("subprocess.run",side_effect=AssertionError("仅检测")):
            report = setup.describe(self.manager.report())
            setup.prepare_first_run(self.service)
        self.assertFalse(self.manager.root.exists())
        self.assertEqual(report["estimated_bytes"], setup.SOFTWARE_BYTES+13)
        self.assertEqual({c["id"] for c in report["components"]},{"isis","asp","moon","scene","science"})
        self.assertTrue(report["needs_setup"])
        self.assertFalse(report["offline"])

    def test_automatic_discovery_zero_download_validation_and_second_start(self):
        science(self.prefix)
        self.write_data(self.data)
        plan=self.manager.plan("setup")
        self.assertEqual(plan["previous_data"],str(self.data))
        self.assertEqual(plan["estimated_bytes"],0)
        self.assertEqual(self.execute(plan),0)
        again=DependencyManager(self.state)
        self.assertEqual(again.profile()["prefix"],str(self.prefix))
        self.assertFalse(setup.describe(again.report())["needs_setup"])
        with self.assertRaises(ValidationError):
            again.plan("setup")

    def test_local_file_same_size_corruption_is_detected(self):
        science(self.prefix)
        self.write_data(self.data)
        self.assertEqual(setup.describe(self.manager.report())["data_bytes"],0)
        (self.data/list(self.files)[0]).write_bytes(b"wrong")
        self.assertEqual(setup.describe(self.manager.report())["data_bytes"],5)

    def test_failed_reusable_environment_offers_independent_install(self):
        science(self.prefix)
        self.write_data(self.data)
        plan=self.manager.plan("setup")
        self.assertFalse(plan["install"])
        self.assertEqual(self.execute(plan,False),1)
        self.assertTrue(self.manager.plan("setup")["install"])
        self.assertFalse(self.manager.profile())

    def test_missing_data_overlay_keeps_existing_content(self):
        science(self.prefix)
        self.write_data(self.data)
        self.write_data(self.resources/"moon")
        (self.resources/"full").touch()
        rel=list(self.files)[-1]
        (self.data/rel).unlink()
        extra=self.data/"terrain.img"
        extra.write_bytes(b"local terrain")
        plan=self.manager.plan("setup")
        self.assertFalse(plan["install"])
        self.assertEqual(plan["estimated_bytes"],0)
        self.assertEqual(self.execute(plan),0)
        new=Path(self.manager.profile()["isisdata"])
        self.assertNotEqual(new,self.data)
        self.assertTrue((new/"terrain.img").samefile(extra))
        self.assertFalse((self.data/rel).exists())
        self.assertEqual((new/rel).read_bytes(),self.files[rel])

    def test_corrupted_offline_file_and_failed_validation_do_not_replace_profile(self):
        science(self.prefix)
        self.data.mkdir()
        self.manager.configure({"prefix":str(self.prefix),"isisdata":str(self.data)})
        before=self.manager.profile()
        (self.resources/"full").touch()
        self.write_data(self.resources/"moon")
        (self.resources/"moon"/list(self.files)[0]).write_bytes(b"wrong")
        plan=self.manager.plan("setup")
        self.assertEqual(self.execute(plan),1)
        self.assertEqual(self.manager.profile(),before)
        self.write_data(self.resources/"moon")
        self.assertEqual(self.execute(plan,False),1)
        self.assertEqual(self.manager.profile(),before)
        self.assertEqual(self.execute(plan),0)

    def test_reuse_second_candidate_registered_outside_conda_and_keep_original(self):
        science(self.prefix)
        (self.prefix/"bin/gdalinfo").unlink()
        self.write_data(self.data)
        self.manager.configure({"prefix":str(self.prefix),"isisdata":str(self.data)})
        valid=self.root/"my_env"
        science(valid)
        registry=self.root/".conda/environments.txt"
        registry.parent.mkdir()
        registry.write_text(str(valid)+"\n")
        plan=self.manager.plan("setup")
        self.assertEqual(plan["prefix"],str(valid))
        self.assertEqual(plan["estimated_bytes"],0)
        self.assertEqual(self.execute(plan),0)
        self.assertEqual(self.manager.profile()["prefix"],str(valid))
        self.assertTrue(self.prefix.is_dir())

    def test_stale_data_or_source_rejects_before_install(self):
        plan=self.manager.plan("setup")
        (self.resources/"full").touch()
        self.assertEqual(self.execute(plan),1)
        self.assertFalse(self.manager.profile())

    def test_only_fresh_full_edition_starts_offline_job(self):
        (self.resources/"full").touch()
        with patch("planetary_workbench.offline_runtime.inspect_bundle",return_value=True),patch.object(self.manager,"start") as start:
            setup.prepare_first_run(self.service)
            plan=self.manager.job(start.call_args.args[0])["plan"]
            self.assertEqual(plan["estimated_bytes"],0)
            self.assertTrue(plan["offline"] and self.service.setup_started)
            science(self.prefix)
            setup.prepare_first_run(self.service)
            start.assert_called_once()

    def test_download_validates_and_reuses_completed_files(self):
        target=self.root/"package"
        meta=self.index[list(self.files)[0]]
        with patch("urllib.request.urlopen",return_value=io.BytesIO(b"wrong")),self.assertRaises(ValidationError):
            setup._fetch("https://example.invalid/item",target,meta)
        self.assertFalse(target.exists())
        with patch("urllib.request.urlopen",return_value=io.BytesIO(b"clock")) as fetch:
            setup._fetch("https://example.invalid/item",target,meta)
            setup._fetch("https://example.invalid/item",target,meta)
            fetch.assert_called_once()

    def test_worker_declines_low_disk_space_and_preserves_profile(self):
        plan=self.manager.plan("setup")
        usage=SimpleNamespace(free=1,total=1024)
        with patch("shutil.disk_usage",return_value=usage),patch("subprocess.Popen") as spawn:
            with self.assertRaisesRegex(ValidationError,"磁盘空间"):
                self.manager.start(plan["id"])
            spawn.assert_not_called()
        self.assertFalse(self.manager.profile())
