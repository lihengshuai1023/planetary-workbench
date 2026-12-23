"""冻结本任务的明确输入。依据内嵌标签辨别仪器和处理级别。"""

import io
import re
from datetime import datetime
from itertools import islice
from pathlib import Path

from .archive_files import attrs
from .domain import ValidationError
from .filechecks import inspect_reference
from .labels import parse_label, read_pvl_label, scalar

MAX_SOURCE_BYTES = 8 * 1024**3
MAX_CAMERA_PIXELS = 360_000_000


def reference(product):
    path = Path(product["path"])
    if (
        not path.is_absolute()
        or path.resolve() != path
        or inspect_reference(product, include_metadata=True)["status"] != "attributes_match"
    ):
        raise ValidationError(f"{path.name} 的位置或属性已变化，请重新导入并检查")
    info = path.stat()
    if not 0 < info.st_size <= MAX_SOURCE_BYTES:
        raise ValidationError(f"{path.name} 为空或超过单文件 8 GiB 限制，请提供分区文件")
    return {
        "id": product["id"],
        "path": str(path),
        "name": path.name,
        "attrs": attrs(info),
        "size": info.st_size,
    }


def check_source(record):
    path = Path(record["path"])
    if path.resolve() != path or not path.is_file() or attrs(path.stat()) != record["attrs"]:
        raise ValidationError(f"{path.name} 与冻结输入不一致，请重新生成方案")
    return path


def _value(entries, key, path=()):
    matches = [
        scalar(entry["value"]) for entry in entries if entry["key"] == key and entry["path"] == list(path)
    ]
    if len(matches) > 1:
        raise ValidationError(f"标签中 {key} 字段重复")
    return matches[0] if matches else None


def _positive(entries, key, path=()):
    value = _value(entries, key, path) or ""
    if not re.fullmatch(r"[1-9][0-9]{0,11}", value):
        raise ValidationError(f"缺少有效的 {key}，无法确认像元布局")
    return int(value)


def _cube(fields, entries, size, *, geometry_only=False):
    core = ("ISISCUBE", "CORE")
    if any(e["key"].startswith("^") or "MAPPING" in e["path"] for e in entries):
        raise ValidationError("相机输入须为未投影、像元内嵌的独立 CUB")
    width, height = fields["samples"], fields["lines"]
    fmt = (_value(entries, "FORMAT", core) or "").upper()
    if fmt == "TILE":
        tw = _positive(entries, "TILESAMPLES", core)
        th = _positive(entries, "TILELINES", core)
        width = (width + tw - 1) // tw * tw
        height = (height + th - 1) // th * th
    elif fmt != "BANDSEQUENTIAL":
        raise ValidationError("不支持此 CUB 存储布局")
    types = {"UNSIGNEDBYTE": 1, "REAL": 4}
    if geometry_only:
        types["SIGNEDWORD"] = 2
    bpp = types.get(fields.get("pixel_type", "").upper())
    offset = _positive(entries, "STARTBYTE", core) - 1
    if fields.get("bands") != 1 or not bpp or offset + width * height * bpp > size:
        raise ValidationError("CUB 需要完整的单波段原始 ShadowCam 或 Float32 定标像元")
    tables = {
        scalar(e["value"]).upper()
        for e in entries
        if e["path"] == ["TABLE"] and e["key"] == "NAME" and scalar(e["value"])
    }
    return {"INSTRUMENTPOINTING", "INSTRUMENTPOSITION", "BODYROTATION", "SUNPOSITION"} <= tables


