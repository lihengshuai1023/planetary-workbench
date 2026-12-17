"""NASA PDS LOLA GDR 高程整图。研究区留在本机，仅请求官方目录和目标标签。"""

import http.client
import io
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

from .domain import MOON_CRS, ValidationError
from .download_manifest import Links, request
from .labels import parse_label, scalar
from .meridian_regions import POLAR_KINDS
from .production_grid import polar_projection


BASE = "https://pds-geosciences.wustl.edu/lro/lro-l-lola-3-rdr-v1/lrolol_1xxx/data/lola_gdr/"
DIRECTORIES = {"polar": BASE + "polar/img/", "global": BASE + "cylindrical/img/"}
GEOGRAPHIC = ('GEOGCS["Moon 2000",DATUM["D_Moon_2000",SPHEROID["Moon",1737400,0]],'
              'PRIMEM["Reference meridian",0],UNIT["degree",0.0174532925199433]]')

# PDS GDRDEM LBL 的整图规格。排除分块、计数图、地形粗糙度图和 SLDEM。
# 绝对纬度下界、投影平面正方形边长（米）、可选像元间距（米）。
POLAR = (
    (45, 2880000, (100, 200, 400)),
    (60, 1862400, (60, 120, 240)),
    (75, 914880, (30, 60, 120, 240)),
    (80, 608000, (20, 40, 80)),
    (85, 303360, (10, 20, 40)),
    (87.5, 151680, (5, 10, 20)),
)
# 全球产品的 MAP_RESOLUTION (pix/deg) 与 MAP_SCALE (m/pix，赤道处)。
GLOBAL = {4: 7580.84, 16: 1895.21, 64: 473.802, 128: 236.901}


def _entry(name, pole, resolution, width, height, coverage, ppd=None, latitude=None):
    kind = "polar" if pole else "global"
    base = DIRECTORIES[kind] + name.lower()
    return dict(id=name, kind=kind, pole=pole, resolution_m=resolution, ppd=ppd, latitude=latitude,
                width=width, height=height, bytes=2*width*height, coverage=coverage,
                url=base+".img", label_url=base+".lbl")


def _available(region):
    if not region or region.get("coordinate_system") != MOON_CRS or not region.get("bounds"):
        raise ValidationError("请先在「研究区」绘制并保存月球区域，再检索 LOLA DEM。")
    for ppd, resolution in GLOBAL.items():
        yield _entry(f"LDEM_{ppd}", None, resolution, ppd*360, ppd*180, "全球", ppd=ppd)

    bounds = region["bounds"]
    if bounds["south"] >= 45:
        pole, code, title, nearest = "north", "N", "北纬", bounds["south"]
    elif bounds["north"] <= -45:
        pole, code, title, nearest = "south", "S", "南纬", -bounds["north"]
    else:
        return
    # PDS 标称纬界经过舍入，复核边界是否实际落在投影图框内。
    if region.get("kind") in POLAR_KINDS:
        reach = max(map(abs, region["extent"]))
    else:
        # 经纬矩形最靠近赤道的边是圆弧，须包括圆弧沿坐标轴的极值。
        west, east = bounds["west"], bounds["east"]
        project = polar_projection(pole)[3]
        lat = nearest if pole == "north" else -nearest
        meridians = [west, east] + [x for x in (-180, -90, 0, 90, 180) if west <= x <= east or west > east]
        reach = max(abs(v) for lon in meridians for v in project(lon, lat))
    for latitude, side, scales in POLAR:
        if nearest < latitude or reach > side/2:
            continue
        tag = "875" if latitude == 87.5 else str(latitude)
        for resolution in scales:
            pixels = side // resolution
            yield _entry(f"LDEM_{tag}{code}_{resolution}M", pole, resolution, pixels, pixels,
                         f"{title} {latitude}°–90°", latitude=latitude)


