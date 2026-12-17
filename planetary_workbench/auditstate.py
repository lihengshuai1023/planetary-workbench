"""绑定冻结配置的审计检查点；损坏记录不作为成功依据。"""

import hashlib
import json
import os
import tempfile
from pathlib import Path


def fingerprint(snapshot):
    return hashlib.sha256(json.dumps(snapshot,sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()


def atomic_json(path,value):
    temporary=None
    try:
        with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,
                prefix=path.name+".",suffix=".tmp",delete=False) as stream:
            temporary=Path(stream.name)
            json.dump(value,stream,ensure_ascii=False,allow_nan=False,indent=2)
            stream.write("\n");stream.flush();os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:temporary.unlink(missing_ok=True)
    directory=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(directory)
    finally:os.close(directory)


def read_checkpoint(directory,snapshot,run_id):
    try:
        path=directory/"checkpoint.json"
        if path.stat().st_size>4*1024**2:return [],"检查点超过大小限制"
        document=json.loads(path.read_bytes())
        if not isinstance(document,dict) or document.get("schema")!=1 or document.get("run_id")!=run_id or document.get("snapshot_sha256")!=fingerprint(snapshot):
            return [],"检查点与冻结运行不匹配"
        results=document.get("results")
        if not isinstance(results,list) or len(results)>len(snapshot["inputs"]):return [],"检查点结果数量无效"
        for result,product in zip(results,snapshot["inputs"]):
            if not isinstance(result,dict) or result.get("id")!=product["id"] or result.get("path")!=product["path"] or type(result.get("valid")) is not bool:
                return [],"检查点产品顺序或内容无效"
        return results,"检查点已绑定冻结配置；旧结果仍须复核文件属性"
    except (OSError,ValueError,KeyError,TypeError):
        return [],"无可用检查点，将重新审计"
