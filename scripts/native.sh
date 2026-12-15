#!/bin/sh
# macOS 原生服务的启停逻辑，由 make native-up / native-down 调用（见 README 4.8）。
# 配置通过环境变量传入，缺省值与 Makefile 一致。
set -eu

NATIVE_KIT=${NATIVE_KIT:-.venv/bin/mineru-kit}
MCP_PY=${MCP_PY:-.venv-mcp/bin/python}
DATA_DIR=${DATA_DIR:-./data}
NATIVE_RUN="$DATA_DIR/native"
API_PORT=${API_PORT:-8000}
MCP_PORT=${MCP_PORT:-8004}
MINERU_TIER=${MINERU_TIER:-advanced}

# 轮询直到服务就绪：wait_http <地址> <次数> <间隔秒> <日志> <curl附加参数>
wait_http() {
    i=0
    while [ "$i" -lt "$2" ]; do
        if curl -s $5 -o /dev/null "$1" 2>/dev/null; then return 0; fi
        i=$((i + 1))
        sleep "$3"
    done
    echo "启动超时，日志尾部："
    tail -20 "$4"
    return 1
}

cmd_up() {
    [ -x "$NATIVE_KIT" ] || { echo "未安装 MinerU，先执行 make native-deps"; exit 1; }
    for name in api mcp; do
        pidfile="$NATIVE_RUN/$name.pid"
        if [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile")" 2>/dev/null; then
            echo "原生服务已在运行 ($name, PID $(cat "$pidfile"))，先执行 make native-down"
            exit 1
        fi
    done
    mkdir -p "$NATIVE_RUN"

    nohup "$NATIVE_KIT" api-server --host 127.0.0.1 --port "$API_PORT" --tier "$MINERU_TIER" \
        > "$NATIVE_RUN/api.log" 2>&1 &
    echo $! > "$NATIVE_RUN/api.pid"
    echo "等待 API 就绪..."
    wait_http "http://127.0.0.1:$API_PORT/v1/health" 60 2 "$NATIVE_RUN/api.log" -f

    # 配置由 Makefile 传入，后台进程直接继承
    MINERU_API_URL="http://127.0.0.1:$API_PORT" MINERU_API_KEY="${MINERU_API_KEY:-}" \
    MCP_OUTPUT_DIR="$DATA_DIR/mcp/out" MCP_API_KEY="${MCP_API_KEY:-}" \
    MCP_MAX_FILE_MB="${MCP_MAX_FILE_MB:-20}" MCP_ALLOW_PRIVATE_URL="${MCP_ALLOW_PRIVATE_URL:-0}" \
    nohup "$MCP_PY" -m mcp_server.server --host 127.0.0.1 --port "$MCP_PORT" \
        > "$NATIVE_RUN/mcp.log" 2>&1 &
    echo $! > "$NATIVE_RUN/mcp.pid"
    wait_http "http://127.0.0.1:$MCP_PORT/mcp" 30 1 "$NATIVE_RUN/mcp.log" ""

    echo "API: http://127.0.0.1:$API_PORT  MCP: http://127.0.0.1:$MCP_PORT/mcp"
    echo "日志: $NATIVE_RUN/api.log  $NATIVE_RUN/mcp.log；停止: make native-down"
}

cmd_down() {
    for name in api mcp; do
        pidfile="$NATIVE_RUN/$name.pid"
        if [ ! -f "$pidfile" ]; then
            echo "$name 未在运行"
            continue
        fi
        pid=$(cat "$pidfile")
        if kill -0 "$pid" 2>/dev/null; then
            kill "$pid" 2>/dev/null || true
            for _ in 1 2 3 4 5; do
                kill -0 "$pid" 2>/dev/null || break
                sleep 1
            done
            if kill -0 "$pid" 2>/dev/null; then kill -9 "$pid" 2>/dev/null || true; fi
            echo "已停止 $name (PID $pid)"
        else
            echo "$name 未在运行 (清理残留 PID 文件)"
        fi
        rm -f "$pidfile"
    done
}

case "${1:-}" in
    up) cmd_up ;;
    down) cmd_down ;;
    *) echo "用法：sh scripts/native.sh up|down（一般通过 make native-up / native-down 调用）"; exit 1 ;;
esac