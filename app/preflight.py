"""启动自检：把部署时最常见的权限、目录、依赖问题变成可读诊断。

真实部署里踩过的坑，全部在这里转成中文提示：
- 以非 root 运行，但 /data 或 /downloads 的属主不是当前 UID，写入直接 PermissionError；
- 源码目录权限被收成 700，容器内非 root 读不到 app/*.py，Python 抛 ImportError；
- 下载目录不存在，且父目录不可创建。

自检不改变任何业务状态，只在 <dir> 下写一个探针文件后立即删除。
"""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path

# 这些目录必须可写，否则应用无法正常工作（配置丢失、文件落不了盘）
FATAL = "fatal"
WARN = "warn"


def _whoami() -> str:
    try:
        uid, gid = os.getuid(), os.getgid()
    except AttributeError:  # pragma: no cover - Windows 上不适用
        return "unknown"
    return f"uid={uid} gid={gid}"


def _perm(path: Path) -> str:
    """返回 `user:group (uid:gid, 0755)` 形式，拿不到用户名就退回数字。"""
    try:
        st = path.stat()
    except OSError as e:
        return f"无法 stat：{e.strerror or e}"
    try:
        import pwd

        user = pwd.getpwuid(st.st_uid).pw_name
    except (ImportError, KeyError):
        user = str(st.st_uid)
    gid = st.st_gid
    try:
        import grp

        group = grp.getgrgid(gid).gr_name
    except (ImportError, KeyError):
        group = str(gid)
    return f"{user}:{group} ({st.st_uid}:{gid}, {oct(st.st_mode & 0o777)})"


def owner_of(path: Path) -> str:
    """目录属主的可读描述，供接口报错时直接贴给用户。"""
    return _perm(path)


def _unescape_mountinfo(value: str) -> str:
    """mountinfo 把空格等字符写成 \\040 这种八进制转义。"""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), value)


