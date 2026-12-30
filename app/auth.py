"""面板账号与密码登录：账号密码存在 `/data/panel_account.json`，会话存在内存 + cookie。

与旧版「访问令牌」的区别：不再有可放在 URL/请求头里的共享口令，只有
「用户名 + 密码登录 → 服务端发会话 cookie」这一条路径，登出即失效。

- 账号文件只存 PBKDF2 派生值，不落明文，权限 600。
- 首次启动（账号文件不存在）生成初始密码，写 `/data/panel_password.txt`(600) 并打启动日志；
  用户改过密码后该文件即被删除，避免明文长期留在磁盘上。
- 旧版的 `access_token_settings.json` / `panel_auth.json` 是单向哈希，无法还原成密码，
  启动时改名为 `.migrated-<时间戳>` 停用，并重新生成初始密码。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import string
import sys
import threading
import time
from pathlib import Path

from . import config as cfgmod

ITERATIONS = 200_000
ALGO = "pbkdf2_sha256"
MAX_LEN = 200
MIN_LEN = 8

DEFAULT_USERNAME = "admin"
SESSION_COOKIE = "panel_session"
SESSION_IDLE_SEC = 30 * 60          # 30 分钟无操作自动失效
SESSION_ABS_SEC = 7 * 24 * 3600     # 会话最长 7 天

_state: dict = {"account": None}
_loaded = False
_lock = threading.Lock()
_sessions: dict[str, dict] = {}


def account_path() -> Path:
    return cfgmod.DATA_DIR / "panel_account.json"


def password_file() -> Path:
    return cfgmod.DATA_DIR / "panel_password.txt"


def _legacy_files() -> list[Path]:
    return [cfgmod.DATA_DIR / "access_token_settings.json", cfgmod.DATA_DIR / "panel_auth.json"]


def _username() -> str:
    return os.environ.get("PANEL_USERNAME", "").strip() or DEFAULT_USERNAME


def _valid_hash(data: dict) -> bool:
    if data.get("algo") != ALGO:
        raise ValueError("未知算法")
    int(data["iter"])
    base64.b64decode(data["salt"])
    base64.b64decode(data["hash"])
    return True


def _read_account() -> dict | None:
    path = account_path()
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text("utf-8"))
        _valid_hash(data)
        return data
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"[启动] 读取面板账号失败，忽略：{e}", file=sys.stderr, flush=True)
        return None


def _hash_password(password: str, salt: bytes | None = None) -> dict:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS)
    return {
        "algo": ALGO,
        "iter": ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "hash": base64.b64encode(dk).decode("ascii"),
    }


def _write_account(password: str) -> None:
    global _loaded
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    old = _state["account"] or {}
    data = {
        "username": old.get("username") or _username(),
        "created_at": old.get("created_at") or now,
        "updated_at": now,
        **_hash_password(password),
    }
    path = account_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    _state["account"] = data
    _loaded = True


def _write_password_file(password: str) -> None:
    """初始密码落盘，方便用户在文件管理里查；改密码后由调用方删除。"""
    path = password_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(password + "\n", "utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError as e:
        print(f"[启动] 写入 panel_password.txt 失败：{e}", file=sys.stderr, flush=True)


def _remove_password_file() -> None:
    try:
        password_file().unlink()
    except FileNotFoundError:
        pass
    except OSError as e:
        print(f"[启动] 删除 panel_password.txt 失败：{e}", file=sys.stderr, flush=True)


def _gen_password(length: int = 12) -> str:
    """避开 0/O/1/l/I 这些抄起来会认错的字符。"""
    alphabet = "".join(c for c in string.ascii_letters + string.digits if c not in "0O1lI")
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _retire_legacy() -> list[str]:
    """旧版令牌文件是单向哈希，兑换不回密码；改名停用，返回处理过的文件名。"""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    done = []
    for path in _legacy_files():
        if not path.exists():
            continue
        try:
            path.rename(path.with_name(f"{path.name}.migrated-{stamp}"))
            done.append(path.name)
        except OSError as e:
            print(f"[启动] 停用旧令牌文件 {path.name} 失败：{e}", file=sys.stderr, flush=True)
    return done


def init() -> None:
    """读取账号；没有就创建（含初始密码生成）。返回本次生成的明文密码（仅首次）。"""
    global _loaded
    if _loaded:
        return
    with _lock:
        if _loaded:
            return
        account = _read_account()
        if account is None:
            retired = _retire_legacy()
            if retired:
                print(f"[启动] 已停用旧版访问令牌文件：{'、'.join(retired)}；"
                      "面板改为账号密码登录，将生成新的初始密码。", flush=True)
            password = os.environ.get("PANEL_PASSWORD", "").strip() or _gen_password()
            _write_account(password)
            _write_password_file(password)
            _loaded = True
            _state["fresh_password"] = password
            return
        _state["account"] = account
        _loaded = True


def fresh_password() -> str | None:
    """首次创建账号时生成的初始密码明文（其它情况为 None），供启动日志使用。"""
    init()
    return _state.pop("fresh_password", None)


def username() -> str:
    init()
    account = _state["account"] or {}
    return str(account.get("username") or _username())


def enabled() -> bool:
    """面板是否要求登录：账号存在即要求（不再有「关闭验证」开关）。"""
    init()
    return bool(_state["account"])


def source() -> str:
    init()
    return "account" if _state["account"] else "none"


def _check(data: dict, provided: str) -> bool:
    salt = base64.b64decode(data["salt"])
    expected = base64.b64decode(data["hash"])
    calc = hashlib.pbkdf2_hmac("sha256", provided.encode("utf-8"), salt, int(data["iter"]))
    return hmac.compare_digest(calc, expected)


def verify(user: str, password: str) -> bool:
    init()
    password = str(password or "")
    user = str(user or "").strip()
    if not password or len(password) > MAX_LEN:
        return False
    account = _state["account"]
    if not account:
        return False
    if not hmac.compare_digest(user.lower(), username().lower()):
        # 用户名错也走一次哈希，避免通过响应时间判断账号是否存在
        _check(account, password)
        return False
    return _check(account, password)


WEAK_PASSWORDS = {
    "12345678", "123456789", "1234567890", "password", "passw0rd", "admin123",
    "admin888", "qwertyui", "1qaz2wsx", "abc12345", "iloveyou", "88888888",
}


def validate_password(password: str, user: str = "") -> None:
    """面板密码策略：够长、不等于账号名、不是常见弱口令。不满足抛 ValueError。"""
    password = str(password or "")
    if not (MIN_LEN <= len(password) <= MAX_LEN):
        raise ValueError(f"密码长度需要 {MIN_LEN}–{MAX_LEN} 位")
    if password.strip() != password:
        raise ValueError("密码首尾不能有空格")
    if user and password.lower() == str(user).strip().lower():
        raise ValueError("密码不能和账号相同")
    if password.lower() in WEAK_PASSWORDS:
        raise ValueError("这个密码太常见了，换一个")
    if len(set(password)) < 4:
        raise ValueError("密码至少要有 4 种不同字符，别用 88888888 这类")


def set_password(new_password: str, user: str = "") -> None:
    init()
    validate_password(new_password, user or username())
    _write_account(new_password)
    _remove_password_file()


def reset_account(password: str = "") -> str:
    """重置面板账号：删掉账号文件，重新生成初始密码（写在 panel_password.txt）。

    忘记密码时用：在文件管理里删 data/panel_account.json 后重启应用，效果相同；
    这里是给命令行 / 环境变量用法准备的同一套逻辑。
    """
    global _loaded
    with _lock:
        strip = password.strip()
        if strip:
            validate_password(strip, _username())
        else:
            strip = os.environ.get("PANEL_PASSWORD", "").strip() or _gen_password()
        try:
            account_path().unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            raise OSError(f"删除旧账号文件失败：{e}")
        _state["account"] = None
        _loaded = False
        _sessions.clear()
        _write_account(strip)
        _write_password_file(strip)
        _state["fresh_password"] = strip
        return strip


# ---------- 会话 ----------
def _session_gc(now: float) -> None:
    dead = [sid for sid, rec in _sessions.items()
            if now - float(rec.get("last") or 0) > SESSION_IDLE_SEC
            or now - float(rec.get("created") or 0) > SESSION_ABS_SEC]
    for sid in dead:
        _sessions.pop(sid, None)


def create_session(ip: str = "", ua: str = "") -> str:
    init()
    sid = secrets.token_urlsafe(32)
    now = time.time()
    with _lock:
        _session_gc(now)
        _sessions[sid] = {"created": now, "last": now,
                          "ip": str(ip or ""), "ua": str(ua or "")[:120]}
    return sid


def session_valid(sid: str) -> bool:
    sid = str(sid or "")
    if not sid:
        return False
    now = time.time()
    with _lock:
        rec = _sessions.get(sid)
        if not rec:
            return False
        if now - float(rec.get("created") or 0) > SESSION_ABS_SEC:
            _sessions.pop(sid, None)
            return False
        if now - float(rec.get("last") or 0) > SESSION_IDLE_SEC:
            _sessions.pop(sid, None)
            return False
        rec["last"] = now
        return True


def revoke_session(sid: str) -> None:
    with _lock:
        _sessions.pop(str(sid or ""), None)


def revoke_other_sessions(keep: str = "") -> int:
    """改密码后把其它设备踢下线，保留当前这条。"""
    keep = str(keep or "")
    with _lock:
        others = [sid for sid in _sessions if sid != keep]
        for sid in others:
            _sessions.pop(sid, None)
    return len(others)


def session_count() -> int:
    now = time.time()
    with _lock:
        _session_gc(now)
        return len(_sessions)


# ---------- 登录失败限速 ----------
# 同一来源连续失败 5 次，冷却 60 秒：公网爆破时不必每次猜测都算一次哈希，
# 也不至于把输错一次密码的正常用户长期挡在外面。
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