def _nac_img(entries, fields, size, product):
    cdr = _value(entries, "PRODUCT_TYPE") == "CDR"
    if (
        _value(entries, "PRODUCT_TYPE") not in ("EDR", "CDR")
        or _value(entries, "DATA_SET_ID") != ("LRO-L-LROC-3-CDR-V1.0" if cdr else "LRO-L-LROC-2-EDR-V1.0")
        or _value(entries, "INSTRUMENT_HOST_ID") != "LRO"
        or fields.get("sample_bits") != (16 if cdr else 8)
        or fields.get("bands", 1) != 1
    ):
        raise ValidationError("LROC IMG 仅支持 NAC 原始 EDR 或 16 位定标 CDR，请检查数据集、级别和位深")
    if not re.fullmatch(r"M\d{9,10}[LR]" + ("C" if cdr else "E"), product):
        raise ValidationError("未识别到与处理级别一致的 LROC NAC 观测编号")
    record_bytes = _positive(entries, "RECORD_BYTES")
    image_offset = (_positive(entries, "^IMAGE") - 1) * record_bytes
    if (
        any(e["key"].startswith("^") and e["key"] != "^IMAGE" for e in entries)
        or image_offset <= 0
        or image_offset + fields["samples"] * fields["lines"] * (2 if cdr else 1) != size
        or _positive(entries, "FILE_RECORDS") * record_bytes != size
    ):
        raise ValidationError("NAC IMG 影像指针、尺寸或文件长度不符，拒绝分离数据和截断影像")
    digest = _value(entries, "MD5_CHECKSUM", ("IMAGE",))
    if digest and not re.fullmatch("[0-9a-fA-F]{32}", digest):
        raise ValidationError("NAC 影像的像元 MD5 声明无效")
    info = {"pixel_offset": image_offset, "pixel_md5": digest.lower() if digest else None, "level": "edr"}
    if cdr:
        from .nac_cdr import describe_cdr

        info.update(level="cdr", unit="iof", cdr=describe_cdr(entries, product, fields["samples"]))
    return info


