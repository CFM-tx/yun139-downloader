#!/bin/bash

### 为 data-share 声明的共享目录准备一个稳定的宿主路径：
###   <应用目录>/share/downloads   → 平台创建的共享目录
###   <应用目录>/share/downloads2  → 同上
### compose 里挂载的就是这两个路径（与开发文档「/var/apps/myapp/share/<name>」一致）。
###
### 为什么需要这一步：共享目录的实际位置由平台按存储空间决定（/volN/@appshare/... 形态），
### 平台同时会在 <应用目录>/share/ 下建软链，但不同版本落点可能是 share 或 shares。
### 回调在容器启动前补齐软链，挂载就不会因为路径不存在被 docker 建成 root 属主空目录。
### 全部操作以包用户身份完成，不做任何属主/ACL 改动——共享目录的 ACL 由平台在创建时授好。

# 由调用方设定：APP_ROOT（应用目录）、SHARE_ROOT（$APP_ROOT/share）
SHARE_ROOT="${SHARE_ROOT:-${APP_ROOT:-${TRIM_PKGVAR%/var}}/share}"

share_basename() {
    printf '%s' "${1%/}" | sed 's#.*/##'
}

# 找一个 basename 与 name 相同的真实共享目录
find_share_target() {
    _name="$1"
    # 1) 平台告知的共享路径（TRIM_DATA_SHARE_PATHS，: 分隔）
    if [ -n "${TRIM_DATA_SHARE_PATHS:-}" ]; then
        old_ifs="$IFS"
        IFS=':'
        for _p in $TRIM_DATA_SHARE_PATHS; do
            [ -n "$_p" ] || continue
            if [ "$(share_basename "$_p")" = "$_name" ] && [ -d "$_p" ]; then
                IFS="$old_ifs"
                printf '%s' "$_p"
                return 0
            fi
        done
        IFS="$old_ifs"
    fi
    # 2) 已知布局兜底
    for _cand in "$APP_ROOT/share/$_name" "$APP_ROOT/shares/$_name"; do
        if [ -d "$_cand" ] && [ ! -L "$_cand" ]; then
            printf '%s' "$_cand"
            return 0
        fi
    done
    return 1
}

ensure_share_path() {
    _name="$1"
    _link="$SHARE_ROOT/$_name"
    mkdir -p "$SHARE_ROOT" 2>/dev/null || true
    _target="$(find_share_target "$_name" 2>/dev/null)" || _target=""

    # 已经是软链：目标不对就换成平台当前给的目录（换存储卷后会变）
    if [ -L "$_link" ]; then
        if [ -n "$_target" ] && [ "$(readlink "$_link")" != "$_target" ]; then
            if rm -f "$_link" 2>/dev/null && ln -s "$_target" "$_link" 2>/dev/null; then
                say "共享目录软链已更新：$_link -> $_target"
            else
                say "警告：软链指向旧目录且无法更新：$_link"
            fi
        fi
        return 0
    fi

    # 真实目录：如果它只是 docker 自动建的空目录，容器里的包用户写不进去
    # （面板表现为「只读」）。能找到平台共享目录时，空目录就换成软链。
    if [ -d "$_link" ]; then
        if [ -n "$_target" ] && [ -z "$(ls -A "$_link" 2>/dev/null)" ]; then
            if rmdir "$_link" 2>/dev/null && ln -s "$_target" "$_link" 2>/dev/null; then
                say "空目录已改为共享目录软链：$_link -> $_target"
                return 0
            fi
            say "提示：$_link 是空目录但由其它用户创建，无法替换为共享目录；"\
"若面板显示只读，请在应用设置里改「下载位置」或在文件管理里给该目录授权"
        fi
        return 0
    fi

    if [ -n "$_target" ]; then
        if ln -s "$_target" "$_link" 2>/dev/null; then
            say "共享目录已链接：$_link -> $_target"
            return 0
        fi
        say "警告：无法创建软链 $_link -> $_target"
    fi
    # 找不到平台共享目录时自建一个可写目录，保证容器挂载点可用
    if mkdir -p "$_link" 2>/dev/null; then
        say "提示：未找到平台共享目录 $_name，已自建 $_link（用户可在文件管理里改为共享）"
        return 0
    fi
    say "警告：共享目录不可用：$_link"
    return 1
}
