"""只从 Conda 原始发行包构建 Linux x86_64 离线运行库。

不复制已展开的用户环境、激活脚本、用户目录、任务或影像。
用独立的 Miniforge micromamba 及其原始包缓存构建。
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory


CHANNELS = {"conda-forge", "nasa-ames-stereo-pipeline", "usgs-astrogeology"}
BOOTSTRAP_SHA256 = "366cd9cd8be14df1ab8ed50352a82111082a36686b2d389fdb79a92c3fafb3e3"
# 这两个旧包在安装记录中只有 MD5。另行固定原始包内容摘要。
LEGACY = {
    "jama-125-0.tar.bz2": "0e75c1f710e9a95361df82fc742217324b737d56d645f5547ad7dda4c2fb59c0",
    "tnt-126-0.tar.bz2": "711dbe44aa8fb691421d0b4487c38681924c24f4228940da04690e4d6ecf8e7a",
}
NOTICES = {
    "Miniforge.txt": "LICENSE.txt",
    "Mamba.txt": "pkgs/mamba-2.9.0-h323ee07_3/info/licenses/LICENSE",
    "ISIS.md": "pkgs/isis-10.0.0-asp_4/LICENSE.md",
    "ASP.txt": "pkgs/stereo-pipeline-3.7.0-asp_8/LICENSE",
    "ASP-third-party.rst": "pkgs/stereo-pipeline-3.7.0-asp_8/THIRDPARTYLICENSES.rst",
}


def copy_checked(source, output, checksum=None):
    if not source.is_file() or source.is_symlink():
        raise ValueError(f"缺少原始包或授权说明 {source.name}")
    output.parent.mkdir(exist_ok=True)
    digest = hashlib.sha256()
    with source.open("rb") as stream, output.open("xb") as target:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            target.write(chunk)
    if checksum is not None and digest.hexdigest() != checksum:
        raise ValueError(f"原始包校验失败 {source.name}")
    return {"bytes": output.stat().st_size, "sha256": digest.hexdigest()}


def build(prefix, miniforge, output):
    if output.exists() or output.is_symlink():
        raise ValueError("请指定新的输出目录")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        root = Path(tmp) / "science"
        root.mkdir()
        manifest = {"format": 1, "platform": "linux-64", "files": {}}
        files = manifest["files"]
        files["micromamba"] = copy_checked(miniforge / "micromamba", root / "micromamba", BOOTSTRAP_SHA256)
        for name, src in NOTICES.items():
            target = "licenses/" + name
            files[target] = copy_checked(miniforge / src, root / target)
        packages = {}
        for metadata in sorted((prefix / "conda-meta").glob("*.json")):
            rec = json.loads(metadata.read_text(encoding="utf-8"))
            name, version, build_id = rec["name"], rec["version"], rec["build"]
            filename, subdir = rec["fn"], rec["subdir"]
            if subdir not in ("linux-64", "noarch") or name in packages:
                raise ValueError(f"软件包平台不受支持或重复 {name}")
            stem = f"{name}-{version}-{build_id}"
            if (not re.fullmatch(r"[a-zA-Z0-9_!+.-]+", stem)
                    or filename not in (stem + ".conda", stem + ".tar.bz2")):
                raise ValueError(f"无效的包名 {name}")
            channel = rec["channel"]
            if (channel not in {f"https://conda.anaconda.org/{c}/{subdir}" for c in CHANNELS}
                    or rec["url"] != channel + "/" + filename):
                raise ValueError(f"不是公开发行包 {name}")
            sha = LEGACY.get(filename, rec.get("sha256"))
            if not sha:
                raise ValueError(f"原始包缺少摘要 {name}")
            relative = f"{subdir}/{filename}"
            info = copy_checked(miniforge / "pkgs" / filename, root / relative, sha)
            if info["bytes"] != rec["size"]:
                raise ValueError(f"包长度不符 {name}")
            files[relative] = {**info, "channel": channel.split("/")[-2], "license": rec.get("license", "")}
            packages[name] = version
        if packages.get("isis") != "10.0.0" or packages.get("stereo-pipeline") != "3.7.0":
            raise ValueError("需要 ISIS 10.0.0 和 ASP 3.7.0")
        if not {"python", "gdal", "numpy", "py-opencv", "rclone", "cspice"} <= packages.keys():
            raise ValueError("未找到完整科研依赖")
        data = (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
        (root / "manifest.json").write_bytes(data)
        root.rename(output)
        return {"packages": len(packages), "bytes": sum(x["bytes"] for x in files.values()) + len(data),
                "fingerprint": hashlib.sha256(data).hexdigest()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True, help="已有科研环境，仅读取 conda-meta 原始发行包记录")
    parser.add_argument("--miniforge", type=Path, required=True, help="带 micromamba 2.9.0、授权文件和完整 pkgs 缓存的目录")
    parser.add_argument("--output", type=Path, required=True, help="全新的 science 输出目录")
    opts = parser.parse_args()
    print(json.dumps(build(opts.prefix, opts.miniforge, opts.output), ensure_ascii=False))
