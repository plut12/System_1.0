#!/usr/bin/env bash
# 从 Ollama 容器内直接探测模型进程的 HTTP 接口，记录返回内容和响应耗时。
# 在 Ollama 容器内运行。仅依赖 Bash，不需要 curl、Python 或 wget。
# 端口可通过第一个参数指定；默认值来自 2026-10-17 的 Qwen 进程快照。
runner_port=${1:-44008}
case "$runner_port" in *[!0-9]*|'') printf 'Invalid runner port\n' >&2; exit 2;; esac

# 参数依次为等待秒数、HTTP 方法、路由与可选 ASCII 请求体；直接探测容器内 runner，超时后关闭本次 TCP 描述符。
probe() {
    local wait_seconds=$1 method=$2 route=$3 payload=${4:-} line='' started=$SECONDS received=0 read_status
    printf '\n%s %s on 127.0.0.1:%s\n' "$method" "$route" "$runner_port"
    if ! exec 3<>/dev/tcp/127.0.0.1/"$runner_port"; then
        printf 'Connection failed\n'; return 1
    fi
    # 请求体为 ASCII，字符数与 Content-Length 字节数一致。
    printf '%s %s HTTP/1.0\r\nHost: 127.0.0.1\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: %s\r\n\r\n%s' \
        "$method" "$route" "${#payload}" "$payload" >&3
    while true; do
        line=''
        IFS= read -r -t "$wait_seconds" line <&3
        read_status=$?
        if [ -n "$line" ]; then printf '%s\n' "$line"; received=1; fi
        if [ "$read_status" -ne 0 ]; then
            if [ "$read_status" -gt 128 ]; then printf '\nNo new response line within %s seconds\n' "$wait_seconds"; fi
            break
        fi
        if [ $((SECONDS - started)) -ge "$wait_seconds" ]; then printf '\nDiagnostic time budget reached\n'; break; fi
    done
    exec 3>&-
    printf '\nElapsed: %s seconds; received_data=%s\n' "$((SECONDS - started))" "$received"
}

probe 5 GET /health
probe 20 POST /v1/chat/completions '{"messages":[{"role":"user","content":"Reply OK."}],"stream":true,"max_tokens":16,"temperature":0.3,"chat_template_kwargs":{"enable_thinking":false}}'
