"""PWF 交接包的有界读写。只处理显式选择的文件，包内路径不作为本机输入。"""

import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import unicodedata
import uuid
import zipfile
import zlib

from .archive_files import READ_FLAGS, attrs, directory, publish, regular_stat, rename_new, target_path
from .domain import ValidationError

MIB = 1024**2
MAX_DOCUMENT = 2 * MIB
MAX_ZIP = 16 * MIB
MAX_CONTENT = 32 * MIB
MAX_MEMBER = 8 * MIB
MAX_ENTRIES = 512
_ROOT = {"workflow.draft.json", "workflow.pwf.json"}
_RESERVED = re.compile(r"^(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\.|$)", re.I)
_ATTACH = {"scripts", "commands", "environment", "configs", "validation"}
_SOURCE = {".py", ".sh", ".bash", ".cpp", ".h", ".cc", ".hpp", ".c", ".cxx", ".f90", ".cu",
           ".m", ".r", ".ipynb", ".jl", ".rs", ".cmake", ".js", ".ts", ".java"}
_TEXT = {".json", ".txt", ".csv", ".tsv", ".toml", ".yml", ".yaml", ".md", ".rst", ".ini", ".cfg",
         ".conf", ".xml", ".pvl", ".lbl", ".log", ".lock", ".map"}


def check(ok, message):
    if not ok:
        raise ValidationError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def summary(name, data):
    return dict(path=name, bytes=len(data), sha256=sha(data))


def _path(value):
    path = Path(target_path(value))
    check(path.parts[1] not in {"proc", "dev", "sys"}, "请选择本地普通文件")
    return path


def read_file(filename, limit):
    path = _path(filename)
    with directory(path.parent) as parent:
        current = regular_stat(parent, path.name)
        check(current is not None, f"找不到文件 {path.name}，请重新选择")
        check(current.st_size <= limit, f"{path.name} 超过 {limit // MIB} MiB，请分开整理")
        with os.fdopen(os.open(path.name, READ_FLAGS, dir_fd=parent), "rb") as stream:
            check(attrs(current) == attrs(os.fstat(stream.fileno())), "文件在打开前已变化，请重新选择")
            data = stream.read(limit + 1)
            check(len(data) == current.st_size and attrs(current) == attrs(os.fstat(stream.fileno())),
                  "读取时文件发生变化，请重新选择")
    return data


def _create(parent, name, data):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        os.unlink(name, dir_fd=parent)
        raise


def write_new(path, data):
    """只发布新文件，避免覆盖已有的流程或脚本。调用者负责限制后缀。"""
    dest = _path(path)
    temporary = ".pwf-" + uuid.uuid4().hex
    try:
        with directory(dest.parent) as parent:
            _create(parent, temporary, data)
            try:
                publish(parent, temporary, dest.name)
            finally:
                try:
                    os.unlink(temporary, dir_fd=parent)
                except FileNotFoundError:
                    pass
    except FileExistsError:
        raise ValidationError(f"{dest.name} 已存在，请改用新文件名") from None
    except OSError as exc:
        raise ValidationError("导出失败，请确认所选目录存在、可写且不含符号链接") from exc
    return summary(str(dest), data)


def member_name(name):
    check(isinstance(name, str) and name.isprintable() and 1 <= len(name.encode("utf-8")) <= 512
          and not any(ch in name for ch in '\\:*?"<>|'), "包内路径不合法")
    parts = name.split("/")
    check(len(parts) <= 16 and all(p and not p.startswith(".") and p == p.strip()
          and not p.endswith(".") and not _RESERVED.match(p)
          and len(p.encode("utf-8")) <= 255 for p in parts), f"包内路径不安全 · {name}")
    return name


def _index(names):
    """在读取内容和导出之前检查冲突，兼顾大小写不敏感和规范化文件系统。"""
    check(len(names) <= MAX_ENTRIES, f"单包最多 {MAX_ENTRIES} 项，请拆分附件")
    files, prefixes, seen = set(), set(), set()
    for name in names:
        canonical = member_name(name.removesuffix("/"))
        key = unicodedata.normalize("NFC", canonical).casefold()
        parents = {str(p) for p in PurePosixPath(key).parents}
        check(key not in seen and not files.intersection(parents)
              and (name.endswith("/") or key not in prefixes), f"包内路径重复或与目录冲突 · {canonical}")
        seen.add(key)
        prefixes.update(parents)
        if not name.endswith("/"):
            files.add(key)