def candidate(region, product_id):
    """始终由服务器按已保存区域重建官方地址，不接受前端提供的 URL 或规格。"""
    for row in _available(region):
        if row["id"] == product_id:
            return row
    raise ValidationError("此 LOLA DEM 不在支持的整图中或未覆盖完整研究区，请重新检索。")


def _read(url, limit):
    try:
        with request(url, timeout=20) as response:
            if response.status != 200 or response.geturl() != url:
                raise ValidationError("PDS 返回了异常的文件地址或状态。")
            raw = response.read(limit+1)
    except (OSError, http.client.HTTPException) as exc:
        raise ValidationError(f"无法读取 PDS LOLA，请检查网络后重试。{exc}") from exc
    if not raw or len(raw) > limit:
        raise ValidationError("PDS 目录或标签为空或超出大小限制，请稍后重试。")
    return raw


def _listing(kind):
    url = DIRECTORIES[kind]
    parser = Links()
    parser.feed(_read(url, 1024*1024).decode("utf-8", errors="replace"))
    parser.close()
    paths = {urljoin(url, link["href"]) for link in parser.links if link.get("href")}
    if not any(p.startswith(url+"ldem_") and p.endswith(".img") for p in paths):
        raise ValidationError("PDS 文件目录未列出可识别的 LDEM 栅格，请稍后重试。")
    return paths


def search(region):
    """只列出官方在线目录同时提供 IMG 与 LBL、整图能覆盖完整研究区的产品。"""
    rows = list(_available(region))
    items, warnings = [], []
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = {kind: pool.submit(_listing, kind) for kind in dict.fromkeys(r["kind"] for r in rows)}
        for kind, job in jobs.items():
            try:
                files = job.result()
                items.extend(r for r in rows if r["kind"] == kind and
                             r["url"] in files and r["label_url"] in files)
            except (OSError, ValueError) as exc:
                warnings.append(("极区" if kind == "polar" else "全球") + "目录不可用。" + str(exc))
    if not items and warnings:
        raise ValidationError(" ".join(warnings))
    items.sort(key=lambda row: (row["resolution_m"], row["bytes"]))
    return dict(items=items, warnings=warnings)


