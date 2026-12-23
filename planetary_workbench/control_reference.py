"""External survey values in a fixed lunar frame, independent of image measurements."""

from .domain import ValidationError

FRAME="MOON_ME_DE421"
BASE=("kind","id","source","frame")
PLANAR=("lon_deg","lat_deg","sigma_xy_m")
VERTICAL=("height_m","sigma_h_m")
KINDS={"horizontal":PLANAR,"height":VERTICAL,"xyz":PLANAR+VERTICAL}
FIELDS=BASE+PLANAR+VERTICAL
COLUMNS=["ground_"+v for v in FIELDS]
LABELS={"horizontal":"平面","height":"高程","xyz":"三维"}
LIMITS={"lon_deg":(-180,180,"东经"),"lat_deg":(-90,90,"行星中心纬度"),
        "height_m":(-25000,25000,"相对 1737400 米基准球的高程"),
        "sigma_xy_m":(.001,10000,"平面单轴标准差（米）"),
        "sigma_h_m":(.001,10000,"高程标准差（米）")}


def normalize(ground):
    if ground is None:
        return None
    if not isinstance(ground,dict) or not isinstance(ground.get("kind"),str) or ground["kind"] not in KINDS:
        raise ValidationError("请选择外部地控类型，普通同名点请移除地控字段")
    numeric=KINDS[ground["kind"]]
    if ground.get("frame")!=FRAME:
        raise ValidationError(f"地控须使用 {FRAME} 月固框架，经纬度用度，距离用米。请先核实基准")
    if set(ground)!=set(BASE+numeric):
        raise ValidationError(f"{LABELS[ground['kind']]}控制只填写地控编号、来源、框架及 "+"、".join(numeric))
    for key,title,limit in [("source","资料来源及版本",160),("id","地控编号",72)]:
        v=ground[key]
        if (not isinstance(v,str) or not v.strip() or len(v)>limit or not v.isprintable()
                or v.lstrip().startswith(("+","-","@","="))):
            raise ValidationError(f"请填写{title}（最长 {limit} 个可见字符，不以公式符号开头）")
    result={k:ground[k].strip() for k in BASE}
    for k in numeric:
        a,b,name=LIMITS[k]
        v=ground[k]
        if type(v) not in (float,int) or not a<=v<=b:
            raise ValidationError(f"{name}应为 {a} 至 {b}，请核对单位")
        result[k]=float(v)
    return result


def parse(row):
    values={}
    for k,name in zip(FIELDS,COLUMNS):
        v=row.get(name,"").strip()
        if v:
            values[k]=float(v) if k in LIMITS else v
    return normalize(values or None)


def verify_unique(records):
    """Reject duplicated controls, including identical positions under aliases."""
    occupied={}
    for code,t in records.items():
        g=normalize(t.get("ground"))
        if not g:
            continue
        keys=[("id",g["source"].casefold(),g["id"].casefold())]
        if "lon_deg" in g:
            lat=g["lat_deg"]
            keys.append(("xy",0 if abs(lat)==90 else (g["lon_deg"]+180)%360,lat))
        for key in keys:
            other=occupied.setdefault(key,code)
            if other!=code:
                raise ValidationError(f"{code} 与 {other} 引用了同一地控。请合并同一地物的量测并整组分配用途")


def summary(records):
    counts={}
    for t in records.values():
        g=t.get("ground")
        if g:
            key=t.get("status",t["purpose"])
            counts.setdefault(key,{})
            counts[key][g["kind"]]=counts[key].get(g["kind"],0)+1
    return counts