def unpack(raw):
    """仅在内存中展开普通文件。允许归档工具额外包一层同名目录。"""
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as package:
            entries = package.infolist()
            _index([info.orig_filename for info in entries])
            check(sum(info.file_size for info in entries) <= MAX_CONTENT, "流程包展开后超过 32 MiB")
            members = {}
            for info in entries:
                mode = stat.S_IFMT(info.external_attr >> 16)
                check(info.filename == info.orig_filename and not info.flag_bits & 1
                      and info.compress_type in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                      and mode in {0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG},
                      "流程包不能包含链接、加密文件、特殊文件或不支持的压缩方式")
                if info.is_dir():
                    check(info.file_size == 0, "请移除含有数据的目录项")
                    continue
                check(info.file_size <= MAX_MEMBER, f"包内文件超过 8 MiB · {info.filename}")
                with package.open(info) as member:
                    data = member.read(MAX_MEMBER + 1)
                check(len(data) == info.file_size, f"包内文件长度与声明不符 · {info.filename}")
                members[info.filename] = data
    except (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, UnicodeError,
            EOFError, zlib.error, OverflowError, OSError) as exc:
        raise ValidationError("流程包损坏或压缩方式不支持，请提供完整的 ZIP 文件") from exc
    if members and all("/" in name for name in members) and len({p.split("/")[0] for p in members}) == 1:
        members = {p.split("/", 1)[1]: data for p, data in members.items()}
    check(_ROOT.intersection(members), "包内缺少 workflow.draft.json 或 workflow.pwf.json")
    return members


def pack(members):
    _index(list(members))
    check(sum(map(len, members.values())) <= MAX_CONTENT, "流程包展开后超过 32 MiB，请减少附件")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as package:
        for name, data in sorted(members.items()):
            check(len(data) <= MAX_MEMBER, f"单个附件超过 8 MiB · {name}")
            package.writestr(name, data)
    check(buf.tell() <= MAX_ZIP, "流程包超过 16 MiB，请减少附件")
    return buf.getvalue()


def attachment(item):
    """只能显式选取文本源码及说明，不从导入的流程推导本机附件路径。"""
    check(isinstance(item, dict) and set(item) == {"path", "file"}, "请明确选择附件和包内文件名")
    name = member_name(item["file"])
    dest = PurePosixPath(name)
    path = _path(item["path"])
    suffix = path.suffix.lower()
    check(len(dest.parts) > 1 and dest.parts[0] in _ATTACH and not path.name.startswith(".")
          and dest.suffix.lower() == suffix and (suffix in _TEXT or (suffix in _SOURCE and dest.parts[0] == "scripts")),
          "请选择文本源码、配置或接口说明，保留原后缀。源码只能放入 scripts 目录")
    data = read_file(str(path), MAX_MEMBER)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError:
        raise ValidationError("附件必须为 UTF-8 文本") from None
    check("\0" not in text and not re.search(r"-----BEGIN [^\n]*PRIVATE KEY-----", text),
          "请移除二进制文件或密钥")
    return name, data


def extract(members, directory_name, filename, source_sha):
    """用户确认后提取到新目录。全部文件移除执行权限，绝不自动注册。"""
    if filename != "":
        check(member_name(filename) in members, "流程包中没有选定的附件")
        members = {filename: members[filename]}
    _index(list(members))
    target = _path(directory_name)
    nonce = uuid.uuid4().hex
    temporary = ".pwf-" + nonce
    folder = "pwf-" + nonce[:12]
    with directory(target) as parent:
        os.mkdir(temporary, 0o700, dir_fd=parent)
        try:
            for name, data in members.items():
                parts = name.split("/")
                fd = os.open(temporary, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                try:
                    for component in parts[:-1]:
                        try:
                            os.mkdir(component, 0o700, dir_fd=fd)
                        except FileExistsError:
                            pass
                        child = os.open(component, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                        os.close(fd)
                        fd = child
                    _create(fd, parts[-1], data)
                finally:
                    os.close(fd)
            rename_new(parent, temporary, folder)
        except BaseException:
            shutil.rmtree(temporary, dir_fd=parent)
            raise
    result = target / folder
    return dict(directory=str(result), path=str(result / filename), bytes=sum(map(len, members.values())),
                sha256=sha(members[filename]) if filename else source_sha)
