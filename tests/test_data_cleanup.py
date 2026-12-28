"""仅在临时任务库生成真实格式的底图缓存和模拟 LRO 核。"""

import fcntl
import hashlib
import io
import json
import os
import tempfile
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from planetary_workbench.data_cleanup import DataCleanup, PREVIEW_SECONDS
from planetary_workbench.data_inventory import DataInventory
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.store import TaskStore


class TileResponse(io.BytesIO):
    def geturl(self):
        return 'https://trek.nasa.gov/tiles/Moon/example'


class DataCleanupTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, ISISDATA='')
        environment.start()
        self.addCleanup(environment.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inventory = DataInventory(TaskStore(self.root))
        self.cleanup = DataCleanup(self.inventory)

    def tile(self, x=0, days=0):
        stamp = time.time() - days * 86400
        with Image.new('RGB', (256, 256), (31, 88, 130)) as image, io.BytesIO() as stream:
            image.save(stream, format='PNG')
            with (patch('planetary_workbench.lunar_tiles.urllib.request.urlopen',
                        return_value=TileResponse(stream.getvalue())),
                  patch('planetary_workbench.data_inventory.now', return_value=datetime.fromtimestamp(stamp, UTC).isoformat())):
                self.cleanup.tiles.tile('wac', 1, 0, x)
        path = self.root / f'cache/lunar-tiles/wac/1/0/{x}.png'
        if days:
            for item in (path, path.with_suffix('.json')):
                os.utime(item, (stamp, stamp))
        return path

    def kernel(self):
        directory = self.root / 'lro-spice'
        directory.mkdir(exist_ok=True)
        body = b'DAF/CK' + b'\x00' * 1018
        name = 'lrolc_2020001_2020031_v01.bc'
        digest = hashlib.md5(body, usedforsecurity=False).hexdigest()
        path = directory / (digest + '-' + name)
        path.write_bytes(body)
        path.with_suffix('.size.json').write_text(json.dumps({'size': len(body)}))
        (directory / 'index.json').write_text(json.dumps({'entries': [{'md5': digest, 'name': name}]}))
        return path

    def kplo_kernel(self):
        folder = self.root / 'kplo-spice'
        folder.mkdir(exist_ok=True)
        path = folder / 'kplo_d_20241001_20241002_v01.bsp'
        body = b'DAF/SPK' + b'\x00' * 1017
        path.write_bytes(body)
        etag = hashlib.md5(body, usedforsecurity=False).hexdigest()
        path.with_suffix('.bsp.etag.json').write_text(json.dumps({'size': len(body), 'etag': etag}))
        return path

    def select(self, *paths):
        return {'ids': [hashlib.sha256(os.fsencode(path)).hexdigest() for path in paths]}

    def preview(self, *paths):
        summary = self.inventory.refresh()
        self.assertTrue(summary['complete'], summary)
        return self.cleanup.preview(self.select(*paths))

    def execute(self, plan):
        return self.cleanup.execute({'token': plan['token'], 'confirm': True})

    def test_finished_control_candidates_are_optional_but_restarts_and_versions_are_not(self):
        from planetary_workbench import control_cache
        from planetary_workbench.auditstate import atomic_json
        control=self.root/"control"
        run=control/"task"/("a"*32)
        cache=run/"cache"
        cache.mkdir(parents=True)
        lock=control/"slot.lock"
        lock.touch()
        state=dict(id=run.name,task_id="task",guided="r",status="succeeded",failed_pairs=[],
                   resumable=False,plan_sha256="c"*64)
        q=cache/"pair-0-1.json"
        other=cache/"pair-1-2.json"
        outside=cache/"pair-0-2.json"
        version=run/"versions"/"v"/"network.json"
        version.parent.mkdir(parents=True)
        for p in q,other,outside,version:
            atomic_json(p,{"demo":p.name})
        plan=dict(schedule=dict(count=2,total=3,guided=dict(support={"width":12}),
                  pairs=[dict(left=0,right=1,planned=True),dict(left=1,right=2,planned=True)]))
        self.assertTrue(control_cache.publish(run,state,plan,lambda:None))
        atomic_json(run/"state.json",state)
        self.inventory.configure(dict(idle_days=0))
        preview=self.preview(q,other,outside,version)
        self.assertEqual(preview["eligible_count"],2,preview)
        self.assertEqual(self.cleanup.recommendations()["count"],2)
        with lock.open("rb") as stream:
            fcntl.flock(stream,fcntl.LOCK_EX)
            self.assertEqual(self.execute(preview)["removed_count"],0)
        state["resumable"]=True
        atomic_json(run/"state.json",state)
        self.assertEqual(self.preview(q,other)["eligible_count"],0)
        state["resumable"]=False
        atomic_json(run/"state.json",state)
        # A changed proposal is neither usable as evidence nor removable.
        atomic_json(other,{"demo":"altered"})
        preview=self.preview(q,other,outside,version)
        self.assertEqual(preview["eligible_count"],1,preview)
        self.assertEqual(self.execute(preview)["removed_count"],1)
        self.assertFalse(q.exists())
        self.assertTrue(all(p.exists() for p in [other,outside,version,cache/control_cache.INDEX]))
        self.assertNotIn(q.name,control_cache.available(run,state))

    def test_held_queue_claim_after_cleanup_preview_pins_spice_until_cancelled(self):
        from planetary_workbench import compute_queue as cq, compute_engine as engine
        path=self.kernel()
        preview=self.preview(path)
        self.assertEqual(preview["eligible_count"],1)
        store=self.inventory.store
        tid=store.create_task({"name":"月球长任务"})["id"]
        spec=dict(cpu=1,ram_mib=1024,scratch_mib=512,gpu=False)
        plan=dict(images=[dict(lro_archive=dict(ck=dict(zip(("md5","name"),path.name.split("-",1)))) )])
        keys=engine.input_keys(self.root,plan)
        self.assertEqual(keys,self.select(path)["ids"])
        info=dict(engine="production",token="held",minimum=spec,_input_keys=keys)
        with store.connection() as db:
            cq.schema(db)
            job=cq.create(db,tid,info,{},spec,1)
        self.assertNotIn("_input_keys",job["info"])
        self.assertEqual(self.execute(preview)["removed_count"],0)
        self.assertTrue(path.exists())
        self.assertEqual(self.preview(path)["protected_count"],1)
        with store.connection() as db:
            cq.save(db,job,status="cancelled")
        self.assertEqual(self.preview(path)["eligible_count"],1)

    def test_idle_frequency_capacity_and_locked_sidecar(self):
        used, idle, locked, fresh = self.tile(0, 40), self.tile(1, 40), self.tile(2, 90), self.tile(3)
        summary = self.inventory.refresh()
        self.inventory.set_locked(dict(self.select(locked.with_suffix('.json')), locked=True))
        self.inventory.record_use([used])
        self.inventory.configure({'idle_days': 10})
        report = self.cleanup.recommendations()
        self.assertEqual([v['path'] for v in report['items']], [str(idle)])
        self.assertEqual(report['cache_bytes'], summary['cache_bytes'])
        self.inventory.configure({'cache_limit_bytes': summary['cache_bytes'] - 1, 'idle_days': 100})
        report = self.cleanup.recommendations()
        self.assertEqual(report['count'], 1)
        self.assertEqual(report['excess_bytes'], 1)
        self.assertEqual(report['items'][0]['path'], str(idle))
        self.assertEqual(report['items'][0]['reason'], '缓存容量超限')
        with patch('planetary_workbench.data_cleanup.time.time', return_value=time.time() + 120 * 86400):
            ranked = self.cleanup.recommendations()['items']
        self.assertEqual([v['path'] for v in ranked], list(map(str, (idle, fresh, used))))
        self.assertTrue(all(p.is_file() for p in (used, idle, locked, fresh)))

    def test_manual_duplicate_scan_hashes_whole_files_and_skips_changed_paths(self):
        a, b, changed = self.tile(0), self.tile(1), self.tile(2)
        self.inventory.refresh()
        previous = changed.stat()
        changed.write_bytes(changed.read_bytes()[:-1] + b'!')
        os.utime(changed, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        report = self.cleanup.duplicates(self.select(a, b, changed))
        self.assertEqual((report['count'], report['scanned'], report['skipped']), (1, 2, 1))
        self.assertEqual(report['groups'][0]['sha256'], hashlib.sha256(a.read_bytes()).hexdigest())
        self.assertEqual(report['duplicate_bytes'], b.stat().st_size)
        self.inventory.refresh()
        report = self.cleanup.duplicates(self.select(a, b, changed))
        self.assertEqual((report['count'], report['scanned'], report['skipped']), (1, 3, 0))
        self.assertEqual({v['path'] for v in report['groups'][0]['items']}, {str(a), str(b)})
        b.unlink()
        os.link(a, b)
        self.inventory.refresh()
        self.assertEqual(self.cleanup.duplicates(self.select(a, b))['count'], 0)
        self.assertEqual(self.preview(a, b)['eligible_count'], 0)

    def test_single_use_confirmation_estimate_and_durable_audit(self):
        tile, kernel = self.tile(), self.kernel()
        record = tile.with_suffix('.json')
        expected = sum(p.stat().st_blocks * 512 for p in (tile, record, kernel))
        plan = self.preview(tile, kernel)
        self.assertEqual(plan['eligible_count'], 2, plan)
        self.assertEqual(plan['items'][0]['related_paths'], [str(record)])
        self.assertEqual(plan['estimated_bytes'], expected)
        for payload in ({'token': plan['token']}, {'confirm': 1, 'token': plan['token']},
                        {'confirm': True, 'token': plan['token'], 'ids': []}):
            with self.assertRaises(ValidationError):
                self.cleanup.execute(payload)
        self.assertTrue(tile.exists() and record.exists() and kernel.exists())
        result = self.execute(plan)
        self.assertEqual(result['removed_count'], 2, result)
        self.assertEqual(result['released_bytes'], expected)
        self.assertFalse(tile.exists() or record.exists() or kernel.exists())
        self.assertTrue(tile.with_suffix('.lock').exists())
        self.assertTrue(kernel.with_suffix('.size.json').exists())
        self.assertEqual(DataCleanup(self.inventory).history()[0]['id'], result['id'])
        self.assertEqual(DataCleanup(self.inventory).history(result['id']), result)
        with self.assertRaises(ConflictError):
            self.execute(plan)

    def test_post_commit_scan_failure_does_not_turn_removal_into_error(self):
        path = self.tile()
        plan = self.preview(path)
        with patch.object(self.inventory, 'refresh', side_effect=[self.inventory.refresh(), OSError('busy')]):
            receipt = self.execute(plan)
        self.assertFalse(path.exists() or path.with_suffix('.json').exists())
        self.assertEqual(receipt['removed_count'], 1)
        self.assertIn('busy', receipt.pop('refresh_warning'))
        self.assertEqual(self.cleanup.history(receipt['id']), receipt)
        with self.assertRaises(ConflictError):
            self.execute(plan)

    def test_scene_kernel_coverage_cache_and_references_created_after_preview(self):
        kplo, lro = self.kplo_kernel(), self.kernel()
        lro.with_suffix('.size.json').unlink()
        plan = self.preview(kplo, lro)
        self.assertEqual(plan['eligible_count'], 2)
        view = self.root / 'auxiliary' / 'views' / ('a' * 32)
        view.mkdir(parents=True)
        (view / '.workbench-files.json').write_text(json.dumps({'task_id': 'one', 'paths': [str(lro)]}))
        (view / 'shared.bsp').symlink_to(kplo)
        self.assertEqual(self.execute(plan)['skipped_count'], 2)
        self.assertTrue(kplo.is_file() and lro.is_file())

    def test_kplo_checksum_and_lro_without_legacy_size_sidecar(self):
        kplo, lro = self.kplo_kernel(), self.kernel()
        lro.with_suffix('.size.json').unlink()
        self.inventory.refresh()
        self.inventory.configure({'idle_days': 0})
        self.assertEqual(self.cleanup.recommendations()['count'], 2)
        self.assertEqual(self.execute(self.preview(kplo, lro))['removed_count'], 2)
        self.assertFalse(kplo.exists() or lro.exists())
        self.kplo_kernel()
        kplo.write_bytes(kplo.read_bytes()[:-1] + b'!')
        self.assertEqual(self.preview(kplo)['eligible_count'], 0)

    def test_protected_imports_and_shared_activity_are_never_targets(self):
        kernel = self.kernel()
        imported = self.root / 'auxiliary' / 'imports' / 'lro' / 'kernels' / 'ck' / kernel.name
        imported.parent.mkdir(parents=True)
        imported.write_bytes(kernel.read_bytes())
        for task in ('one', 'two'):
            self.inventory.record_use(kernel, task)
        plan = self.preview(kernel, imported)
        self.assertEqual(plan['items'][0]['task_ids'], ['one', 'two'])
        self.assertEqual(plan['protected_count'], 2)
        self.assertEqual(self.cleanup.duplicates(self.select(kernel, imported))['count'], 1)
        self.assertEqual(self.execute(plan)['removed_count'], 0)
        self.assertTrue(kernel.exists() and imported.exists())

    def test_journal_must_be_writable_before_removing(self):
        path = self.tile()
        plan = self.preview(path)
        with patch('planetary_workbench.data_cleanup._record', side_effect=OSError('journal unavailable')):
            with self.assertRaises(OSError):
                self.execute(plan)
        self.assertTrue(path.exists())

    def test_joint_selection_and_new_lock_during_verification(self):
        tile = self.tile()
        record = tile.with_suffix('.json')
        plan = self.preview(record, tile)
        self.assertEqual((plan['eligible_count'], plan['protected_count']), (1, 0))
        self.assertEqual(plan['items'][0]['related_paths'], [str(record)])
        peer = DataInventory(self.inventory.store)
        verify = self.cleanup._validate_tile

        def lock_during_verification(*args):
            verify(*args)
            peer.set_locked(dict(self.select(record), locked=True))

        with patch.object(self.cleanup, '_validate_tile', side_effect=lock_during_verification):
            result = self.execute(plan)
        self.assertEqual(result['skipped_count'], 1)
        self.assertTrue(tile.exists() and record.exists())

    def test_expiry_invalid_selection_and_no_direct_path(self):
        path = self.tile()
        plan = self.preview(path)
        key = self.select(path)['ids'][0]
        for payload in (None, {}, {'path': str(path)}, {'ids': [str(path)]}, {'ids': [key, key]}, {'ids': ['f' * 64]}):
            with self.assertRaises(ValidationError):
                self.cleanup.preview(payload)
        with patch('planetary_workbench.data_cleanup.time.monotonic',
                   return_value=time.monotonic() + PREVIEW_SECONDS + 1):
            with self.assertRaises(ConflictError):
                self.execute(plan)
        self.assertTrue(path.exists())

    def test_changes_since_preview_are_skipped_and_new_permissions_are_not_inherited(self):
        replaced, locked, touched, protected = [self.tile(i) for i in range(4)]
        self.inventory.refresh()
        self.inventory.set_locked(dict(self.select(protected), locked=True))
        plan = self.preview(replaced, locked, touched, protected)
        self.assertEqual(plan['eligible_count'], 3)
        replacement = replaced.with_suffix('.new')
        replacement.write_bytes(replaced.read_bytes())
        replacement.replace(replaced)
        self.inventory.set_locked(dict(self.select(locked.with_suffix('.json')), locked=True))
        self.inventory.record_use([touched])
        self.inventory.set_locked(dict(self.select(protected), locked=False))
        report = self.execute(plan)
        self.assertEqual(report['skipped_count'], 4, report)
        self.assertTrue(all(p.exists() for p in (replaced, locked, touched, protected)))

    def test_pending_download_bad_source_corruption_and_active_writer(self):
        partial, unknown, busy = [self.tile(i) for i in range(3)]
        partial.with_suffix('.part').write_bytes(b'work')
        record = unknown.with_suffix('.json')
        record.write_text(json.dumps(dict(json.loads(record.read_text()), source_url='untrusted')))
        kernel = self.kernel()
        kernel.write_bytes(kernel.read_bytes()[:-1] + b'x')
        with busy.with_suffix('.lock').open('a') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            report = self.preview(partial, unknown, busy, kernel)
        self.assertEqual(report['protected_count'], 4, report)
        self.assertEqual(self.execute(report)['removed_count'], 0)
        self.assertTrue(all(p.exists() for p in (partial, unknown, busy, kernel)))

    def test_production_auxiliary_lock_and_incomplete_inventory_prevent_cleanup(self):
        kernel = self.kernel()
        for lock in (self.root / 'production' / 'production.lock', self.root / 'auxiliary.lock'):
            plan = self.preview(kernel)
            self.assertEqual(plan['eligible_count'], 1)
            with lock.open('a') as stream:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(self.execute(plan)['removed_count'], 0)
        plan = self.preview(kernel)
        with patch.object(self.inventory, 'refresh', return_value={'complete': False}):
            self.assertEqual(self.execute(plan)['removed_count'], 0)
        self.assertTrue(kernel.exists())

    def test_symlink_swap_after_preview_does_not_touch_user_file(self):
        path = self.tile()
        plan = self.preview(path)
        moved = self.root / 'user'
        path.parent.rename(moved)
        path.parent.symlink_to(moved)
        self.assertEqual(self.execute(plan)['removed_count'], 0)
        self.assertTrue((moved / path.name).exists())

    def test_final_same_name_replacement_is_restored(self):
        path = self.tile()
        plan = self.preview(path)
        original_rename = os.rename

        def replace_before_isolation(src, dst, **kwargs):
            if src == path.name:
                path.replace(path.with_suffix('.old'))
                path.write_bytes(b'not cached data')
            original_rename(src, dst, **kwargs)

        with patch('planetary_workbench.data_cleanup.os.rename', side_effect=replace_before_isolation):
            result = self.execute(plan)
        self.assertEqual(result['removed_count'], 0, result)
        self.assertEqual(path.read_bytes(), b'not cached data')
        self.assertTrue(path.with_suffix('.json').exists())


if __name__ == '__main__':
    unittest.main()
