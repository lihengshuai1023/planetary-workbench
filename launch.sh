#!/bin/sh
# 使用基于系统 Python 的桌面环境，不激活科研 Conda。
set -eu
WORKBENCH_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$WORKBENCH_ROOT"
WORKBENCH_DEFAULT_PYTHON=/usr/bin/python3
if [ -z "${WORKBENCH_PYTHON:-}" ] && [ -f "$WORKBENCH_ROOT/.venv/.workbench-ready" ]; then
    if [ -x "$WORKBENCH_ROOT/.venv/bin/python" ]; then
        WORKBENCH_DEFAULT_PYTHON="$WORKBENCH_ROOT/.venv/bin/python"
    else
        # 复制目录时可能丢失解释器软链接。只复用与系统 Python ABI 一致的包。
        libdir=$(/usr/bin/python3 -I -c 'import sys; print("python%d.%d" % sys.version_info[:2])')
        packages="$WORKBENCH_ROOT/.venv/lib/$libdir/site-packages"
        if [ -d "$packages" ]; then
            export PYTHONPATH="$packages${PYTHONPATH:+:$PYTHONPATH}"
        else
            echo '工作台虚拟环境不可用，可运行 /usr/bin/python3 scripts/setup_regions.py 恢复区域依赖。' >&2
        fi
    fi
fi
exec "${WORKBENCH_PYTHON:-$WORKBENCH_DEFAULT_PYTHON}" -m planetary_workbench "$@"
