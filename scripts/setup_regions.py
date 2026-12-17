"""仅在工作台 .venv 安装区域导入依赖，不修改系统或科研环境。"""

import hashlib
import json
import subprocess
import sys
import urllib.request
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIP_VERSION = "26.2.2"
PIP_SHA = "fd7f4dfa8190e014013b9f08f3e973f4e4c26ffd179a204895533a7254813a70"


def install_packages(target, python):
    wheel = target / f"pip-{PIP_VERSION}-py3-none-any.whl"
    cached = (
        wheel.is_file()
        and wheel.stat().st_size <= 4 * 1024**2
        and hashlib.sha256(wheel.read_bytes()).hexdigest() == PIP_SHA
    )
    if not cached:
        with urllib.request.urlopen(f"https://pypi.org/pypi/pip/{PIP_VERSION}/json", timeout=30) as response:
            meta = json.load(response)
        spec = next(item for item in meta["urls"] if item["filename"].endswith("py3-none-any.whl"))
        if spec["digests"]["sha256"] != PIP_SHA:
            raise RuntimeError("pip 引导摘要与固定记录不符")
        with urllib.request.urlopen(spec["url"], timeout=30) as response:
            payload = response.read(4 * 1024**2)
        if hashlib.sha256(payload).hexdigest() != PIP_SHA:
            raise RuntimeError("pip 引导下载校验失败")
        wheel.write_bytes(payload)
    # 直接从已校验 wheel 运行 pip；没有 ensurepip 也无需安装系统包。
    runner = (
        'import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_module("pip",run_name="__main__")'
    )
    subprocess.run(
        [
            str(python),
            "-I",
            "-c",
            runner,
            str(wheel),
            "install",
            "--only-binary=:all:",
            "--index-url",
            "https://pypi.org/simple",
            "-r",
            str(ROOT / "requirements-regions.txt"),
        ],
        check=True,
    )


def main():
    target = ROOT / ".venv"
    # EnvBuilder 会跳过已存在的失效链接。只清理项目 bin 内指向不存在解释器的链接。
    if not target.is_symlink() and not (target / "bin").is_symlink():
        for name in ("python", "python3", f"python{sys.version_info.major}.{sys.version_info.minor}"):
            link = target / "bin" / name
            if link.is_symlink() and not link.exists():
                link.unlink()
    venv.EnvBuilder(system_site_packages=True, with_pip=False, symlinks=True).create(target)
    python = target / "bin/python"
    # 搬迁后可离线恢复解释器和激活脚本。版本不符时才调用 pip。
    check = """import sys, shapefile, pyproj, shapely
versions = (shapefile.__version__, pyproj.__version__, shapely.__version__)
sys.exit(0 if versions == ('3.1.6', '3.7.2', '2.1.2') else 1)
"""
    if subprocess.run([str(python), "-I", "-c", check], stderr=subprocess.DEVNULL).returncode:
        install_packages(target, python)
        subprocess.run([str(python), "-I", "-c", check], check=True)
    subprocess.run(
        [
            str(python),
            "-I",
            "-c",
            'import shapefile,pyproj,shapely;import gi;print("区域依赖与桌面绑定可用",shapefile.__version__,pyproj.__version__,shapely.__version__)',
        ],
        check=True,
    )
    (target / ".workbench-ready").write_text("regions: pyshp 3.1.6 / pyproj 3.7.2 / shapely 2.1.2\n")


if __name__ == "__main__":
    main()
