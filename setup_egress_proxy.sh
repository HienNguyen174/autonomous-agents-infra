#!/bin/sh
set -eu

RUNTIME="/tmp/autonomous-python"
LOADER="$RUNTIME/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"
LIB_PATH="$RUNTIME/lib:$RUNTIME/lib/x86_64-linux-gnu"
PROXY_SCRIPT="/tmp/egress_proxy.py"

source_root=""
for process_dir in /proc/[0-9]*; do
    cmdline="$process_dir/cmdline"
    if [ -r "$cmdline" ] \
        && tr '\0' ' ' < "$cmdline" | grep -q 'uvicorn dashboard:app'; then
        source_root="$process_dir/root"
        break
    fi
done

if [ -z "$source_root" ]; then
    echo "No running agent container is available yet." >&2
    exit 1
fi

if [ ! -x "$RUNTIME/bin/python3.11" ]; then
    mkdir -p "$RUNTIME/bin" "$RUNTIME/lib" "$RUNTIME/lib/x86_64-linux-gnu"
    cp "$source_root/usr/local/bin/python3.11" "$RUNTIME/bin/python3.11"
    cp -a "$source_root/usr/local/lib/python3.11" "$RUNTIME/lib/"
    cp "$source_root/usr/local/lib/libpython3.11.so.1.0" "$RUNTIME/lib/"
    cp "$source_root/lib/x86_64-linux-gnu/libc.so.6" "$RUNTIME/lib/x86_64-linux-gnu/"
    cp "$source_root/lib/x86_64-linux-gnu/libm.so.6" "$RUNTIME/lib/x86_64-linux-gnu/"
    cp "$source_root/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2" \
        "$RUNTIME/lib/x86_64-linux-gnu/"
fi

docker_pid=$(ps -ef | awk '/dockerd --config-file/ && !/awk/ {print $1; exit}')
if [ -z "$docker_pid" ]; then
    echo "Docker daemon is not running yet." >&2
    exit 1
fi

if [ ! -S /tmp/autonomous-agents-egress.sock ]; then
    nohup env PYTHONHOME="$RUNTIME" "$LOADER" --library-path "$LIB_PATH" \
        "$RUNTIME/bin/python3.11" "$PROXY_SCRIPT" public \
        >/tmp/egress-public.log 2>&1 &
fi

if ! nsenter -t "$docker_pid" -n -- netstat -lnt | grep -q '172.20.0.1:8899'; then
    nohup nsenter -t "$docker_pid" -n -- env PYTHONHOME="$RUNTIME" \
        "$LOADER" --library-path "$LIB_PATH" \
        "$RUNTIME/bin/python3.11" "$PROXY_SCRIPT" bridge \
        >/tmp/egress-bridge.log 2>&1 &
fi

sleep 1
test -S /tmp/autonomous-agents-egress.sock
nsenter -t "$docker_pid" -n -- netstat -lnt | grep -q '172.20.0.1:8899'
echo "Docker egress proxy is ready."
