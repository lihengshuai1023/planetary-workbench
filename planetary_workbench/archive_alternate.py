"""LROC 节点不可达时，仅使用同卷同路径的 NASA PDS 档案。"""

import hashlib
import http.client
import re
import socket
import urllib.error

from . import archive_files as archive
from . import download_manifest as source
from .domain import ValidationError
from .labels import parse_label, scalar


def candidate(file):
    """文件须来自已核对的清单。不给缩略图、标签或其他仪器构造备用源。"""
    if file.get("display_only") or file.get("role") not in ("raw", "calibrated"):
        return None
    level, suffix, prefix = ("2-EDR", "E", "0") if file["role"] == "raw" else ("3-CDR", "C", "1")
    dataset = f"LRO-L-LROC-{level}"
    match = re.fullmatch(
        r"https://pds\.lroc\.im-ldi\.com/data/" + dataset + r"-V1\.0/"
        r"(LROLRC_" + prefix + r"\d{3}[A-Z]?)/DATA/[A-Z0-9_-]+/\d{7}/NAC/"
        r"(M\d{9,10}[LR]" + suffix + r")\.IMG", file.get("url", ""), re.ASCII,
    )
    if not match or file["filename"] != match[2] + ".IMG":
        return None
    url = source.lroc_archive_url(file["url"])
    return dict(url=url, label_url=url[:-3] + "xml", product=match[2], dataset=dataset + "-V1.0",
                level=level[2:], lid=f"urn:nasa:pds:{dataset}:{match[1]}_data:nac.{match[2]}".lower())


def unreachable(exc):
    """限流、权限、证书、本地读写、校验错误均不能触发换源。"""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in (404, 410, 500, 502, 503, 504) and not (exc.headers or {}).get("Retry-After")
    return source.transient_error(exc) or isinstance(
        getattr(exc, "reason", exc), (socket.gaierror, ConnectionRefusedError, http.client.RemoteDisconnected)
    )


def _unique(root, path):
    fields = root.findall(path)
    if len(fields) != 1 or len(fields[0]) or not (value := (fields[0].text or "").strip()):
        raise ValidationError("NASA PDS 标签缺少唯一的观测、级别或版本字段，未切换归档")
    return value


def parse(file, data):
    spec = candidate(file)
    if not spec:
        raise ValidationError("没有可复核的同卷 NAC 备用档案")
    root, records = archive.label_records(data)
    if root.tag != "{http://pds.nasa.gov/pds4/pds/v1}Product_Observational":
        raise ValidationError("NASA PDS 未返回观测产品标签")
    lid = _unique(root, "./{*}Identification_Area/{*}logical_identifier")
    version = _unique(root, "./{*}Identification_Area/{*}version_id")
    product_version = _unique(root, ".//{*}LRO_Parameters/{*}product_version_id")
    level = _unique(root, ".//{*}LRO_Parameters/{*}product_type")
    if lid != spec["lid"] or level != spec["level"]:
        raise ValidationError("NASA PDS 的观测、左右相机、卷号或产品级别与清单不一致")
    if not re.fullmatch(r"\d{1,6}\.\d{1,6}", version) or not re.fullmatch(r"v?\d{1,6}(?:\.\d{1,6}){1,3}", product_version):
        raise ValidationError("NASA PDS 产品版本无法核实")
    if (len(records) != 1 or records[0]["filename"] != file["filename"]
            or not records[0]["md5"] or not records[0]["bytes"]):
        raise ValidationError("NASA PDS 标签未唯一声明本景文件名、大小和整文件 MD5")
    if file.get("bytes") not in (None, records[0]["bytes"]):
        raise ValidationError("NASA PDS 声明的文件大小与清单不一致")
    return dict(**spec, **records[0], version=version, product_version=product_version,
                label_sha256=hashlib.sha256(data).hexdigest())


def inspect(file, state):
    """重新从清单构造只读地址。任何变化都需用户重建清单，绝不跟随本地缓存中的地址。"""
    spec = candidate(file)
    if not spec:
        raise ValidationError("本景没有可核实的备用归档")
    url = spec["label_url"]
    with source.request(url, headers={"Accept-Encoding": "identity"}, timeout=12) as response:
        if (response.geturl() != url or response.status != 200 or
                response.headers.get("Content-Encoding", "identity").lower() != "identity"):
            raise ValidationError("NASA PDS 配套标签的来源或传输方式无法核对")
        data = response.read(archive.MAX_LABEL + 1)
        length = response.headers.get("Content-Length")
        if length is not None and str(len(data)) != length:
            raise ValidationError("NASA PDS 配套标签不完整或超过大小限制")
    proof = parse(file, data)
    if state.get("alternate") not in (None, proof) or state.get("total_bytes") not in (None, proof["bytes"]):
        raise ValidationError("备用归档文件或版本已变化，请复查来源并重新生成清单")
    return proof


def verify(stream, file, proof, md5, size):
    """同时核对 PDS4 整文件摘要和 PDS3 内嵌头，不能用像元区摘要代替整文件摘要。"""
    spec = candidate(file)
    if not spec or any(proof.get(k) != v for k, v in spec.items()):
        raise ValidationError("归档切换记录与清单不一致")
    if proof["bytes"] != size or proof["md5"] != md5:
        raise ValidationError("NASA PDS 整文件大小或 MD5 不符，未采用备用文件")
    stream.seek(0)
    rows, _, _ = parse_label(stream)
    expected = {"PDS_VERSION_ID": "PDS3", "INSTRUMENT_ID": "LROC", "PRODUCT_ID": spec["product"],
                "DATA_SET_ID": spec["dataset"], "PRODUCT_VERSION_ID": proof["product_version"]}
    fields = {}
    for row in rows:
        key = row["key"]
        if row["path"] or key not in (*expected, "FILE_RECORDS", "RECORD_BYTES"):
            continue
        if key in fields:
            raise ValidationError("NASA PDS 文件头存在重复字段")
        fields[key] = scalar(row["value"])
    if any(fields.get(key) != value for key, value in expected.items()):
        raise ValidationError("影像内嵌观测、级别或产品版本与 NASA PDS 声明不符")
    counts = [fields.get(key) for key in ("FILE_RECORDS", "RECORD_BYTES")]
    if (not all(re.fullmatch(r"[1-9]\d{0,18}", v or "") for v in counts)
            or int(counts[0]) * int(counts[1]) != size):
        raise ValidationError("影像内嵌记录大小与 NASA PDS 声明不符")
