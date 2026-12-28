"""文件属性检查共用逻辑；不打开影像内容。"""

import stat
from pathlib import Path

from .store import now
from .labels import TRACKED, linked_xml, metadata_signature


def raster_file_version(info):
    """Tie an inspected header to a local file instance, without reading pixels."""
    from .archive_files import attrs
    from .auditstate import fingerprint
    return fingerprint(attrs(info))


def checked_raster_version(product):
    # A full catalog entry and a compact audit snapshot carry the same marker.
    if not isinstance(product,dict):
        return None
    meta=product.get("metadata")
    header=meta.get("raster_metadata") if isinstance(meta,dict) else None
    return header.get("file_version") if isinstance(header,dict) else product.get("raster_version")


def inspect_reference(product, include_metadata=False):
    result={"status":"not_checked","detail":"","checked_at":now()}
    try:
        version=checked_raster_version(product)
        path=Path(product["path"])
        info=path.lstat() if version is not None else path.stat()
        if not stat.S_ISREG(info.st_mode):
            result.update(status="not_file",detail="索引位置不再是普通文件")
        elif info.st_size!=product["size"] or info.st_mtime_ns!=product["mtime_ns"]:
            result.update(status="changed",detail="大小或修改时间与索引不一致，请重新导入更新索引")
        elif version is not None and version!=raster_file_version(info):
            result.update(status="changed",detail="文件属性与上次检查栅格时不同，请重新导入并检查空间信息")
        else:
            result.update(status="attributes_match",detail="存在且大小/修改时间符合索引；内容与科学质量未验证")
        if result["status"]=="attributes_match" and include_metadata:
            stored = product['metadata_signature']
            signature = metadata_signature(product['path'], stored.startswith(TRACKED), linked_xml(product['path'], stored))
            if signature!=product["metadata_signature"]:
                result.update(status="metadata_changed",detail="伴随元数据已变化，请重新导入；当前显示的是历史索引")
    except FileNotFoundError:
        result.update(status="missing",detail="索引位置不存在；可能已移动、删除或存储未挂载")
    except PermissionError:
        result.update(status="inaccessible",detail="当前进程无权访问索引位置")
    except OSError as exc:
        result.update(status="inaccessible",detail=str(exc))
    return result
