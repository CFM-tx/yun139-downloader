"""生命周期回调的目录授权冒烟测试（不依赖飞牛、不依赖 docker）。

实测踩过的坑：install_callback 里 `chown -R` 会把用户自己目录里的文件全改成包用户
（1000:1001 775 → 960:955 705），之后 admin 通过文件管理/SMB 反而写不进去。
另外 fnOS 存储卷挂 trimacl，setfacl 写的 posix ACL 不生效，必须优先用 /usr/trim/bin/trimacl。

这里校验：
  1. 目录属主不被改动（用户自己的文件安全）
  2. 优先调用 trimacl，参数是 fnOS 的 a:u:<uid>:rwx:sfd
  3. 没有 trimacl/setfacl 时也不递归、不把安装判失败

运行：python tests/callback_acl_smoke.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CMD = ROOT / "fnos" / "yun139-downloader" / "cmd"

FAILED = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("[OK] " if cond else "[FAIL] ") + name + ("" if cond else f" {extra}"))
    if not cond:
        FAILED.append(name)


base = Path(tempfile.mkdtemp(prefix="cb-acl-"))
vol = base / "vol3"
target = vol / "1000" / "Downloads" / "yun139"
target.mkdir(parents=True)
# 用户自己的文件：递归 chown 会把它一起改掉
user_file = target / "用户自己的文件.txt"
user_file.write_text("mine", "utf-8")

pkgvar = base / "var"
(pkgvar / "data").mkdir(parents=True)
(pkgvar / "data" / "config.json").write_text("{}", "utf-8")
tmplog = base / "tmplog"

trimbin = base / "trimbin"
trimbin.mkdir()
trimlog = base / "trim.log"
(trimbin / "trimacl").write_text(f'#!/bin/bash\necho "$@" >> "{trimlog}"\nexit 0\n')
(trimbin / "trimacl").chmod(0o755)

uid_before = target.stat().st_uid
file_uid_before = user_file.stat().st_uid

env = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "TRIM_PKGVAR": str(pkgvar),
    "TRIM_UID": "99999",           # 不存在的包用户：chown 一定失败，只验证「不递归改属主」
    "TRIM_GID": "99999",
    "TRIM_TEMP_LOGFILE": str(tmplog),
    "TRIM_DATA_SHARE_PATHS": "",
    "wizard_download_dir": str(target),
    "wizard_download_dir2": "",
    "YUN139_TRIMACL": str(trimbin / "trimacl"),
}

r = subprocess.run(["/bin/bash", str(CMD / "install_callback")], env=env, capture_output=True, text=True)
check("安装回调自身退出码为 0（容器起不来也不判安装失败）", r.returncode == 0, r.stderr[-300:])
check("下载目录属主没被改", target.stat().st_uid == uid_before,
      f"{uid_before} -> {target.stat().st_uid}")
check("目录里的用户文件属主没被改", user_file.stat().st_uid == file_uid_before)
calls = trimlog.read_text() if trimlog.exists() else ""
check("优先调用 trimacl", calls.strip() != "", calls)
check("trimacl 参数符合 fnOS 规范", "a:u:99999:rwx:sfd" in calls, calls)
print((tmplog.read_text() if tmplog.exists() else "")[-400:])

# 既没有 trimacl 也没有 setfacl：只警告，不改属主，不递归
env2 = dict(env)
env2.pop("YUN139_TRIMACL")
env2["PATH"] = "/tmp/empty-bin"        # 让 command -v setfacl 找不到（bash 用绝对路径调用）
Path("/tmp/empty-bin").mkdir(exist_ok=True)
env2["TRIM_TEMP_LOGFILE"] = str(base / "tmplog2")
r2 = subprocess.run(["/bin/bash", str(CMD / "install_callback")], env=env2, capture_output=True, text=True)
check("没有 ACL 工具时仍不判失败", r2.returncode == 0, r2.stderr[-300:])
check("没有 ACL 工具时也不递归改属主", user_file.stat().st_uid == file_uid_before)
log2 = (base / "tmplog2").read_text() if (base / "tmplog2").exists() else ""
check("缺少工具时写警告日志", "无法授权" in log2 or "trimacl" in log2 or "没有可用的 ACL" in log2, log2[-300:])

print()
if FAILED:
    print(f"失败 {len(FAILED)} 项：", ", ".join(FAILED))
    sys.exit(1)
print("生命周期回调授权校验全部通过")
