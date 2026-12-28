import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from planetary_workbench.dependencies import DependencyManager, DependencySpaceError
from planetary_workbench.environment import TOOL_SPECS,activation_values,find_prefixes
from planetary_workbench.domain import ValidationError


def populate(prefix,count=6):
    (prefix/"bin").mkdir(parents=True,exist_ok=True);(prefix/"conda-meta").mkdir(exist_ok=True)
    for name in [item[0] for item in TOOL_SPECS[:count]]+["python","rclone","downloadIsisData","campt"]:
        path=prefix/"bin"/name;path.write_text("#!/bin/sh\necho probe\n");path.chmod(0o755)
    for name,version in [("isis","10.0.0"),("stereo-pipeline","3.7.0")]:
        (prefix/"conda-meta"/f"{name}-{version}-asp.json").write_text(json.dumps({"name":name,"version":version,"build":"asp_fixture"}))
    (prefix/"isis_version.txt").write_text("10.0.0 # Public version\n2026-06-09\nbeta # stage\n")
    (prefix/'bin/downloadIsisData').write_text("#!/usr/bin/env python3\nfilter_list = ['- archive/**']\n")
    config=prefix/'etc/isis';config.mkdir(parents=True,exist_ok=True);(config/'rclone.conf').write_text('[base]\ntype=local\n[kplo]\ntype=local\n')