def _authorized_map() -> dict[str, str]:
    """cmd/storage.sh 生成的映射表：容器路径 → 宿主路径（授权目录）。"""
    data_dir = Path(os.environ.get("DATA_DIR", "/data"))
    try:
        raw = json.loads((data_dir / "authorized_mounts.json").read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    out = {}
    for item in raw.get("mounts") or []:
        if isinstance(item, dict) and item.get("container"):
            out[str(item["container"])] = str(item.get("host") or "")
    return out


def _authorized_paths() -> list[str]:
    """应用设置里「授权目录」的结果，平台通过 TRIM_DATA_ACCESSIBLE_PATHS 告知（: 分隔）。"""
    raw = (os.environ.get("TRIM_DATA_ACCESSIBLE_PATHS") or "").strip()
    if not raw:
        return []
    return [p.strip() for p in raw.split(":") if p.strip().startswith("/")]


def _mount_details(text: str) -> dict[str, dict]:
    """挂载点 → 宿主机上的真实来源与文件系统类型。

    mountinfo 一行形如：
      36 35 98:0 /mnt1 /mnt2 rw,noatime master:1 - ext4 /dev/sdb1 rw
    分隔符 `-` 之后是 fstype 与 source。共享目录在这里能看到它到底指向
    `/vol1/@appshare/...` 还是被 docker 自动建出来的空目录——排查只读时最有用。
    """
    out: dict[str, dict] = {}
    for line in text.splitlines():
        parts = line.split(" ")
        if len(parts) < 6 or "-" not in parts:
            continue
        path = _unescape_mountinfo(parts[4])
        idx = parts.index("-")
        rest = parts[idx + 1:]
        if not rest:
            continue
        # rest[0]=fstype，rest[1]=设备/来源。fuse 类挂载这里是 "trimfs" 这种名字，
        # bind 挂载才是宿主路径；偶尔路径会落在 super options 的第一个位置。
        src = _unescape_mountinfo(rest[1]) if len(rest) > 1 else ""
        if len(rest) > 2 and rest[2].startswith("/") and not src.startswith("/"):
            src = _unescape_mountinfo(rest[2])
        out.setdefault(path, {"fstype": rest[0], "mount_source": src,
                              "mount_root": _unescape_mountinfo(parts[3])})
    return out


def write_block_reason(path: str) -> str:
    """目录写不进去的原因，用中文说清「谁能改」——只读多半是共享目录 ACL 没授给应用用户。"""
    try:
        fd, probe = tempfile.mkstemp(prefix=".probe-", dir=path)
        os.close(fd)
        os.unlink(probe)
        return ""
    except OSError as e:
        code = e.errno
        uid = f"{os.getuid()}:{os.getgid()}"
        if code in (errno.EACCES, errno.EPERM):
            return (f"应用用户（{uid}）对该目录没有写权限：共享目录的 ACL 没有授予应用用户。"
                    "在「应用设置 → 下载位置」换到其它目录，或在飞牛文件管理里把该目录"
                    f"的读写权限授予 uid {os.getuid()} 后重试。")
        if code == errno.EROFS:
            return "该目录所在的挂载是只读的（只读挂载或存储卷已降级为只读）。"
        if code == errno.ENOSPC:
            return "磁盘空间不足，探针文件都写不进去。"
        if code == errno.ENOENT:
            return "目录不存在或已被删除。"
        return f"写入失败：{e.strerror or e}"
    except Exception as e:  # noqa: BLE001 - 探针失败不该打挂接口
        return f"写入探测异常：{e}"


def _probe_writable(item: dict) -> dict:
    """就地补 writable 与不可写原因（原因只在不可写时给，省得前端渲染噪声）。"""
    reason = write_block_reason(item["path"])
    item["writable"] = not reason
    if reason:
        item["write_error"] = reason
    return item


def _share_targets() -> dict[str, str]:
    """平台告知的共享目录（TRIM_DATA_SHARE_PATHS，:` 分隔）按 basename 建索引。"""
    raw = (os.environ.get("TRIM_DATA_SHARE_PATHS") or "").strip()
    out: dict[str, str] = {}
    for p in raw.split(":"):
        p = p.strip()
        if p.startswith("/"):
            out.setdefault(p.rstrip("/").rsplit("/", 1)[-1], p)
    return out


def list_mounts() -> list[dict]:
    """列出容器里真正被挂进来的目录，并标出可写与剩余空间。

    用户最容易踩的坑：把宿主路径（例如 /vol3/...）填进面板。容器里没有这条
    路径，必须先挂载；这里把「实际能选的目录」直接摆给前端，省一轮试错。
    用户在应用设置里授权的目录（TRIM_DATA_ACCESSIBLE_PATHS）也一并列出：
    挂进容器的会和上面的挂载点重合，没挂进来的单独标成 state=missing，
    面板据此直接说明「已授权但没挂进容器」，不用让人去猜 compose。
    """
    try:
        text = Path("/proc/self/mountinfo").read_text("utf-8", "replace")
    except OSError:
        text = ""
    skip = ("/proc", "/sys", "/dev", "/run", "/etc/hostname", "/etc/hosts",
            "/etc/resolv.conf", "/var/run/trim_open_gateway_apiscope.socket")
    # 系统目录本身对「存文件」没有意义，全树跳过；用户自挂的数据盘通常不在这些下面
    system_roots = ("/", "/bin", "/boot", "/etc", "/lib", "/lib64", "/opt", "/root",
                    "/sbin", "/usr", "/var", "/runtime", "/sandboxdata")
    auth_map = _authorized_map()
    details = _mount_details(text)
    shares = _share_targets()
    items: list[dict] = []
    seen: set[str] = set()
    for line in text.splitlines():
        parts = line.split(" ")
        if len(parts) < 6:
            continue
        path = _unescape_mountinfo(parts[4])
        if path in seen or not path.startswith("/"):
            continue
        if any(path == s or path.startswith(s + "/") for s in skip):
            continue
        if any(path == r or (r != "/" and path.startswith(r + "/")) for r in system_roots):
            continue
        # 用 os.stat 而不是 Path.is_dir：mountinfo 里可能有当前 uid 连 stat 都不许的路径
        # （例如别的应用的私有目录），Path 会抛 PermissionError 把整个接口打挂。
        try:
            st = os.stat(path)
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode):
            continue
        seen.add(path)
        # /data 是应用自己的数据卷（系统卷），能写但绝不该拿来存下载——单独标出来让面板置灰
        item = {"path": path, "writable": False, "free_gb": None,
                "source": auth_map.get(path, ""),
                "kind": ("authorized" if path in auth_map
                         else "appdata" if path == "/data"
                         else "default" if path in ("/downloads", "/downloads2")
                         else "custom")}
        try:
            item["free_gb"] = round(shutil.disk_usage(path).free / (1024 ** 3), 1)
        except OSError:
            pass
        # 真实来源：宿主上的路径，排「只读」时先看它是不是被 docker 建成了 root 空目录
        det = details.get(path) or {}
        if det.get("mount_source"):
            item["mount_source"] = det["mount_source"]
        if det.get("fstype"):
            item["fstype"] = det["fstype"]
        if path in ("/downloads", "/downloads2"):
            _probe_writable(item)
            # 共享目录软链名与平台告知的目录对一下，能直接看出挂载的是哪个共享空间
            name = "downloads" if path == "/downloads" else "downloads2"
            if shares.get(name):
                item["share_path"] = shares[name]
        else:
            _probe_writable(item)
        items.append(item)

    # 已经挂进容器的授权目录，它的宿主路径在容器里本来就不可见；再照原样列一遍
    # 会变成「已授权，未挂载进容器」的假红字（其实它就在 /mnt/authN 上）。
    mounted_hosts = {h for h in auth_map.values() if h}

    for p in _authorized_paths():
        if p in seen or p in mounted_hosts:
            continue
        seen.add(p)
        if not os.path.isdir(p):
            items.append({"path": p, "writable": False, "free_gb": None,
                          "source": p, "kind": "missing", "state": "missing"})
            continue
        item = {"path": p, "writable": False, "free_gb": None, "source": p, "kind": "custom"}
        try:
            item["free_gb"] = round(shutil.disk_usage(p).free / (1024 ** 3), 1)
        except OSError:
            pass
        _probe_writable(item)
        items.append(item)

    # /data 是应用自己的数据卷，放最前；其余按路径长度+字典序，/downloads、/downloads2 相邻
    items.sort(key=lambda x: (x["path"] != "/data", len(x["path"]), x["path"]))
    return items


