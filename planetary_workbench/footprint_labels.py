"""只读 ShadowCam 官方元数据。观测标签可含足迹，投影范围只能供定位。"""

import http.client
import io
import math
import re
import urllib.error
from datetime import UTC, datetime
from xml.etree import ElementTree as ET

from .domain import MOON_CRS, ValidationError

LIMIT = 256 * 1024
ORIGIN = "https://pds.shadowcam.im-ldi.com/observation"
PDS = "{http://pds.nasa.gov/pds4/pds/v1}"
CART = "{http://pds.nasa.gov/pds4/cart/v1}"
GEOM = "{http://pds.nasa.gov/pds4/geom/v1}"
NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"


class SourceUnavailable(ValidationError):
    """归档暂时不可用，调用方应暂停本批后续标签请求。"""


class MissingLabel(ValidationError):
    """产品没有归档这份标签。"""


class MultipleTargets(ValidationError):
    """同一原片标签列出了多个观测目标，不能将其轮廓视为月面足迹。"""


def _source(raw):
    product = raw.get("identifier") if isinstance(raw, dict) else None
    if not isinstance(product, str) or not re.fullmatch(r"M[0-9]{9}S[CE]", product):
        raise ValidationError("缺少可核实的 ShadowCam 产品编号")
    scene = product[:-1]
    if raw.get("image_name", scene) != scene:
        raise ValidationError("ShadowCam 观测号与产品编号不一致")
    value = raw.get("start_time")
    try:
        if not isinstance(value, str) or not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}"
                r"(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}(?::?[0-5][0-9])?)", value):
            raise ValueError
        day = datetime.fromisoformat(value).astimezone(UTC).date()
    except (ValueError, OverflowError) as exc:
        raise ValidationError("缺少可换算到 UTC 的有效观测开始时间") from exc
    return scene, f"{ORIGIN}/{day.year:04d}/{day:%j}/{scene}/{scene}_map_raw.xml"


def _read(url):
    # 复用清单请求的默认禁止跳转策略，不允许从来源页、XML 或用户字段指定地址。
    from .download_manifest import request

    try:
        with request(url, timeout=8, headers={"Accept-Encoding": "identity"}) as response:
            if response.geturl() != url or response.status != 200:
                raise ValidationError("ShadowCam 标签地址或响应状态不符")
            headers = response.headers
            mime = headers.get("Content-Type", "").partition(";")[0].strip().lower()
            if (mime not in ("", "application/xml", "text/xml", "application/octet-stream")
                    or headers.get("Content-Encoding", "identity").lower() != "identity"):
                raise ValidationError("ShadowCam 标签类型或编码不支持")
            length = headers.get("Content-Length")
            if length is not None and (not re.fullmatch("[0-9]{1,10}", length) or not 0 < int(length) <= LIMIT):
                raise ValidationError("ShadowCam 标签长度无效或超过 256 KiB")
            data = response.read(LIMIT + 1)
            if len(data) > LIMIT:
                raise ValidationError("ShadowCam 标签超过 256 KiB")
            if not data or length is not None and int(length) != len(data):
                raise SourceUnavailable("ShadowCam 标签未完整读取，请稍后重试")
            return data
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code == 404:
            raise MissingLabel("官方未提供此标签（HTTP 404）") from exc
        if exc.code in (408, 429) or 500 <= exc.code < 600:
            raise SourceUnavailable(f"ShadowCam 标签归档暂时不可用，HTTP {exc.code}") from exc
        raise ValidationError(f"ShadowCam 标签归档返回 HTTP {exc.code}") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise SourceUnavailable("ShadowCam 标签读取失败，请稍后重试") from exc


def _xml(data):
    if b"\0" in data or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", data, re.I):
        raise ValidationError("ShadowCam 标签包含不支持的编码、文档类型或实体声明")
    try:
        text = data.decode("utf-8-sig")
        declaration = re.match(r"""<\?xml\b[^?]*?\bencoding\s*=\s*["']([^"']+)""", text, re.I)
        if declaration and declaration[1].lower() not in ("utf-8", "utf8", "us-ascii", "ascii"):
            raise ValidationError("ShadowCam 标签仅支持 UTF-8 或 ASCII")
        parser = ET.iterparse(io.StringIO(text), events=("start", "end"))
        count = depth = 0
        for event, node in parser:
            if event == "end":
                depth -= 1
                continue
            count += 1
            depth += 1
            if count > 4096 or depth > 32 or len(node.tag) > 512 or len(node.attrib) > 64:
                raise ValidationError("ShadowCam 标签字段过多或嵌套过深")
        return parser.root
    except (UnicodeError, ET.ParseError, LookupError) as exc:
        raise ValidationError("ShadowCam 标签 XML 编码或结构无效") from exc


def _one(parent, path):
    nodes = parent.findall(path)
    if len(nodes) != 1 or nodes[0].get(NIL, "false") not in ("false", "0"):
        raise ValidationError("ShadowCam 标签缺少唯一有效字段 " + path.rsplit("}", 1)[-1])
    return nodes[0]


def _text(parent, name, unit=None):
    node = _one(parent, name)
    if len(node) or not node.text or unit and node.get("unit") != unit:
        raise ValidationError("ShadowCam 标签字段或单位无效 " + name.rsplit("}", 1)[-1])
    return node.text.strip()


def _number(parent, name, unit):
    value = _text(parent, ".//" + CART + name, unit)
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value):
        raise ValidationError("ShadowCam 标签坐标数值无效")
    result = float(value)
    if not math.isfinite(result):
        raise ValidationError("ShadowCam 标签坐标数值超出范围")
    return result


