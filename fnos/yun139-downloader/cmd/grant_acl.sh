#!/bin/bash

### 把目录授权给应用用户（容器里的进程）。
### 三个坑，实测都踩过：
###   1. chown -R 会把用户自己目录里的文件全改成包用户（1000:1001 → 960:955，权限从 775 掉到 705），
###      之后 admin 通过文件管理/SMB 反而写不进去；所以这里只对目录本身动手，绝不递归。
###   2. fnOS 的存储卷挂载带 trimacl 选项，判定权限看 system.trim_acl。setfacl 写的
###      system.posix_acl_access 在 getfacl 里看得见，但 960 写入仍然 Permission denied。
###   3. 平台共享区（/volN/@appshare）是平台管的，只加 ACL，不改属主。
###
### 用法：source 本文件后调用
###   grant_dir <目录> <说明> [uid] [gid]
### 需要先定义 say()；未定义时退化为 echo。

TRIMACL_BIN="${YUN139_TRIMACL:-/usr/trim/bin/trimacl}"

grant_dir() {
    _gd_path="${1:-}"
    _gd_label="${2:-目录}"
    _gd_uid="${3:-}"
    _gd_gid="${4:-}"

    [ -n "$_gd_path" ] || return 0

    if [ ! -e "$_gd_path" ]; then
        case "$_gd_path" in
            /vol*) mkdir -p "$_gd_path" 2>/dev/null ;;
            *) say "$_gd_label 不存在，跳过：$_gd_path（应由平台按 data-share 创建）"; return 0 ;;
        esac
    fi
    if [ ! -d "$_gd_path" ]; then
        say "$_gd_label 不是目录，跳过：$_gd_path"
        return 0
    fi
    if [ -z "$_gd_uid" ]; then
        say "缺少 TRIM_UID，跳过 $_gd_label：$_gd_path"
        return 0
    fi

    if [ -x "$TRIMACL_BIN" ]; then
        if "$TRIMACL_BIN" -m "a:u:${_gd_uid}:rwx:sfd" "$_gd_path" 2>/dev/null; then
            say "$_gd_label 已用 trimacl 授权 $_gd_uid：$_gd_path"
            return 0
        fi
        say "警告：trimacl 失败，改用 setfacl：$_gd_path"
    fi

    if command -v setfacl >/dev/null 2>&1; then
        if setfacl -m "u:${_gd_uid}:rwx" "$_gd_path" 2>/dev/null; then
            setfacl -d -m "u:${_gd_uid}:rwx" "$_gd_path" 2>/dev/null || true
            say "$_gd_label 已用 setfacl 授权 $_gd_uid：$_gd_path（fnOS 的 trimacl 卷上这层可能不生效）"
            return 0
        fi
        say "警告：setfacl 失败 $_gd_path"
    fi

    # 最后兜底：只改目录本身属主，不递归，至少能往里建文件
    if [ -n "$_gd_gid" ] && chown "$_gd_uid:$_gd_gid" "$_gd_path" 2>/dev/null; then
        say "警告：没有可用的 ACL 工具，已把目录属主改为 $_gd_uid:$_gd_gid（未递归）：$_gd_path"
    else
        say "警告：无法授权 $_gd_path，容器内可能写不进去"
    fi
}
