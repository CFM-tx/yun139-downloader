#!/usr/bin/env bash
# 打包飞牛应用包：先同步图标，再调 fnpack。
#   ./fnos/build.sh            -> fnpack build
#   ./fnos/build.sh --nosign   -> 本地调试包
# 需要 fnpack 在 PATH，或用 FNPACK=/path/to/fnpack 指定。
set -euo pipefail

cd "$(dirname "$0")"

python3 sync-assets.py

FNPACK_BIN="${FNPACK:-}"
if [[ -z "$FNPACK_BIN" ]]; then
  if command -v fnpack >/dev/null 2>&1; then
    FNPACK_BIN="$(command -v fnpack)"
  else
    echo "找不到 fnpack。安装：curl -fsSL -o fnpack https://static2.fnnas.com/fnpack/fnpack-1.3.4-linux-amd64 && chmod +x fnpack" >&2
    echo "或指定 FNPACK=/path/to/fnpack ./fnos/build.sh" >&2
    exit 1
  fi
fi

cd yun139-downloader
exec "$FNPACK_BIN" build "$@"
