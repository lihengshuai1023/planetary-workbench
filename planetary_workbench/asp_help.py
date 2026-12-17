"""读取当前 ASP 环境随附的 RST 参数表。只取纯文本，不渲染指令、不加载外部引用。"""
from pathlib import Path
import re

from .asp_schema import opt

_SHARED = {
    "mapproject_single": ("mapproject",),
    "parallel_bundle_adjust": ("bundle_adjust",),
    "parallel_sfs": ("sfs",),
    "texrecon_bin": ("texrecon",),
    "correlate": ("correlator",),
}
_STEREO = {"parallel_stereo","stereo"}
_SWITCH = re.compile(r"^(-{1,2}[a-zA-Z][\w-]*(?:, *-{1,2}[a-zA-Z][\w-]*)*)(?:\s+([<(].*))?$")
_SETTING = re.compile(r"^([a-z][a-z0-9_-]*)(?:\s+([<(].*))?$")


def _read(prefix, relative):
    if not prefix:
        return []
    try:
        root = Path(prefix).resolve()
        path = root/"docs"/relative
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
            return []
        with path.open("rb") as src:
            raw = src.read(1024*1024+1)
        if len(raw)>1024*1024:
            return []
        return raw.decode("utf-8",errors="replace").splitlines()
    except (OSError,RuntimeError):
        return []


def _options(lines, settings=False):
    # 只接受顶格的选项标题和缩进正文，忽略示例中的命令和续行。
    pattern = _SETTING if settings else _SWITCH
    for index,line in enumerate(lines):
        if len(line)>400 or not (match:=pattern.fullmatch(line.rstrip())):
            continue
        if index+1==len(lines) or not lines[index+1].startswith((" ","\t")):
            continue
        parts = []
        for j in range(index+1,min(index+20,len(lines))):
            text = lines[j]
            if text and not text[0].isspace():
                break
            if text.strip():
                parts.append(text.strip())
            elif parts and not parts[-1].startswith("(default"):
                break
        if not parts:
            continue
        names = ["--"+match[1]] if settings else [s.strip() for s in match[1].split(",")]
        text = re.sub(r":(?:numref|ref|cite|math|doc):","", " ".join(parts))[:1200]
        yield names, (match[2] or ""), text.replace(chr(96),"")


def add_options(prefix, entry):
    """将表单选项与安装版本说明合并。文档不影响工具、参数类型或可执行权限。"""
    command = entry["name"]
    known = {p["flag"]:p for p in entry["parameters"] if p.get("flag")}
    existing = {p["name"] for p in entry["parameters"]}
    stems = (command.removesuffix(".py"), *_SHARED.get(command,()))
    pages = [("tools/"+stem+".rst",False) for stem in stems]
    if command in _STEREO:
        pages.append(("stereodefault.rst",True))
    used = set()
    for relative, settings in pages:
        for aliases, syntax, text in _options(_read(prefix, relative),settings):
            if used.intersection(aliases):
                continue
            used.update(aliases)
            field = next((known[a] for a in aliases if a in known),None)
            if field is not None:
                field["description"] = (field["description"]+"\n"+text).strip()
                continue
            flag = next((a for a in aliases if a.startswith("--")), aliases[0])
            if flag in existing or len(entry["parameters"])>=400:
                continue
            existing.add(flag)
            entry["parameters"].append(opt(
                flag, flag,"string",text, description=syntax, group="更多选项（查阅）",
                blocked="来自本机 ASP 说明，独立表单不接受此选项。"))
