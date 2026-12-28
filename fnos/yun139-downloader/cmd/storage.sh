#!/bin/bash

### 把「应用设置 → 可访问文件」里授权的目录真正挂进容器。
### 平台只做两件事：给应用用户打 ACL，并把目录列表写进生命周期脚本的
### TRIM_DATA_ACCESSIBLE_PATHS；它不会给 docker 容器加挂载，也不会改 compose。
### 所以这一步必须由包自己完成：校验路径 → 补 ACL → 生成 compose override → 留一份映射表。

set -u

PKGVAR="${TRIM_PKGVAR:-}"
PKGETC="${TRIM_PKGETC:-}"
APP_UID="${TRIM_UID:-}"
APP_GID="${TRIM_GID:-}"
LOG="${TRIM_TEMP_LOGFILE:-/dev/null}"

say() {
    echo "[storage] $*" >>"$LOG" 2>/dev/null
    echo "[storage] $*"
}

# 没有 PKGETC 就没地方放 override，直接跳过（不阻断启动）
if [ -z "$PKGETC" ]; then
    say "缺少 TRIM_PKGETC，跳过授权目录挂载。"
    exit 0
fi

SCRIPT_DIR="${0%/*}"
[ "$SCRIPT_DIR" = "$0" ] && SCRIPT_DIR="."
if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/grant_acl.sh" ]; then
    # shellcheck source=/dev/null
    . "$SCRIPT_DIR/grant_acl.sh"
else
    say "缺少 grant_acl.sh，授权目录只会挂载、不保证可写。"
fi

OVERRIDE="$PKGETC/compose.override.yaml"
MAP_DIR="$PKGVAR/data"
MAP_JSON="$MAP_DIR/authorized_mounts.json"

mkdir -p "$PKGETC" 2>/dev/null || true
mkdir -p "$MAP_DIR" 2>/dev/null || true

# 1) 解析授权路径：兼容 JSON 数组 / 冒号分隔 / 换行或逗号分隔三种形态
raw="${TRIM_DATA_ACCESSIBLE_PATHS:-}"
paths=""
if [ -n "$raw" ]; then
    case "$raw" in
        \[*)
            paths=$(printf '%s' "$raw" | python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(0)
out = []
for item in data if isinstance(data, list) else []:
    if isinstance(item, str):
        out.append(item)
    elif isinstance(item, dict):
        out.append(item.get("path") or item.get("dir") or "")
print("\n".join(x for x in out if x))
' 2>/dev/null)
            ;;
        *:*)
            paths=$(printf '%s' "$raw" | tr ':' '\n')
            ;;
        *)
            paths=$(printf '%s' "$raw" | tr ',' '\n')
            ;;
    esac
fi

# 2) 去空行、去重、排序：编号固定，重启后 /mnt/authN 不会串到别的目录
clean=$(printf '%s\n' "$paths" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//' | grep -v '^$' | sort -u)

keep=""
skipped=""
count=0
map_items=""
volumes_tmp="$OVERRIDE.volumes.tmp"
: >"$volumes_tmp"

# 存储空间路径前缀。生产固定是 /volN；测试时可指向临时目录（见 tests/storage_smoke.py）
VOL_GLOB="${YUN139_VOL_GLOB:-/vol[0-9]*}"
VOL_DIR=$(printf '%s' "$VOL_GLOB" | sed 's/\[.*$//')   # /vol[0-9]* -> /vol

while IFS= read -r p; do
    [ -n "$p" ] || continue

    # 只接受存储空间下的具体目录
    if ! printf '%s' "$p" | grep -Eq "^${VOL_DIR}[0-9]+/"; then
        skipped="$skipped $p(不在存储空间)"
        say "跳过：不是存储空间路径 $p"
        continue
    fi

    # 拒绝卷根、用户根、系统/应用目录
    if printf '%s' "$p" | grep -Eq "^${VOL_DIR}[0-9]+/?$|^${VOL_DIR}[0-9]+/[0-9]+/?$|^${VOL_DIR}[0-9]+/@" ; then
        skipped="$skipped $p(卷根或系统目录)"
        say "跳过：卷根/用户根/系统目录 $p，请在设置里换成具体子目录"
        continue
    fi

    # 必须存在、必须是目录、不能是软链（授权值要等于真实路径）
    if [ ! -d "$p" ]; then
        skipped="$skipped $p(不存在)"
        say "跳过：目录不存在 $p"
        continue
    fi
    real=$(readlink -f "$p" 2>/dev/null || true)
    if [ -n "$real" ] && [ "$real" != "$p" ]; then
        skipped="$skipped $p(软链)"
        say "跳过：软链路径 $p -> $real，请授权真实路径"
        continue
    fi

    # 容器里的进程要能写：fnOS 的 trimacl 卷上 setfacl 无效，交给 grant_dir 选工具
    if [ -n "$APP_UID" ]; then
        grant_dir "$p" "授权目录" "$APP_UID" "${APP_GID:-}"
    else
        say "缺少 TRIM_UID，跳过 ACL $p"
    fi

    ctr="/mnt/auth${count}"
    printf '      - "%s:%s"\n' "$p" "$ctr" >>"$volumes_tmp"
    map_items="${map_items}{\"host\":\"${p}\",\"container\":\"${ctr}\"},"
    keep="$keep $p"
    count=$((count + 1))
done <<<"$clean"

# 3) 写 override：只追加 volumes，compose 会把列表合并到 base 上。
#    一个都没有时删掉 override，绝不留 `volumes: []`——空数组一旦被当成覆盖，
#    base 里的 /data、/downloads 就全没了。
if [ -s "$volumes_tmp" ]; then
    {
        echo "services:"
        echo "  yun139-downloader:"
        echo "    volumes:"
        cat "$volumes_tmp"
    } >"$OVERRIDE"
else
    rm -f "$OVERRIDE"
fi
rm -f "$volumes_tmp"

# 4) 给容器里的面板一份映射表，用来显示「容器路径 ← 宿主路径」
{
    echo "{\"mounts\":[${map_items%,}]}"
} >"$MAP_JSON"
if [ -n "$APP_UID" ] && [ -n "$APP_GID" ]; then
    chown "$APP_UID:$APP_GID" "$MAP_JSON" 2>/dev/null || true
fi

say "授权目录已处理：挂载 ${count} 个。${skipped:+跳过：${skipped} }"
if [ "$count" -eq 0 ] && [ -n "$raw" ]; then
    say "提示：没有可挂载的授权目录，面板里只会出现默认落点。"
fi
exit 0