def _verify_label(row, raw):
    entries, label, length = parse_label(io.BytesIO(raw))
    if raw[length:].strip():
        raise ValidationError("LOLA 标签结束后存在未识别内容，请重新检索。")
    fields = {}
    for entry in entries:
        section = fields.setdefault(tuple(entry["path"]), {})
        key = entry["key"]
        if key in section:
            raise ValidationError(f"LOLA 标签字段 {key} 重复，请改选其他产品。")
        section[key] = scalar(entry["value"])
    main = fields.get((), {})
    file = fields.get(("UNCOMPRESSED_FILE",), {})
    image = fields.get(("UNCOMPRESSED_FILE", "IMAGE"), {})
    projection = fields.get(("IMAGE_MAP_PROJECTION",), {})

    def require(section, **expected):
        for key, wanted in expected.items():
            if section.get(key) != wanted:
                raise ValidationError(f"LOLA 标签的 {key} 与支持的高程产品规格不符，请改选其他产品。")

    def number(section, key, expected, unit=""):
        raw_value = section.get(key) or ""
        match = re.fullmatch(r"([-+]?\d+(?:\.\d*)?)\s*" + re.escape(unit), raw_value)
        if not match or float(match[1]) != expected:
            raise ValidationError(f"LOLA 标签的 {key} 与预期值 {expected} {unit} 不符，请改选其他产品。")

    width, height, resolution = row["width"], row["height"], row["resolution_m"]
    require(main, PDS_VERSION_ID="PDS3", DATA_SET_ID="LRO-L-LOLA-4-GDR-V1.0", INSTRUMENT_ID="LOLA",
            TARGET_NAME="MOON")
    if "PRODUCT_ID" in main:
        require(main, PRODUCT_ID=row["id"])
    filename = row["id"]+".IMG"
    require(file, FILE_NAME=filename, RECORD_TYPE="FIXED_LENGTH", FILE_RECORDS=str(height),
            RECORD_BYTES=str(width*2), **{"^IMAGE":filename})
    require(image, NAME="HEIGHT", LINES=str(height), LINE_SAMPLES=str(width), SAMPLE_TYPE="LSB_INTEGER",
            SAMPLE_BITS="16", UNIT="METER")
    number(image, "SCALING_FACTOR", 0.5)
    number(image, "OFFSET", MOON_CRS["radius_m"])
    for key, value in (("BANDS", "1"), ("LINE_PREFIX_BYTES", "0"), ("LINE_SUFFIX_BYTES", "0")):
        if key in image:
            require(image, **{key:value})
    if any("MISSING" in k or "NULL" in k or "INVALID" in k or "SATURATION" in k for k in image):
        raise ValidationError("LOLA 标签含未支持的缺测或饱和值标记，请改选其他产品。")
    require(projection, POSITIVE_LONGITUDE_DIRECTION="EAST", COORDINATE_SYSTEM_NAME="MEAN EARTH/POLAR AXIS OF DE421",
            LINE_FIRST_PIXEL="1", SAMPLE_FIRST_PIXEL="1", LINE_LAST_PIXEL=str(height), SAMPLE_LAST_PIXEL=str(width))
    for axis in "ABC":
        number(projection, axis+"_AXIS_RADIUS", MOON_CRS["radius_m"]/1000, "<km>")
    number(projection, "MAP_PROJECTION_ROTATION", 0)
    number(projection, "MAP_SCALE", resolution, "<m/pix>")
    number(projection, "LINE_PROJECTION_OFFSET", (height-1)/2, "<pix>")
    number(projection, "SAMPLE_PROJECTION_OFFSET", (width-1)/2, "<pix>")
    if row["pole"]:
        sign = 1 if row["pole"] == "north" else -1
        require(projection, MAP_PROJECTION_TYPE="POLAR STEREOGRAPHIC", KEYWORD_LATITUDE_TYPE="PLANETOCENTRIC")
        south, north = sorted((sign*row["latitude"], sign*90))
        center = sign*90, 0
        half = width * resolution / 2
        transform = [-half, resolution, 0, half, 0, -resolution]
        wkt = polar_projection(row["pole"])[2]
    else:
        require(projection, MAP_PROJECTION_TYPE="SIMPLE CYLINDRICAL")
        number(projection, "MAP_RESOLUTION", row["ppd"], "<pix/deg>")
        number(projection, "WESTERNMOST_LONGITUDE", 0, "<deg>")
        number(projection, "EASTERNMOST_LONGITUDE", 360, "<deg>")
        south, north, center = -90, 90, (0, 180)
        transform = [0, 1/row["ppd"], 0, 90, 0, -1/row["ppd"]]
        wkt = GEOGRAPHIC
    number(projection, "CENTER_LATITUDE", center[0], "<deg>")
    number(projection, "CENTER_LONGITUDE", center[1], "<deg>")
    number(projection, "MINIMUM_LATITUDE", south, "<deg>")
    number(projection, "MAXIMUM_LATITUDE", north, "<deg>")
    extrema = {}
    for key in ("MINIMUM", "MAXIMUM"):
        if key in image and re.fullmatch(r"-?\d{1,5}", image[key] or ""):
            extrema[key.lower()] = int(image[key])
    # PDS OFFSET 是月球参考球半径。HEIGHT = DN × 0.5 m，转成相对高程时不加半径。
    return dict(row, geotransform=transform, wkt=wkt, dtype="<i2", scale=0.5, offset=0.0, nodata=None,
                label=label, **extrema)


def product(region, product_id):
    """准备下载前只读取请求产品的 PDS 标签，核验后返回只读原图解码参数。"""
    row = candidate(region, product_id)
    return _verify_label(row, _read(row["label_url"], 64*1024))
