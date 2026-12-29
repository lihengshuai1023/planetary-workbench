"""木卫四多任务影像、相机视场和立体初选。数据来源与限制见 docs/CALLISTO_CATALOG.md。"""

import gzip
import hashlib
import json
from functools import lru_cache
from pathlib import Path

from .domain import ValidationError

ROOT = Path(__file__).with_name("resources")
INDEX = "callisto-observations-v1"
DIGESTS = {
    INDEX: "7be42d8852776fe157e563883fa88ffe5e8cbb2483aea3fc52fdef16b1b32e04",
    "callisto-pairs-v1": "aad9159805567cdf71bef279e723c536bb6902a861ef2d444129eccb53c423c4",
}
RMS = "https://pds-rings.seti.org/holdings/volumes/"
IMG = "https://planetarydata.jpl.nasa.gov/img/data/"
SERIES = {"VG1": "VGISS_5xxx", "VG2": "VGISS_5xxx", "CO": "COISS_1xxx",
          "LORRI": "NHxxLO_xxxx", "MVIC": "NHxxMV_xxxx"}


@lru_cache(maxsize=2)
def _load(name):
    try:
        raw = (ROOT / (name + ".json.gz")).read_bytes()
        if hashlib.sha256(raw).hexdigest() != DIGESTS[name]:
            raise ValidationError("木卫四扩展索引校验失败，请恢复随软件发布的索引")
        return json.loads(gzip.decompress(raw))
    except (OSError, ValueError) as exc:
        raise ValidationError("无法读取木卫四扩展索引") from exc


@lru_cache(maxsize=1)
def images():
    return {r["id"]: r for r in _load(INDEX)["images"]}


def catalog():
    data = _load(INDEX)
    return dict(version=INDEX, images=[{k: v for k, v in r.items() if k != "md5"}
                                      for r in data["images"]], footprints=data["footprints"])


def pairs():
    return _load("callisto-pairs-v1")


def files_for(scene, make):
    """所有远端路径仅取自核过摘要的内置索引。保留分离式标签及原始大小写。"""
    row = images().get(scene)
    if not row:
        raise ValidationError("未知的木卫四影像编号")
    source = row["src"]
    if source == "NIMS":
        base = IMG + ("go-j-nims-3-tube-v1.0/" if row["camera"][0] == "T" else "go-j-nims-4-mosaic-v1.0/")
    elif source == "JUNO":
        base = IMG + "juno/"
    else:
        base = RMS + SERIES[source] + "/"
    for index, path in enumerate(row["files"]):
        role = "label" if path.lower().endswith(".lbl") else "raw"
        dest = "callisto/" + source.lower() + "/" + path
        f = make(scene, base + path, dest, role, row.get("size"))
        f["instrument"] = source
        if source != "NIMS":
            f["archive_md5"] = row["md5"][index]
        yield f


def verify(file, stream, size, md5):
    if file["instrument"] != "NIMS":
        # PDS 的 MD5 仅用于比对官方卷清单，传输器另有独立的 SHA-256 回读。
        if md5 != file["archive_md5"]:
            raise ValidationError("文件与 PDS 归档卷的校验值不符")
        return
    row = images()[file["scene_id"]]
    stream.seek(0)
    label = stream.read(row["labelSize"])
    if (size != row["size"] or b"CALLISTO" not in label or b"NIMS" not in label
            or row["product"].encode("ascii") not in label):
        raise ValidationError("NIMS 产品编号、目标天体或文件大小不符")
    # PDS3 QUBE 的 CHECKSUM 为标签记录之后所有字节之和，按无符号 32 位取值。
    checksum = sum(sum(block) for block in iter(lambda: stream.read(1024 * 1024), b""))
    if checksum % 2**32 != row["checksum"]:
        raise ValidationError("NIMS 数据区与归档标签校验值不符")
