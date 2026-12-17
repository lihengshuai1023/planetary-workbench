import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from planetary_workbench.domain import ValidationError
from planetary_workbench.isis_download import remote_size,download,default_filters,prepare_overlay
from test_environment import populate


class IsisDownloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.prefix=self.root/'prefix';populate(self.prefix)

    def test_size_has_one_source_and_no_destination_with_pinned_installed_filters(self):
        with patch('planetary_workbench.isis_download.subprocess.run',return_value=SimpleNamespace(stdout=json.dumps({'bytes':123,'count':2}))) as execute:
            self.assertEqual(remote_size(self.prefix,'base',self.root,{}),123)
        args=execute.call_args.args[0]
        self.assertEqual(args[args.index('size')+1],'base:')
        self.assertNotIn(str(self.root),args);self.assertIn('--filter=- archive/**',args)

    def test_exact_file_query_requires_unique_nonempty_object(self):
        for response in ({'bytes':0,'count':0},{'bytes':20,'count':2},{'bytes':-1,'count':1}):
            with patch('planetary_workbench.isis_download.subprocess.run',return_value=SimpleNamespace(stdout=json.dumps(response))),self.assertRaises(ValidationError):
                remote_size(self.prefix,'kplo',self.root,{},'kernels/spk/needed.bsp')

    def test_exact_download_is_copyto_and_cannot_write_outside_new_root(self):
        target=self.root/'staged';target.mkdir()
        with patch('planetary_workbench.isis_download.subprocess.run') as execute:
            download(self.prefix,'kplo',target,self.root,{},'kernels/spk/needed.bsp')
        args=execute.call_args.args[0]
        self.assertIn('copyto',args);self.assertIn('kplo:kernels/spk/needed.bsp',args)
        self.assertIn(str(target/'kplo/kernels/spk/needed.bsp'),args)
        with self.assertRaises(ValidationError):download(self.prefix,'kplo',target,self.root,{},'../../outside.bsp')

    def test_filter_source_is_literal_data_never_executed(self):
        marker=self.root/'do-not-create'
        (self.prefix/'bin/downloadIsisData').write_text(f"filter_list = __import__('pathlib').Path({str(marker)!r}).touch()\n")
        with self.assertRaises(ValidationError):default_filters(self.prefix)
        self.assertFalse(marker.exists())

    def test_overlay_preserves_siblings_and_only_missing_branch_is_writable(self):
        old=self.root/'old';(old/'kplo/kernels/spk').mkdir(parents=True);(old/'kplo/kernels/spk/existing.bsp').write_bytes(b'old')
        (old/'base').mkdir();new=self.root/'new';new.mkdir()
        prepare_overlay(old,new,'kplo/kernels/spk/needed.bsp')
        self.assertTrue((new/'base').is_symlink());self.assertTrue((new/'kplo/kernels/spk/existing.bsp').is_symlink())
        (new/'kplo/kernels/spk/needed.bsp').write_bytes(b'new')
        self.assertFalse((old/'kplo/kernels/spk/needed.bsp').exists())
        self.assertEqual((old/'kplo/kernels/spk/existing.bsp').read_bytes(),b'old')


if __name__=='__main__':unittest.main()
