"""重开与换安装包的兼容边界。夹具只写临时目录，不启动安装程序。"""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_basic_setup as fixtures
from test_extensions import populate as crater
from planetary_workbench import basic_setup as setup, dependencies, environment, extensions, offline_runtime
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.dependencies import DependencyManager, DependencySpaceError
from planetary_workbench.domain import ValidationError


class Reopen(unittest.TestCase):
    write_data = fixtures.BasicTests.write_data
    execute = fixtures.BasicTests.execute
    seed = fixtures.BasicTests.seed

    def setUp(self):
        fixtures.BasicTests.setUp(self)
        self.enterContext(patch.object(environment,"find_prefixes",return_value=[]))
        self.enterContext(patch("platform.platform",return_value="fixture-linux"))
        self.prefix=self.root/"外接 科研环境"
        self.data=self.root/"月球 目录"
        self.spawn=self.enterContext(patch("subprocess.Popen"))
        self.inspect=self.enterContext(patch.object(offline_runtime,"inspect_bundle",return_value=True))

    def configured(self):
        fixtures.science(self.prefix)
        self.write_data(self.data)
        self.manager.configure({"prefix":str(self.prefix),"isisdata":str(self.data)})
        self.assertEqual(self.execute(self.manager.plan("setup")),0)

    def test_reopen_full_in_another_locale_preserves_custom_environment_and_partial_extensions(self):
        self.configured()
        old=self.manager.profile()
        bundle=self.root/"扩展 一"
        crater(bundle)
        ext=extensions.configure(self.state,self.prefix,{"directory":str(bundle)})
        patch_dir=self.root/"替换匹配"
        extensions.export_directory(patch_dir,matchcrater=bundle/"bin/MatchCrater")
        (self.resources/"full").touch()
        # Simulate a non-UTF-8 default codec, without changing the process locale.
        read_text=Path.read_text
        def ascii_default(path,encoding=None,**kwargs):
            return read_text(path,encoding=encoding or "ascii",**kwargs)
        with patch.object(Path,"read_text",ascii_default),patch.object(offline_runtime,"BUNDLE_SHA256","f"*64):
            manager=DependencyManager(self.state)
            setup.prepare_first_run(SimpleNamespace(dependencies=manager))
            self.spawn.assert_not_called()
            self.assertEqual(manager.profile(),old)
            self.assertFalse(setup.current_setup(manager.report())["needs_setup"])
            with self.assertRaisesRegex(ValidationError,"无需重复安装"):
                manager.plan("setup")
            self.assertEqual(extensions.report(self.state,self.prefix),ext)
            updated=extensions.configure(self.state,self.prefix,{"directory":str(patch_dir)})
            for key in ("yolo_python","yolo_dir"):
                self.assertEqual(updated["bindings"][key],ext["bindings"][key])
            self.assertEqual(updated["bindings"]["matchcrater"],str(patch_dir/"bin/MatchCrater"))
            self.assertEqual(manager.profile(),old)
        self.inspect.assert_not_called()

    def test_unreadable_previous_profile_is_not_fresh(self):
        (self.resources/"full").touch()
        self.manager.root.mkdir()
        profile=self.manager.root/"profile.json"
        for content in (b'{"prefix":',b'{"prefix":"/gone\\u0000bad"}'):
            profile.write_bytes(content)
            service=SimpleNamespace(dependencies=self.manager)
            setup.prepare_first_run(service)
            self.spawn.assert_not_called()
            self.assertIn("配置",service.setup_error)
            self.assertEqual(profile.read_bytes(),content)
            self.assertFalse((self.manager.root/"jobs").exists())

    def test_unconfirmed_light_plan_does_not_start_automatically_in_full_edition(self):
        old=self.manager.plan("setup")
        (self.resources/"full").touch()
        with patch("shutil.disk_usage",return_value=SimpleNamespace(free=32*setup.GiB,total=40*setup.GiB)):
            setup.prepare_first_run(self.service)
        self.spawn.assert_not_called()
        self.assertIsNone(self.manager.active())
        self.assertEqual(self.manager.job(old["id"])["state"]["status"],"planned")
        self.assertEqual(len(list((self.manager.root/"jobs").iterdir())),1)
        self.assertTrue(self.manager.plan("setup")["offline"])

    def test_incompatible_verification_receipts_only_require_rechecking(self):
        self.configured()
        path=self.manager.root/"validation.json"
        valid=environment.small_json(path)
        for bad in (None, {"crop":"passed"}, [{"status":"passed"}], [None]):
            with self.subTest(tools=bad):
                atomic_json(path,dict(valid,tools=bad))
                report=self.manager.report()
                self.assertIsNone(report["validation"])
                plan=self.manager.plan("setup")
                self.assertFalse(plan["install"])
                self.assertEqual(plan["estimated_bytes"],0)
        valid.pop("science_status")
        atomic_json(path,valid)
        self.assertEqual(self.manager.report()["validation"],valid)

    def test_damaged_version_text_falls_back_to_package_metadata(self):
        self.configured()
        (self.prefix/"isis_version.txt").write_bytes(b"\xff")
        report=self.manager.report()
        self.assertEqual(report["packages"][0]["version"],"10.0.0")
        self.assertFalse(setup.describe(report)["install"])

    def failed_after_extract(self):
        self.seed()
        self.write_data(self.resources/"moon")
        plan=self.manager.plan("setup")
        directory=self.manager._directory(plan["id"])
        staged=directory/"environment"
        fixtures.science(staged)
        (staged/offline_runtime.MARKER).write_text(offline_runtime.BUNDLE_SHA256,encoding="ascii")
        atomic_json(directory/"state.json",{"status":"failed","error":"补齐月球文件中断"})
        atomic_json(self.manager.root/"active.json",{"id":plan["id"]})
        return plan,staged

    def test_reopen_failed_plan_reuses_validated_staging_and_remaining_space(self):
        plan,staged=self.failed_after_extract()
        fresh=DependencyManager(self.state)
        resume=fresh.active()["plan"]
        self.assertGreaterEqual(plan["minimum_free_bytes"],22*setup.GiB)
        self.assertEqual(resume["minimum_free_bytes"],setup.GiB//2+13)
        self.assertEqual(resume["estimated_bytes"],0)
        self.assertEqual(fresh.plan("setup"),resume)
        summary=setup.current_setup(fresh.report())
        for key in ("minimum_free_bytes","estimated_bytes","steps","source_key","setup_key"):
            self.assertEqual(summary[key],resume[key])
        self.assertEqual(environment.small_json(staged.parent/"plan.json"),plan)
        usage=SimpleNamespace(free=1,total=40*setup.GiB)
        with patch("shutil.disk_usage",return_value=usage):
            with self.assertRaises(DependencySpaceError):
                fresh.start(plan["id"])
            self.spawn.assert_not_called()
            usage.free=2*setup.GiB
            fresh.start(plan["id"])
            self.spawn.assert_called_once()
            with patch.object(setup,"_online_bundle",side_effect=AssertionError("重复下载")), \
                    patch.object(offline_runtime,"_create_prefix",side_effect=AssertionError("重复安装")):
                self.assertEqual(self.execute(plan),0)
        self.assertEqual(fresh.profile()["prefix"],str(staged))
        self.assertFalse(setup.current_setup(fresh.report())["needs_setup"])

    def test_changed_bundle_or_incomplete_staging_never_lowers_install_reserve(self):
        plan,staged=self.failed_after_extract()
        usage=SimpleNamespace(free=2*setup.GiB,total=40*setup.GiB)
        def check():
            self.assertEqual(self.manager.active()["plan"],plan)
            fresh=self.manager.plan("setup")
            self.assertNotEqual(fresh["id"],plan["id"])
            self.assertEqual(fresh["minimum_free_bytes"],plan["minimum_free_bytes"])
            with patch("shutil.disk_usage",return_value=usage),self.assertRaises(DependencySpaceError):
                self.manager.start(fresh["id"])
            self.spawn.assert_not_called()
        with patch.object(offline_runtime,"BUNDLE_SHA256","0"*64):
            check()
        (staged/"bin/stereo").unlink()
        check()
        self.assertFalse(self.manager.profile())

    def test_failed_runtime_checks_allow_fresh_plan_or_explicit_recheck(self):
        plan,staged=self.failed_after_extract()
        self.assertEqual(self.execute(plan,False),1)
        self.assertFalse(self.manager.profile())
        self.assertNotEqual(self.manager.plan("setup")["id"],plan["id"])
        self.assertLess(self.manager.job(plan["id"])["plan"]["minimum_free_bytes"],setup.GiB)
        self.assertEqual(self.execute(plan),0)
        self.assertEqual(self.manager.profile()["prefix"],str(staged))

    def test_broken_staging_cannot_be_retried_even_with_large_disk(self):
        plan,staged=self.failed_after_extract()
        (staged/"bin/stereo").unlink()
        info=self.manager.active()
        self.assertIn("stereo",info["retry_issue"])
        with patch("shutil.disk_usage",return_value=SimpleNamespace(free=40*setup.GiB,total=64*setup.GiB)):
            with self.assertRaisesRegex(ValidationError,"重新生成"):
                self.manager.start(plan["id"])
        self.spawn.assert_not_called()
        self.assertNotEqual(self.manager.plan("setup")["id"],plan["id"])
        self.assertTrue(staged.is_dir())

    def test_continue_cannot_turn_into_new_install_if_staging_disappears(self):
        plan,staged=self.failed_after_extract()
        preview=self.manager.plan("setup")
        self.assertTrue(preview["reuse_environment"])
        moved=staged.with_name("other")
        staged.rename(moved)
        with self.assertRaisesRegex(ValidationError,"重新"):
            self.manager.start(plan["id"],require_existing=True)
        self.spawn.assert_not_called()
        self.assertTrue(moved.is_dir())

    def test_resume_does_not_reinstall_if_destination_changes_after_admission(self):
        plan,staged=self.failed_after_extract()
        with patch("shutil.disk_usage",return_value=SimpleNamespace(free=2*setup.GiB,total=40*setup.GiB)):
            self.manager.start(plan["id"],require_existing=True)
        staged.rename(staged.with_name("moved"))
        with patch.object(setup,"_online_bundle",side_effect=AssertionError("重复下载")) as online, \
                patch.object(offline_runtime,"_create_prefix",side_effect=AssertionError("重复解压")) as create:
            self.assertEqual(self.execute(plan),1)
            online.assert_not_called()
            create.assert_not_called()
        self.assertFalse(self.manager.profile())
        self.assertIn("重新",self.manager.active()["state"]["error"])

    def test_changing_sources_stops_original_plan_before_launch(self):
        plan,_=self.failed_after_extract()
        (self.resources/"full").touch()
        with self.assertRaisesRegex(ValidationError,"重新"):
            self.manager.start(plan["id"])
        self.spawn.assert_not_called()

    def test_offline_recovery_rechecks_marker_at_confirmation(self):
        (self.resources/"full").touch()
        plan,staged=self.failed_after_extract()
        resume=self.manager.plan("setup")
        self.assertEqual(resume["id"],plan["id"])
        self.assertLess(resume["minimum_free_bytes"],setup.GiB)
        (staged/offline_runtime.MARKER).write_text("f"*64,encoding="ascii")
        self.assertEqual(self.manager.active()["plan"],plan)
        self.assertEqual(self.manager.plan("setup")["minimum_free_bytes"],20*setup.GiB+13)
        with patch.object(offline_runtime,"_create_prefix",side_effect=AssertionError("覆盖既有目录")) as installer:
            self.assertEqual(self.execute(plan),1)
            installer.assert_not_called()
        self.assertFalse(self.manager.profile())

    def advanced(self):
        self.configured()
        (self.prefix/"bin/stereo").unlink()
        self.enterContext(patch.object(self.manager,"install_software",
            side_effect=lambda directory,target:fixtures.science(target)))
        return self.manager.plan("install_software")

    def test_advanced_install_preserves_old_profile_on_science_check_failure(self):
        plan=self.advanced()
        previous=self.manager.profile()
        self.assertEqual(self.execute(plan,False),1)
        self.assertEqual(self.manager.profile(),previous)
        self.assertIn("科研 Python",self.manager.job(plan["id"])["state"]["error"])

    def test_advanced_install_does_not_claim_failure_after_profile_switch(self):
        plan=self.advanced()
        def write(path,value):
            if path.name=="validation.json":
                raise OSError("模拟回执写失败")
            atomic_json(path,value)
        with patch.object(dependencies,"atomic_json",write),patch.object(setup,"atomic_json",write):
            self.assertEqual(self.execute(plan),0)
        state=self.manager.job(plan["id"])["state"]
        self.assertEqual(state["status"],"completed")
        self.assertIn("重新验证",state["warning"])
        self.assertEqual(self.manager.profile()["prefix"],plan["destination"])
