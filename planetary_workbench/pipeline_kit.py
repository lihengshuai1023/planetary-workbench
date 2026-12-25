"""只导出指南、脱敏命令清单和示例，不读取任务输入、实验附件或历史运行。"""
import json

from .pipeline_archive import check, pack, read_file, write_new
from .pipeline_templates import _catalog, _DOCS, _recipes


def export(service, body):
    path = body.get("path")
    check(set(body) == {"path"} and isinstance(path, str) and path.lower().endswith(".zip"),
          "请为 AI 资料选择新的 .zip 文件")
    catalog = _catalog(service)
    members = {
        "AI_GUIDE.md": read_file(str(_DOCS / "AI_GUIDE.md"), 1024 * 1024),
        "commands.json": json.dumps(catalog, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(),
        "examples/window.pwf.json": read_file(str(_DOCS / "window.pwf.json"), 48 * 1024),
    }
    for template in _recipes():
        members["examples/" + template["id"] + ".pwf.json"] = json.dumps(
            template["recipe"], ensure_ascii=False, allow_nan=False, indent=2).encode()
    return dict(write_new(path, pack(members)), count=len(catalog["commands"]))
