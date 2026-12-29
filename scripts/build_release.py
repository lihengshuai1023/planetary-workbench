"""构建两种 Linux 发行包。仅收集明确列出的代码、公共基础数据和依赖。"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from planetary_workbench import __version__
from planetary_workbench.basic_setup import moon_files, _valid
from planetary_workbench.offline_runtime import load_manifest, inspect_bundle
from scripts.release_updates import build_update, default_key, init_key
from planetary_workbench.update_bundle import KEY

NAME = "planetary-workbench-" + __version__ + "-ubuntu26.04-x86_64"
PYTHON = "python3.14"
PYDIR = Path("/usr/lib") / PYTHON
SYSTEM = Path("/usr/lib/python3/dist-packages")
DOCS = ("WORKBENCH_UI", "COMMAND_LIBRARY", "DATA_MANAGEMENT", "CUSTOM_COMMANDS",
        "OBSERVATION_ANALYSIS", "LUNAR_PRODUCTION", "CONTROL_NETWORK", "BASIC_SETUP",
        "PRODUCTION_CHECK", "DATA_FORMATS", "COMPUTE_NODES")
LAUNCH = r"""#!/bin/sh
set -eu
umask 077
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$root"
if [ "$(uname -sm)" != "Linux x86_64" ]; then
  echo '此版本适用于 Linux x86_64。' >&2
  exit 1
fi
glibc=$(getconf GNU_LIBC_VERSION 2>/dev/null || true)
case "$glibc" in
  "glibc 2."[0-9][0-9]) if [ "${glibc##*.}" -ge 43 ]; then compatible=yes; fi ;;
esac
if [ "${compatible:-no}" != yes ]; then
  echo '此包需要 Ubuntu 26.04 x86_64（glibc 2.43 或更新版本）。' >&2
  exit 1
fi
exec "$root/runtime/bin/pwb-python" -B -m planetary_workbench.update_launcher "$@"
"""
INTERPRETER = r"""#!/bin/sh
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
unset PYTHONPATH PYTHONHOME PYTHONSTARTUP PYTHONUSERBASE PYTHONSAFEPATH VIRTUAL_ENV
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
export LD_LIBRARY_PATH="$here/../native"
exec "$here/python3.14" "$@"
"""
CUSTOMIZE = '''# Bundled native libraries are only for this Python process.
import os
import sys
os.environ.pop("LD_LIBRARY_PATH", None)
sys.executable = os.path.join(sys.prefix, "bin", "pwb-python")
# 所有独立后台进程也持有原安装目录的共享锁，直到进程退出。
if sys.orig_argv[1:4] != ["-B", "-m", "planetary_workbench.update_launcher"]:
    import fcntl
    _pwb_session = os.open(os.path.dirname(sys.prefix), os.O_RDONLY | os.O_DIRECTORY)
    fcntl.flock(_pwb_session, fcntl.LOCK_SH)
    # 同一用户可能同时打开轻量版和完整版，两者共用任务库。
    _pwb_data = os.environ.get("XDG_DATA_HOME", "")
    if not os.path.isabs(_pwb_data):
        _pwb_data = os.path.expanduser("~/.local/share")
    _pwb_updates = os.path.join(_pwb_data, "planetary-workbench-updates")
    if os.path.isdir(_pwb_updates):
        _pwb_account = os.open(_pwb_updates, os.O_RDONLY | os.O_DIRECTORY)
        fcntl.flock(_pwb_account, fcntl.LOCK_SH)
'''
MENU = r"""#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec "$root/runtime/bin/pwb-python" -I -B - "$root" "$@" <<'PYINSTALL'
import os,sys
from pathlib import Path
from tempfile import TemporaryDirectory
root=Path(sys.argv[1])
data=Path(os.environ.get('XDG_DATA_HOME',''))
target=(data if data.is_absolute() else Path.home()/'.local/share')/'applications'
file=target/'planetary-workbench.desktop'
if len(sys.argv)!=2:
    raise SystemExit(f"安装应用菜单请运行 ./install-menu.sh。要移除菜单入口，请删除 {file}")