FALLBACK_ORDER = ("/downloads", "/downloads2", "/data")


def storage_health() -> dict:
    """下载落点体检：每个落点挂的是什么、能不能写、不能写该去哪儿改。

    面板「下载设置」直接渲染这份结果，用户不用再去 SSH 里 ls -l。
    """
    mounts = {m["path"]: m for m in list_mounts()}
    shares = _share_targets()
    out: dict = {"uid": _whoami(), "shares": shares, "items": []}
    for path in ("/downloads", "/downloads2"):
        m = mounts.get(path)
        if not m:
            out["items"].append({
                "path": path, "mounted": False, "writable": False, "free_gb": None,
                "mount_source": "", "share_path": "",
                "hint": "没有挂载进容器：应用设置里的「下载位置」为空，或 compose 没声明这个卷"})
            continue
        item = {"path": path, "mounted": True, "writable": bool(m.get("writable")),
                "free_gb": m.get("free_gb"), "mount_source": m.get("mount_source", ""),
                "fstype": m.get("fstype", ""), "share_path": m.get("share_path", ""),
                "write_error": m.get("write_error", "")}
        if item["writable"]:
            item["hint"] = "可写"
        elif item["share_path"] or (item["fstype"] or "").startswith(("fuse.trimfs", "trimfs")):
            item["hint"] = ("挂的是平台共享目录，但 ACL 没授给应用用户：在飞牛文件管理里给该共享目录"
                            "添加应用用户（读写），或把「应用设置 → 下载位置」改到可写目录")
        elif (item["mount_source"] or "").startswith(("/vol", "/var/apps")):
            item["hint"] = ("挂载源是宿主上的普通目录，不是平台共享目录：确认该目录对应用用户可写，"
                            "或在「应用设置 → 下载位置」改回共享目录")
        else:
            item["hint"] = ("挂载源不是平台共享目录（多半是 docker 自动建的空目录或自建目录，属主不是"
                            "应用用户）：把「应用设置 → 下载位置」改回共享目录后保存，再回这里重新检测")
        out["items"].append(item)
    return out


def pick_download_root(current: str, mounts: list[dict]) -> tuple[str, str | None]:
    """返回 (可用目录, 被替换掉的旧值)。

    判据是「这个目录此刻真的存在且能写」，而不是「它必须正好是挂载点」——子目录
    （/downloads/电影）也是合法落点。只有目录消失或写不进去才回退，典型场景是用户
    在应用设置里撤销了授权，容器重建后 /mnt/authN 没了，配置里还指着它。
    """
    def writable(path: str) -> bool:
        try:
            fd, probe = tempfile.mkstemp(prefix=".probe-", dir=path)
            os.close(fd)
            os.unlink(probe)
            return True
        except OSError:
            return False

    if current and os.path.isdir(current) and writable(current):
        return current, None
    for pref in FALLBACK_ORDER:
        for m in mounts:
            if m["path"] == pref and m.get("writable"):
                return pref, current
    for m in mounts:
        if m.get("writable"):
            return m["path"], current
    return current, None


