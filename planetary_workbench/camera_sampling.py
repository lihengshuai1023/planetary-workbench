"""对月球 ShadowCam 和 NAC 内嵌标签 CUB 做有界的几何采样与相机往返检查。"""

import math
import os
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from .camera_diagnostic import check_tool, isis_scratch, isolated_environment, parse_point, prepare_cube, probe_workspace
from .domain import ValidationError
from .store import now

MAX_LOG = 128 * 1024
MAX_PVL = 256 * 1024
NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
VECTOR = re.compile(rf"Vector2\(\s*({NUMBER}),\s*({NUMBER})\s*\)")


def grid_axis(length):
    """ISIS 像元中心从 1 开始。保留首末样本，小尺寸不重复采样。"""
    if type(length) is not int or length<1:
        raise ValidationError("相机采样行列数必须是正整数")
    if length <= 5:
        return list(range(1, length + 1))
    return [1 + (length - 1) * i / 4 for i in range(5)]


def grid_points(samples, lines):
    return [(x, y) for y in grid_axis(lines) for x in grid_axis(samples)]


def parse_grid(text, samples, lines, *, source=None, moon=False):
    requested = grid_points(samples, lines)
    # 先核对完整组数及边界，缺组时不能把后一个结果错配给前一个请求。
    chunks = re.split(r"(?im)^[ \t]*End_Group[ \t]*\r?$", text)
    if len(chunks) != len(requested) + 1 or chunks[-1].strip().upper() not in ("", "END"):
        raise ValidationError("campt 点组数量与请求不一致，请查看原始报告")
    points = []
    for raw, expected in zip(chunks, requested):
        raw = raw.strip() + "\nEnd_Group"
        if not re.match(r"(?i)^Group\s*=\s*GroundPoint\s*[\r\n]", raw):
            raise ValidationError("campt 返回未知坐标组，未采用")
        try:
            point = parse_point(raw, samples, lines, expected, source=source, moon=moon)
        except ValidationError as exc:
            point = {"sample": expected[0], "line": expected[1], "error": str(exc)}
        points.append(point)
    good = [point for point in points if not point.get("error")]
    state = "measured" if len(good) == len(points) else "partial" if good else "failed"
    result = {"status": state, "points": points, "measured": len(good), "requested": len(points)}
    if good:
        sizes = [p[k] for p in good for k in ("sample_resolution_m", "line_resolution_m")]
        result.update(min_resolution_m=min(sizes), max_resolution_m=max(sizes))
    if state != "measured":
        result["error"] = f"有 {len(points) - len(good)} 个点无法核对，详见采样记录"
    return result


def sample_step(samples, lines):
    """ASP 为正方形步长，最长一维至多 8 个点。"""
    if not all(type(v) is int and v>0 for v in (samples, lines)):
        raise ValidationError("相机采样行列数必须是正整数")
    return (max(samples, lines) + 7) // 8


def parse_roundtrip(text, samples, lines):
    dims = re.findall(r"(?m)^Image dimensions:\s*(\d+)\s+(\d+)[ \t]*$", text)
    if dims != [(str(samples), str(lines))]:
        raise ValidationError("ASP 报告中的影像尺寸不匹配")
    datum = re.findall(r"(?m)^Using datum:.*$", text)
    if (
        len(datum) != 1
        or len(re.findall(r"\bName:",datum[0])) != 1
        or not re.search(r"\bName:\s*D_MOON\b", datum[0])
        or datum[0].count("Semi-major axis:") != 1
        or datum[0].count("Semi-minor axis:") != 1
        or not re.search(r"\bSemi-major axis:\s*1737400(?:\.0+)?\s", datum[0])
        or not re.search(r"\bSemi-minor axis:\s*1737400(?:\.0+)?(?:\s|$)", datum[0])
    ):
        raise ValidationError("ASP 未确认使用 1,737,400 m 月球球体")
    step = sample_step(samples, lines)
    wanted = {(x, y) for y in range(0, lines, step) for x in range(0, samples, step)}
    total = re.findall(r"(?m)^Number of samples:\s*(\d+)[ \t]*$", text)
    blocks = re.split(r"(?m)^Pixel:\s*", text)
    if total != [str(len(wanted))] or len(blocks) != len(wanted) + 1:
        raise ValidationError("ASP 样本数不完整或报告重复")
    points = []
    for block in blocks[1:]:
        pixel = VECTOR.fullmatch(block.partition("\n")[0].strip())
        if not pixel:
            raise ValidationError("ASP 缺少采样像元位置")
        xy = tuple(map(float, pixel.groups()))
        if xy not in wanted:
            raise ValidationError("ASP 采样位置重复或与请求不符")
        wanted.remove(xy)
        offsets = []
        for label in ("cam1 to cam2", "cam2 to cam1"):
            values = re.findall(r"(?m)^" + label + r" pixel diff:[ \t]*(.*)$", block)
            match = VECTOR.fullmatch(values[0].strip()) if len(values) == 1 else None
            if not match:
                raise ValidationError("ASP 缺少往返像素差或数值无效")
            dx, dy = map(float, match.groups())
            delta = math.hypot(dx, dy)
            if not math.isfinite(delta):
                raise ValidationError("ASP 报告含非有限像素差")
            offsets.append(delta)
        points.append({"x": int(xy[0]), "y": int(xy[1]), "max_error_px": max(offsets)})
    residuals = [p["max_error_px"] for p in points]
    peak = max(residuals)
    # 先归一化再合并，防止有限残差的平方和溢出，导出不可读的 Infinity。
    rms = peak * math.sqrt(math.fsum((v/peak)**2 for v in residuals) / len(points)) if peak else 0.
    return {
        "status": "measured",
        "sample_step": step,
        "points": points,
        "measured": len(points),
        "max_error_px": peak,
        "min_error_px": min(residuals),
        "rms_px": rms,
    }