def _bounds(root):
    model = _one(root, ".//" + CART + "Horizontal_Coordinate_System_Definition")
    if (_text(model, ".//" + CART + "longitude_direction") != "Positive East"
            or _text(model, ".//" + CART + "latitude_type") != "Planetocentric"
            or any(_number(model, axis + "_axis_radius", "m") != MOON_CRS["radius_m"] for axis in "abc")):
        raise ValidationError("ShadowCam 标签与月球参考球或经纬度约定不符")
    box = _one(root, ".//" + CART + "Bounding_Coordinates")
    west, east, south, north = (
        _number(box, side + "_bounding_coordinate", "deg") for side in ("west", "east", "south", "north"))
    low, high = sorted((west, east))
    if not (-90 <= south < north <= 90 and (-180 <= low <= high <= 180 or 0 <= low <= high <= 360)):
        raise ValidationError("ShadowCam 标签经纬度范围无效")
    # 先识别整周，避免 0° 和 360° 都归一到 0° 而丢失环极范围。
    if east - west == 360:
        west, east = -180.0, 180.0
    elif (east - west) % 360 == 0:
        raise ValidationError("ShadowCam 标签经度范围退化")
    else:
        west, east = (x - 360 if x > 180 else x for x in (west, east))
    return dict(west=west, east=east, south=south, north=north)


def _map_label(raw):
    """按原始 SER 记录核实投影产品及范围。只返回标签证据，不推断边界框内的有效像元。"""
    scene, url = _source(raw)
    root = _xml(_read(url))
    if root.tag != PDS + "Product_Browse":
        raise ValidationError("ShadowCam 标签并非投影产品对应的 PDS4 浏览标签")
    area = _one(root, PDS + "Identification_Area")
    expected = f"urn:nasa:pds:kplo-shadowcam:browse-calibrated-map:{scene.lower()}_map_raw"
    if _text(area, PDS + "logical_identifier") != expected:
        raise ValidationError("ShadowCam 标签与所选观测或投影产品不符")
    version = _text(area, PDS + "version_id")
    if not re.fullmatch(r"[0-9]{1,10}\.[0-9]{1,10}", version):
        raise ValidationError("ShadowCam 标签缺少有效版本号")
    for target in root.iter(PDS + "Target_Identification"):
        if _text(target, PDS + "name").casefold() != "moon":
            raise ValidationError("ShadowCam 标签目标不是月球")
    return dict(url=url, version=version, bounds=_bounds(root))


def _observation(raw):
    """只采用原片 GEOM 明示的有序足迹。单独的中心截点、投影角点均不采用。"""
    from .footprint_geometry import check
    from .pds4 import _coordinate

    scene, map_url = _source(raw)
    url = map_url.removesuffix("_map_raw.xml") + "E.xml"
    root = _xml(_read(url))
    if root.tag != PDS + "Product_Observational":
        raise ValidationError("ShadowCam 原片标签类型不符")
    area = _one(root, PDS + "Identification_Area")
    expected = f"urn:nasa:pds:kplo-shadowcam:data-raw:{scene.lower()}e"
    version = _text(area, PDS + "version_id")
    if _text(area, PDS + "logical_identifier") != expected or not re.fullmatch(r"[0-9]{1,10}\.[0-9]{1,10}", version):
        raise ValidationError("ShadowCam 原片标签观测号或版本不符")
    observation = _one(root, PDS + "Observation_Area")
    targets = observation.findall(PDS + "Target_Identification")
    if len(targets) > 1:
        names = {_text(target, PDS + "name").casefold() for target in targets}
        if len(names)>1:
            detail = "同时列出月球和地球" if names=={"moon","earth"} else "列出多个观测目标"
            raise MultipleTargets(f"官方原片标签{detail}，无法确认月面足迹")
    if _text(_one(observation, PDS + "Target_Identification"), PDS + "name").casefold() != "moon":
        raise ValidationError("原片标签观测目标与月球目录不一致")
    if not observation.findall(".//" + GEOM + "Footprint_Vertices"):
        return None
    start = _text(_one(observation, PDS + "Time_Coordinates"), PDS + "start_date_time")
    try:
        instant = datetime.fromisoformat(start)
        if not instant.tzinfo or abs((instant - datetime.fromisoformat(raw["start_time"])).total_seconds()) > 2:
            raise ValueError
    except (ValueError, OverflowError) as exc:
        raise ValidationError("原片标签观测时间不符") from exc
    vertices = _one(observation, ".//" + GEOM + "Footprint_Vertices")
    if not 3 <= len(vertices) <= 4096:
        return None
    for key, expected in (("coordinate_system_type", "planetocentric"), ("longitude_direction", "positive east")):
        if any((n.text or "").strip().casefold() != expected for n in observation.iter(GEOM + key)):
            return None
    points = []
    try:
        for pixel in vertices:
            if pixel.tag != GEOM + "Pixel_Intercept" or pixel.get(NIL, "false") not in ("false", "0"):
                return None
            points.append([_coordinate(_one(pixel, GEOM+"pixel_longitude"), False),
                           _coordinate(_one(pixel, GEOM+"pixel_latitude"), True)])
    except (ValueError, TypeError, OverflowError):
        return None
    if points[0] != points[-1]:
        points.append(points[0])
    shape = dict(type="Polygon", coordinates=[points])
    if check(shape):
        return dict(url=url, version=version, geometry=shape)
    return None


def lookup(raw):
    try:
        observation = _observation(raw)
    except MissingLabel:
        observation = None
    return observation or _map_label(raw)