def base_data(path):
    for group,name in [("lsk","naif.tls"),("pck","moon.tpc")]:
        target=path/"base"/"kernels"/group;target.mkdir(parents=True,exist_ok=True);(target/name).write_text("fixture data\n")


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.home=patch("planetary_workbench.environment.Path.home",return_value=self.root);self.home.start();self.addCleanup(self.home.stop)
        self.env=patch.dict(os.environ,{"ISISROOT":"","ISISDATA":"","ISISTESTDATA":"","CONDA_PREFIX":""});self.env.start();self.addCleanup(self.env.stop)
        self.prefix=self.root/"miniconda3"/"envs"/"science";populate(self.prefix)
        self.data=self.root/"data";base_data(self.data)
        hook=self.prefix/"etc"/"conda"/"activate.d";hook.mkdir(parents=True)
        (hook/"isis.sh").write_text(f'export ISISROOT="${{CONDA_PREFIX}}"\nexport ISISDATA="{self.data}"\n')
        self.state=self.root/"workbench";self.state.mkdir();self.manager=DependencyManager(self.state)

    def test_conda_registry_preserves_the_exact_existing_directory(self):
        prefix = self.root / """ 月面 %20 '甲' "乙"  """
        sibling = Path(str(prefix).rstrip())
        populate(prefix)
        populate(sibling)
        registry = self.root / ".conda/environments.txt"
        registry.parent.mkdir()
        registry.write_bytes((str(prefix) + "\r\n").encode())
        with (patch.object(Path, "iterdir", side_effect=FileNotFoundError),
              patch("planetary_workbench.environment.shutil.which", return_value=None)):
            self.assertEqual(find_prefixes(), [prefix])
            self.assertEqual(self.manager.report()["selected_prefix"], str(prefix))

    def test_detects_versions_and_unactivated_configuration_without_false_missing(self):
        report=self.manager.report()
        self.assertEqual(report["selected_prefix"],str(self.prefix))
        self.assertEqual([p["version"] for p in report["packages"]],["10.0.0","3.7.0"])
        self.assertEqual(next(a for a in report["auxiliary"] if a["name"]=="ISISDATA")["path"],str(self.data))
        self.assertEqual(report["base_data"]["status"],"present_basic")
        optional=next(a for a in report["auxiliary"] if a["name"]=="ISISTESTDATA")
        self.assertFalse(optional["required"]);self.assertEqual(optional["status"],"optional_not_configured")
        self.assertFalse(next(a for a in report["actions"] if a["id"]=="install_software")["enabled"])
        self.assertFalse(any(t["name"]=="isisversion" for t in report["tools"]))

    def test_activation_command_substitution_is_never_executed(self):
        marker=self.root/"must-not-exist"
        hook=self.prefix/"etc"/"conda"/"activate.d"/"unsafe.sh"
        hook.write_text(f'export ISISTESTDATA="$(touch {marker})"\n')
        self.assertNotIn("ISISTESTDATA",activation_values(self.prefix));self.assertFalse(marker.exists())

    def test_profile_and_runtime_verification_are_bound_to_actual_tool_files(self):
        before=os.environ.copy();self.manager.configure({"prefix":str(self.prefix),"isisdata":str(self.data)})
        def run(*args,**kwargs):kwargs["stdout"].write(b"tool help / version\n");return SimpleNamespace(returncode=0)
        with patch("planetary_workbench.dependencies.subprocess.run",side_effect=run) as execute:
            report=self.manager.verify();self.assertEqual(execute.call_count,6)
        self.assertTrue(all(t["runtime_status"]=="passed" for t in report["tools"]))
        self.assertEqual(before,dict(os.environ))
        (self.prefix/"bin"/"stereo").write_text("changed executable")
        self.assertIsNone(self.manager.report()["validation"])

    def test_missing_base_has_specific_supplement_action_but_installed_tools_do_not(self):
        (self.data/"base"/"kernels"/"lsk"/"naif.tls").unlink()
        report=self.manager.report()
        self.assertEqual(report["base_data"]["status"],"missing")
        actions={a["id"]:a for a in report["actions"]}
        self.assertTrue(actions["prepare_base"]["enabled"]);self.assertFalse(actions["install_software"]["enabled"])
        plan=self.manager.plan("prepare_base")
        self.assertTrue(Path(plan["destination"]).is_relative_to(self.manager.root))
        self.assertNotEqual(plan["destination"],str(self.data))
        with self.assertRaises(ValidationError):self.manager.plan("install_software")

    def test_isolated_install_stages_validates_then_switches_only_workbench_profile(self):
        (self.prefix/"bin"/"stereo").unlink();plan=self.manager.plan("install_software")
        directory=self.manager._directory(plan["id"]);original=(self.prefix/"isis_version.txt").read_bytes()
        def run(arguments,**kwargs):
            if "create" in arguments:populate(Path(arguments[arguments.index("--prefix")+1]))
            elif "stdout" in kwargs:kwargs["stdout"].write(b"version / help\n")
            return SimpleNamespace(returncode=0)
        self.manager.root.mkdir(exist_ok=True)
        with (self.manager.root/"prepare.lock").open("a") as lock,patch.object(self.manager,"_solver",return_value=("/fixture/conda","conda")),patch("planetary_workbench.dependencies.subprocess.run",side_effect=run):
            code=self.manager.execute(plan["id"],os.dup(lock.fileno()))
        self.assertEqual(code,0);self.assertEqual(self.manager.profile()["prefix"],plan["destination"])
        self.assertEqual((self.prefix/"isis_version.txt").read_bytes(),original)
        self.assertEqual(self.manager.job(plan["id"])["state"]["status"],"completed")

    def test_failed_install_never_switches_existing_profile(self):
        (self.prefix/"bin"/"stereo").unlink();self.manager.configure({"prefix":str(self.prefix),"isisdata":str(self.data)})
        plan=self.manager.plan("install_software");before=self.manager.profile()
        def run(arguments,**kwargs):populate(Path(plan["destination"]),count=1);return SimpleNamespace(returncode=0)
        with (self.manager.root/"prepare.lock").open("a") as lock,patch.object(self.manager,"_solver",return_value=("/fixture/conda","conda")),patch("planetary_workbench.dependencies.subprocess.run",side_effect=run):code=self.manager.execute(plan["id"],os.dup(lock.fileno()))
        self.assertEqual(code,1);self.assertEqual(self.manager.profile(),before)

    def test_base_supplement_queries_size_and_preserves_existing_mission_data(self):
        (self.data/'base/kernels/lsk/naif.tls').unlink()
        old=self.data/'kplo/kernels';old.mkdir(parents=True);(old/'existing.txt').write_text('do not change')
        plan=self.manager.plan('prepare_base')
        def run(arguments,**kwargs):
            if 'size' in arguments:return SimpleNamespace(returncode=0,stdout=json.dumps({'bytes':100}))
            if 'copy' in arguments:base_data(Path(plan['destination']))
            elif 'stdout' in kwargs:kwargs['stdout'].write(b'help or version\n')
            return SimpleNamespace(returncode=0)
        with (self.manager.root/'prepare.lock').open('a') as lock,patch('planetary_workbench.dependencies.subprocess.run',side_effect=run):
            code=self.manager.execute(plan['id'],os.dup(lock.fileno()))
        self.assertEqual(code,0);self.assertEqual((old/'existing.txt').read_text(),'do not change')
        self.assertTrue((Path(plan['destination'])/'kplo').is_symlink())
        self.assertEqual(self.manager.profile()['isisdata'],plan['destination'])

    def test_conditional_activation_is_not_guessed(self):
        path=self.prefix/'etc/conda/activate.d/conditional.sh'
        path.write_text('if false; then\nexport ISISTESTDATA="/not/actually/active"\nfi\n')
        self.assertNotIn('ISISTESTDATA',activation_values(self.prefix))

    def test_missing_supplement_record_is_not_a_server_failure(self):
        import uuid
        with self.assertRaises(KeyError):self.manager.job(str(uuid.uuid4()))

    def test_free_space_alert_follows_settings_but_installation_uses_plan_reserve(self):
        from planetary_workbench.data_inventory import DataInventory
        from planetary_workbench.store import TaskStore
        (self.prefix/"bin"/"stereo").unlink()
        gib = 1024**3
        usage = SimpleNamespace(free=50*gib, total=100*gib)
        with patch("shutil.disk_usage", return_value=usage):
            plan = self.manager.plan("install_software")
            self.assertFalse((self.state/"inventory.sqlite3").exists())
            inventory = DataInventory(TaskStore(self.state))
            for limit, free, warn in [(20,15,True), (5,8,False), (8,8,False), (0,1,False)]:
                with self.subTest(limit=limit, free=free):
                    inventory.configure({"min_free_bytes": limit*gib})
                    usage.free = free*gib
                    report = self.manager.report()
                    warning = report["storage"]["warning"]
                    summary = inventory.page()["summary"]
                    self.assertEqual(report["fingerprint"], plan["fingerprint"])
                    self.assertEqual(bool(warning), warn)
                    self.assertEqual(summary["storage_warning"], warning)
                    self.assertEqual(summary["warnings"], [warning] if warn else [])
            with patch("planetary_workbench.dependencies.subprocess.Popen") as launch:
                with self.assertRaisesRegex(DependencySpaceError, "磁盘空间低于补充计划预留要求") as error:
                    self.manager.start(plan["id"])
                self.assertEqual(error.exception.issue, {"free_bytes": usage.free, "minimum_free_bytes": plan["minimum_free_bytes"]})
                launch.assert_not_called()
                self.assertFalse((self.manager._directory(plan["id"])/"state.json").exists())

    def test_only_dependency_space_errors_include_free_bytes(self):
        from planetary_workbench.server import Handler
        for error in [ValidationError("检测结果已变化"), DependencySpaceError(0, 500)]:
            handler = SimpleNamespace(dispatch=Mock(side_effect=error), send_payload=Mock())
            Handler.handle_request(handler)
            expected = {"error": str(error)}
            if isinstance(error, DependencySpaceError):
                expected["space_issue"] = {"free_bytes": 0, "minimum_free_bytes": 500}
            handler.send_payload.assert_called_once_with(400, expected)

    def test_lost_supplement_worker_is_persisted_and_can_be_retried(self):
        from planetary_workbench.auditstate import atomic_json
        (self.data/'base/kernels/lsk/naif.tls').unlink()
        plan=self.manager.plan('prepare_base');directory=self.manager._directory(plan['id'])
        atomic_json(directory/'state.json',{'status':'running'})
        self.assertEqual(self.manager.job(plan['id'])['state']['status'],'interrupted')
        self.assertEqual(json.loads((directory/'state.json').read_text())['status'],'interrupted')
        with patch('planetary_workbench.dependencies.subprocess.Popen') as spawn,patch('planetary_workbench.dependencies.shutil.disk_usage',return_value=SimpleNamespace(free=100*1024**3,total=200*1024**3)):
            self.manager.start(plan['id'])
        self.assertEqual(spawn.call_count,1)


if __name__=="__main__":unittest.main()
