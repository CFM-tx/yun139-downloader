"""授权目录 → 容器挂载的冒烟测试（不依赖飞牛、不依赖 docker）。

做法：用临时目录冒充存储空间（YUN139_VOL_GLOB），伪造 TRIM_* 环境变量，
用一个只记录参数、不真改 ACL 的 setfacl 替身，跑 cmd/storage.sh，
校验它生成的 compose override 与 authorized_mounts.json。

运行：python tests/storage_smoke.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STORAGE = ROOT / "fnos" / "yun139-downloader" / "cmd" / "storage.sh"

FAILED = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("[OK] " if cond else "[FAIL] ") + name + ("" if cond else f" {extra}"))
    if not cond:
        FAILED.append(name)


base = Path(tempfile.mkdtemp(prefix="storage-smoke-"))
vol = base / "vol3"
(vol / "1000" / "Downloads" / "yun139").mkdir(parents=True)
(vol / "1000" / "Downloads" / "two").mkdir(parents=True)
(vol / "1000" / "Downloads" / "ro").mkdir(parents=True)
(vol / "@appshare").mkdir(parents=True)
(vol / "1000" / "Downloads" / "real").mkdir(parents=True)
(vol / "1000" / "Downloads" / "link").symlink_to(vol / "1000" / "Downloads" / "real")

pkgvar = base / "var"
pkgetc = base / "etc"
bin_dir = base / "bin"
bin_dir.mkdir()
acl_log = base / "acl.log"
# setfacl 替身：只记录，不真改权限
(bin_dir / "setfacl").write_text(f'#!/bin/bash\necho "$@" >> "{acl_log}"\nexit 0\n')
(bin_dir / "setfacl").chmod(0o755)


def run(paths_raw: str, uid: str = "960", gid: str = "955", extra_env: dict | None = None) -> subprocess.CompletedProcess:
    env = {
        "PATH": f"{bin_dir}:/usr/local/bin:/usr/bin:/bin",
        "TRIM_PKGVAR": str(pkgvar),
        "TRIM_PKGETC": str(pkgetc),
        "TRIM_UID": uid,
        "TRIM_GID": gid,
        "TRIM_TEMP_LOGFILE": str(base / "tmplog"),
        "YUN139_VOL_GLOB": str(vol.parent / "vol[0-9]*"),
        "TRIM_DATA_ACCESSIBLE_PATHS": paths_raw,
    }
    env.update(extra_env or {})
    return subprocess.run(["bash", str(STORAGE)], env=env, capture_output=True, text=True)


def read_override() -> str:
    return (pkgetc / "compose.override.yaml").read_text()


def read_map() -> dict:
    return json.loads((pkgvar / "data" / "authorized_mounts.json").read_text())


# 1) 没有任何授权目录：override 是空列表，映射表为空
r = run("")
check("无授权时正常退出", r.returncode == 0, r.stderr)
check("无授权时不生成 override", not (pkgetc / "compose.override.yaml").exists())
check("无授权时映射表为空", read_map() == {"mounts": []})

# 2) 两个目录：按路径排序编号，映射表记录容器路径
r = run(f"{vol}/1000/Downloads/two:{vol}/1000/Downloads/yun139")
ov = read_override()
mp = read_map()
check("两个目录都挂上", ov.count("/mnt/auth") == 2, ov)
check("排序稳定（two 在前 -> auth0）", '"' + str(vol / "1000/Downloads/two") + ':/mnt/auth0"' in ov, ov)
check("映射表容器路径", [m["container"] for m in mp["mounts"]] == ["/mnt/auth0", "/mnt/auth1"], mp)
check("映射表宿主路径", mp["mounts"][0]["host"] == str(vol / "1000/Downloads/two"), mp)
check("给了 ACL（含默认 ACL）", acl_log.read_text().count("u:960:rwx") >= 4, acl_log.read_text())

# 3) 拒绝：卷根、用户根、@ 目录、软链、不存在的目录、非存储空间路径
bad = ":".join([
    f"{vol}",                            # 卷根
    f"{vol}/1000",                       # 用户根
    f"{vol}/@appshare",                  # 系统目录
    f"{vol}/1000/Downloads/link",         # 软链
    f"{vol}/1000/Downloads/ghost",        # 不存在
    "/tmp/somewhere",                     # 非存储空间
])
r = run(bad + f":{vol}/1000/Downloads/real")
ov = read_override()
check("非法路径全部被拒绝，只挂 1 个", ov.count("/mnt/auth") == 1, ov)
check("留下的是合规目录", f"{vol}/1000/Downloads/real:/mnt/auth0" in ov, ov)
check("跳过原因写进日志", "卷根" in r.stdout and "软链" in r.stdout and "不存在" in r.stdout, r.stdout)

# 4) JSON 数组形态也能解析（部分系统版本给的是 JSON）
r = run(json.dumps([{"path": str(vol / "1000/Downloads/real")}]))
check("JSON 数组形态可解析", f"{vol}/1000/Downloads/real:/mnt/auth0" in read_override(), read_override())

# 5) 重复路径只挂一次
r = run(f"{vol}/1000/Downloads/real:{vol}/1000/Downloads/real")
check("重复路径去重", read_override().count("/mnt/auth") == 1, read_override())

# 6) 缺 PKGETC 时不报错退出（避免把安装搞挂）
env = {"PATH": "/usr/bin:/bin", "TRIM_PKGVAR": str(pkgvar), "TRIM_TEMP_LOGFILE": str(base / "tmplog")}
r = subprocess.run(["bash", str(STORAGE)], env=env, capture_output=True, text=True)
check("缺 PKGETC 时仍 exit 0", r.returncode == 0, r.stderr)

# fnOS 的存储卷挂 trimacl：setfacl 写的 posix ACL 不生效，必须优先用 /usr/trim/bin/trimacl
trimlog = base / "trim.log"
trimbin = base / "trimbin"
trimbin.mkdir()
(trimbin / "trimacl").write_text(f'#!/bin/bash\necho "$@" >> "{trimlog}"\nexit 0\n')
(trimbin / "trimacl").chmod(0o755)
if trimlog.exists():
    trimlog.unlink()
if acl_log.exists():
    acl_log.unlink()
run(f"{vol}/1000/Downloads/two", extra_env={"YUN139_TRIMACL": str(trimbin / "trimacl")})
trim_calls = trimlog.read_text() if trimlog.exists() else ""
check("优先调用 trimacl", trim_calls.strip() != "", trim_calls)
check("trimacl 参数符合 fnOS 规范",
      "a:u:960:rwx:sfd" in trim_calls, trim_calls)
check("trimacl 可用时不再退回 setfacl",
      not acl_log.exists() or acl_log.read_text().strip() == "",
      acl_log.read_text() if acl_log.exists() else "")

print()
if FAILED:
    print(f"失败 {len(FAILED)} 项：", ", ".join(FAILED))
    shutil.rmtree(base, ignore_errors=True)
    sys.exit(1)
shutil.rmtree(base, ignore_errors=True)
print("授权目录挂载校验全部通过")
