"""离线安装固定的 Linux 摄影测量环境。只处理本版本发布清单中的包。"""

import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
from tempfile import TemporaryDirectory

from .domain import ValidationError


# 摘要随工作台代码发布。不能从用户指定的清单或旁边的摘要文件中读取信任锚。
BUNDLE_SHA256 = "32097980d65e746fc31d476b3fe2e8040fcaddb77a2fc355dc23d97f722437e7"
MINIMUM_FREE_BYTES = 20 * 1024**3
PACKAGE_DIRS = ("linux-64/", "noarch/")
MARKER = ".workbench-science"


def load_manifest(directory):
    """离线包和联网下载共用原始包清单，读取不执行任何命令。"""
    path = Path(directory) / "manifest.json"
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024**2:
            raise ValidationError("未找到有效的科研环境清单")
        raw = path.read_bytes()
    except OSError as exc:
        raise ValidationError("无法读取科研环境清单") from exc
    if hashlib.sha256(raw).hexdigest() != BUNDLE_SHA256:
        raise ValidationError("科研环境清单已损坏或与工作台版本不符")
    return json.loads(raw)


def _member(root, name, spec):
    # 仅在清单摘要验证通过后调用。拒绝替换为指向其他目录的链接。
    path = root / name
    try:
        if (path.parent.is_symlink() or path.is_symlink() or not path.is_file()
                or path.stat().st_size != spec["bytes"]):
            raise ValidationError(f"离线科研组件缺失或长度不符 {name}")
    except OSError as exc:
        raise ValidationError(f"无法检查离线科研组件 {name}") from exc
    return path


def inspect_bundle(directory):
    """配置界面只核对固定清单与长度，确认安装时逐文件校验内容。"""
    root = Path(directory)
    if not root.exists():
        return None
    manifest = load_manifest(root)
    total = (root / "manifest.json").stat().st_size
    files = manifest["files"]
    for name, spec in files.items():
        _member(root, name, spec)
        total += spec["bytes"]
    return {"bytes": total, "packages": sum(name.startswith(PACKAGE_DIRS) for name in files),
            "fingerprint": BUNDLE_SHA256, "minimum_free_bytes": MINIMUM_FREE_BYTES}


def _stage_bundle(root, scratch, manifest):
    """隔离副本经过校验才交给安装程序。源目录可只读，也可带中文或空格。"""
    explicit = ["@EXPLICIT"]
    for name, spec in manifest["files"].items():
        source = _member(root, name, spec)
        target = scratch / name
        target.parent.mkdir(exist_ok=True)
        sha = hashlib.sha256()
        with source.open("rb") as src, target.open("xb") as dst:
            while chunk := src.read(1024 * 1024):
                sha.update(chunk)
                dst.write(chunk)
        if sha.hexdigest() != spec["sha256"]:
            raise ValidationError(f"离线科研组件 SHA-256 校验失败 {name}")
        if name.startswith(PACKAGE_DIRS):
            explicit.append(target.as_uri() + "#" + spec["sha256"])
    (scratch / "packages.txt").write_text("\n".join(explicit) + "\n", encoding="ascii")
    (scratch / "micromamba").chmod(0o700)


def _create_prefix(scratch, destination):
    # 使用显式 file URI、临时 HOME 和本地包缓存。禁止读取用户 Conda 配置、联网求解或运行包脚本。
    staged = scratch / "environment"
    command = [
        str(scratch / "micromamba"), "--no-rc", "create", "-y", "--quiet", "--offline",
        "--no-pyc", "--skip-run-link-scripts", "--root-prefix", str(scratch / "mamba"),
        "--prefix", str(staged), "--relocate-prefix", str(destination),
        "--file", str(scratch / "packages.txt"),
    ]
    env = {"HOME": str(scratch), "TMPDIR": str(scratch), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    try:
        subprocess.run(command, env=env, cwd=scratch, check=True, timeout=7200, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValidationError("离线科研环境安装失败，请检查安装日志、目录执行权限及磁盘空间") from exc
    return staged


def _check_structure(prefix):
    for binary in ("python", "spiceinit", "campt", "stereo", "bundle_adjust", "point2dem",
                   "mapproject", "gdalinfo", "downloadIsisData", "rclone"):
        path = prefix / "bin" / binary
        if not path.is_file() or not os.access(path, os.X_OK):
            raise ValidationError(f"离线科研环境缺少可执行程序 {binary}")


def inspect_destination(destination, expected_fingerprint):
    """重试预估与实际安装共用同一套版本、位置和工具检查，不创建目录。"""
    if platform.system() != "Linux" or platform.machine() not in ("x86_64", "amd64"):
        raise ValidationError("离线科研环境需要 Linux x86_64")
    if expected_fingerprint != BUNDLE_SHA256:
        raise ValidationError("科研环境版本已变化，请重新生成配置计划")
    target = Path(destination).absolute()
    if target.is_symlink():
        raise ValidationError("科研环境安装位置不能是符号链接")
    target = target.resolve()
    if not str(target).isascii() or any(c.isspace() for c in str(target)):
        raise ValidationError("ISIS 与 ASP 运行目录需为不带空格的英文路径，请调整工作台数据目录")
    if target.exists():
        marker = target / MARKER
        if (not marker.is_file() or marker.is_symlink() or marker.stat().st_size != 64
                or marker.read_bytes() != BUNDLE_SHA256.encode()):
            raise ValidationError("科研环境目标目录已存在，未覆盖原有文件。请重新生成补齐计划。")
        try:
            _check_structure(target)
        except ValidationError as exc:
            raise ValidationError(f"{exc}。原安装目录已保留，请重新生成补齐计划。") from exc
        return target, True
    return target, False


def install_bundle(directory, destination, expected_fingerprint):
    """在工作台专用的新目录原子落地，后续程序启动验证与配置切换交给调用方。"""
    target, installed = inspect_destination(destination, expected_fingerprint)
    if installed:
        return target
    root = Path(directory)
    manifest = load_manifest(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(target.parent).free < MINIMUM_FREE_BYTES:
        raise ValidationError("离线安装科研环境需预留 20 GiB 磁盘空间")
    with TemporaryDirectory(dir=target.parent, prefix=".science-") as tmp:
        scratch = Path(tmp)
        print("正在校验离线科研组件…", flush=True)
        _stage_bundle(root, scratch, manifest)
        print("已校验全部科研组件，正在离线安装…", flush=True)
        staged = _create_prefix(scratch, target)
        _check_structure(staged)
        (staged / MARKER).write_text(BUNDLE_SHA256, encoding="ascii")
        staged.rename(target)
    return target
