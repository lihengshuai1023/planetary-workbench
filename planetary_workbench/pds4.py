"""本地 PDS4 观测 XML。只读取标签，按 File_Area 匹配同目录的指定影像。"""

import hashlib
import io
import math
import os
import re
import stat
from collections import defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET

from .archive_files import MAX_LABEL, attrs
from .domain import MOON_CRS, ValidationError
from .observation_time import observation_utc

CORE = "http://pds.nasa.gov/pds4/pds/v1"
GEOM = "http://pds.nasa.gov/pds4/geom/v1"
CART = "http://pds.nasa.gov/pds4/cart/v1"
MISSION_URIS = {"http://pds.nasa.gov/pds4/mission/lro/v1", "http://pds.nasa.gov/pds4/mission/kplo/v1",
                "http://www.kari.re.kr/kpds/mission/kplo/v1"}
QUALITY_FLAGS = {"dqi_corruption_detected", "dqi_fpa_out_of_bounds", "dqi_under_saturated",
                 "dqi_missing_data", "dqi_missing_spice", "dqi_uncalibratable"}
NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"
DISTANCE = {"m":1, "meter":1, "metre":1, "km":1000, "cm":0.01, "mm":0.001}
ANGLE = {"deg":1, "degree":1, "degrees":1, "rad":180/math.pi, "radian":180/math.pi}
MISSING = {"NULL", "N/A", "UNK", "UNKNOWN", "NOT APPLICABLE"}
IMAGE_ARRAYS = {"Array_2D_Image", "Array_3D_Image", "Array_3D_Spectrum", "Array_2D", "Array_3D"}


def xml_candidates(path):
    return [path.with_suffix(s) for s in (".xml", ".XML")] + [Path(str(path)+s) for s in (".xml", ".XML")]


def find_xml(path, linked=None):
    """不对目录作模糊搜索。非同名引用须来自显式选择的同目录标签。"""
    path = Path(path)
    options = xml_candidates(path)
    if linked:
        linked = Path(linked)
        if linked.parent != path.parent or linked.suffix.lower() != ".xml":
            raise ValidationError("标签与影像须在同一目录")
        if linked not in options:
            options.append(linked)
    found = [p for p in options if p.exists() or p.is_symlink()]
    if len(found) > 1:
        raise ValidationError("存在多个相邻 XML 标签，无法确定唯一来源")
    return found[0] if found else None


def _local(element):
    return element.tag.rsplit("}", 1)[-1]


def _namespace(element):
    return element.tag.partition("}")[0].lstrip("{").replace("https:", "http:", 1)


def _value(node):
    if node is None or node.get(NIL, "").lower() in ("true", "1"):
        return None
    value = " ".join((node.text or "").split())
    if not value or value.upper() in MISSING:
        return None
    return value


def _integer(node):
    v = _value(node)
    if not v or not re.fullmatch(r"[1-9][0-9]{0,9}", v) or int(v) > 2**31-1:
        raise ValueError("不是有效的正整数")
    return int(v)


def _measure(node, units, lower=None, upper=None):
    unit = node.get("unit", "").strip().lower()
    if units is DISTANCE:
        unit = re.sub(r"/(?:pixel|pix|px)$", "", unit)
    if unit not in units:
        raise ValueError("缺少或不支持单位")
    value = float(_value(node)) * units[unit]
    if not math.isfinite(value) or (lower is not None and value < lower) or (upper is not None and value > upper):
        raise ValueError("数值越界")
    return value


def _coordinate(node, latitude):
    limit = 90 if latitude else 180
    value = _measure(node, ANGLE, -limit, 90 if latitude else 360)
    return value - 360 if value > 180 else value


def _file_name(value):
    if (not value or value in {".",".."} or len(value)>255 or re.search(r"[/:\\\x00-\x1f]", value)):
        raise ValidationError("PDS4 文件名必须是当前目录中的单个名称")
    return value


