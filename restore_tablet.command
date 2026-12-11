#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

if [ ! -x "backend/.venv/bin/python" ]; then
    echo "[AirDesk] 尚未初始化虚拟环境，请先双击运行一次 start_airdesk.command。"
    if [ -t 0 ]; then
        read -n 1 -s -r -p "按任意键关闭窗口..."
        echo ""
    fi
    exit 1
fi

"backend/.venv/bin/python" "scripts/launch_airdesk.py" --restore-tablet "$@"

if [ -t 0 ]; then
    echo ""
    read -n 1 -s -r -p "按任意键关闭窗口..."
    echo ""
fi
