"""固定归档来源、下载目标与内容核验。所有目标写入使用目录文件描述符。"""

import base64
import hashlib
import errno
import os
import re
import stat
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from .domain import ValidationError
from .download_manifest import safe_asset, archive_redirect

CHUNK = 512 * 1024
RESERVE = 32 * 1024**2
MAX_LABEL = 4 * 1024**2
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def target_path(value):
    if (
        not isinstance(value, str)
        or not value.startswith("/")
        or value.startswith("//")
        or any(ord(ch) < 32 or 0xD800 <= ord(ch) <= 0xDFFF for ch in value)
        or len(os.fsencode(value)) > 4095
    ):
        raise ValidationError("请选择本机或已挂载磁盘上的绝对目录")
    path = PurePosixPath(value)
    if ".." in path.parts or not path.name:
        raise ValidationError("目录不能回到上级或直接使用文件系统根目录")
    return str(path)


def verified_files(manifest, selected_ids=None):
    """只执行已有清单中的文件。由固定来源重新推出 URL 摘要及相对路径。"""
    if not isinstance(manifest, dict):
        raise ValidationError("不支持此下载清单")
    if manifest.get("target") == "Callisto":
        from .callisto_catalog import verified_files as verify_callisto
        return verify_callisto(manifest, selected_ids)
    files = manifest.get("files")
    if (
        manifest.get("target") != "Moon"
        or manifest.get("schema_version") != 1
        or manifest.get("purpose") != "lunar_download_manifest"
        or not isinstance(files, list)
        or not 1 <= len(files) <= 1000
    ):
        raise ValidationError("不支持此下载清单")
    if selected_ids is not None and (
        not isinstance(selected_ids, list)
        or not 1 <= len(selected_ids) <= len(files)
        or not all(isinstance(v, str) for v in selected_ids)
        or len(set(selected_ids)) != len(selected_ids)
    ):
        raise ValidationError("请至少选择一个不重复的清单文件")
    chosen = set(selected_ids) if selected_ids is not None else None
    result, seen = [], set()
    for file in files:
        if (
            not isinstance(file, dict)
            or not isinstance(file.get("id"), str)
            or file.get("target", "Moon") != "Moon"
            or file.get("role") not in ("raw", "calibrated", "map_projected", "ancillary", "browse", "label")
            or type(file.get("display_only")) is not bool
        ):
            raise ValidationError("清单文件记录无效")
        fid = file.get("id")
        if chosen is not None and fid not in chosen:
            continue
        url = file.get("url")
        if (
            not isinstance(url, str)
            or not url.isascii()
            or hashlib.sha256(url.encode()).hexdigest() != fid
            or fid in seen
        ):
            raise ValidationError("文件来源、标识或清单去重检查未通过")
        seen.add(fid)
        origins = file.get("origins")
        if not isinstance(origins, list) or not origins:
            raise ValidationError("清单条目没有产品来源记录")
        for origin in origins:
            if not isinstance(origin, dict) or not isinstance(origin.get("product_id"), str):
                raise ValidationError("清单文件缺少来源记录")
            dataset, _, product = origin.get("product_id", "").partition(":")
            if dataset == "luna_shadowcam_pds":
                instrument, folder = "ShadowCam", "shadowcam"
            elif dataset == "luna_lroc_pds_nac_edrcdr":
                instrument, folder = "LROC NAC", "lroc"
            else:
                raise ValidationError("清单条目数据集不支持")
            if not safe_asset(url, {"instrument": instrument, "product_id": product}):
                raise ValidationError("归档链接不属于该月球观测")
            path = PurePosixPath(urlsplit(url).path)
            if file.get("relative_path") != folder + str(path) or file.get("filename") != path.name:
                raise ValidationError("清单目标文件与归档路径不相符")
        size = file.get("bytes")
        if size is not None and (type(size) is not int or not 0 < size < 2**63):
            raise ValidationError("清单字节数无效")
        result.append(file)
    if chosen is not None and seen != chosen:
        raise ValidationError("指定文件不属于此清单")
    return sorted(result, key=lambda item: item["role"] != "label")


