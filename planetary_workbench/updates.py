"""Per-installation preferences and non-blocking update jobs, outside the task store."""
import fcntl
import threading
import time
from pathlib import Path
from urllib.error import HTTPError

from . import __version__
from .domain import ValidationError
from .update_bundle import KEY, INDEX, MAX_INDEX, verified, version
from .update_launcher import BASE, record, storage
from . import update_transfer as transfer


class _Paused(Exception):
    """Stop preparing the update, leaving verified and partial ranges for reuse."""


class UpdateManager:
    def __init__(self, root=None, running=__version__, enabled=False):
        self.folder = Path(root or Path(__file__).resolve().parents[1])
        self.install = (self.folder/"components").resolve().parent
        self.home = storage(self.install)
        self.running = running
        self.enabled = enabled
        self.distribution = (self.install/"components/distribution").is_file()
        self.signed = self.distribution and (self.install/"components"/KEY).is_file()
        self.current = BASE if self.folder == self.install else self.folder.name
        self.guard = threading.RLock()
        self.candidate = None
        self.job = {"phase": "idle"}
        self.thread = None

    def _version(self, name):
        if not name:
            return ""
        if name == BASE:
            return (self.install/"components/distribution").read_text().strip()
        return name.split("-")[0]

    def _prefs(self):
        if not self.distribution or not (self.home/"state.json").exists():
            return {}
        with record(self.home) as state:
            return dict(state)

    def status(self):
        with self.guard:
            prefs = self._prefs()
            return dict(self.job, installed=self.distribution, signed=self.signed,
                        version=self.running, auto=self.distribution and prefs.get("auto", True),
                        pending=self._version(prefs.get("pending")),
                        previous=self._version(prefs.get("previous")),
                        message=prefs.get("message", ""), last=prefs.get("last", 0),
                        skipped=prefs.get("skip", ""), url=transfer.SITE+"/latest")

    def action(self, action, data):
        with self.guard:
            if not isinstance(data, dict):
                raise ValidationError("请核对更新操作")
            if action == "ready":
                if self.enabled and self.distribution:
                    with record(self.home) as state:
                        if state.get("current", BASE) == self.current and state.pop("trial", False):
                            state["message"] = f"已启用 v{self.running}，可在软件更新中回退。"
                return self.status()
            if action in ("auto", "later", "skip", "discard", "rollback"):
                if not self.distribution:
                    raise ValidationError("源码模式不更改安装设置")
                with record(self.home) as state:
                    if action == "auto":
                        if type(data.get("value")) is not bool:
                            raise ValidationError("自动检查设置无效")
                        state["auto"] = data["value"]
                    elif self._busy():
                        raise ValidationError("正在更新，请稍候")
                    elif action in ("later", "skip"):
                        if not self.job.get("latest") or data.get("version") != self.job["latest"]:
                            raise ValidationError("请先检查更新")
                        if action == "later":
                            state["later"] = time.time()+86400
                        else:
                            state["skip"] = self.job["latest"]
                        self.job = {"phase": "idle"}
                        self.candidate = None
                    elif action == "rollback":
                        if (not self.signed or not state.get("previous") or state.get("pending")
                                or state.get("current", BASE) != self.current):
                            raise ValidationError("当前无法回退")
                        if data.get("version") != self._version(state["previous"]):
                            raise ValidationError("可回退版本已变化，请刷新")
                        state.update(pending=state["previous"], skip=self.running, message="")
                    else:
                        if not state.get("pending") or self._version(state["pending"]) != data.get("version"):
                            raise ValidationError("待启用版本已变化，请刷新")
                        state.pop("pending")
                        if state.get("skip") == self.running:
                            state.pop("skip")
                        self.job = {"phase": "idle"}
                return self.status()
            if action == "pause":
                if self.job["phase"] == "downloading" and data.get("version") == self.job.get("latest"):
                    self.job["pausing"] = True
                return self.status()
            if action not in ("check", "daily", "download"):
                raise ValidationError("未知更新操作")
            if self._busy():
                return self.status()
            prefs = self._prefs()
            if prefs.get("pending"):
                return self.status()
            if action == "daily" and (self.job["phase"] == "paused" or not self.enabled
                    or not self.distribution or not prefs.get("auto", True)
                    or time.time() < max(prefs.get("last", 0)+86400, prefs.get("later", 0))):
                return self.status()
            if action == "download":
                if not self.candidate or self.candidate[0] != data.get("version") or not self.signed:
                    raise ValidationError("版本已变化，请重新检查更新")
                self.job.update(phase="downloading", done=0, error="", retry=False, pausing=False)
            else:
                self.job = {"phase": "checking"}
                self.candidate = None
            self.thread = threading.Thread(target=self._run, args=(action,), daemon=True, name="pwb-update")
            self.thread.start()
            return self.status()

    def _busy(self):
        return self.job["phase"] in ("checking", "downloading")

    def _progress(self, done, total):
        with self.guard:
            self.job.update(done=done, total=total)
            if self.job.get("pausing"):
                raise _Paused

    def _check(self, automatic):
        newest, notes, has_pack = transfer.latest()
        release = version(newest)
        local = version(self.running.split(".dev")[0])
        result = dict(phase="current", latest=newest)
        if release <= local or (automatic and self._prefs().get("skip") == newest):
            return result if release <= local else {"phase": "idle"}
        result.update(phase="manual", notes=notes)
        if not self.signed or not has_pack:
            return result
        raw = transfer.fetch(transfer.url(newest, INDEX), MAX_INDEX)
        doc = verified(raw, self.install/"components"/KEY, newest)
        missing = transfer.changes(self.folder, doc)
        result.update(phase="available", changed=len(missing), total=sum(i["length"] for i in missing),
                      reused=len(doc["files"])-len(missing))
        self.candidate = (newest, raw)
        return result

    def _download(self):
        newest, raw = self.candidate
        with (self.home/"download.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValidationError("另一个工作台正在下载更新") from exc
            latest = self._prefs()
            if latest.get("pending") or latest.get("current", BASE) != self.current:
                raise ValidationError("更新状态已变化，请重新打开工作台")
            target = transfer.stage(self.install, self.folder, self.home, raw, newest, self._progress)
            with self.guard:
                if self.job.get("pausing"):
                    raise _Paused
                with record(self.home) as state:
                    if state.get("pending") or state.get("current", BASE) != self.current:
                        raise ValidationError("更新状态已变化，请重新打开工作台")
                    state.update(pending=target, message="", skip="", later=0)
        return {"phase": "idle"}

    def _run(self, action):
        try:
            if action == "download":
                result = self._download()
            else:
                if self.distribution:
                    with record(self.home) as state:
                        state["last"] = int(time.time())
                result = self._check(action == "daily")
        except _Paused:
            result = dict(self.job, phase="paused", pausing=False)
        except Exception as exc:
            if isinstance(exc, ValidationError):
                message = str(exc)
            elif isinstance(exc, HTTPError) and exc.code in (403, 429):
                message = "GitHub 暂时限制请求，请稍后重试。"
            elif action == "download":
                message = "更新下载未完成。已保留断点，请检查网络和可用空间后重试。"
            else:
                message = "暂时无法检查更新，请检查网络后重试。当前版本仍可使用。"
            result = dict(phase="error", error=message)
            if action == "download":
                result.update(retry=True, latest=self.candidate[0], total=self.job.get("total", 0))
        with self.guard:
            self.job = result