launcher,icon=root/'launch.sh',root/'workbench.svg'
if any(c in str(root) for c in '\r\n'):
    raise SystemExit("请使用不含换行的安装路径")
if not launcher.is_file() or not os.access(launcher,os.X_OK) or not icon.is_file():
    raise SystemExit("请完整解压安装包并确认 launch.sh 有执行权限，原菜单未更改。")
if file.is_symlink():
    raise SystemExit(f"菜单入口是符号链接，请先核对其指向，原文件未更改。{file}")
def value(p):
    return str(p).replace('\\','\\\\')
def quoted(p):
    text=str(p)
    for char in ('\\','"','`','$'):
        text=text.replace(char,'\\'+char)
    return '"'+value(text.replace('%','%%'))+'"'
# GIO 在展开 %% 前就检查 Exec 的可执行文件。脚本路径只作为参数，不能用 sh -c。
entry=('[Desktop Entry]\nType=Application\nName=行星摄影测量工作台\n'
       f'TryExec={value(launcher)}\nExec=/bin/sh {quoted(launcher)}\nIcon={value(icon)}\n'
       'Terminal=false\nCategories=Science;Geography;\n')
target.mkdir(parents=True,exist_ok=True)
with TemporaryDirectory(dir=target,prefix=".pwb-menu-") as staging:
    new=Path(staging)/'entry'
    new.write_text(entry,encoding='utf-8')
    new.chmod(0o755)
    new.replace(file)
