import tempfile
import unittest
from pathlib import Path

from planetary_workbench.domain import ValidationError
from planetary_workbench.region_files import expand_region_files


class RegionFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)

    def make(self,extensions=('.shp','.shx','.dbf','.prj','.cpg')):
        for extension in extensions:(self.root/('area'+extension)).write_bytes(b'fixture')
        return self.root/'area.shp'

    def test_one_shp_expands_to_existing_case_insensitive_companions_without_changes(self):
        shp=self.make(('.shp','.SHX','.Dbf','.PRJ','.cpg'))
        before={p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in self.root.iterdir()}
        files=expand_region_files([shp]);self.assertEqual(len(files),5)
        self.assertEqual(before,{p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in self.root.iterdir()})

    def test_missing_prj_is_visible_instead_of_guessing_crs(self):
        shp=self.make(('.shp','.shx','.dbf'))
        with self.assertRaisesRegex(ValidationError,'.prj'):expand_region_files([shp])

    def test_mixed_datasets_and_duplicate_case_are_rejected(self):
        shp=self.make();other=self.root/'other.shp';other.touch()
        with self.assertRaises(ValidationError):expand_region_files([shp,other])
        (self.root/'area.SHX').touch()
        with self.assertRaisesRegex(ValidationError,'重复'):expand_region_files([shp])

    def test_limits_and_non_shp_inputs(self):
        shp=self.make()
        with shp.open('wb') as stream:stream.truncate(2*1024**2+1)
        with self.assertRaisesRegex(ValidationError,'上限'):expand_region_files([shp])
        self.assertEqual(expand_region_files([str(self.root/'region.zip')]),[str(self.root/'region.zip')])


if __name__=='__main__':unittest.main()