@contextmanager
def directory(path, create=False):
    """逐层打开，禁止符号链接。上层路径替换不会重定向已打开的目录。"""
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in PurePosixPath(target_path(str(path))).parts[1:]:
            if create:
                try:
                    os.mkdir(part, mode=0o755, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def identity(stat_result):
    return [stat_result.st_dev, stat_result.st_ino]


def attrs(stat_result):
    return identity(stat_result) + [stat_result.st_size, stat_result.st_mtime_ns, stat_result.st_ctime_ns]


def regular_stat(parent, name):
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValidationError("文件位置为目录、链接或特殊文件，已停止")
    return info


def checkpoint_files(target, job_id, file_id):
    """仅盘点内置断点和 aria2 的两个已知文件，不跟随链接或递归扫描下载目录。"""
    part = target.with_name(f".lunar-{job_id}-{file_id[:16]}.part")
    pieces = part.with_name(part.name + ".pieces")
    try:
        info = part.lstat()
        if stat.S_ISREG(info.st_mode):
            yield part, info
    except (FileNotFoundError, NotADirectoryError):
        pass
    try:
        if not stat.S_ISDIR(pieces.lstat().st_mode):
            return
        with directory(pieces) as folder:
            for name in ("image", "image.aria2"):
                try:
                    info = os.stat(name, dir_fd=folder, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    yield pieces / name, info
    except (FileNotFoundError, NotADirectoryError):
        pass


def rename_new(parent, temporary, name):
    """Atomically move a file or directory without replacing an existing destination."""
    import ctypes

    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if not rename:
        raise ValidationError("该文件系统不支持无覆盖发布，未覆盖目标")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(parent, os.fsencode(temporary), parent, os.fsencode(name), 1):  # RENAME_NOREPLACE
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), name)


def publish(parent, temporary, name):
    """普通磁盘使用硬链接，挂载盘不支持硬链接时尝试 Linux 的独占重命名。"""
    try:
        os.link(temporary, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
    except OSError as exc:
        if exc.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.EMLINK, errno.ENOSYS):
            raise
        rename_new(parent, temporary, name)
    else:
        os.fsync(parent)
        os.unlink(temporary, dir_fd=parent)
    os.fsync(parent)


def free_space(parent, needed):
    disk = os.fstatvfs(parent)
    if disk.f_bavail * disk.f_frsize < needed + RESERVE:
        raise ValidationError("目标磁盘剩余空间不足，保留断点，至少需要额外 32 MiB 余量")


def strong_etag(value):
    return isinstance(value, str) and bool(re.fullmatch(r'"[!#-~]{0,1024}"', value))


def response_info(response, file, offset, state, label_size=None):
    """校验响应的身份、范围和大小，收齐所有证据后才能动断点文件。"""
    resolved = response.geturl()
    if resolved != file["url"] and not archive_redirect(file["url"], resolved):
        raise ValidationError("归档重定向与所选文件不一致")
    headers = response.headers
    if headers.get("Content-Encoding", "identity").strip().lower() != "identity":
        raise ValidationError("归档返回压缩编码，不能核对原始文件大小")
    if "html" in headers.get("Content-Type", "").lower():
        raise ValidationError("归档返回网页，未作为文件保存")
    etag = headers.get("ETag")
    if strong_etag(file.get("etag")) and file["etag"] != etag:
        raise ValidationError("远端文件版本与清单不符，需重新检查来源并生成清单")
    length = headers.get("Content-Length")
    if length is not None:
        if not re.fullmatch("[0-9]{1,19}", length) or headers.get("Transfer-Encoding"):
            raise ValidationError("归档响应长度不明确")
        length = int(length)
    if response.status == 206 and offset:
        match = re.fullmatch(r"bytes (\d{1,19})-(\d{1,19})/(\d{1,19})", headers.get("Content-Range", ""))
        if not match:
            raise ValidationError("缺少有效的断点范围")
        start, end, total = map(int, match.groups())
        if (
            start != offset
            or end != total - 1
            or total != state["total_bytes"]
            or not 0 < offset < total
            or length is not None
            and length != total - offset
            or etag != state["etag"]
            or not strong_etag(etag)
            or resolved != state["resolved_url"]
        ):
            raise ValidationError("断点范围、来源或版本不一致，未拼接旧文件")
    elif response.status == 200 and not headers.get("Content-Range"):
        offset = 0
        total = length if length is not None else (file.get("bytes") or label_size)
    else:
        raise ValidationError("归档没有返回可核对的完整文件或断点响应")
    if not total or not 0 < total < 2**63:
        raise ValidationError("远端未提供可核对的文件大小")
    if file.get("bytes") is not None and total != file["bytes"]:
        raise ValidationError("远端文件大小与所选清单不一致，请重新核对来源")
    if file["filename"].lower().endswith((".xml", ".lbl")) and total > MAX_LABEL:
        raise ValidationError("配套标签超过 4 MiB，未采用")
    return offset, {
        "total_bytes": total,
        "etag": etag,
        "resolved_url": resolved,
        "last_modified": headers.get("Last-Modified"),
        "resumed_bytes": offset,
    }