def probe_writable(path: Path, label: str, level: str = FATAL) -> dict:
    """写探针文件 + 删除，验证真实的写权限（不只看 mode 位）。

    故意不创建目录：容器里没挂载的路径（典型是宿主 /vol3/...）必须报「不存在」。
    以前的 mkdir(parents=True) 会在 / 下硬建目录，非 root 直接 EACCES，把
    「没挂载」误报成「没权限」，把排查方向带偏。
    """
    item = {"name": label, "path": str(path), "level": level, "ok": False,
            "detail": "", "owner": ""}
    if not path.exists():
        item["detail"] = "路径不存在（容器内没有这个目录，宿主路径要先在 compose 里挂载）"
        item["owner"] = _perm(path.parent) if path.parent.exists() else ""
        return item
    if not path.is_dir():
        item["detail"] = "不是目录"
        item["owner"] = _perm(path)
        return item
    item["owner"] = _perm(path)
    try:
        fd, tmp = tempfile.mkstemp(prefix=".preflight-", dir=str(path))
        os.close(fd)
        os.unlink(tmp)
    except FileNotFoundError:
        item["detail"] = "路径不存在（多半没挂载进容器）"
        return item
    except PermissionError:
        item["detail"] = f"无权访问（属主 {item['owner']}，{_whoami()}）"
        return item
    except OSError as e:
        item["detail"] = f"目录不可写：{e.strerror or e}（属主 {item['owner']}）"
        return item
    item["ok"] = True
    item["detail"] = "可读写"
    return item


def probe_readable(path: Path, label: str) -> dict:
    """检查 Python 源码是否可读——非 root 运行 + 源码目录 700 时的经典故障。"""
    item = {"name": label, "path": str(path), "level": FATAL, "ok": False,
            "detail": "", "owner": ""}
    target = path / "app" / "main.py"
    if not target.exists():
        item["detail"] = f"缺少 {target}，镜像可能不完整"
        return item
    item["owner"] = _perm(target)
    try:
        with target.open("rb") as fh:
            fh.read(1)
    except OSError as e:
        item["detail"] = f"源码不可读：{e.strerror or e}"
        return item
    item["ok"] = True
    item["detail"] = "可读"
    return item


def probe_space(path: Path, label: str) -> dict:
    item = {"name": label, "path": str(path), "level": WARN, "ok": False,
            "detail": "", "owner": ""}
    try:
        du = shutil.disk_usage(str(path))
    except OSError as e:
        item["detail"] = f"无法读取磁盘信息：{e.strerror or e}"
        return item
    free_mb = du.free / 1048576
    item["ok"] = free_mb >= 512
    item["detail"] = f"可用 {free_mb:.0f}MB / 共 {du.total / 1073741824:.1f}GB"
    item["free"] = du.free
    item["total"] = du.total
    return item


def run(data_dir: Path, download_root: Path, app_root: Path) -> dict:
    checks = [
        probe_writable(data_dir, "数据目录（配置与任务队列）"),
        # 下载目录允许运行中在面板里改，所以只告警不阻断启动
        probe_writable(download_root, "下载目录", WARN),
        probe_readable(app_root, "程序源码"),
    ]
    try:
        checks.append(probe_space(download_root, "下载目录磁盘空间"))
    except OSError:
        pass
    # 数据目录不可写是最致命的：配置存不下，重启后凭据全丢
    fatal_ok = all(c["ok"] for c in checks if c["level"] == FATAL)
    return {"ok": fatal_ok, "checks": checks, "uid": _whoami()}


def _suggest(item: dict) -> str:
    uid = os.getuid() if hasattr(os, "getuid") else 1000
    gid = os.getgid() if hasattr(os, "getgid") else 1001
    lines = [f"  - {item['name']}：{item['detail']}"]
    if item.get("owner"):
        lines.append(f"    当前属主/权限：{item['owner']}")
    cmd = f"chown -R {uid}:{gid} {item['path']} && chmod 775 {item['path']}"
    lines.append(f"    宿主机上执行：{cmd}")
    lines.append("    或改为以目录属主运行：docker compose 里设置 user: \"<你的 UID>:<GID>\"")
    return "\n".join(lines)


def format_report(report: dict) -> str:
    bad = [c for c in report["checks"] if not c["ok"]]
    if not bad:
        return ""
    head = (f"启动自检未通过（当前进程 {report['uid']}）：\n"
            if not report["ok"] else "启动自检有告警：\n")
    body = "\n".join(_suggest(c) for c in bad)
    tail = ""
    if not report["ok"]:
        tail = ("\n提示：自检不过时进程仍会启动（v1.0.1 起），诊断写入日志并在面板展示；\n"
                "     但数据目录不可写时配置无法保存，请按上面的命令修正属主后重启。\n"
                "     如需恢复「自检不过就退出」，设置环境变量 STRICT_PREFLIGHT=1。\n")
    return head + body + tail
