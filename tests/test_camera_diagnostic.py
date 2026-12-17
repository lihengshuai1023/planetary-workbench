import copy
import fcntl
import hashlib
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from planetary_workbench.camera_diagnostic import diagnose,parse_point
from planetary_workbench.domain import ValidationError
from planetary_workbench.labels import parse_label
from planetary_workbench.service import WorkbenchService
from test_labels import ISIS

PVL='''Group = GroundPoint
  Sample = 1572.5
  Line = 41984.5
  # Numerical geometry, not a science quality verdict
  PlanetocentricLatitude = -85 <degrees>
  PositiveEast180Longitude = 20 <degrees>
  LocalRadius = 1737400 <meters>
  SampleResolution = 2 <meters/pixel>
  LineResolution = 2 <meters/pixel>
End_Group
End
'''


class CameraTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.cube=self.root/'fixture.cub';self.cube.write_text(ISIS)
        self.prefix=self.root/'prefix';(self.prefix/'bin').mkdir(parents=True)
        tool=self.prefix/'bin/campt';tool.write_text('mock tool');tool.chmod(0o755)

    def test_parse_center_units_unique_fields_and_hash_comments(self):
        point=parse_point(PVL,3144,83968)
        self.assertEqual(point['latitude'],-85);self.assertEqual(point['sample'],1572.5)
        for content in [PVL.replace('1737400 <meters>','1737.4 <km>'),PVL.replace('1572.5','1572'),PVL.replace('End_Group','Sample = 1572.5\nEnd_Group'),PVL.replace('-85 <degrees>','NaN <degrees>')]:
            with self.assertRaises(ValidationError):parse_point(content,3144,83968)
        entries,_,_=parse_label(io.BytesIO(b'PDS_VERSION_ID = PDS3 # note\nBITS = 2#101#\nNAME = "hash # inside"\nEND\n'))
        self.assertEqual(entries[1]['value'],'2#101#');self.assertEqual(entries[2]['value'],'"hash # inside"')

    def test_real_campt_group_without_document_end_and_wrapped_filename(self):
        raw=(Path(__file__).parent/'fixtures/mgs_campt.pvl').read_text(encoding='ascii')
        point=parse_point(raw,640,768)
        self.assertEqual((point['sample'],point['line']),(320.5,384.5))
        self.assertAlmostEqual(point['latitude'],22.737009820088)
        self.assertAlmostEqual(point['longitude'],-134.36576887712)
        entries,_,_=parse_label(io.BytesIO((raw+'\nEnd\n').encode('ascii')))
        filename=next(e['value'] for e in entries if e['key']=='FILENAME')
        self.assertTrue(filename.endswith('/cache/camera-example/example.cub'))
        for content in (raw.replace('End_Group',''),
                        raw.replace('End_Group','End_Group\nUnexpected text'),
                        raw.replace('320.5','320'),
                        raw.replace('495.99638640536 <meters/pixel>','495.99638640536 <km/pixel>')):
            with self.assertRaises(ValidationError):parse_point(content,640,768)

    def test_label_continuation_preserves_values_and_requires_complete_document(self):
        entries,_,_=parse_label(io.BytesIO(b'NAME = /long/-\n    path/-\n    file.cub\nN = -2\nTEXT = "literal-"\nEND\n'))
        self.assertEqual([e['value'] for e in entries],['/long/path/file.cub','-2','"literal-"'])
        for content in (b'NAME = /long/-\n',b'GROUP = G\nNAME = file\nEND_GROUP\n'):
            with self.assertRaises(ValidationError):parse_label(io.BytesIO(content))

    def test_fixed_arguments_readonly_temp_environment_and_success_record(self):
        before=dict(os.environ);source=self.cube.read_bytes()
        def run(args,**kwargs):
            self.assertIn('-B',args);self.assertEqual(args[args.index('--sample')+1],'1572.5')
            self.assertEqual(kwargs['env']['ISISROOT'],str(self.prefix));self.assertNotEqual(kwargs['env']['HOME'],str(Path.home()))
            Path(args[args.index('--output')+1]).write_text(PVL)
            return SimpleNamespace(returncode=0)
        with patch('planetary_workbench.camera_diagnostic.subprocess.run',side_effect=run):report=diagnose(self.cube,self.prefix,'/fixture/data')
        self.assertEqual(report['status'],'passed_single_point');self.assertTrue(report['moon_target_declared'])
        self.assertEqual(report['raw_pvl'],PVL);self.assertEqual(self.cube.read_bytes(),source);self.assertEqual(dict(os.environ),before)

    def test_missing_kernel_failure_preserves_log_without_installing_or_initializing(self):
        def run(args,**kwargs):kwargs['stdout'].write(b'Spice file does not exist [/fixture/missing.bsp]');return SimpleNamespace(returncode=1)
        with patch('planetary_workbench.camera_diagnostic.subprocess.run',side_effect=run):report=diagnose(self.cube,self.prefix,None)
        self.assertEqual(report['status'],'failed');self.assertIn('missing.bsp',report['error']);self.assertIsNone(report['point'])

    def test_timeout_missing_output_and_unavailable_tool_do_not_fake_success(self):
        with patch('planetary_workbench.camera_diagnostic.subprocess.run',side_effect=subprocess.TimeoutExpired('fixture',15)):
            self.assertEqual(diagnose(self.cube,self.prefix,None)['status'],'failed')
        with patch('planetary_workbench.camera_diagnostic.subprocess.run',return_value=SimpleNamespace(returncode=0)):
            self.assertEqual(diagnose(self.cube,self.prefix,None)['status'],'failed')
        (self.prefix/'bin/campt').unlink()
        with self.assertRaises(ValidationError):diagnose(self.cube,self.prefix,None)

    def test_isis_attribute_path_notation_is_rejected_before_invocation(self):
        with patch('planetary_workbench.camera_diagnostic.subprocess.run') as run,self.assertRaises(ValidationError):diagnose(self.root/'a+1.cub',self.prefix,None)
        run.assert_not_called()

    def test_catalog_failure_is_saved_and_diagnostics_are_serialized(self):
        service=WorkbenchService(self.root/'state');task=service.store.create_task({'name':'camera'})
        service.catalog.import_path(task['id'],str(self.cube));product=service.catalog.list(task['id'])[0]
        environment={'selected_prefix':str(self.prefix),'auxiliary':[{'name':'ISISDATA','path':None}],'packages':[]}
        def run(args,**kwargs):kwargs['stdout'].write(b'missing SPICE kernel');return SimpleNamespace(returncode=1)
        with patch('planetary_workbench.camera_diagnostic.subprocess.run',side_effect=run):
            result=service.catalog.camera_diagnostic(task['id'],product['id'],environment)
        self.assertEqual(result['metadata']['camera_diagnostic']['status'],'failed')
        self.assertNotIn('log_tail',service.catalog.page(task['id'])['items'][0]['metadata']['camera_diagnostic'])
        with (service.store.data_dir/'diagnostics/check.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaises(ValidationError):service.catalog.camera_diagnostic(task['id'],product['id'],environment)
            with self.assertRaises(ValidationError):service.catalog.inspect_raster(task['id'],product['id'],str(self.prefix))


@unittest.skipUnless(all(os.environ.get(k) for k in ('PLANETARY_TEST_ISIS_PREFIX','PLANETARY_TEST_ISISDATA','PLANETARY_TEST_ISIS_EXAMPLE')),'需显式提供 ISIS 公共样例环境')
class RealCameraTests(unittest.TestCase):
    def test_public_example_copy_is_readonly_and_real_result_is_reported(self):
        source=Path(os.environ['PLANETARY_TEST_ISIS_EXAMPLE'])
        if source.stat().st_size>4*1024**2:self.skipTest('只使用不超过 4 MiB 的独立公共样例')
        with tempfile.TemporaryDirectory() as scratch:
            cube=Path(scratch)/'example.cub';shutil.copyfile(source,cube)
            before=hashlib.sha256(cube.read_bytes()).hexdigest();stamp=cube.stat().st_mtime_ns
            result=diagnose(cube,os.environ['PLANETARY_TEST_ISIS_PREFIX'],os.environ['PLANETARY_TEST_ISISDATA'])
            if os.environ.get('PLANETARY_TEST_ISIS_EXPECT_SUCCESS')=='1':
                self.assertEqual(result['status'],'passed_single_point',result.get('error'))
            self.assertIn(result['status'],('passed_single_point','failed'))
            if result['status']=='failed':self.assertTrue(result['error'])
            else:self.assertIsNotNone(result['point'])
            self.assertEqual(hashlib.sha256(cube.read_bytes()).hexdigest(),before);self.assertEqual(cube.stat().st_mtime_ns,stamp)


if __name__=='__main__':unittest.main()
