"""将用户指定的撞击坑算法文件导出为可单独交付的本地扩展目录。"""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from planetary_workbench.extensions import export_directory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="尚未创建的输出目录")
    parser.add_argument("--yolo-dir", type=Path, help="包含 crater.py、utils.py 和 v8x.pt 的目录")
    parser.add_argument("--matchcrater", type=Path, help="可执行的 MatchCrater 文件")
    args = parser.parse_args()
    try:
        export_directory(args.destination, args.yolo_dir, args.matchcrater)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print("扩展目录已生成。目标电脑需另备对应 Python 或科研环境。", args.destination.absolute())


if __name__ == "__main__":
    main()
