"""面板访问令牌：可启用/停用，配置落在 /data/access_token_settings.json。

优先级：
1. `/data/access_token_settings.json`（面板开关，enabled=false 时面板开放）
2. `/data/panel_auth.json`（v2.0.1 的旧密码文件，兼容）
3. `PANEL_PASSWORD_FILE` / `PANEL_PASSWORD`（部署初始值）

令牌只存 PBKDF2 派生值，不落明文；配置文件权限 600。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
from pathlib import Path

from . import config as cfgmod

ITERATIONS = 200_000
ALGO = "pbkdf2_sha256"
MAX_LEN = 200

_state: dict = {"stored": None, "plain": "", "settings": None}
_loaded = False


def settings_path() -> Path:
    return cfgmod.DATA_DIR / "access_token_settings.json"


def legacy_path() -> Path:
    return cfgmod.DATA_DIR / "panel_auth.json"


def _load_plain() -> str:
    pw = os.environ.get("PANEL_PASSWORD", "").strip()
    if pw:
        return pw
    secret = os.environ.get("PANEL_PASSWORD_FILE", "").strip()
    if secret:
        try:
            return Path(secret).read_text("utf-8").strip()
        except OSError as e:
            print(f"[启动] 读取 PANEL_PASSWORD_FILE 失败：{e}", file=sys.stderr, flush=True)
    return ""


def _valid_hash(data: dict) -> bool:
    if data.get("algo") != ALGO:
        raise ValueError("未知算法")
    int(data["iter"])
    base64.b64decode(data["salt"])
    base64.b64decode(data["hash"])
    return True


def _read_hash(path: Path, label: str) -> dict | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text("utf-8"))
        _valid_hash(data)
        return data
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"[启动] 读取{label}失败，忽略：{e}", file=sys.stderr, flush=True)
        return None


def _read_settings() -> dict | None:
    path = settings_path()
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text("utf-8"))
        if not isinstance(data.get("enabled"), bool):
            raise TypeError("enabled 必须是布尔值")
        if data.get("hash"):
            _valid_hash(data)
        return data
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"[启动] 读取访问令牌设置失败，忽略：{e}", file=sys.stderr, flush=True)
        return None


def init() -> None:
    global _loaded
    if _loaded:
        return
    _state["plain"] = _load_plain()
    _state["stored"] = _read_hash(legacy_path(), "旧面板密码文件")
    _state["settings"] = _read_settings()
    _loaded = True


def enabled() -> bool:
    """访问令牌验证是否启用；设置文件里的 enabled 优先。"""
    init()
    settings = _state["settings"]
    if settings:
        return bool(settings["enabled"])
    return bool(_state["stored"] or _state["plain"])


def source() -> str:
    init()
    settings = _state["settings"]
    if settings:
        return "settings" if settings["enabled"] else "settings-disabled"
    if _state["stored"]:
        return "file"
    if _state["plain"]:
        return "env"
    return "none"


def active_hash() -> dict | None:
    init()
    settings = _state["settings"]
    if settings and settings.get("hash"):
        return settings
    return _state["stored"]


def _check(data: dict, provided: str) -> bool:
    salt = base64.b64decode(data["salt"])
    expected = base64.b64decode(data["hash"])
    calc = hashlib.pbkdf2_hmac("sha256", provided.encode("utf-8"), salt, int(data["iter"]))
    return hmac.compare_digest(calc, expected)


def verify(provided: str) -> bool:
    init()
    provided = str(provided or "")
    if len(provided) > MAX_LEN:
        return False
    if not enabled():
        return True
    data = active_hash()
    if data:
        return _check(data, provided)
    if _state["plain"]:
        return hmac.compare_digest(provided, _state["plain"])
    # 启用了验证却没有任何令牌，属于坏配置：宁可锁死，也不放行
    return False


# ---------- 令牌失败限速 ----------
# 只做「同一来源连续失败」的短冷却：公网爆破时不必让每次猜测都拿到一次哈希计算，
# 也不至于把密码输错一次的正常用户长期挡在外面。
MAX_FAILS = 5
COOLDOWN_SEC = 60
_MAX_TRACKED = 2000

_rate_lock = threading.Lock()
_fails: dict[str, dict] = {}


def _now() -> float:
    return time.time()


def client_cooldown(ip: str) -> int:
    """返回该来源剩余冷却秒数；0 表示未封禁，同时顺手清掉过期记录。"""
    ip = str(ip or "")
    if not ip:
        return 0
    now = _now()
    with _rate_lock:
        rec = _fails.get(ip)
        if not rec:
            return 0
        until = float(rec.get("until") or 0)
        if not until:
            # 还在累计失败次数，尚未进入冷却
            return 0
        if until <= now:
            _fails.pop(ip, None)
            return 0
        return max(1, int(until - now + 0.999))


def note_failure(ip: str) -> bool:
    """记一次失败；返回 True 表示本次已触发冷却（调用方可以写一条告警日志）。"""
    ip = str(ip or "")
    if not ip:
        return False
    now = _now()
    with _rate_lock:
        if len(_fails) > _MAX_TRACKED:
            # 上限保护：清掉已过期的，仍然过多就整体丢弃，避免被伪造来源撑爆内存
            stale = [k for k, v in _fails.items() if float(v.get("until") or 0) <= now]
            for k in stale:
                _fails.pop(k, None)
            if len(_fails) > _MAX_TRACKED:
                _fails.clear()
        rec = _fails.setdefault(ip, {"count": 0, "until": 0})
        rec["count"] = int(rec.get("count") or 0) + 1
        if rec["count"] >= MAX_FAILS:
            rec["count"] = 0
            rec["until"] = now + COOLDOWN_SEC
            rec["last"] = now
            return True
        return False


def note_success(ip: str) -> None:
    ip = str(ip or "")
    if not ip:
        return
    with _rate_lock:
        rec = _fails.get(ip)
        if rec and float(rec.get("until") or 0) > _now():
            return  # 冷却中，不因为一次成功就提前放行
        _fails.pop(ip, None)


def _hash_token(token: str) -> dict:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", token.encode("utf-8"), salt, ITERATIONS)
    return {
        "algo": ALGO,
        "iter": ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "hash": base64.b64encode(dk).decode("ascii"),
    }


def _write_settings(enabled_flag: bool, token: str = "") -> None:
    global _loaded
    current = _state["settings"] or {}
    if token:
        if not (8 <= len(token) <= MAX_LEN):
            raise ValueError("访问令牌长度需要 8–200 位")
        data = {"enabled": enabled_flag, **_hash_token(token)}
    else:
        data = {"enabled": enabled_flag}
        if current.get("hash"):
            data.update({k: current[k] for k in ("algo", "iter", "salt", "hash")})
        elif _state["stored"]:
            data.update(_state["stored"])
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), "utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    _state["settings"] = data
    _loaded = True


def set_enabled(enabled_flag: bool, token: str = "", current_token: str = "") -> None:
    """启用/停用访问令牌。

    - 启用：token 为新的访问令牌；留空则沿用旧密码/环境变量（若存在）。
    - 停用：当前处于启用状态时，必须提供正确的 current_token。
    """
    init()
    was_enabled = enabled()
    if was_enabled and not verify(current_token):
        raise PermissionError("当前访问令牌不正确")
    # 已停用时再次停用是幂等的，无需校验
    if enabled_flag and not token and not active_hash() and not _state["plain"]:
        raise ValueError("启用验证需要设置访问令牌（至少 8 位）")
    _write_settings(bool(enabled_flag), token)


def bootstrap_default() -> str | None:
    """首次启动且没有任何令牌来源时，自动生成一个并启用。

    默认关闭意味着：面板一旦被反代到公网，任何人不带令牌就能读 /api/config
    （里面有手机号）、改下载目录、下发任务。实测就是这么裸奔的。
    这里只在「从未配置过」时动作一次，用户之后在面板里关掉是明确的个人选择。
    返回生成的明文，仅用于启动日志与 /data/panel_key.txt。
    """
    init()
    if _state["settings"] is not None or _state["stored"] or _state["plain"]:
        return None
    token = secrets.token_urlsafe(9)          # 12 位，够随机也不难抄
    _write_settings(True, token)
    try:
        path = cfgmod.DATA_DIR / "panel_key.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(token, "utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError as e:
        print(f"[启动] 写入 panel_key.txt 失败：{e}", file=sys.stderr, flush=True)
    return token


def set_password(new_password: str) -> None:
    """兼容旧接口：等价于启用验证并写入新令牌。"""
    init()
    if not (8 <= len(new_password) <= MAX_LEN):
        raise ValueError("密码长度需要 8–200 位")
    _write_settings(True, new_password)
