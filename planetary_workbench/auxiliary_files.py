"""按实际处理路径挑选 ISIS 定标、基础和仪器数据，不递归下载数据组。"""
import io
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .archive_files import attrs
from .dependencies import child_environment
from .domain import ValidationError
from .isis_download import rclone_base
from .labels import parse_label, read_pvl_label, scalar

MAX_FILE = 8 * 1024**3
DB = "kernels.????.db"
CLOCK = ("base/kernels/lsk", (DB, "naif????.tls"))
COMMON = (
    CLOCK,
    ("base/kernels/pck", (DB, "pck?????.tpc")),
    ("base/kernels/spk", (DB, "de???.bsp")),
    ("base/kernels/fk", ("lunarMeanEarth???.tf",)),
)
MISSION = {
    "nac": {
        "fk": (DB, "lro_frames_???????_v01.tf"),
        "iak": (DB, "lro_instrumentAddendum_v??.ti"),
        "ik": (DB, "lro_instruments_v??.ti"),
        "pck": (DB, "moon_080317.tf", "moon_assoc_me.tf"),
        "sclk": ("lro_clkcor_???????_v??.tsc",),
        "tspk": ("de421.bsp", "moon_pa_de421_1900-2050.bpc"),
    },
    "shadowcam": {
        "fk": (DB, "kplo_v06.tf"),
        "iak": (DB, "kplo_instrumentAddendum_v??.ti"),
        "ik": (DB, "kplo_shadowcam_v00.ti"),
        "pck": (DB, "pck?????.tpc", "moon_080317.tf", "moon_assoc_me.tf"),
        "sclk": (DB, "kplo_sclkscet_v???.tsc"),
        "tspk": (DB, "de430.bsp", "moon_pa_de421_1900-2050.bpc"),
    },
}
CAL_FILES = ("dark_subtract_intercept.csv", "dark_subtract_slope.csv", "flat_field.csv",
             "gain_factors.csv", "radiance.csv")
VALID = re.compile(
    r"(?:base|lro|kplo)/(?:kernels/(?:fk|ik|iak|sclk|pck|lsk|tspk|ck|spk)|calibration(?:/nac_darks)?)/"
    r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,180}\.(?:db|tf|ti|tsc|tpc|tls|bsp|bpc|bc|pvl|cub|csv|xml|txt|dat|lbl)", re.I)


def check_relative(value):
    if not isinstance(value, str) or not VALID.fullmatch(value) or value.split("/")[0] not in ("base","kplo","lro"):
        raise ValidationError("请指定 ISISDATA 下的相对路径，例如 lro/kernels/ik/lro_instruments_v12.ti")
    return value


def remote_files(prefix, folder):
    mission, subdir = folder.split("/", 1)
    args = rclone_base(prefix, mission) + ["lsjson", mission + ":" + subdir, "--files-only",
                                         "--max-depth", "1", "--no-mimetype", "--no-modtime"]
    try:
        result = subprocess.run(args, cwd=prefix, env=child_environment(prefix), timeout=90,
                                check=True, capture_output=True)
        if len(result.stdout) > 8 * 1024**2:
            raise ValueError
        rows = json.loads(result.stdout)
        return {r["Name"]: r["Size"] for r in rows if r["Name"] == r["Path"]
                and VALID.fullmatch(folder + "/" + r["Name"]) and 0 < r["Size"] <= MAX_FILE}
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        raise ValidationError(f"无法读取 ISIS 的 {folder} 文件列表，请检查网络和处理环境的 rclone") from exc


def nac_settings(path):
    label = read_pvl_label(path)
    entries, _, _ = parse_label(io.BytesIO(label["raw_label"].encode("ascii")))
    fields = {e["key"]: scalar(e["value"]) for e in entries
              if e["key"] in ("CROSSTRACK_SUMMING", "LRO:LINE_EXPOSURE_CODE")}
    summing = fields.get("CROSSTRACK_SUMMING")
    exposure = fields.get("LRO:LINE_EXPOSURE_CODE")
    return {"summed": summing != "1" if summing in ("1", "2") else None,
            "exp0": int(exposure) == 0 if exposure and exposure.isdecimal() else None}


def camera_needed(image, stage):
    return stage != "calibrate" and not image.get("attached_camera")


