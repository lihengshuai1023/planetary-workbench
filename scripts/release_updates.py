"""Build one signed, independently compressed application stream for both Linux editions."""
import base64
import json
import os
from pathlib import Path
import tempfile
import zlib

from planetary_workbench.update_bundle import (INDEX, PACK, KEY, FORMAT, check_tree, entries,
                                               openssl, sha, verified, version)


def default_key():
    return Path.home() / ".config/planetary-workbench-release/ed25519.pem"


def init_key(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.stat().st_mode & 0o077:
        raise ValueError("请选择仅发布者可访问的密钥目录（权限 700）")
    secret = openssl("genpkey", "-algorithm", "ED25519")
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as dst:
        dst.write(secret)
    print("已创建发布签名密钥，请离线备份，勿上传", path)


def build_update(folder, output, release, key):
    version(release)
    if (key.is_symlink() or not key.is_file() or key.stat().st_mode & 0o077
            or key.stat().st_uid != os.getuid()):
        raise ValueError("需要本人持有的 Ed25519 私钥（权限 600）")
    public = folder/"components"/KEY
    public.write_bytes(openssl("pkey", "-in", key, "-pubout"))
    files = []
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        tmp = Path(tmp)
        with (tmp/PACK).open("wb") as stream:
            for name, path in sorted(entries(folder).items()):
                raw = path.read_bytes()
                data = zlib.compress(raw, 9)
                files.append(dict(path=name, size=len(raw), offset=stream.tell(),
                                  length=len(data), sha256=sha(raw)))
                stream.write(data)
        payload = json.dumps(dict(format=FORMAT, version=release, files=files),
                             separators=(",", ":"), sort_keys=True).encode()
        (tmp/"payload").write_bytes(payload)
        sig = openssl("pkeyutl", "-sign", "-rawin", "-inkey", key, "-in", tmp/"payload")
        raw = json.dumps(dict(payload=base64.b64encode(payload).decode(),
                              signature=base64.b64encode(sig).decode())).encode()
        check_tree(folder, verified(raw, public, release))
        (tmp/INDEX).write_bytes(raw)
        for name in (PACK, INDEX):
            (tmp/name).replace(output/name)
        print("两版共用的更新附件，请与安装包一同发布", INDEX, PACK)