def measure(mode, cube, tool, scratch, env, samples, lines, pass_fds):
    result = {"tool_path": str(tool), "status": "failed", "measured": 0, "points": []}
    if not tool.is_file() or not os.access(tool, os.X_OK):
        return result | {"status": "unavailable", "error": "当前处理环境缺少 " + tool.name}
    info = tool.stat()
    result["tool_signature"] = f"{info.st_size}:{info.st_mtime_ns}"
    output = Path(scratch) / "grid.pvl"
    args = [
        sys.executable,
        "-B",
        str(Path(__file__).with_name("camera_probe.py")),
        "--mode",
        mode,
        "--prefix",
        str(tool.parent.parent),
        "--input",
        str(cube),
        "--output",
        str(output),
    ]
    if mode == "grid":
        points = grid_points(samples, lines)
        result["requested"] = len(points)
        (Path(scratch) / "points.csv").write_text("".join(f"{x},{y}\n" for x, y in points), encoding="ascii")
    else:
        args.extend(["--step", str(sample_step(samples, lines))])
    try:
        with tempfile.TemporaryFile() as log:
            process = subprocess.run(
                args,
                cwd=scratch,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=20,
                pass_fds=pass_fds,
            )
            length = log.seek(0, 2)
            log.seek(max(0, length - MAX_LOG))
            text = log.read(MAX_LOG).decode("utf-8", errors="replace")
            result["exit_code"] = process.returncode
            if process.returncode:
                result["log_tail"] = text[-16384:]
                raise ValidationError(text[-2000:] or tool.name + " 异常退出")
            if mode == "grid":
                if not output.is_file() or not 0 < output.stat().st_size <= MAX_PVL:
                    raise ValidationError("campt 采样报告缺失或超过 256 KiB")
                result["raw_pvl"] = output.read_text(encoding="utf-8")
                parsed = parse_grid(result["raw_pvl"], samples, lines, source=cube, moon=True)
            else:
                result["log_tail"] = text
                if length > MAX_LOG:
                    raise ValidationError("ASP 报告超出 128 KiB 限制")
                parsed = parse_roundtrip(text, samples, lines)
        check_tool(tool,info)
        result.update(parsed)
    except (OSError, ValueError, ValidationError, subprocess.TimeoutExpired) as exc:
        result.update(status="failed", measured=0, points=[], error=str(exc)[:2000])
    return result


def diagnose(cube, prefix, data, lock_fd=None):
    cube, label, campt = prepare_cube(cube, prefix)
    fields = label["fields"]
    instrument = str(fields.get("instrument") or "").upper()
    if str(fields.get("target") or "").upper() != "MOON" or instrument not in ("SHADOWCAM", "NACL", "NACR"):
        raise ValidationError(
            f"此文件的标签为 {fields.get('target') or '天体未知'} / {fields.get('instrument') or '仪器未知'}。"
            "多点检查支持月球 ShadowCam、NACL 或 NACR 的 ISIS CUB。请先在影像处理准备相机。"
        )
    from .camera_trace import inspect
    samples, lines = fields["samples"], fields["lines"]
    report = {
        "id": str(uuid.uuid4()),
        "scope": "shadowcam_camera_samples" if instrument == "SHADOWCAM" else "nac_camera_samples",
        "checked_at": now(),
        "input_path": str(cube),
        "label_fields": fields,
        "label_sha256": label["sha256"],
        "source_label": label,
        "trace": inspect(cube),
        "isisdata": str(data) if data else None,
        "quality_status": "not_evaluated",
        "notice": "ISIS 只计算所列像元的月面几何。ASP 在月球球体上使用同一个相机做往返检查。"
        "仅反映模型内部一致性，未验证整景、绝对定位、定标或地形精度。",
    }
    with (probe_workspace(cube,report,lock_fd) as (scratch,source,fds),
          isis_scratch(isolated_environment(prefix,data,scratch,report),scratch) as env):
        report["isis"] = measure("grid", source, campt, scratch, env, samples, lines, fds)
        if report["isis"]["measured"]:
            report["asp"] = measure(
                "roundtrip", source, Path(prefix) / "bin/cam_test", scratch, env, samples, lines, fds
            )
        else:
            report["asp"] = {
                "status": "skipped",
                "error": "无可用 ISIS 采样结果，未运行 ASP",
                "measured": 0,
                "points": [],
            }
    report["status"] = (
        "measured"
        if report["asp"]["status"] == report["isis"]["status"] == "measured"
        else "partial"
        if report["isis"]["measured"]
        else "failed"
    )
    return report
