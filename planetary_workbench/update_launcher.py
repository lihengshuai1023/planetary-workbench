"""Stable entry point, always run from the original read-only distribution."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import sys

from .auditstate import atomic_json
from .domain import ValidationError
from .update_bundle import KEY, INDEX, verified, check_tree, sha, version

BASE = "original"
LINKS = ("components", "docs", "scripts")


def storage(install):
    data = Path(os.environ.get("XDG_DATA_HOME") or "")
    if not data.is_absolute():
        data = Path.home()/".local/share"
    return data/"planetary-workbench-updates"/sha(os.fsencode(install.resolve()))[:24]


@contextmanager
def record(home):
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (home/"settings.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = home/"state.json"
        data = json.loads(path.read_bytes()) if path.is_file() else {}
        if not isinstance(data, dict):
            raise ValidationError("更新状态损坏")
        before = data.copy()
        yield data
        if data != before:
            atomic_json(path, data)


def slot(home, name):
    if not isinstance(name, str) or not re.fullmatch(r"\d+\.\d+\.\d+-[a-f0-9]{64}", name):
        raise ValidationError("更新目录名称无效")
    return home/name


def resolve(install, home, name):
    if name == BASE:
        return install
    folder = slot(home, name)
    release, digest = name.split("-")
    base = (install/"components/distribution").read_text().strip()
    if folder.is_symlink() or version(release) <= version(base):
        raise ValidationError("此版本不适用于当前安装包")
    raw = (folder/INDEX).read_bytes()
    if sha(raw) != digest:
        raise ValidationError("更新清单已变更")
    doc = verified(raw, install/"components"/KEY, release)
    for link in LINKS:
        if not (folder/link).is_symlink() or (folder/link).readlink() != install/link:
            raise ValidationError("安装包组件目录已改变")
    if {p.name for p in folder.iterdir()} != {*LINKS, INDEX, "planetary_workbench"}:
        raise ValidationError("更新目录含未登记的文件")
    package = folder/"planetary_workbench"
    if package.is_symlink() or any(p.is_symlink() for p in package.rglob("*")):
        raise ValidationError("更新文件类型异常")
    check_tree(folder, doc)
    return folder


def select(install, home, exclusive):
    """An unacknowledged first start is rolled back at the next idle launch."""
    with record(home) as state:
        current = state.get("current", BASE)
        if exclusive and state.pop("trial", False):
            current = state.pop("previous", BASE)
            state.update(current=current, message="上次新版启动未完成，已自动回退。")
            state.pop("pending", None)
        if exclusive and "pending" in state:
            target = state.pop("pending")
            try:
                candidate = resolve(install, home, target)
            except (OSError, ValueError, ValidationError):
                state["message"] = "新版文件核验失败，已保留当前版本，请重新检查更新。"
            else:
                state.update(current=target, previous=current, trial=True, message="")
                return candidate
        try:
            return resolve(install, home, current)
        except (OSError, ValueError, ValidationError):
            if exclusive:
                state.update(current=BASE, message="已安装的更新损坏，已启动原始安装版。")
                for key in ("previous", "pending", "trial"):
                    state.pop(key, None)
            return install


def choose(install, args):
    if not (install/"components"/KEY).is_file():
        return install
    locks = [os.open(install, os.O_RDONLY | os.O_DIRECTORY)]
    exclusive = not any(flag in args for flag in ("--smoke-test", "--diagnose", "--headless", "--help", "-h"))
    try:
        home = storage(install)
        home.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        locks.append(os.open(home.parent, os.O_RDONLY | os.O_DIRECTORY))
        for lock in locks:
            if exclusive:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    exclusive = False
            if not exclusive:
                fcntl.flock(lock, fcntl.LOCK_SH)
        target = select(install, home, exclusive)
    except (OSError, ValueError, ValidationError) as exc:
        print("无法读取更新，使用原始安装版", exc, file=sys.stderr)
        target = install
    # Bridge exec until the new interpreter acquires its own shared lock.
    for lock in locks:
        fcntl.flock(lock, fcntl.LOCK_SH)
        os.set_inheritable(lock, True)
    return target


if __name__ == "__main__":
    base = Path(__file__).resolve().parents[1]
    os.chdir(choose(base, sys.argv[1:]))
    interpreter = str(base/"runtime/bin/pwb-python")
    os.execv(interpreter, [interpreter, "-B", "-m", "planetary_workbench", *sys.argv[1:]])
