#!/usr/bin/env bash
# 打包飞牛应用包：先同步图标，再进包目录调 fnpack。
#   ./scripts/build-fpk.sh            -> fnpack build（签名包）
#   ./scripts/build-fpk.sh --nosign   -> 本地调试包
# 需要 fnpack 在 PATH，或用 FNPACK=/path/to/fnpack 指定。
# 包目录 fnos/yun139-downloader/ 是 fnpack 的打包根，只放官方规范要求的
# manifest / ICON*.PNG / app / cmd / config / wizard，脚本本身不放进去。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"

python3 "$ROOT/scripts/sync-fnos-assets.py"

FNPACK_BIN="${FNPACK:-}"
if [[ -z "$FNPACK_BIN" ]]; then
  if command -v fnpack >/dev/null 2>&1; then
    FNPACK_BIN="$(command -v fnpack)"
  else
    echo "找不到 fnpack。安装：curl -fsSL -o fnpack https://static2.fnnas.com/fnpack/fnpack-1.3.4-linux-amd64 && chmod +x fnpack" >&2
    echo "或指定 FNPACK=/path/to/fnpack ./scripts/build-fpk.sh" >&2
    exit 1
  fi
fi

cd "$ROOT/fnos/yun139-downloader"
exec "$FNPACK_BIN" build "$@"