class FilePlan:
    def __init__(self, prefix, roots, online):
        self.prefix, self.roots, self.online = prefix, roots, online
        self.local, self.remote, self.files = {}, {}, {}
        self.blockers, self.warnings = set(), set()

    def names(self, folder):
        if folder not in self.local:
            entries = self.local[folder] = {}
            for root in self.roots:
                location = root / folder
                if location.is_dir():
                    for p in location.iterdir():
                        if VALID.fullmatch(folder + "/" + p.name) and p.is_file() and 0 < p.stat().st_size <= MAX_FILE:
                            entries.setdefault(p.name, p)
        return self.local[folder]

    def listing(self, folder):
        if self.online and folder not in self.remote:
            try:
                self.remote[folder] = remote_files(self.prefix, folder)
            except (ValidationError, OSError) as exc:
                # 单个目录离线时，继续核对其他任务文件，以便只补齐可获取项。
                self.remote[folder]={}
                self.blockers.add(f"{folder} 暂时无法查询，请重试或登记本地目录 · {str(exc)[:180]}")
        return self.remote.get(folder, {})

    def add(self, image, folder, name):
        relative = check_relative(folder + "/" + name)
        if relative not in self.files:
            path = self.names(folder).get(name)
            self.files[relative] = {
                "relative_path": relative, "path": str(path) if path else None,
                "source": "local" if path else "isis", "products": [],
                "size": path.stat().st_size if path else self.remote[folder][name],
                "attrs": attrs(path.stat()) if path else None,
            }
        products = self.files[relative]["products"]
        if image["product_id"] not in products:
            products.append(image["product_id"])

    def need(self, image, folder, patterns):
        for pattern in patterns:
            expression = re.escape(pattern).replace(r"\?", "[0-9]")
            if pattern == "kplo_sclkscet_v???.tsc":
                expression = r"kplo_sclkscet_v\d{3,4}\.tsc"
            match = re.compile(expression).fullmatch
            def version(name):
                return tuple(map(int, re.findall(r"\d+", name)))
            name = max(filter(match, self.names(folder)), key=version, default=None)
            if not name:
                name = max(filter(match, self.listing(folder)), key=version, default=None)
            if name:
                self.add(image, folder, name)
            else:
                self.blockers.add("缺少 " + folder + "/" + pattern)

    def darks(self, image, camera, suffix):
        folder = "lro/calibration/nac_darks"
        # ISIS 的暗场文件名使用 J2000 ET 秒。只在定位月度邻居时使用近似值，
        # 边界两侧留出闰秒余量，最终插值仍由 lronaccal 按标签计算。
        start = datetime.fromisoformat(image["start"].replace("Z", "+00:00"))
        if not start.tzinfo:
            start = start.replace(tzinfo=timezone.utc)
        et = (start - datetime(2000, 1, 1, 12, tzinfo=timezone.utc)).total_seconds() + 68
        pattern = re.compile(camera + r"_AverageDarks_(\d+)T" + suffix + r"\.\d{4}\.cub")
        candidates = {}
        for names in (self.names, self.listing):
            for name in names(folder):
                if match := pattern.fullmatch(name):
                    t = int(match[1])
                    candidates[t] = max(candidates.get(t, ""), name)
            before = max((i for i in candidates if i < et - 5), default=None)
            after = min((i for i in candidates if i > et + 5), default=None)
            if before and after and after - before <= 45 * 86400:
                break
        if not candidates:
            self.blockers.add(f"缺少 {camera} 对应暗场文件（{suffix or '标准'}）")
            return
        if not before or not after or after - before > 45 * 86400:
            self.warnings.add(image["product_id"] + " 缺少邻近暗场对，将由 ISIS 判断可用暗场")
        for t in sorted(candidates):
            if t in (before, after) or abs(t - et) <= 5:
                self.add(image, folder, candidates[t])

    def add_image(self, image, stage):
        sensor = image["sensor"]
        shadow = sensor == "shadowcam"
        if image["level"] == "edr" and stage != "spice":
            self.need(image, *CLOCK)
            if shadow:
                self.need(image, "kplo/calibration", CAL_FILES)
            else:
                camera = "NAC" + image["product_id"][-2]
                self.need(image, "lro/calibration", (camera + "_MaskedPixels.????.pvl",
                          camera + "_LinearizationCoefficients.????.txt", "NAC_RadiometricResponsivity.????.pvl"))
                summed = image.get("summed")
                exp0 = image.get("exp0")
                if summed is None or exp0 is None:
                    self.warnings.add("部分标签缺少采样或曝光码，仅为缺失的参数检查两种可能的定标模式")
                for mode in ([summed] if summed is not None else [False, True]):
                    suffix = "_Summed" if mode else ""
                    self.need(image, "lro/calibration", [camera + "_" + k + suffix + ".????.cub"
                                                       for k in ("LinearizationOffsets", "Flatfield")])
                    for exp in ([exp0] if exp0 is not None else [False, True]):
                        self.darks(image, camera, suffix + ("_exp0" if exp else ""))
        if camera_needed(image, stage):
            for folder, patterns in COMMON:
                self.need(image, folder, patterns)
            for key, patterns in MISSION[sensor].items():
                self.need(image, ("kplo" if shadow else "lro") + "/kernels/" + key, patterns)