def describe_camera(path, *, declared=False, for_calibration=False, geometry_only=False):
    label = read_pvl_label(path)
    if not label["attached"]:
        raise ValidationError("实算只支持内嵌标签的独立 IMG/CUB，不读取分离标签指针")
    fields = label["fields"]
    entries, _, _ = parse_label(io.BytesIO(label["raw_label"].encode("ascii")))
    instrument = fields.get("instrument", "").upper()
    product = fields.get("product_id", "").upper()
    if fields.get("target", "").upper() != "MOON":
        raise ValidationError("标签未明确声明 MOON")
    try:
        start = datetime.fromisoformat(fields["observed_at"])
        stop = datetime.fromisoformat(fields["stop_time"])
        duration = (stop - start).total_seconds()
    except (KeyError, ValueError, TypeError) as exc:
        raise ValidationError("缺少有效的观测起止时间") from exc
    samples, lines = fields.get("samples", 0), fields.get("lines", 0)
    if min(samples, lines) < 2 or samples * lines > MAX_CAMERA_PIXELS or not 0 < duration < 3600:
        raise ValidationError("仅支持二维月球影像，单景最多 3.6 亿像元，观测起止时间需有效")
    record = {
        "label_sha256": label["sha256"],
        "product_id": product,
        "instrument": instrument,
        "samples": samples,
        "lines": lines,
        "start": fields["observed_at"],
        "stop": fields["stop_time"],
        "attached_camera": False,
        "unit": "radiance",
        "warnings": [],
    }
    size = path.stat().st_size
    if path.suffix.lower() == ".img" and label["format"] == "pds3" and instrument == "LROC":
        record.update(_nac_img(entries, fields, size, product))
        record.update(sensor="nac", observation=product[:-2], instrument="NAC" + product[-2])
        return record
    if path.suffix.lower() != ".cub" or label["format"] != "isis_pvl":
        raise ValidationError("仅支持 ShadowCam CUB、LROC NAC EDR / CDR IMG 和已定标的 ISIS 相机 CUB")
    archive = ("ISISCUBE", "ARCHIVE")
    scaled=instrument in ("NACL","NACR") and product.endswith("C") and fields["pixel_type"].upper()=="SIGNEDWORD"
    record["attached_camera"] = _cube(fields, entries, size, geometry_only=geometry_only or scaled)
    real = fields["pixel_type"].upper() == "REAL"
    if instrument == "SHADOWCAM" and re.fullmatch(r"M\d{9}S[EC]", product):
        record.update(sensor="shadowcam", observation=product[:-1])
        for flag in (
            "DQIUNCALIBRATABLE",
            "DQICORRUPTIONDETECTED",
            "DQIMISSINGDATA",
            "DQIUNDEREXPOSED",
            "DQIUNDEREXOPSED",
            "DQIMISSINGSPICE",
        ):
            if (_value(entries, flag, archive) or "").upper() == "TRUE":
                if flag == "DQIUNCALIBRATABLE":
                    raise ValidationError("归档标签声明该影像不可定标")
                record["warnings"].append("来源质量标记 " + flag)
        if (
            not real
            and product.endswith("SE")
            and samples == 3144
            and not record["attached_camera"]
            and _value(entries, "PRODUCERID", archive) == "KPLO_SHADOWCAM_TEAM"
            and all(_value(entries, f"GAINCH{i}", ("ISISCUBE", "INSTRUMENT")) for i in range(6))
        ):
            record["level"] = "edr"
            return record
        if not real or samples > 3072:
            raise ValidationError("无法确认 ShadowCam 处理级别，原始输入需含偏置列的 3144 列归档 EDR")
        # PDS 的 EDR 与 CDR 可能共用 PDSIdentifier，Float32 也可能只是导入结果。
        if for_calibration:
            raise ValidationError("定标需要带偏置列的原始 ShadowCam EDR。若此 CUB 已定标，请改选相机初始化或后续处理")
        if not declared:
            raise ValidationError("请确认该 ShadowCam CUB 已做辐射定标，或选择原始 EDR")
        record["warnings"].append("ShadowCam 定标级别据用户确认")
    elif instrument in ("NACL", "NACR") and re.fullmatch(r"M\d{9,10}" + instrument[-1] + "[EC]", product):
        rtype = (_value(entries, "RADIOMETRICTYPE", ("ISISCUBE", "RADIOMETRY")) or "").upper()
        if scaled and record["attached_camera"]:
            import math
            pixels=("ISISCUBE","CORE","PIXELS")
            try:
                base=float(_value(entries,"BASE",pixels))
                scale=float(_value(entries,"MULTIPLIER",pixels))
            except (TypeError,ValueError) as exc:
                raise ValidationError("缩放整型相机缺少像元基值或比例因子") from exc
            if not math.isfinite(base) or not math.isfinite(scale) or scale<=0:
                raise ValidationError("缩放整型相机像元比例或基值无效")
            record.update(sensor="nac",observation=product[:-2],level="geometry_only",
                          unit=None,scale=scale,base=base)
            from .nac_cdr import embedded
            try:
                evidence=embedded(path,entries,record,scale,base)
            except ValidationError as exc:
                if not geometry_only:
                    raise ValidationError(f"整型 NAC 相机缺少定量依据，请提供带原始标签的 CDR 或定标浮点相机。{exc}") from exc
                record["warnings"].append("NAC 整型 CDR 相机仅核验几何。辐射单位与定标须另行核实")
            else:
                record.update(level="calibrated",unit="iof",scaled_source=evidence)
                record["warnings"].append("原始 PDS 标签声明了缩放 I/F，将逐像素核对归档摘要和浮点转换")
            return record
        if not real or rtype not in ("RADIANCE", "ABSOLUTERADIANCE", "IOF", "I/F"):
            raise ValidationError("NAC CUB 缺少明确的 Radiometry 定标记录，请使用归档 EDR 或已定标 CUB")
        record.update(
            sensor="nac", observation=product[:-2], unit="iof" if rtype in ("IOF", "I/F") else "radiance"
        )
    else:
        raise ValidationError("该月球 CUB 的仪器或观测编号不属于 ShadowCam / LROC NAC")
    record["level"] = "calibrated"
    return record


def shadow_kernels(data, image):
    """只在常规索引失败时尝试日期包络覆盖整景的 KPLO 成对文件，覆盖最终由 ISIS 验证。"""
    start, stop = (image[key][:10].replace("-", "") for key in ("start", "stop"))
    result = {}
    for kind, stem, ext in (("ck", "kplo_sc", "bc"), ("spk", "kplo_d", "bsp")):
        folder = data / "kplo" / "kernels" / kind
        pattern = re.compile(rf"{stem}_(\d{{8}})_(\d{{8}})_v(\d+)\.{ext}")
        candidates = []
        for n, path in enumerate(islice(folder.glob(f"{stem}_*.{ext}"), 4097)):
            if n >= 4096:
                return {}
            match = pattern.fullmatch(path.name)
            if (
                match
                and match[1] <= start <= stop < match[2]
                and path.is_file()
                and not path.is_symlink()
                and path.stat().st_size
                and not any(c in str(path) for c in "(),+$\n\r")
            ):
                candidates.append((-int(match[3]), match[1], match[2], str(path)))
        if not candidates:
            return {}
        path = Path(min(candidates)[-1])
        result[kind] = {"path": str(path), "attrs": attrs(path.stat())}
    return result
