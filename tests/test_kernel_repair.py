"""隔离补充流程模拟回归；不访问远程任务数据、不运行科学处理。"""
import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from planetary_workbench.camera_diagnostic import missing_kernel_hint
from planetary_workbench.domain import ValidationError
from planetary_workbench.labels import read_label
from planetary_workbench.service import WorkbenchService
from planetary_workbench.store import now
from test_environment import populate,base_data
from test_labels import ISIS


class KernelRepairTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.prefix=self.root/'prefix';populate(self.prefix)
        self.data=self.root/'isisdata';base_data(self.data);(self.data/'kplo/kernels/spk').mkdir(parents=True)
        (self.data/'othermission').mkdir();(self.data/'othermission/preserve.txt').write_text('original')
        self.cube=self.root/'fixture.cub';self.cube.write_text(ISIS)
        self.service=WorkbenchService(self.root/'state');self.manager=self.service.dependencies
        self.manager.configure({'prefix':str(self.prefix),'isisdata':str(self.data)})
        self.task=self.service.store.create_task({'name':'repair'})
        self.service.catalog.import_path(self.task['id'],str(self.cube));self.product=self.service.catalog.list(self.task['id'])[0]
        missing=self.data/'kplo/kernels/spk/needed.bsp'
        def failed(args,**kwargs):kwargs['stdout'].write(f'Spice file does not exist [{missing}]'.encode());return SimpleNamespace(returncode=1)
        with patch('planetary_workbench.camera_diagnostic.subprocess.run',side_effect=failed):
            self.product=self.service.catalog.camera_diagnostic(self.task['id'],self.product['id'],self.manager.report())

    def plan(self):return self.manager.plan_camera_repair(self.task['id'],self.product)

    def execute(self,plan,success=True,download_extra=None):
        def run(args,**kwargs):
            if 'size' in args:return SimpleNamespace(returncode=0,stdout=json.dumps({'bytes':len(b'fake test kernel'),'count':1}))
            if 'copyto' in args:
                file=Path(plan['destination'])/plan['repair']['relative_missing'];file.parent.mkdir(parents=True,exist_ok=True);file.write_bytes(b'fake test kernel')
                if download_extra:download_extra()
            elif 'stdout' in kwargs:kwargs['stdout'].write(b'tool help / version\n')
            return SimpleNamespace(returncode=0)
        def camera(path,prefix,data,**kwargs):
            label=read_label(path);stat=(Path(prefix)/'bin/campt').stat()
            return {'id':'verified-fixture','checked_at':now(),'status':'passed_single_point' if success else 'failed','error':None if success else 'still missing another kernel',
                    'source_label':label,'label_sha256':label['sha256'],'tool_signature':f'{stat.st_size}:{stat.st_mtime_ns}',
                    'tool_path':str(Path(prefix)/'bin/campt'),'isisdata':data,'moon_target_declared':True,'notice':'mock only','point':None}
        with (self.manager.root/'prepare.lock').open('a') as lock,patch('planetary_workbench.dependencies.subprocess.run',side_effect=run),patch('planetary_workbench.camera_diagnostic.diagnose',side_effect=camera):
            return self.manager.execute(plan['id'],os.dup(lock.fileno()))

    def test_recognizes_only_explicit_base_kplo_paths_and_rejects_escape(self):
        self.assertTrue(missing_kernel_hint(f'Spice file does not exist [{self.data}/kplo/kernels/spk/x.bsp]',self.data)['supported'])
        for location in [self.root/'outside/x.bsp',self.data/'mgs/kernels/spk/x.bsp',self.data/'kplo/../base/kernels/spk/x.bsp']:
            self.assertFalse(missing_kernel_hint(f'Spice file does not exist [{location}]',self.data)['supported'])
        self.assertIsNone(missing_kernel_hint('other camera error',self.data))

    def test_present_mission_directory_does_not_hide_specific_missing_file(self):
        with self.assertRaises(ValidationError):self.manager.plan('prepare_kplo')
        plan=self.plan();self.assertEqual(plan['kind'],'prepare_kplo')
        self.assertEqual(plan['repair']['relative_missing'],'kplo/kernels/spk/needed.bsp')
        self.assertNotEqual(plan['destination'],str(self.data))

    def test_success_stages_verifies_updates_only_app_profile_and_product_record(self):
        plan=self.plan();before=self.cube.read_bytes()
        self.assertEqual(self.execute(plan),0)
        self.assertEqual(self.manager.profile()['isisdata'],plan['destination'])
        self.assertFalse((self.data/'kplo/kernels/spk/needed.bsp').exists());self.assertEqual(self.cube.read_bytes(),before)
        self.assertTrue((Path(plan['destination'])/'othermission').is_symlink())
        self.assertEqual((self.data/'othermission/preserve.txt').read_text(),'original')
        current=self.service.catalog.detail(self.task['id'],self.product['id'])
        self.assertEqual(current['metadata']['camera_diagnostic']['id'],'verified-fixture')

    def test_failed_camera_reverification_preserves_previous_profile(self):
        plan=self.plan();before=self.manager.profile()
        self.assertEqual(self.execute(plan,success=False),1)
        self.assertEqual(self.manager.profile(),before)
        self.assertTrue((Path(plan['destination'])/plan['repair']['relative_missing']).is_file())

    def test_file_appeared_or_input_changed_before_plan_requires_new_diagnostic(self):
        (self.data/'kplo/kernels/spk/needed.bsp').write_bytes(b'appeared')
        with self.assertRaises(ValidationError):self.plan()
        (self.data/'kplo/kernels/spk/needed.bsp').unlink();self.cube.write_text(ISIS+'changed')
        with self.assertRaises(ValidationError):self.plan()

    def test_manual_configuration_change_during_download_is_never_overwritten(self):
        plan=self.plan();alternate=self.root/'alternate';base_data(alternate)
        def changed():self.manager.configure({'prefix':str(self.prefix),'isisdata':str(alternate)})
        self.assertEqual(self.execute(plan,download_extra=changed),1)
        self.assertEqual(self.manager.profile()['isisdata'],str(alternate))

    def test_original_missing_file_repaired_by_someone_else_keeps_original_profile(self):
        plan=self.plan();before=self.manager.profile()
        def repaired(): (self.data/'kplo/kernels/spk/needed.bsp').write_bytes(b'other operation')
        self.assertEqual(self.execute(plan,download_extra=repaired),1)
        self.assertEqual(self.manager.profile(),before)

    def test_newer_product_diagnostic_is_not_overwritten_by_background_result(self):
        plan=self.plan()
        def newer():
            with self.service.store.connection() as db:
                db.execute("UPDATE products SET metadata=json_set(metadata,'$.camera_diagnostic.id','newer-user-record') WHERE id=?",(self.product['id'],))
        self.assertEqual(self.execute(plan,download_extra=newer),0)
        self.assertEqual(self.service.catalog.detail(self.task['id'],self.product['id'])['metadata']['camera_diagnostic']['id'],'newer-user-record')
        self.assertTrue(self.manager.job(plan['id'])['state']['warning'])

    def test_tampered_relative_path_never_reaches_downloader(self):
        plan=self.plan();directory=self.manager._directory(plan['id'])
        value=json.loads((directory/'plan.json').read_text());value['repair']['relative_missing']='../outside.bsp';(directory/'plan.json').write_text(json.dumps(value))
        with (self.manager.root/'prepare.lock').open('a') as lock,patch('planetary_workbench.dependencies.subprocess.run') as run:
            self.assertEqual(self.manager.execute(plan['id'],os.dup(lock.fileno())),1)
            run.assert_not_called()


if __name__=='__main__':unittest.main()
