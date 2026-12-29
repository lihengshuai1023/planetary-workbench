"""木卫四离线目录及其受控下载。场景和归档分段有各自的标识。"""

import hashlib
import json
import re
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from .domain import ValidationError
from . import callisto_observations as observations


VERSION = "callisto-ssi-v1"
PDS = "https://planetarydata.jpl.nasa.gov/img/data/go-j_jsa-ssi-2-redr-v1.0/"
INDEX = PDS + "go_0023/index/cumindex.tab"
USGS = "https://planetarymaps.usgs.gov/mosaic/Callisto_Voyager_GalileoSSI_global_mosaic_1km.tif"
# 清单仍使用原始 USGS 地址和文件标识，只允许官方 302 指向此对象。
USGS_OBJECT = "https://asc-pds-services.s3.us-west-2.amazonaws.com/mosaic/" + USGS.rsplit("/", 1)[1]
USGS_SIZE = 114640717
# 对实测文件固定摘要，同时锁定其球半径、中央经线、格网及缺测值定义。
USGS_SHA256 = "e1f0bd2e0e05de605d067d6b5f5ededddaf31ca6c064562a1ca770f15a7dbaa3"
PURPOSE = "callisto_download_manifest"
MAX_VICAR = 256 * 1024


@lru_cache(maxsize=1)
def _scenes():
    """由 PDS CUMINDEX.TAB 的 TARGET_NAME=CALLISTO 行按 IMAGE_ID 分组，保留各段的时钟号。"""
    try:
        raw = Path(__file__).with_name("resources").joinpath(VERSION + ".json").read_bytes()
        # 允许 Windows 检出时的换行变化。发布新版需保留旧清单对应的目录。
        digest = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
        if digest != "a2a8134ee4f55cc9a9962b324483c230cc79d340f5f28aba017d91b34c0f33e3":
            raise ValidationError("木卫四影像索引与发布版本不符，请恢复内置目录")
        scenes = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError("无法读取木卫四内置影像索引") from exc
    return {r["id"]: dict(r, e=round((360 - r["w"]) % 360, 3)) for r in scenes}


def catalog():
    return {
        "body_id": "Callisto", "version": VERSION, "base_url": PDS, "source_url": INDEX,
        "scenes": deepcopy(list(_scenes().values())),
        "products": [
            dict(id="usgs", name="全球影像镶嵌图", url=USGS, bytes=USGS_SIZE, downloadable=True),
            dict(id="figshare", name="Doh、Har、Tindr 局部 DEM 与配准影像",
                 url="https://doi.org/10.6084/m9.figshare.25199435", bytes=206807491, downloadable=False),
        ],
    }


def _file(scene, url, path, role, size=None, clock=None):
    return dict(id=hashlib.sha256(url.encode("ascii")).hexdigest(), scene_id=scene, clock=clock,
                url=url, filename=path.rsplit("/", 1)[1], relative_path=path, role=role,
                display_only=False, bytes=size, target="Callisto")


def files_for(ids):
    scenes = _scenes()
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 2048 or
            any(not isinstance(s, str) for s in ids) or
            len(set(ids)) != len(ids)):
        raise ValidationError("请从内置木卫四目录中选择不重复的影像编号或全球镶嵌图")
    files = []
    for scene in ids:
        if scene == "usgs":
            path = "callisto/usgs/" + USGS.rsplit("/", 1)[1]
            files.append(_file(scene, USGS, path, "map_projected", USGS_SIZE))
            continue
        if scene not in scenes:
            files.extend(observations.files_for(scene, _file))
            continue
        entry = scenes[scene]
        for path, clock in zip(entry["files"], entry["clocks"], strict=True):
            files.append(_file(scene, PDS + path, "callisto/ssi/" + path, "raw", clock=clock))
    return files


def verified_files(manifest, selected_ids):
    """始终从内置目录重建文件。清单、历史状态及 API 都不能指定 URL 或相对路径。"""
    files = files_for(manifest.get("ids"))
    if (manifest.get("target") != "Callisto" or manifest.get("purpose") != PURPOSE
            or manifest.get("schema_version") != 1 or manifest.get("catalog_version") != VERSION
            or manifest.get("files") != files or manifest.get("file_count") != len(files)):
        raise ValidationError("木卫四清单与内置目录不一致，未启动传输")
    if selected_ids is not None and selected_ids != [f["id"] for f in files]:
        raise ValidationError("木卫四下载需要清单中的全部分段")
    return files


def inspect_vicar(stream, total, expected=None):
    """校验 SSI REDR 的 VICAR 主标签、数据区长度和可用的观测标识。"""
    def label_at(offset):
        stream.seek(offset)
        start = stream.read(64)
        size = re.match(rb"LBLSIZE\s*=\s*(\d{1,9})\b", start)
        if not size or not 64 <= int(size[1]) <= min(MAX_VICAR, total - offset):
            raise ValidationError("缺少完整的 Galileo SSI VICAR 标签")
        return (start + stream.read(int(size[1]) - len(start))).decode("latin1").upper()

    label = label_at(0)

    def value(key):
        match = re.search(r"(?:^|\s)" + key + r"""\s*=\s*['"]?([^'"\s\x00]+)""", label)
        return match[1] if match else ""

    def number(key, default=""):
        text = value(key) or default
        if not re.fullmatch(r"[0-9]{1,10}", text):
            raise ValidationError("VICAR 标签字段无效：" + key)
        return int(text)

    lines, samples, record = number("NL"), number("NS"), number("RECSIZE")
    end = len(label) + (number("NLB", "0") + lines) * record
    if (not 1 <= lines <= 800 or not 1 <= samples <= 800 or number("NB", "1") != 1
            or record < samples + number("NBB", "0") or end > total):
        raise ValidationError("VICAR 尺寸无效或影像数据不完整")
    if value("EOL") == "1":
        label += " " + label_at(end)
    if (value("TARGET") != "CALLISTO" or value("MISSION") not in ("", "GALILEO")
            or value("SENSOR") not in ("", "SSI")):
        raise ValidationError("标签未能确认木卫四 Galileo SSI 影像")
    scene = value("PICNO")
    if scene not in _scenes() or expected and expected["scene_id"] != scene:
        raise ValidationError("VICAR 影像编号与木卫四目录不符")
    clock = None
    if value("RIM") or value("MOD91"):
        clock = f"{number('RIM'):08d}.{number('MOD91'):02d}"
        if clock not in _scenes()[scene]["clocks"] or expected and clock != expected["clock"]:
            raise ValidationError("VICAR 航天器时钟与影像分段不符")
    elif expected and len(_scenes()[scene]["clocks"]) > 1:
        raise ValidationError("多分段影像缺少航天器时钟，无法核对具体分段")
    window = re.search(r"\bCUT_OUT_WINDOW\s*=\s*\(([\d,\s]+)\)", label)
    note = f"VICAR {samples} × {lines}"
    if window:
        note += "，窗口 " + window[1].strip()[:64]
    return scene, clock, note


def verify_download(file, stream, size, digest, md5=None):
    if file.get("instrument"):
        observations.verify(file, stream, size, md5)
    elif file["scene_id"] == "usgs":
        if size != USGS_SIZE or digest != USGS_SHA256:
            raise ValidationError("全球影像与已核对格网的 USGS GeoTIFF 版本不符")
    else:
        inspect_vicar(stream, size, file)
