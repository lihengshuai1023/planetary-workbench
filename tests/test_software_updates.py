"""Offline, signed two-edition upgrade fixtures. No production data or network."""
import base64
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import update_transfer as transfer
from planetary_workbench.domain import ValidationError
from planetary_workbench.update_bundle import INDEX, KEY, PACK, verified, version, validate
from planetary_workbench.update_launcher import BASE, record, select, storage
from planetary_workbench.updates import UpdateManager
from scripts.release_updates import build_update, init_key


class Response(io.BytesIO):
    def __init__(self, raw, status=200, content_range=""):
        super().__init__(raw)
        self.status = status
        self.headers = {"Content-Range": content_range}


def application(folder, release):
    package = folder/"planetary_workbench"
    (package/"web").mkdir(parents=True)
    (folder/"components").mkdir()
    (folder/"components/distribution").write_text(release)
    (folder/"docs").mkdir()
    (folder/"scripts").mkdir()
    (package/"__init__.py").write_text(f'__version__ = "{release}"\n')
    (package/"__main__.py").write_text("print('hello')")
    (package/"updates.py").write_text("pass\n")
    (package/"web/index.html").write_text("test")
    (package/"web/app.js").write_text("v"+release)


class SoftwareUpdates(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name)
        env = patch.dict(os.environ, XDG_DATA_HOME=str(self.base/"data"))
        env.start()
        self.addCleanup(env.stop)
        self.key = self.base/"sign"/"key"
        self.release = self.base/"published"
        self.release.mkdir()
        self.install = self.base/"lite"
        self.other = self.base/"full"
        self.source = self.base/"new"
        self.home = storage(self.install)
        application(self.install, "1.1.9")
        application(self.source, "1.1.10")
        (self.install/"planetary_workbench/obsolete.py").write_text("prior")
        (self.source/"planetary_workbench/new.py").write_text("added")
        with contextlib.redirect_stdout(io.StringIO()):
            init_key(self.key)
            build_update(self.source, self.release, "1.1.10", self.key)
        shutil.copyfile(self.source/"components"/KEY, self.install/"components"/KEY)
        shutil.copytree(self.install, self.other)
        (self.other/"components/full").write_bytes(b"scientific data")
        self.raw = (self.release/INDEX).read_bytes()
        self.stream = (self.release/PACK).read_bytes()
        self.meta = dict(tag_name="v1.1.10", body="改进", assets=[
            dict(name=n, state="uploaded") for n in [INDEX,PACK]])
        self.calls = []
        mock = patch.object(transfer,"request",side_effect=self.request)
        self.mock = mock.start()
        self.addCleanup(mock.stop)
        self.manager = UpdateManager(self.install,"1.1.9",enabled=True)

    def request(self,url,interval=None):
        if url==transfer.LATEST:
            return Response(json.dumps(self.meta).encode())
        if url.endswith(INDEX):
            return Response(self.raw)
        assert url.endswith(PACK)
        start, end = interval
        self.calls.append(interval)
        return Response(self.stream[start:end+1],206,f"bytes {start}-{end}/{len(self.stream)}")

    def run_job(self,action="check",manager=None):
        manager = manager or self.manager
        manager.action(action,{"version":"1.1.10"})
        if manager.thread:
            manager.thread.join(6)
            self.assertFalse(manager.thread.is_alive())
        return manager.status()

    def stage(self,manager=None):
        self.assertEqual(self.run_job(manager=manager)["phase"],"available")
        s=self.run_job("download",manager)
        self.assertEqual(s["pending"],"1.1.10",s)

    def test_only_new_changed_files_and_both_editions(self):
        old = self.install/"planetary_workbench"
        marker=self.base/"data/planetary-workbench/tasks/important"
        marker.parent.mkdir(parents=True)
        marker.write_text("任务及原片")
        for install in (self.install,self.other):
            with self.subTest(install=install):
                manager=UpdateManager(install,"1.1.9",enabled=True)
                state=self.run_job(manager=manager)
                self.assertEqual((state["changed"],state["reused"]),(3,3))
                self.calls.clear()
                self.stage(manager)
                self.assertEqual(sum(b-a+1 for a,b in self.calls),state["total"])
                self.assertLess(state["total"], len(self.stream))
                home=storage(install)
                self.assertEqual(select(install,home,False),install)
                new=select(install,home,True)
                self.assertNotEqual(new,install)
                self.assertFalse((new/"planetary_workbench/obsolete.py").exists())
                self.assertTrue((new/"planetary_workbench/new.py").exists())
                self.assertTrue((old/"obsolete.py").exists())
                self.assertEqual((new/"components/full").exists(),install==self.other)
                after=UpdateManager(new,"1.1.10",enabled=True)
                self.assertEqual(after.action("ready",{})["previous"],"1.1.9")
                self.assertEqual(select(install,home,True),new)
                after.action("rollback",{"version":"1.1.9"})
                self.assertEqual(select(install,home,False),new)
                self.assertEqual(select(install,home,True),install)
                manager.action("ready",{})
                self.assertEqual(marker.read_text(),"任务及原片")

    def test_unacknowledged_or_tampered_candidate_rolls_back(self):
        self.stage()
        new=select(self.install,self.home,True)
        self.assertNotEqual(new,self.install)
        self.assertEqual(select(self.install,self.home,True),self.install)
        self.assertIn("自动回退",self.manager.status()["message"])
        self.stage()
        with record(self.home) as state:
            saved=self.home/state["pending"]
        (saved/"planetary_workbench/new.py").write_text("modified")
        self.assertEqual(select(self.install,self.home,True),self.install)
        self.assertIn("核验失败",self.manager.status()["message"])

    def test_unsigned_or_altered_and_traversal_rejected(self):
        with self.assertRaises(ValidationError):
            verified(self.raw,self.install/"components"/KEY,"1.2.0")
        env=json.loads(self.raw)
        doc=json.loads(base64.b64decode(env["payload"]))
        doc["files"][0]["path"]="planetary_workbench/../tasks"
        with self.assertRaises(ValidationError):
            validate(doc,"1.1.10")
        env["payload"]=base64.b64encode(json.dumps(doc).encode()).decode()
        self.raw=json.dumps(env).encode()
        self.assertEqual(self.run_job()["phase"],"error")
        self.assertFalse(self.manager.status()["pending"])
        self.assertFalse(self.calls)

    def test_bad_payload_cannot_be_activated(self):
        self.assertEqual(self.run_job()["phase"],"available")
        self.stream=b"x"*len(self.stream)
        s=self.run_job("download")
        self.assertEqual(s["phase"],"error")
        self.assertFalse(s["pending"])
        self.assertEqual(select(self.install,self.home,True),self.install)

    def test_interrupted_download_and_resume(self):
        self.run_job()
        def broken(url, interval):
            start,end=interval
            self.calls.append(interval)
            return Response(self.stream[start:start+1],206,f"bytes {start}-{end}/{len(self.stream)}")
        self.mock.side_effect=broken
        with patch.object(transfer.time,"sleep"):
            self.assertTrue(self.run_job("download")["retry"])
        self.mock.side_effect=self.request
        self.assertEqual(self.run_job("download")["pending"],"1.1.10")
        self.assertEqual(self.calls[3][0],self.calls[0][0]+3)
        self.assertFalse(self.manager.action("discard",{"version":"1.1.10"})["pending"])

    def test_pause_and_continue_only_remaining_intervals(self):
        self.run_job()
        def pause_after_request(url, interval):
            response = self.request(url, interval)
            self.manager.action("pause", {"version":"1.1.10"})
            return response
        self.mock.side_effect = pause_after_request
        paused = self.run_job("download")
        self.assertEqual(paused["phase"], "paused")
        self.assertFalse(paused["pending"])
        self.assertGreater(paused["done"], 0)
        with record(self.home) as state:
            state["last"] = 0
        self.assertEqual(self.run_job("daily")["phase"], "paused")
        self.mock.side_effect = self.request
        self.assertEqual(self.run_job("download")["pending"], "1.1.10")
        self.assertEqual(sum(b-a+1 for a,b in self.calls), paused["total"])

    def test_no_range_falls_back_to_program_only(self):
        self.run_job()
        self.mock.side_effect=lambda url,interval:Response(self.stream)
        self.assertEqual(self.run_job("download")["pending"],"1.1.10")

    def test_wrong_range_rejected(self):
        self.run_job()
        self.mock.side_effect=lambda url,interval:Response(self.stream,206,"bytes 1-2/3")
        self.assertIn("位置",self.run_job("download")["error"])

    def test_daily_and_manual_skip(self):
        self.manager.action("auto",{"value":False})
        self.run_job("daily")
        self.mock.assert_not_called()
        self.manager.action("auto",{"value":True})
        self.assertEqual(self.run_job("daily")["phase"],"available")
        self.manager.action("skip",{"version":"1.1.10"})
        self.mock.reset_mock()
        self.run_job("daily")
        self.mock.assert_not_called()
        with record(self.home) as state:state["last"]=0
        self.assertEqual(self.run_job("daily")["phase"],"idle")
        self.assertEqual(self.run_job()["phase"],"available")
        self.manager.action("later",{"version":"1.1.10"})
        self.assertEqual(self.run_job("daily")["phase"],"idle")

    def test_old_release_source_and_conflicts(self):
        self.assertGreater(version("1.1.10"),version("1.1.9"))
        self.meta["tag_name"]="v1.0.0"
        self.assertEqual(self.run_job()["phase"],"current")
        self.meta["tag_name"]="v1.1.10"
        self.meta["assets"]=[]
        self.assertEqual(self.run_job()["phase"],"manual")
        with self.assertRaises(ValidationError):
            self.manager.action("download",{"version":"1.1.10"})
        src=UpdateManager(self.base/"src","1.1.9.dev0",enabled=True)
        self.assertEqual(self.run_job(manager=src)["phase"],"manual")
        self.assertFalse(src.status()["auto"])

    def test_parallel_install_lock(self):
        self.run_job()
        with (self.home/"download.lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            self.assertIn("另一个",self.run_job("download")["error"])
        self.assertFalse(self.manager.status()["pending"])
        self.assertFalse(self.calls)

    def test_two_successive_updates_return_to_immediate_predecessor(self):
        self.stage()
        first = select(self.install,self.home,True)
        newer = UpdateManager(first,"1.1.10",enabled=True)
        newer.action("ready",{})
        next_release = self.base/"next"
        application(next_release,"1.1.11")
        with contextlib.redirect_stdout(io.StringIO()):
            build_update(next_release,self.release,"1.1.11",self.key)
        self.raw = (self.release/INDEX).read_bytes()
        self.stream = (self.release/PACK).read_bytes()
        self.meta["tag_name"]="v1.1.11"
        self.assertEqual(self.run_job(manager=newer)["phase"],"available")
        newer.action("download",{"version":"1.1.11"})
        newer.thread.join(5)
        self.assertEqual(newer.status()["pending"],"1.1.11")
        second = select(self.install,self.home,True)
        self.assertNotIn(second,(first,self.install))
        active = UpdateManager(second,"1.1.11",enabled=True)
        self.assertEqual(active.action("ready",{})["previous"],"1.1.10")
        active.action("rollback",{"version":"1.1.10"})
        self.assertEqual(select(self.install,self.home,True),first)
        self.assertEqual(newer.action("ready",{})["previous"],"1.1.11")

    def test_discard_and_resume_verified_copy_without_network(self):
        self.stage()
        self.manager.action("discard",{"version":"1.1.10"})
        self.calls.clear()
        self.stage()
        self.assertFalse(self.calls)

    def test_valid_signature_from_another_publisher_does_not_work(self):
        another = self.base/"unrelated"/"key"
        with contextlib.redirect_stdout(io.StringIO()):
            init_key(another)
            build_update(self.source,self.release,"1.1.10",another)
        self.raw=(self.release/INDEX).read_bytes()
        self.assertIn("签名",self.run_job()["error"])
        self.assertFalse(self.calls)

    def test_worker_and_other_edition_hold_switch(self):
        from planetary_workbench.update_launcher import choose
        self.stage()
        # Close the descriptors that the launcher normally hands off to exec.
        real_open=os.open
        for busy_path in (self.install,self.home.parent):
            handles=[]
            def capture(path,flags,*args,**kwargs):
                fd=real_open(path,flags,*args,**kwargs)
                if flags & os.O_DIRECTORY and path in (self.install,self.home.parent):
                    handles.append(fd)
                return fd
            held=real_open(busy_path,os.O_DIRECTORY|os.O_RDONLY)
            try:
                fcntl.flock(held,fcntl.LOCK_SH)
                with patch.object(os,"open",side_effect=capture):
                    self.assertEqual(choose(self.install,[]),self.install)
                self.assertEqual(self.manager.status()["pending"],"1.1.10")
            finally:
                os.close(held)
                for fd in handles:os.close(fd)
        self.assertNotEqual(select(self.install,self.home,True),self.install)