def sha256_header(value):
    """RFC 9530 中的 sha-256 字节序列。其他算法不作为已核对依据。"""
    digest = None
    for item in (value or "").split(","):
        key, _, data = item.strip().partition("=")
        if key.strip().lower() != "sha-256":
            continue
        match = re.fullmatch(r":([A-Za-z0-9+/]{43}=):", data.strip())
        if not match or digest is not None:
            raise ValidationError("来源 SHA-256 摘要格式无效")
        digest = base64.b64decode(match[1], validate=True).hex()
    return digest


def label_records(content):
    """只读取有界 PDS4 File 元素，不访问所引用的文件、DTD、样式表或网络。"""
    if (
        len(content) > MAX_LABEL
        or b"\0" in content
        or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", content, re.I)
    ):
        raise ValidationError("不支持的 XML 编码、体积或外部实体声明")
    try:
        root = ET.fromstring(content)
    except (ET.ParseError, LookupError, ValueError) as exc:
        raise ValidationError("配套 XML 结构无效") from exc
    records = []
    for entry in root.iter():
        if entry.tag.split("}")[-1] != "File":
            continue
        fields = {}
        for element in entry:
            key = element.tag.split("}")[-1]
            if key in ("file_name", "file_size", "md5_checksum"):
                if key in fields:
                    raise ValidationError("配套 XML 含重复文件字段")
                fields[key] = (element.text or "").strip()
                if key == "file_size" and element.get("unit", "byte").lower() not in ("byte", "bytes"):
                    raise ValidationError("配套 XML 文件大小单位无效")
        name = fields.get("file_name")
        if not name:
            continue
        md5 = fields.get("md5_checksum")
        if md5 is not None and not re.fullmatch("[0-9a-fA-F]{32}", md5):
            raise ValidationError("配套 XML 中的 MD5 格式无效")
        size = fields.get("file_size")
        if size is not None and (not re.fullmatch("[0-9]{1,19}", size) or int(size) == 0):
            raise ValidationError("配套 XML 文件体积无效")
        records.append(
            {"filename": name, "md5": md5.lower() if md5 else None, "bytes": int(size) if size else None}
        )
        if len(records) > 128:
            raise ValidationError("配套 XML 文件条目超过限制")
    if not records:
        raise ValidationError("XML 没有可核对的 PDS4 文件记录")
    return root, records


def read_label(content):
    return label_records(content)[1]


def validate_header(filename, content):
    head = content.lstrip(b"\xef\xbb\xbf \t\n\r").lower()
    if not head or head.startswith((b"<!doctype html", b"<html", b"<head", b"<body", b"<error")):
        raise ValidationError("文件为空或实际为错误页")
    suffix = PurePosixPath(filename).suffix.lower()
    if suffix == ".xml":
        return read_label(content)
    signatures = {
        ".png": (b"\x89PNG\r\n\x1a\n",),
        ".jpg": (b"\xff\xd8\xff",),
        ".tif": (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"),
    }
    if suffix in signatures and not content.startswith(signatures[suffix]):
        raise ValidationError("文件头与影像格式不符")
    if suffix == ".cub" and not re.match(rb"object\s*=\s*isiscube\b", head):
        raise ValidationError("文件缺少 ISIS CUB 头部")
    if suffix in (".img", ".lbl") and not re.search(rb'pds_version_id\s*=\s*["\x27]?pds3', head):
        raise ValidationError("文件缺少 PDS3 头部")
    return None
