import copy
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import lunar_camera_example as example
from planetary_workbench.diagnostics import diagnostic_slot
from planetary_workbench.domain import ValidationError
from planetary_workbench.labels import parse_label,read_label

FIXTURE=Path(__file__).parent/'fixtures/shadowcam_label.pvl'


class LunarExampleTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.prefix=self.root/'prefix'
        (self.prefix/'bin').mkdir(parents=True);(self.prefix/'bin/campt').touch()
        self.data=self.root/'isisdata';self.data.mkdir();self.state=self.root/'state'
        self.content=FIXTURE.read_bytes()
        for name,value in [('BYTES',len(self.content)),('SHA256',hashlib.sha256(self.content).hexdigest())]:
            patcher=patch.object(example,name,value);patcher.start();self.addCleanup(patcher.stop)
        self.result={'id':'test-diagnostic','status':'passed_single_point','moon_target_declared':True,
                     'point':{'sample':1536.5,'line':1},'error':None}

    def source(self,content=None):
        cache=self.state/'cache/lunar-camera-example';cache.mkdir(parents=True)
        source=cache/example.NAME;source.write_bytes(self.content if content is None else content)
        return source

    def test_real_shadowcam_label_negative_naif_keys_collections_and_product_identity(self):
        source=self.source();label=read_label(source)
        self.assertEqual(label['fields']['product_id'],'M013049982SE')
        self.assertEqual(label['fields']['target'],'MOON')
        self.assertEqual(label['fields']['samples'],3072);self.assertEqual(label['fields']['lines'],1)
        entries,_,_=parse_label(io.BytesIO(self.content))
        pointing=next(e['value'] for e in entries if e['key']=='INSTRUMENTPOINTING')
        self.assertIn('kplo_sc_20230103_20230107_v01.bc',pointing)
        self.assertTrue(any(e['key']=='INS-155151_SWAP_OBSERVER_TARGET' for e in entries))
        source.write_bytes(self.content.replace(b'PDSIdentifier           = M013049982SE',
                                               b'ProductId = OTHER\n    PDSIdentifier = M013049982SE'))
        label=read_label(source)
        self.assertNotIn('product_id',label['fields']);self.assertTrue(any('product_id' in w for w in label['warnings']))

    def test_cached_sample_needs_no_network_and_preserves_input_and_configuration(self):
        source=self.source();before=(source.read_bytes(),source.stat().st_mtime_ns)
        profile=self.state/'profile.json';profile.write_text('keep')
        with patch.object(example.urllib.request,'urlopen') as fetch,patch.object(example,'diagnose',return_value=self.result) as diagnose:
            result=example.verify_example(self.prefix,self.data,self.state)
        fetch.assert_not_called();self.assertEqual(result['status'],'passed_single_point')
        self.assertIn('lock_fd',diagnose.call_args.kwargs)
        self.assertEqual(before,(source.read_bytes(),source.stat().st_mtime_ns))
        self.assertEqual(profile.read_text(),'keep')
        manifest=json.loads((source.parent/'manifest.json').read_text())
        self.assertEqual(manifest['quality_status'],'not_evaluated')
        self.assertTrue(manifest['source_quality_flags']['DQICorruptionDetected'])

    def test_fixed_download_hash_and_size_are_checked_before_publishing(self):
        response=io.BytesIO(self.content);response.geturl=lambda:example.URL
        with patch.object(example.urllib.request,'urlopen',return_value=response) as fetch,patch.object(example,'diagnose',return_value=self.result):
            example.verify_example(self.prefix,self.data,self.state)
        fetch.assert_called_once_with(example.URL,timeout=30)
        self.assertEqual((self.state/'cache/lunar-camera-example'/example.NAME).read_bytes(),self.content)

    def test_corrupt_cached_file_is_not_overwritten_or_diagnosed(self):
        source=self.source(b'bad')
        with patch.object(example.urllib.request,'urlopen') as fetch,patch.object(example,'diagnose') as diagnose:
            with self.assertRaises(ValidationError):example.verify_example(self.prefix,self.data,self.state)
        fetch.assert_not_called();diagnose.assert_not_called();self.assertEqual(source.read_bytes(),b'bad')

    def test_bad_download_and_redirect_never_publish_source(self):
        for content,url in ((b'bad',example.URL),(b'X'+self.content[1:],example.URL),
                            (self.content,'https://example.com/unexpected')):
            response=io.BytesIO(content);response.geturl=lambda:url
            with patch.object(example.urllib.request,'urlopen',return_value=response),patch.object(example,'diagnose') as diagnose:
                with self.assertRaises(ValidationError):example.verify_example(self.prefix,self.data,self.state)
            diagnose.assert_not_called();self.assertFalse((self.state/'cache/lunar-camera-example'/example.NAME).exists())

    def test_symlink_and_busy_diagnostic_are_rejected_before_network(self):
        source=self.source();source.unlink();source.symlink_to(FIXTURE.resolve())
        with patch.object(example.urllib.request,'urlopen') as fetch:
            with self.assertRaises(ValidationError):example.verify_example(self.prefix,self.data,self.state)
            with diagnostic_slot(self.state):
                with self.assertRaises(ValidationError):example.verify_example(self.prefix,self.data,self.state)
        fetch.assert_not_called()

    def test_failure_is_recorded_and_input_mutation_cannot_pass(self):
        source=self.source();failed=copy.deepcopy(self.result);failed.update(status='failed',point=None,error='missing kernel')
        with patch.object(example,'diagnose',return_value=failed):
            self.assertEqual(example.verify_example(self.prefix,self.data,self.state)['status'],'failed')
        def mutate(*args,**kwargs):source.write_bytes(b'changed');return self.result
        with patch.object(example,'diagnose',side_effect=mutate):
            with self.assertRaises(ValidationError):example.verify_example(self.prefix,self.data,self.state)
        self.assertEqual(json.loads((source.parent/'diagnostic.json').read_text())['status'],'failed')


@unittest.skipUnless(all(os.environ.get(k) for k in ('PLANETARY_TEST_LUNAR_PREFIX','PLANETARY_TEST_LUNAR_DATA','PLANETARY_TEST_LUNAR_EXAMPLE')),'需显式提供独立月球公共样例及环境')
class RealLunarExampleTests(unittest.TestCase):
    def test_pinned_shadowcam_south_pole_single_point_succeeds_readonly(self):
        source=Path(os.environ['PLANETARY_TEST_LUNAR_EXAMPLE'])
        self.assertEqual(source.stat().st_size,example.BYTES)
        self.assertEqual(example._digest(source),example.SHA256)
        with tempfile.TemporaryDirectory() as scratch:
            state=Path(scratch);cache=state/'cache/lunar-camera-example';cache.mkdir(parents=True)
            cube=cache/example.NAME;shutil.copyfile(source,cube)
            before=(cube.stat().st_mtime_ns,example._digest(cube))
            with patch.object(example.urllib.request,'urlopen',side_effect=AssertionError('真实验收不应下载')):
                result=example.verify_example(os.environ['PLANETARY_TEST_LUNAR_PREFIX'],os.environ['PLANETARY_TEST_LUNAR_DATA'],state)
            self.assertEqual(result['status'],'passed_single_point',result['error'])
            self.assertTrue(result['moon_target_declared'])
            self.assertEqual((result['point']['sample'],result['point']['line']),(1536.5,1))
            self.assertTrue(-88<result['point']['latitude']<-87)
            self.assertEqual(before,(cube.stat().st_mtime_ns,example._digest(cube)))


if __name__=='__main__':unittest.main()
