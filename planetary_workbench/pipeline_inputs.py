"""流程的本次输入独立于任务勾选，只追加本次索引成功的影像。"""

from .domain import ValidationError


def import_inputs(service, task, body):
    if not isinstance(body, dict) or set(body) != {"path", "recursive"}:
        raise ValidationError("请指定影像或目录以及是否包含子目录")
    # 直接取得本次成功项。按目录前缀筛选会误收历史缺失、已截断或索引失败的文件。
    imported = []
    stats = service.catalog.import_path(task, body["path"], body["recursive"], imported_ids=imported)
    matches = set(imported)
    inputs = [{k: item[k] for k in ("id", "path", "size", "selected")}
              for item in service.catalog.list(task)]
    ids = [item["id"] for item in inputs if item["id"] in matches]
    notes = []
    if stats["truncated"]:
        notes.append("扫描达到上限，仅加入已登记的文件。请缩小目录范围，分批导入。")
    if stats["errors"]:
        notes.append("部分文件未能导入。" + "、".join(stats["errors"][:3]))
    if not ids and not notes:
        notes.append("未找到支持的影像。请选择 CUB、IMG、TIFF、JP2、FITS 或对应的 PDS4 XML。")
    return {
        "inputs": inputs,
        "ids": ids,
        "message": f"本次识别 {len(ids)} 景，其中 {stats['linked']} 景新登记到本地输入。",
        "warning": " ".join(notes),
    }
