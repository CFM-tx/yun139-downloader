"""启动自检：把部署时最常见的权限、目录、依赖问题变成可读诊断。

真实部署里踩过的坑，全部在这里转成中文提示：
- 以非 root 运行，但 /data 或 /downloads 的属主不是当前 UID，写入直接 PermissionError；
- 源码目录权限被收成 700，容器内非 root 读不到 app/*.py，Python 抛 ImportError；
- 下载目录不存在，且父目录不可创建。

自检不改变任何业务状态，只在 <dir> 下写一个探针文件后立即删除。
"""

from __future__ import annotations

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


def _authorized_paths() -> list[str]:
    """应用设置里「授权目录」的结果，平台通过 TRIM_DATA_ACCESSIBLE_PATHS 告知（: 分隔）。"""
    raw = (os.environ.get("TRIM_DATA_ACCESSIBLE_PATHS") or "").strip()
    if not raw:
        return []
    return [p.strip() for p in raw.split(":") if p.strip().startswith("/")]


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
        item = {"path": path, "writable": False, "free_gb": None, "source": "mount"}
        try:
            item["free_gb"] = round(shutil.disk_usage(path).free / (1024 ** 3), 1)
        except OSError:
            pass
        try:
            fd, tmp = tempfile.mkstemp(prefix=".probe-", dir=path)
            os.close(fd)
            os.unlink(tmp)
            item["writable"] = True
        except OSError:
            item["writable"] = False
        items.append(item)

    for p in _authorized_paths():
        if p in seen:
            continue
        seen.add(p)
        if not os.path.isdir(p):
            items.append({"path": p, "writable": False, "free_gb": None,
                          "source": "authorized", "state": "missing"})
            continue
        item = {"path": p, "writable": False, "free_gb": None, "source": "authorized"}
        try:
            item["free_gb"] = round(shutil.disk_usage(p).free / (1024 ** 3), 1)
        except OSError:
            pass
        try:
            fd, tmp = tempfile.mkstemp(prefix=".probe-", dir=p)
            os.close(fd)
            os.unlink(tmp)
            item["writable"] = True
        except OSError:
            item["writable"] = False
        items.append(item)

    # /data 是应用自己的数据卷，放最前；其余按路径长度+字典序，/downloads、/downloads2 相邻
    items.sort(key=lambda x: (x["path"] != "/data", len(x["path"]), x["path"]))
    return items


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
