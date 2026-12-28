"""系统识别：判断当前跑在飞牛 fnOS 还是其他 NAS / 普通 Linux 上。

容器里能看到的线索有限，按可靠性从高到低排：

1. 显式环境变量：飞牛应用包会注入 `FNOS_APP_NAME` / `TRIM_*`；其他 NAS 部署可用 `NAS_TYPE` 手动指定；
2. 宿主根目录标记文件（仅裸机部署或把宿主 /etc 挂进容器时可见）；
3. 内核版本串：飞牛内核带 `-trim` 后缀（如 `6.18.18.c1191-trim`）；
4. DMI 厂商/产品名：群晖、威联通、绿联、极空间等整机出厂的 NAS 会带厂商字样；
5. 主机名关键字。

识别不到就明确说「通用 Linux」，不做猜测性归类。
"""

from __future__ import annotations

import os
import platform
import re
from pathlib import Path

# id, 展示名, 根目录标记（相对路径）, 内核/厂商/主机名关键字
VENDORS = [
    ("fnos", "飞牛 fnOS", ["usr/trim", "etc/trim-release", "etc/fnos-release"],
     ("fnos", "-trim")),
    ("synology", "群晖 DSM", ["etc/synoinfo.conf", "etc.defaults/VERSION", "usr/syno"],
     ("synology", "synology_dsm")),
    ("qnap", "威联通 QTS", ["etc/config/uLinux.conf", "sbin/qts_tools"], ("qnap",)),
    ("truenas", "TrueNAS", ["etc/truenas-version", "usr/local/etc/truenas"], ("truenas",)),
    ("unraid", "Unraid", ["etc/unraid-version", "boot/config/docker.cfg"], ("unraid",)),
    ("omv", "OpenMediaVault", ["etc/openmediavault/config.xml"], ("openmediavault",)),
    ("zspace", "极空间 ZOS", ["etc/zspace_version"], ("zspace", "z-space")),
    ("ugos", "绿联 UGOS", ["etc/ugos-release"], ("ugos", "ugreen")),
]

# 飞牛应用包注入的环境变量：出现任意一个即可认定为 fnOS 上运行
FNOS_ENV_KEYS = ("FNOS_APP_NAME", "TRIM_SERVICE_PORT", "TRIM_PKGVAR", "TRIM_API_TOKEN")
# 手动覆写：NAS_TYPE=fnos / synology / qnap / truenas / unraid / omv / zspace / ugos
EXPLICIT_KEY = "NAS_TYPE"

_NAMES = {vid: name for vid, name, _f, _k in VENDORS}


def _text(path: Path) -> str:
    try:
        return path.read_text("utf-8", "replace").strip()
    except OSError:
        return ""


def _os_release(root: Path) -> dict:
    data = {}
    for line in _text(root / "etc/os-release").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip().strip('"')
    return data


def _version(vid: str, root: Path) -> str:
    """尽量取一个人类可读的版本号；取不到就返回空串，不编造。"""
    if vid == "synology":
        data = _os_release(root)
        if data.get("PRETTY_NAME"):
            return data["PRETTY_NAME"].replace("Synology ", "")
        raw = _text(root / "etc.defaults/VERSION")
        major = re.search(r"majorversion=\"?(\d+)", raw)
        minor = re.search(r"minorversion=\"?(\d+)", raw)
        if major:
            return f"{major.group(1)}.{minor.group(1) if minor else '0'}"
    if vid == "qnap":
        raw = _text(root / "etc/config/uLinux.conf")
        m = re.search(r"(?ms)^\[System\].*?^Version\s*=\s*(\S+)", raw)
        if m:
            return m.group(1)
    if vid == "truenas":
        raw = _text(root / "etc/version") or _text(root / "etc/truenas-version")
        if raw:
            first = raw.strip().splitlines()[0][:40]
            return re.sub(r"^(TrueNAS(-SCALE)?|SCALE)[-_ ]?", "", first, flags=re.IGNORECASE)
    if vid == "unraid":
        raw = _text(root / "etc/unraid-version")
        m = re.search(r"(\d+\.\d+(?:\.\d+)?)", raw)
        if m:
            return m.group(1)
    if vid == "fnos":
        raw = _text(root / "etc/trim-release")
        m = re.search(r"(V\d+[\w.\-]+|\d+\.\d+(?:\.\d+)*)", raw)
        if m:
            return m.group(1).lstrip("Vv")
        data = _os_release(root)
        if data.get("ID", "").lower() in ("fnos", "trim"):
            return data.get("VERSION_ID") or data.get("VERSION") or ""
    data = _os_release(root)
    if vid in (data.get("ID", "").lower(), data.get("NAME", "").lower()):
        return data.get("VERSION_ID") or ""
    return ""