print("已添加到当前用户的应用菜单",file)
PYINSTALL
"""


def write(path, value, mode=0o644):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(value)
    path.chmod(mode)


def copy(source, target, mode=0o644):
    target.parent.mkdir(exist_ok=True, parents=True)
    shutil.copyfile(source, target)
    target.chmod(mode)


def tree(source, target):
    if not source.is_dir():
        raise ValueError(str(source))
    for p in source.rglob("*"):
        rel = p.relative_to(source)
        if (not p.is_file() or "__pycache__" in rel.parts or p.suffix in (".pyc",".pyo")
                or (source == PYDIR and (rel.parts[0].startswith("config-") or rel.parts[0] in ("test","tkinter","idlelib")))
                or p.name in ("direct_url.json","sitecustomize.py","INSTALLER","REQUESTED")):
            continue
        if not p.resolve().is_relative_to(source.resolve()):
            raise ValueError("源文件超出发布目录 " + str(p))
        copy(p, target / rel)


def desktop(folder):
    runtime = folder/"runtime"
    python = runtime/"bin"/PYTHON
    copy(Path("/usr/bin")/PYTHON, python, 0o755)
    tree(PYDIR, runtime/"lib"/PYTHON)
    dest = runtime/"lib/python3/dist-packages"
    for item in ("PIL", "certifi", "gi", "cairo"):
        tree(SYSTEM/item, dest/item)
    wheel_root = ROOT/".venv/lib"/PYTHON/"site-packages"
    for pattern in ("numpy","numpy.libs","numpy-*.dist-info","pyproj","pyproj.libs","pyproj-*.dist-info",
                    "shapely","shapely.libs","shapely-*.dist-info","pyshp-*.dist-info"):
        item, = wheel_root.glob(pattern)
        tree(item, dest/item.name)
    copy(wheel_root/"shapefile.py",dest/"shapefile.py")
    # 仅打包 Python 和 Pillow 使用的原生库。GTK/WebKit 由桌面提供，缺失时改用本机浏览器。
    deps = set()
    for path in [python, *(runtime/"lib"/PYTHON/"lib-dynload").glob("*.so"), *(dest/"PIL").glob("*.so")]:
        if path.name.startswith(("_tkinter.", "_test")):
            continue
        lines = subprocess.check_output(["ldd",str(path)],text=True)
        for found in re.findall(r"=> (/[^ ]+) ", lines):
            p = Path(found)
            if not re.fullmatch(r"lib(c|m|pthread|rt|dl|resolv|util)\.so\.[0-9]+",p.name):
                deps.add(p)
    notices = {"python3.14","libpython3.14-stdlib","libpython3.14-minimal","python3-pil",
               "python3-gi","python3-certifi","python3-cairo"}
    for p in sorted(deps):
        copy(p,runtime/"native"/p.name)
        filename=str(p.resolve())
        package=subprocess.check_output(["dpkg-query","-S",filename],text=True).split(":")[0]
        notices.add(package)
    for pkg in sorted(notices):
        copy(Path("/usr/share/doc")/pkg/"copyright",folder/"licenses"/(pkg+".txt"))
    write(runtime/"lib"/PYTHON/"sitecustomize.py",CUSTOMIZE)
    launchers(folder)


def launchers(folder):
    write(folder/"runtime/bin/pwb-python",INTERPRETER,0o755)
    write(folder/"launch.sh",LAUNCH,0o755)
    write(folder/"install-menu.sh",MENU,0o755)
    svg = (ROOT/"planetary_workbench/web/index.html").read_text().split("<svg ",1)[1].split("</svg>",1)[0]
    write(folder/"workbench.svg", '<svg xmlns="http://www.w3.org/2000/svg" '+svg+'</svg>\n')


def check_doc_links(folder):
    for document in [folder/"开始使用.md", *(folder/"docs").rglob("*.md")]:
        for link in re.findall(r"\]\(([^)]+)\)", document.read_text()):
            url = urlsplit(link)
            if url.scheme or url.netloc or not url.path:
                continue
            target = (document.parent/unquote(url.path)).resolve()
            if not target.is_relative_to(folder.resolve()) or not target.is_file():
                raise ValueError(f"{document.name} 缺少本地文档或附件 {link}")


def documentation(folder):
    # 开发记录和验收脚本只在源码树内提供，离线包中标明路径，不留下打不开的链接。
    source_only = {
        "PROGRESS.md": "docs/PROGRESS.md", "ROADMAP.md": "docs/ROADMAP.md",
        **{"../tests/"+name: "tests/"+name for name in
           ("lunar_production.py", "lunar_archive_pair.py", "lunar_pixels.py")},
    }
    def reference(match):
        path = source_only.get(match[2])
        return f"{match[1]}（源码目录 `{path}`）" if path else match[0]
    for doc in DOCS:
        raw = (ROOT/"docs"/(doc+".md")).read_text()
        write(folder/"docs"/(doc+".md"),re.sub(r"\[([^\]\n]+)\]\(([^)\n]+)\)", reference, raw))
    copy(ROOT/"docs/custom-image-sha256.json",folder/"docs/custom-image-sha256.json")
    for doc in ("AI_GUIDE.md", "nac-edr.pwf.json", "window.pwf.json"):
        copy(ROOT/"docs/workflows"/doc, folder/"docs/workflows"/doc)
    intro = (ROOT/"docs/BASIC_SETUP.md").read_text().replace("](", "](docs/")
    release = "https://github.com/lihengshuai1023/planetary-workbench"
    guide = f"[图文操作手册与 PDF]({release}/tree/v{__version__}/guide)"
    if ".dev" in __version__:
        guide = "开发版 · 参阅随附的 docs 目录，正式版手册可能与当前界面有差异。"
    write(folder/"开始使用.md", intro.replace("## 启动", f"v{__version__} · {guide}\n\n## 启动", 1))
    check_doc_links(folder)


def application(folder):
    source=ROOT/"planetary_workbench"
    for file in source.glob("*.py"):
        copy(file, folder/"planetary_workbench"/file.name)
    # 相机核验及高程求解在用户的 ISIS/ASP 环境编译，规划时也要核对源码摘要。
    for name in ("native_camera.cpp", "height_camera.cpp"):
        copy(source/name, folder/"planetary_workbench"/name)
    for sub in ("web","resources"):
        tree(source/sub, folder/"planetary_workbench"/sub)
    documentation(folder)
    copy(ROOT/"scripts/package_crater_extension.py",folder/"scripts/package_crater_extension.py")
    write(folder/"components/distribution",__version__+"\n")


def assets(folder, science, data, edition):
    files=load_manifest(science)["files"]
    full = edition == "full"
    if full:
        if not inspect_bundle(science) or not data:
            raise ValueError("缺少完整科学资源")
        write(folder/"components/full",__version__+"\n")
    if data:
        for name, info in moon_files().items():
            # 可轮换的时钟及小型索引一并附在轻量版，防止上游目录更新导致旧版本消失。
            if not full and (info["bytes"] > 1_000_000 and not name.endswith(".tsc")):
                continue
            source = data/name
            if not _valid(source, info):
                raise ValueError("月球基础数据校验失败 " + name)
            copy(source,folder/"components/moon"/name)
    component = folder/"components"/("science" if full else "seed")
    copy(science/"manifest.json", component/"manifest.json")
    for name, info in files.items():
        if not full and info.get("channel"):
            continue
        if not _valid(science/name, info):
            raise ValueError("基础软件包校验失败 " + name)
        copy(science/name,component/name)


def release(output, science, data, editions, stage_only=False, update_key=None):
    output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as scratch:
        base = Path(scratch)/"base"
        desktop(base)
        pubkey = None
        for edition in editions:
            name = NAME + "-" + edition
            print("构建", name, flush=True)
            folder = Path(scratch)/name
            shutil.copytree(base,folder)
            application(folder)
            if update_key:
                if pubkey is None:
                    build_update(folder, output, __version__, update_key)
                    pubkey = (folder/"components"/KEY).read_bytes()
                else:
                    (folder/"components"/KEY).write_bytes(pubkey)
            assets(folder, science, data, edition)
            if stage_only:
                folder.rename(output/name)
                continue
            target = Path(scratch)/(name+".tar.gz")
            with target.open("wb") as stream:
                archiver = subprocess.Popen(["tar","--sort=name","--numeric-owner","--owner=0","--group=0",
                      "--mtime=@0","--mode=u+rwX,go+rX,go-w","-cf","-",name],cwd=scratch,stdout=subprocess.PIPE)
                try:
                    subprocess.run(["gzip","-n","-1"],stdin=archiver.stdout,stdout=stream,check=True)
                finally:
                    archiver.stdout.close()
                if archiver.wait():
                    raise RuntimeError("打包失败")
            with target.open("rb") as stream:
                sha=hashlib.file_digest(stream,"sha256").hexdigest()
            target.replace(output/target.name)
            write(output/(target.name+".sha256"),sha+"  "+target.name+"\n")
            print(target.name,(output/target.name).stat().st_size,sha,flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edition",choices=("lite","full","both"),default="both")
    parser.add_argument("--output",type=Path,default=ROOT/"dist")
    parser.add_argument("--science",type=Path,default=ROOT/"dist/build-cache/science")
    parser.add_argument("--data",type=Path)
    parser.add_argument("--stage-only",action="store_true")
    parser.add_argument("--update-key", type=Path, help="发布签名私钥，勿放入项目目录")
    parser.add_argument("--init-update-key", action="store_true", help="首次正式发布前创建密钥并退出")
    args=parser.parse_args()
    key = (args.update_key or default_key()).expanduser()
    if key.resolve().is_relative_to(ROOT) or key.resolve().is_relative_to(args.output.resolve()):
        parser.error("签名私钥须保存在项目和发布目录外")
    if args.init_update_key:
        init_key(key)
        sys.exit(0)
    if not args.update_key and (".dev" in __version__ or not key.exists()):
        key = None
        print("本次为普通构建，不支持自动安装更新。正式发布前请先执行 --init-update-key。")
    release(args.output.resolve(),args.science,args.data,
            ("lite","full") if args.edition=="both" else (args.edition,),args.stage_only,key)