def _read_xml(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValidationError("PDS4 标签必须是普通文件，不跟随符号链接")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= MAX_LABEL:
            raise ValidationError("PDS4 XML 为空或超过 4 MiB")
        data = stream.read(MAX_LABEL + 1)
    if len(data) != before.st_size or attrs(before) != attrs(path.lstat()):
        raise ValidationError("读取过程中 PDS4 标签已变化")
    if b"\0" in data or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", data, re.I):
        raise ValidationError("PDS4 XML 不支持外部实体、文档类型声明或非 UTF-8 编码")
    try:
        text = data.decode("utf-8-sig")
        declaration = re.match(r"""\s*<\?xml\s+[^?]*?encoding\s*=\s*["']([^"']+)""", text, re.I)
        if declaration and declaration[1].lower() not in ("utf-8", "utf8", "us-ascii", "ascii"):
            raise ValidationError("PDS4 标签仅支持 UTF-8 或 ASCII")
        parser = ET.iterparse(io.StringIO(text), events=("start", "end"))
        count = depth = 0
        for event, node in parser:
            if event == "start":
                count += 1
                depth += 1
                if count > 32768 or depth > 48 or len(node.attrib)>128 or len(node.tag)>512:
                    raise ValidationError("PDS4 标签字段过多或嵌套过深")
            else:
                depth -= 1
    except (UnicodeError, ET.ParseError, LookupError) as exc:
        raise ValidationError("PDS4 XML 编码或结构无效") from exc
    return parser.root, text, len(data), hashlib.sha256(data).hexdigest(), attrs(before)


class Observation:
    def __init__(self, source):
        self.source = Path(source)
        root, self.raw, self.size, self.sha, self.identity = _read_xml(self.source)
        self.root = root
        ns = root.tag.partition("}")[0]+"}" if root.tag.startswith("{") else ""
        if ns not in ("{"+CORE+"}", "{"+CORE.replace("http:", "https:")+"}") or _local(root) != "Product_Observational":
            raise ValidationError("仅支持带 PDS4 命名空间的 Product_Observational 观测标签")
        self.ns = ns
        self.paths = {}
        self.tree = self._structure(root, "")
        self.index = {}
        for area in self.core(root,"File_Area_Observational"):
            files = self.core(area,"File")
            if len(files)!=1:
                raise ValidationError("PDS4 数据区须声明唯一 File")
            file = files[0]
            values = {}
            for key in ("file_name", "file_size", "md5_checksum"):
                field = self.core(file, key)
                if len(field) > 1:
                    raise ValidationError("PDS4 文件记录重复 " + key)
                values[key] = _value(field[0]) if field else None
            name = _file_name(values["file_name"])
            raw_name = file.find(ns+"file_name").text
            if name != raw_name.strip():
                raise ValidationError("PDS4 文件名包含不明确的空白")
            # 标签排版可带首尾空白，但原文也对应本地文件时不能据此改指另一景。
            if (name != raw_name and os.path.lexists(self.source.parent / raw_name)
                    and os.path.lexists(self.source.parent / name)):
                raise ValidationError("PDS4 文件名保留和去掉首尾空白时分别指向不同文件，请核对标签和文件名")
            if name in self.index:
                raise ValidationError("PDS4 重复声明影像文件 " + name)
            size = values["file_size"]
            digest = values["md5_checksum"]
            if size is not None and (not re.fullmatch("[1-9][0-9]{0,18}",size)
                    or file.find(ns+"file_size").get("unit","byte").lower() not in ("byte","bytes")):
                raise ValidationError("PDS4 文件大小或单位无效")
            if digest is not None and not re.fullmatch("[0-9a-fA-F]{32}",digest):
                raise ValidationError("PDS4 文件 MD5 格式无效")
            self.index[name] = (area, int(size) if size else None, digest.lower() if digest else None)
        if not 1 <= len(self.index) <= 128:
            raise ValidationError("PDS4 观测标签缺少可关联文件或文件数量过多")

    def _structure(self,node,parent,index=""):
        """按文档顺序保留扩展命名空间、属性、单位、重复字段及未映射的对象。"""
        path = parent + "/" + _local(node) + index
        self.paths[node] = path
        item = {"name":node.tag}
        if node.attrib:
            item["attributes"] = node.attrib
        if node.text and node.text.strip():
            item["text"] = node.text.strip()
        if len(node):
            item["children"] = []
            counts = defaultdict(int)
            for child in node:
                counts[child.tag]+=1
            seen = defaultdict(int)
            for child in node:
                seen[child.tag]+=1
                idx = f"[{seen[child.tag]}]" if counts[child.tag]>1 else ""
                item["children"].append(self._structure(child, path, idx))
        return item

    def core(self, node, path):
        return node.findall("/".join(self.ns+k for k in path.split("/")))

    def images(self, extensions):
        files = [self.source.parent / name for name in self.index if Path(name).suffix.lower() in extensions]
        if not files:
            raise ValidationError("PDS4 标签未声明工作台支持的影像文件")
        return files

    def label(self,path,*,verified_link=False):
        path = Path(path)
        if attrs(self.source.lstat()) != self.identity:
            raise ValidationError("读取过程中 PDS4 标签已变化")
        if (path.parent!=self.source.parent and not verified_link) or path.name not in self.index:
            raise ValidationError("PDS4 文件记录与当前影像不匹配")
        area, size, digest = self.index[path.name]
        if path.parent!=self.source.parent and not digest:
            raise ValidationError("跨目录关联需要 PDS4 对原始文件声明的 MD5，请核对原始产品和标签")
        stat_info = path.lstat()
        if not stat.S_ISREG(stat_info.st_mode):
            raise ValidationError("PDS4 影像必须是当前目录下的普通文件")
        if size is not None and stat_info.st_size != size:
            raise ValidationError("PDS4 声明的文件大小与影像不符")
        label = Metadata(self, area)
        label.identification(path)
        label.arrays()
        label.geometry()
        for field,title in (("logical_identifier","逻辑标识"),("instrument","仪器"),("target","观测天体"),
                            ("samples","影像列数"),("lines","影像行数")):
            if not label.fields.get(field):
                label.warnings.append("未获得明确的"+title)
        if label.fields.get("target","MOON").upper()!="MOON":
            label.warnings.append("标签声明的天体不是月球，当前月球流程不可使用")
        return {"format":"pds4","source_path":str(self.source),"attached":False,"label_bytes":self.size,
                "sha256":self.sha,"fields":label.fields,"field_sources":label.sources,"warnings":label.warnings,
                "raw_label":self.raw,"pds4":{"tree":self.tree,"file_name":path.name,"file_size":size,
                                           "md5_checksum":digest,"file_count":len(self.index)},
                "status":"parsed_unverified",
                "notice":"仅核对 XML 声明、文件名和已声明的字节数。未读取像元或校验整份影像，未验证科学质量。"}


class Metadata:
    def __init__(self, document, area):
        self.doc = document
        self.area = area
        self.fields, self.sources, self.warnings = {}, {}, []
        self.observations = document.core(document.root, "Observation_Area")

    def put(self,key,nodes,convert=_value):
        values, paths = [], []
        for node in nodes:
            if _value(node) is None:
                continue
            try:
                value = convert(node)
                if isinstance(value,str) and len(value)>2048:
                    raise ValueError("字段过长")
            except (ValueError,TypeError,OverflowError) as exc:
                self.warnings.append(f"{key} 未采用，{str(exc)[:100]}")
                return
            paths.append(self.doc.paths[node])
            values.append(value)
        if not values:
            return
        if len(set(values))>1:
            self.warnings.append(key + " 含多个不一致的值，未采用")
            return
        self.fields[key] = values[0]
        self.sources[key] = paths

    def observation(self,path):
        return [n for obs in self.observations for n in self.doc.core(obs,path)]

    def identification(self,path):
        core = self.doc.core
        for key in ("logical_identifier","version_id","title","information_model_version","product_class"):
            self.put(key,core(self.doc.root,"Identification_Area/"+key))
        if self.fields.get("product_class","Product_Observational")!="Product_Observational":
            raise ValidationError("PDS4 根节点与产品类别冲突")
        for key,route in (("mission","Investigation_Area/name"),("target","Target_Identification/name"),
                          ("observed_at","Time_Coordinates/start_date_time"),("stop_time","Time_Coordinates/stop_date_time"),
                          ("processing_level","Primary_Result_Summary/processing_level")):
            self.put(key,self.observation(route))
        for key in ("observed_at","stop_time"):
            if key in self.fields and observation_utc(self.fields[key]) is None:
                self.warnings.append(key+" 时间格式未识别，保留标签原值")
        systems = defaultdict(list)
        for item in self.observation("Observing_System/Observing_System_Component"):
            for type_node in core(item,"type"):
                systems[(_value(type_node) or "").casefold()].extend(core(item,"name"))
        self.put("instrument",systems["instrument"])
        self.put("platform",systems["host"]+systems["spacecraft"])
        mission = defaultdict(list)
        for node in self.observation("Mission_Area"):
            for child in node.iter():
                if _namespace(child) in MISSION_URIS:
                    mission[_local(child)].append(child)
        for key in ("orbit_number","mission_phase_name","data_quality_id","frame_id","product_type",
                    "product_id","product_version_id","spacecraft_clock_start_count","spacecraft_clock_stop_count"):
            self.put(key,mission[key])
        if "product_id" not in self.fields:
            self.put("product_id",core(self.area,"File/file_name"),lambda n:path.stem)
        level = self.fields.get("product_type","").upper()
        if level in ("EDR","CDR","RDR"):
            self.fields["level"] = level
            self.sources["level"] = self.sources["product_type"]
        elif "processing_level" in self.fields:
            value = self.fields["processing_level"]
            self.fields["level"] = {"raw":"EDR","calibrated":"CDR"}.get(value.casefold(),value)
            self.sources["level"] = self.sources["processing_level"]
        for key,nodes in mission.items():
            if key in QUALITY_FLAGS:
                self.put(key,nodes)
                if any((_value(n) or "").lower() in ("1","true") for n in nodes):
                    self.warnings.append("来源质量标记 " + key)

    def arrays(self):
        arrays = [c for c in self.area if _local(c) in IMAGE_ARRAYS and c.tag.startswith(self.doc.ns)]
        if len(arrays)!=1:
            if arrays:
                self.warnings.append("文件含多个影像数组，各数组原始维度已保留，未合并尺寸")
            return
        array = arrays[0]
        core = self.doc.core
        groups = defaultdict(list)
        for axis in core(array,"Axis_Array"):
            names = core(axis,"axis_name")
            if len(names)==1:
                groups[(_value(names[0]) or "").casefold()].extend(core(axis,"elements"))
        for item,key in (("sample","samples"),("line","lines"),("band","bands")):
            self.put(key,groups[item]+groups[key],_integer)
        self.put("pixel_type",core(array,"Element_Array/data_type"))
        if "bands" not in self.fields and _local(array)=="Array_2D_Image":
            self.fields["bands"]=1
            self.sources["bands"]=[self.doc.paths[array]]
        if "sample_bits" not in self.fields and "pixel_type" in self.fields:
            kind=self.fields["pixel_type"]
            bits = re.fullmatch(r"(?:Signed|Unsigned)(?:MSB|LSB)([248])",kind)
            width = {"UnsignedByte":8,"SignedByte":8,"IEEE754MSBSingle":32,"IEEE754LSBSingle":32,
                     "IEEE754MSBDouble":64,"IEEE754LSBDouble":64}.get(kind)
            if bits or width:
                self.fields["sample_bits"] = int(bits[1])*8 if bits else width
                self.sources["sample_bits"] = self.sources["pixel_type"]

    def geometry(self):
        nodes = defaultdict(list)
        for section in self.observation("Discipline_Area")+self.observation("Mission_Area"):
            for node in section.iter():
                if _namespace(node) in (GEOM, CART):
                    nodes[_local(node)].append(node)
        for key,names in (("incidence_deg",("incidence_angle",)),("emission_deg",("emission_angle",)),
                          ("phase_deg",("phase_angle",)),("solar_azimuth_deg",("solar_azimuth","sun_azimuth")),
                          ("spacecraft_azimuth_deg",("spacecraft_azimuth",))):
            self.put(key,[n for name in names for n in nodes[name]],
                     lambda n:_measure(n,ANGLE,0,360 if "azimuth" in key else 180))
        for key,names in (("spacecraft_altitude_m",("spacecraft_target_subspacecraft_distance","spacecraft_altitude")),
                          ("target_center_distance_m",("spacecraft_target_center_distance","target_center_distance")),
                          ("horizontal_resolution_m",("horizontal_pixel_footprint","pixel_resolution_x")),
                          ("vertical_resolution_m",("vertical_pixel_footprint","pixel_resolution_y")),
                          ("resolution_m",("pixel_resolution","spatial_resolution"))):
            self.put(key,[n for name in names for n in nodes[name]],lambda n:_measure(n,DISTANCE,1e-15))
        if "resolution_m" not in self.fields:
            resolutions = [k for k in ("horizontal_resolution_m","vertical_resolution_m") if k in self.fields]
            if resolutions:
                self.fields["resolution_m"] = max(self.fields[k] for k in resolutions)
                self.sources["resolution_m"] = sum((self.sources[k] for k in resolutions),[])
        if (any((_value(n) or "").casefold()!="east" for n in nodes["longitude_direction"])
                or any((_value(n) or "").casefold()!="planetocentric"
                       for n in nodes["latitude_type"]+nodes["coordinate_system_type"])):
            self.warnings.append("坐标系不是明确的行星中心纬度、东经为正，未采用经纬度与足迹")
            return
        for key in ("latitude","longitude"):
            for prefix,parts in (("sub_solar_",("subsolar_","sub_solar_")),
                                 ("sub_spacecraft_",("subspacecraft_","sub_spacecraft_")),
                                 ("center_",("center_",))):
                candidates = [n for part in parts for n in nodes[part+key]]
                if prefix=="center_":
                    for intercept in nodes["Pixel_Intercept"]:
                        if any(_namespace(c)==GEOM and _local(c)=="reference_pixel_location" and _value(c)=="Center" for c in intercept):
                            candidates.extend(c for c in intercept if _namespace(c)==GEOM and _local(c)=="pixel_"+key)
                self.put(prefix+key,candidates,lambda n:_coordinate(n,key=="latitude"))
        footprints = nodes["Footprint_Vertices"]
        if not footprints:
            return
        if self.fields.get("target","").upper()!="MOON" or len(footprints)!=1:
            self.warnings.append("仅采用单一月球观测足迹")
            return
        try:
            wrapper = footprints[0]
            if _namespace(wrapper)!=GEOM:
                raise ValidationError("未声明 PDS4 GEOM 足迹")
            points=[]
            for pixel in wrapper:
                if _namespace(pixel)!=GEOM or _local(pixel)!="Pixel_Intercept":
                    continue
                point=[]
                for key in ("pixel_longitude","pixel_latitude"):
                    values=[n for n in pixel if _namespace(n)==GEOM and _local(n)==key]
                    if len(values)!=1 or not _value(values[0]):
                        raise ValidationError("足迹顶点缺少唯一经纬度")
                    point.append(_coordinate(values[0],key=="pixel_latitude"))
                points.append(point)
            from .domain import polygon
            from .meridian_regions import special_polygon
            if points and points[-1]==points[0]:
                points.pop()
            region = special_polygon([{"vertices":points, "holes":[]}]) or polygon(points)
            geometry = region["geometry"]
        except (ValueError,TypeError,OverflowError) as exc:
            self.warnings.append("足迹未采用，"+str(exc)[:120])
            return
        self.fields.update(footprint=geometry,coordinate_system=dict(MOON_CRS))
        self.sources["footprint"]=self.sources["coordinate_system"]=[self.doc.paths[wrapper]]