def detect(root: Path | str = "/", kernel: str | None = None,
           hostname: str | None = None, env: dict | None = None) -> dict:
    """返回 {id, name, version, label, container, kernel, signals}。"""
    root = Path(root)
    env = dict(os.environ if env is None else env)
    uname = platform.uname()
    kernel = kernel if kernel is not None else uname.release
    hostname = hostname if hostname is not None else uname.node
    signals: list[str] = []
    vid = ""
    version = ""

    explicit = (env.get(EXPLICIT_KEY) or "").strip().lower()
    if explicit:
        vid = explicit if explicit in _NAMES else "custom"
        signals.append(f"环境变量 {EXPLICIT_KEY}={explicit}")
        if vid == "custom":
            return {"id": "custom", "name": explicit, "version": "", "label": explicit,
                    "container": _is_container(root), "kernel": kernel, "signals": signals}

    if not vid:
        hit = [k for k in FNOS_ENV_KEYS if env.get(k)]
        if hit:
            vid = "fnos"
            signals.append("飞牛应用环境变量 " + "/".join(hit))

    if not vid:
        for cand_id, _name, markers, _keys in VENDORS:
            for rel in markers:
                if (root / rel).exists():
                    vid = cand_id
                    signals.append(f"存在 /{rel}")
                    break
            if vid:
                break

    if not vid:
        low_kernel = kernel.lower()
        low_host = hostname.lower()
        for cand_id, _name, _markers, keys in VENDORS:
            if any(k in low_kernel or k in low_host for k in keys):
                vid = cand_id
                signals.append(f"内核/主机名匹配 {'/'.join(keys)}")
                break

    if not vid:
        vendor = (_text(root / "sys/class/dmi/id/sys_vendor") + " " +
                  _text(root / "sys/class/dmi/id/product_name")).lower()
        for cand_id, _name, _markers, keys in VENDORS:
            if any(k in vendor for k in keys):
                vid = cand_id
                signals.append("DMI 厂商匹配 " + vendor.strip()[:40])
                break

    if vid:
        version = _version(vid, root)
    name = _NAMES.get(vid, "通用 Linux")
    label = f"{name} {version}".strip()
    return {"id": vid or "generic", "name": name, "version": version, "label": label,
            "container": _is_container(root), "kernel": kernel, "signals": signals}


def _is_container(root: Path) -> bool:
    if (root / ".dockerenv").exists():
        return True
    cgroup = _text(root / "proc/1/cgroup")
    if "docker" in cgroup or "kubepods" in cgroup or "containerd" in cgroup:
        return True
    # cgroup v2 下 /proc/1/cgroup 只有 "0::/"，改看 PID 1 是不是真正的 init
    comm = _text(root / "proc/1/comm")
    return bool(comm) and comm not in ("systemd", "init", "runit", "s6-svscan")


_cache: dict | None = None


def summary() -> dict:
    """进程内缓存一次，/api/version 与诊断包共用。"""
    global _cache
    if _cache is None:
        _cache = detect()
    return _cache


def describe(nas: dict | None = None) -> str:
    """日志/界面用的一行描述，例如「飞牛 fnOS · 容器 · Linux 6.18.18.c1191-trim」。"""
    nas = nas or summary()
    parts = [nas.get("label") or "通用 Linux"]
    if nas.get("container"):
        parts.append("容器")
    parts.append("Linux " + (nas.get("kernel") or ""))
    return " · ".join(p for p in parts if p and not p.endswith(" "))
