import hashlib
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench.domain import ValidationError
from planetary_workbench.filechecks import inspect_reference
from planetary_workbench.jobs import snapshot_for
from planetary_workbench.labels import LIMIT, parse_label, read_label
from planetary_workbench.service import WorkbenchService


ISIS = '''Object = IsisCube
  Object = Core
    StartByte = 65537
    Group = Dimensions
      Samples = 3144
      Lines = 83968
      Bands = 1
    End_Group
    Group = Pixels
      Type = Real
    End_Group
  End_Object
  Group = Instrument
    SpacecraftName = KPLO
    InstrumentId = ShadowCam
    TargetName = Moon
    StartTime = 2026-01-01T00:00:00Z
  End_Group
  Group = Archive
    ProductId = TEST_SC
  End_Group
End_Object
Object = History
  InstrumentId = WrongHistoryInstrument
End_Object
End
'''


def pds(pointer=None, target='MOON'):
    return ('PDS_VERSION_ID = PDS3\n' + (f'^IMAGE = ("{pointer}", 1)\n' if pointer else '') + f'''
MISSION_NAME = "Korea Pathfinder Lunar Orbiter"
INSTRUMENT_ID = SHADOWCAM
PRODUCT_ID = TEST_SC
TARGET_NAME = {target}
START_TIME = 2026-01-01T00:00:00Z
OBJECT = IMAGE
  LINE_SAMPLES = 3144
  LINES = 83968
  SAMPLE_BITS = 8
END_OBJECT = IMAGE
END
''')


class LabelTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.image=self.root/'small.img'

    def test_attached_isis_scope_and_end_boundary_without_reading_large_payload(self):
        path=self.root/'small.cub'
        with path.open('wb') as stream:
            stream.write(ISIS.encode());stream.seek(100*1024**2);stream.write(b'\xff')
        result=read_label(path)
        self.assertEqual(result['fields']['instrument'],'ShadowCam')
        self.assertEqual(result['fields']['samples'],3144)
        self.assertEqual(result['fields']['lines'],83968)
        self.assertEqual(result['label_bytes'],len(ISIS))
        self.assertEqual(result['sha256'],hashlib.sha256(ISIS.encode()).hexdigest())
        self.assertTrue(result['attached'])
        self.assertEqual(result['field_sources']['samples'],['ISISCUBE/CORE/DIMENSIONS/SAMPLES'])

    def test_detached_pds_pointer_identity_and_no_image_open(self):
        self.image.write_bytes(b'\xff\x00not decoded')
        label=self.image.with_suffix('.LBL');label.write_text(pds(self.image.name))
        original=Path.open
        def guard(path,*args,**kwargs):
            if path==self.image:raise AssertionError('分离标签读取不应打开影像')
            return original(path,*args,**kwargs)
        with patch.object(Path,'open',guard):result=read_label(self.image)
        self.assertFalse(result['attached']);self.assertEqual(result['format'],'pds3')
        self.assertEqual(result['fields']['sample_bits'],8)
        self.assertEqual(result['source_path'],str(label))

    def test_detached_wrong_external_or_missing_pointer_and_ambiguous_sources_rejected(self):
        self.image.write_bytes(b'not decoded');label=self.image.with_suffix('.lbl')
        for pointer in ('../other.img','/etc/passwd','other.img',None):
            label.write_text(pds(pointer))
            with self.subTest(pointer=pointer),self.assertRaises(ValidationError):read_label(self.image)
        label.write_text(pds(self.image.name));self.image.with_suffix('.LBL').write_text(pds(self.image.name))
        with self.assertRaises(ValidationError):read_label(self.image)

    def test_truncated_binary_and_invalid_structure_are_rejected(self):
        for content in [b'PDS_VERSION_ID = PDS3\n'+b' '*(LIMIT+1),
                        b'PDS_VERSION_ID = PDS3\n\xff\x00',
                        b'Object = IsisCube\nEnd\n',
                        b'PDS_VERSION_ID = PDS3\nEND_GROUP\nEND\n',
                        b'PDS_VERSION_ID = PDS3\nX = (1,2\nEND\n']:
            with self.subTest(content=content[:40]),self.assertRaises(ValidationError):parse_label(io.BytesIO(content))

    def test_multiline_comments_quotes_and_collection_do_not_terminate_early(self):
        content='''/* leading\n comment */\nPDS_VERSION_ID = PDS3
DESCRIPTION = "END\n/* quoted text */"
UNKNOWN = (1,\n2,\n3)
END /* final comment */
'''
        entries,text,count=parse_label(io.BytesIO(content.encode()+b'\xffbinary payload'))
        self.assertEqual(count,len(content));self.assertEqual(text,content)
        self.assertEqual(len(entries),3)

    def test_conflicting_dimension_unknown_target_and_time_are_preserved_as_warnings(self):
        self.image.write_text(pds().replace('TARGET_NAME = MOON','TARGET_NAME = MARS').replace('LINES = 83968','LINES = 83968\nLINES = 123').replace('2026-01-01T00:00:00Z','invalid-time'))
        result=read_label(self.image)
        self.assertNotIn('lines',result['fields']);self.assertEqual(result['fields']['target'],'MARS')
        self.assertTrue(any('时间格式' in w for w in result['warnings']))
        self.assertTrue(any('不是月球' in w for w in result['warnings']))

    def test_unsupported_format_and_symbolic_label_are_rejected(self):
        self.image.write_text('PDS_VERSION_ID = PDS4\nEND\n')
        with self.assertRaises(ValidationError):read_label(self.image)
        external=self.root/'external.lbl';external.write_text(pds(self.image.name))
        self.image.with_suffix('.lbl').symlink_to(external)
        with self.assertRaises(ValidationError):read_label(self.image)


class LabelCatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.image=self.root/'small.img';self.image.write_bytes(b'not decoded')
        self.label=self.image.with_suffix('.lbl');self.label.write_text(pds(self.image.name))
        self.service=WorkbenchService(self.root/'state');self.catalog=self.service.catalog
        self.task=self.service.store.create_task({'name':'标签测试','goal':'stereo_dem'})
        self.catalog.import_path(self.task['id'],str(self.image));self.product=self.catalog.list(self.task['id'])[0]
        self.catalog.select(self.task['id'],[self.product['id']])

    def read(self):return self.catalog.read_label(self.task['id'],self.product['id'])

    def test_explicit_read_persists_fields_provenance_and_csv_without_polluting_list(self):
        result=self.read();meta=result['metadata']
        self.assertEqual(meta['instrument'],'SHADOWCAM');self.assertEqual(meta['lines'],83968)
        self.assertIn('raw_label',meta['label_metadata']);self.assertTrue(result['selected'])
        listed=self.catalog.page(self.task['id'])['items'][0]['metadata']
        self.assertNotIn('raw_label',listed['label_metadata'])
        self.assertNotIn('metadata',self.catalog.references(self.task['id'])[0])
        self.assertTrue(self.catalog.references(self.task['id'])[0]['label_review']['read'])
        csv=self.catalog.export_csv(self.task['id']).decode('utf-8-sig')
        self.assertIn('label_sha256',csv);self.assertIn(str(self.label),csv)
        self.assertEqual(self.service.workflow(self.task['id'])['label_review']['read'],1)

    def test_label_change_invalidates_file_check_snapshot_and_reimport_discards_old_summary(self):
        self.read();reference=self.catalog.references(self.task['id'])[0]
        snapshot=snapshot_for(self.task,[reference])['inputs'][0]
        self.assertEqual(inspect_reference(snapshot,True)['status'],'attributes_match')
        self.label.write_text(pds(self.image.name).replace('83968','83969'))
        self.assertEqual(inspect_reference(snapshot,True)['status'],'metadata_changed')
        with self.assertRaises(ValidationError):self.read()
        self.catalog.import_path(self.task['id'],str(self.image))
        self.assertNotIn('label_metadata',self.catalog.detail(self.task['id'],self.product['id'])['metadata'])
        self.assertEqual(self.read()['metadata']['lines'],83969)

    def test_unchanged_reimport_keeps_label_metadata_without_reading_image(self):
        before=self.read()['metadata']
        with patch('planetary_workbench.catalog.read_label',side_effect=AssertionError('未改变的产品不应重读')):
            result=self.catalog.import_path(self.task['id'],str(self.image))
        self.assertEqual(result['unchanged'],1)
        self.assertEqual(self.catalog.detail(self.task['id'],self.product['id'])['metadata'],before)

    def test_sidecar_conflicts_retained_and_actual_non_moon_label_blocks_plan(self):
        Path(str(self.image)+'.meta.json').write_text(json.dumps({'instrument':'OTHER','product_id':'USER_PRODUCT'}))
        self.label.write_text(pds(self.image.name,'MARS'))
        self.catalog.import_path(self.task['id'],str(self.image));meta=self.read()['metadata']
        self.assertEqual(meta['instrument'],'OTHER');self.assertEqual(meta['label_metadata']['fields']['instrument'],'SHADOWCAM')
        self.assertIn('instrument',meta['label_conflicts'])
        plan=self.service.workflow(self.task['id'])
        self.assertEqual(plan['label_review']['non_moon'],1);self.assertEqual(plan['label_review']['conflicts'],1)
        self.assertFalse(plan['runnable']);self.assertTrue(any('不是月球' in x for x in plan['nodes'][0]['blockers']))

    def test_parse_failure_never_overwrites_existing_index(self):
        before=self.catalog.detail(self.task['id'],self.product['id'])
        self.label.write_text('not a label')
        with self.assertRaises(ValidationError):self.read()
        self.assertEqual(self.catalog.detail(self.task['id'],self.product['id']),before)

    def test_unrecognized_user_fields_do_not_shadow_recognized_label_dimensions(self):
        Path(str(self.image)+'.meta.json').write_text(json.dumps({'lines':'unknown extension','instrument':'USER'}))
        self.catalog.import_path(self.task['id'],str(self.image));meta=self.read()['metadata']
        self.assertEqual(meta['lines'],83968);self.assertEqual(meta['raw_metadata']['lines'],'unknown extension')
        self.assertEqual(meta['instrument'],'USER')

    def test_unreadable_label_reports_validation_failure_without_mutating_index(self):
        with patch('planetary_workbench.catalog.read_label',side_effect=PermissionError('denied')),self.assertRaises(ValidationError):self.read()
        self.assertNotIn('label_metadata',self.catalog.detail(self.task['id'],self.product['id'])['metadata'])

    def test_changed_input_during_read_never_publishes_summary(self):
        original=read_label
        def concurrent(path):
            result=original(path);self.image.write_bytes(b'changed size after reading');return result
        with patch('planetary_workbench.catalog.read_label',side_effect=concurrent),self.assertRaises(ValidationError):self.read()
        self.assertNotIn('label_metadata',self.catalog.detail(self.task['id'],self.product['id'])['metadata'])

    def test_real_audit_worker_detects_changed_label_and_rejects_stale_resume(self):
        self.read();self.label.write_text(pds(self.image.name).replace('83968','10000'))
        run=self.service.jobs.start(self.task['id']);deadline=time.monotonic()+8
        while time.monotonic()<deadline:
            finished=self.service.jobs.get(self.task['id'],run['id'])
            if finished['status'] not in ('queued','running'):break
            time.sleep(.02)
        self.assertEqual(finished['status'],'failed')
        self.assertEqual(finished['report']['inputs'][0]['file_status'],'metadata_changed')
        self.catalog.import_path(self.task['id'],str(self.image));self.read()
        with self.assertRaises(ValidationError):self.service.jobs.start(self.task['id'],resume_from=run['id'])


if __name__=='__main__':unittest.main()
