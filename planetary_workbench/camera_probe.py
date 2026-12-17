"""仅允许三种固定的只读相机检查，外部工具继承诊断锁和资源限制。"""

import argparse
import os
import resource
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--mode", choices=("center", "grid", "roundtrip"), default="center")
    parser.add_argument("--sample", type=float)
    parser.add_argument("--line", type=float)
    parser.add_argument("--step", type=int)
    args = parser.parse_args()
    resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
    resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024**2, 64 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if args.mode == "roundtrip":
        if not args.step or args.step < 1:
            parser.error("缺少固定的相机采样步长")
        tool = Path(args.prefix) / "bin/cam_test"
        command = [
            "--image",
            args.input,
            "--cam1",
            args.input,
            "--cam2",
            args.input,
            "--session1",
            "isis",
            "--session2",
            "isis",
            "--datum",
            "D_MOON",
            "--threads",
            "1",
            "--sample-rate",
            str(args.step),
            "--print-per-pixel-results",
        ]
    else:
        tool = Path(args.prefix) / "bin/campt"
        command = [
            "from=" + args.input,
            "to=" + args.output,
            "format=pvl",
            "append=false",
            "allowoutside=false",
        ]
        if args.mode == "grid":
            command.extend(["coordlist=points.csv", "coordtype=image", "allowerror=true"])
        else:
            if args.sample is None or args.line is None:
                parser.error("缺少相机中心点坐标")
            command.extend(
                ["sample=" + str(args.sample), "line=" + str(args.line), "type=image", "allowerror=false"]
            )
    os.execv(str(tool), [str(tool), *command])


if __name__ == "__main__":
    main()
