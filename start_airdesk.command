#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
export UV_LINK_MODE="${UV_LINK_MODE:-copy}"

pause_on_error() {
    local code=$?
    if [ "$code" -ne 0 ] && [ -t 0 ]; then
        echo ""
        read -n 1 -s -r -p "启动失败（退出码 ${code}），按任意键关闭窗口..."
        echo ""
    fi
    exit "$code"
}
trap pause_on_error EXIT

find_python311_plus() {
    local candidate
    for candidate in \
        /opt/homebrew/bin/python3 \
        /usr/local/bin/python3 \
        python3.14 python3.13 python3.12 python3.11 python3; do
        if command -v "$candidate" >/dev/null 2>&1; then
            if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
                command -v "$candidate"
                return 0
            fi
        fi
    done
    return 1
}

setup_venv() {
    echo "[AirDesk] 首次启动：正在准备 Python 虚拟环境 (backend/.venv)..."
    local py_bin=""
    if py_bin="$(find_python311_plus)"; then
        :
    else
        echo "[AirDesk] 未找到 Python 3.11+。请先运行 brew install python 或安装 Python 3.11+。"
        return 1
    fi

    if command -v uv >/dev/null 2>&1; then
        if [ ! -x "backend/.venv/bin/python" ]; then
            uv venv "backend/.venv" --python "$py_bin"
        fi
        echo "[AirDesk] 正在使用 uv 安装后端依赖..."
        uv pip install --python "backend/.venv/bin/python" -r "backend/requirements.txt"
    else
        if [ ! -x "backend/.venv/bin/python" ]; then
            "$py_bin" -m venv "backend/.venv"
        fi
        echo "[AirDesk] 正在使用 pip 安装后端依赖..."
        "backend/.venv/bin/python" -m pip install --upgrade pip
        "backend/.venv/bin/python" -m pip install -r "backend/requirements.txt"
    fi
}

build_frontend() {
    echo "[AirDesk] 首次启动：正在构建前端静态资源 (frontend/dist)..."
    (
        cd "$ROOT/frontend"
        if command -v pnpm >/dev/null 2>&1; then
            [ -d "node_modules" ] || pnpm install
            pnpm build
        elif command -v npm >/dev/null 2>&1; then
            [ -d "node_modules" ] || npm install
            npm run build
        else
            echo "[AirDesk] 未找到 Node.js (pnpm/npm)。请先运行 brew install node 后重试。"
            exit 1
        fi
    )
}

if [ ! -x "backend/.venv/bin/python" ] || ! "backend/.venv/bin/python" -c "import uvicorn, rumps, httpx, socksio" >/dev/null 2>&1; then
    setup_venv
fi

if [ ! -f "frontend/dist/index.html" ]; then
    build_frontend
fi

if [ ! -f "frontend/dist/index.html" ]; then
    echo "[AirDesk] 前端构建失败，未找到 frontend/dist/index.html。"
    exit 1
fi

PORT="${AIRDESK_PORT:-18720}"
for ((i = 1; i <= $#; i++)); do
    arg="${!i}"
    if [ "$arg" = "--port" ] && [ $((i + 1)) -le $# ]; then
        next=$((i + 1))
        PORT="${!next}"
    elif [[ "$arg" == --port=* ]]; then
        PORT="${arg#--port=}"
    fi
done

nohup "$ROOT/backend/.venv/bin/python" "$ROOT/scripts/tray_macos.py" "$@" >/dev/null 2>&1 &

for _ in 1 2 3 4 5 6 7 8 9 10; do
    if curl -fsS --noproxy '*' "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
        break
    fi
    sleep 0.3
done

echo "========================================================"
echo "  AirDesk 已在 macOS 顶部菜单栏后台启动"
echo "  iPad 扫码配对页 : http://127.0.0.1:${PORT}/pair"
echo "  本机预览地址    : http://127.0.0.1:${PORT}"
echo "  提示：点击屏幕右上角 AirDesk 图标可打开配对二维码或退出。"
echo "========================================================"
