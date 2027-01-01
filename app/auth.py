"""面板账号与密码登录：账号密码存在 `/data/panel_account.json`，会话存在内存 + cookie。

与旧版「访问令牌」的区别：不再有可放在 URL/请求头里的共享口令，只有
「用户名 + 密码登录 → 服务端发会话 cookie」这一条路径，登出即失效。

- 账号文件只存 PBKDF2 派生值，不落明文，权限 600。
- 首次启动（账号文件不存在）进入待设置状态，不生成随机密码，也不写明文密码文件；
  首次设置成功后才保存 PBKDF2 派生值。
- 旧版的 `access_token_settings.json` / `panel_auth.json` 是单向哈希，无法还原成密码，
  启动时改名为 `.migrated-<时间戳>` 停用，并进入首次设置状态。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import string
import sys
import threading
import time
from pathlib import Path

from . import config as cfgmod
from . import secretbox

ITERATIONS = 200_000
ALGO = "pbkdf2_sha256"
MAX_LEN = 200
MIN_LEN = 8

DEFAULT_USERNAME = "admin"
SESSION_COOKIE = "panel_session"
SESSION_IDLE_SEC = 30 * 60          # 30 分钟无操作自动失效
SESSION_ABS_SEC = 7 * 24 * 3600     # 会话最长 7 天
RECOVERY_CODE_TTL = 10 * 60
RECOVERY_RESEND_SEC = 60
RECOVERY_MAX_ATTEMPTS = 5
RECOVERY_LOCK_SEC = 15 * 60
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")

_state: dict = {"account": None, "recovery": None}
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


def _normalize_recovery(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    email = str(value.get("email") or "").strip().lower()
    if not EMAIL_RE.fullmatch(email):
        return None
    smtp = value.get("smtp") if isinstance(value.get("smtp"), dict) else {}
    host = str(smtp.get("host") or "").strip()
    port = int(smtp.get("port") or 0)
    username = str(smtp.get("username") or "").strip()
    sender = str(smtp.get("sender") or username).strip()
    if not host or not 1 <= port <= 65535 or not username or not sender:
        return None
    try:
        secret = secretbox.decrypt(str(smtp.get("password") or ""), cfgmod.KEY_PATH)
    except Exception:
        return None
    if not secret:
        return None
    return {
        "email": email,
        "smtp": {
            "host": host,
            "port": port,
            "username": username,
            "password": secret,
            "sender": sender,
            "ssl": bool(smtp.get("ssl", True)),
            "starttls": bool(smtp.get("starttls", False)),
        },
        "updated_at": str(value.get("updated_at") or ""),
    }


def _read_account() -> dict | None:
    path = account_path()
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text("utf-8"))
        _valid_hash(data)
        data["recovery"] = _normalize_recovery(data.get("recovery"))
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


def _write_account(password: str, *, pending: bool = False, origin: str = "user") -> None:
    """写账号文件。

    `origin` 记录密码是谁定的：
    - `user`：用户在面板上自己设置的（唯一「正常」状态）；
    - `env`：部署时由 PANEL_PASSWORD / PANEL_PASSWORD_FILE 注入；
    - 老版本写的文件没有这个字段——那些密码多为随机生成、用户并不知道，
      升级后一律回到首次设置，避免把人锁在门外。
    """
    global _loaded
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    old = _state["account"] or {}
    recovery = old.get("recovery") if isinstance(old.get("recovery"), dict) else None
    data = {
        "username": old.get("username") or _username(),
        "created_at": old.get("created_at") or now,
        "updated_at": now,
        "origin": str(origin or "user"),
    }
    if not pending:
        data.update(_hash_password(password))
    if pending:
        data["setup_pending"] = True
    else:
        data.pop("setup_pending", None)
    if recovery:
        data["recovery"] = _recovery_for_storage(recovery)
    path = account_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    _state["account"] = data
    _loaded = True


def _recovery_for_storage(recovery: dict) -> dict:
    smtp = recovery.get("smtp") or {}
    stored = {
        "email": recovery.get("email"),
        "updated_at": recovery.get("updated_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
        "smtp": {
            "host": smtp.get("host"),
            "port": int(smtp.get("port") or 0),
            "username": smtp.get("username"),
            "sender": smtp.get("sender"),
            "ssl": bool(smtp.get("ssl", True)),
            "starttls": bool(smtp.get("starttls", False)),
            "password": secretbox.encrypt(str(smtp.get("password") or ""), cfgmod.KEY_PATH),
        },
    }
    return stored


def _remove_password_file() -> None:
    """清理旧版本遗留的明文密码文件；1.2.5 起不再生成该文件。"""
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
    """读取账号；没有可用账号时进入首次设置状态，不生成随机密码。"""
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
                      "面板改为账号密码登录，等待首次设置。", flush=True)
            # 兼容部署脚本：显式提供 PANEL_PASSWORD 或密码文件时直接完成初始化。
            preset = os.environ.get("PANEL_PASSWORD", "").strip()
            password_file_env = os.environ.get("PANEL_PASSWORD_FILE", "").strip()
            if not preset and password_file_env:
                try:
                    preset = Path(password_file_env).read_text(encoding="utf-8").strip()
                except OSError as exc:
                    print(f"[启动] 读取 PANEL_PASSWORD_FILE 失败：{exc}", file=sys.stderr, flush=True)
            if preset:
                validate_password(preset, _username())
                _write_account(preset, pending=False, origin="env")
                _remove_password_file()
                _loaded = True
                _state["fresh_password"] = preset
                return
            _write_account("", pending=True, origin="user")
            _remove_password_file()
            _loaded = True
            return
        _state["account"] = account
        _state["recovery"] = account.get("recovery")
        _loaded = True


LEGACY_ORIGINS = ("user", "env")


def _legacy_account(account: dict) -> bool:
    """老版本账号（没有 origin 标记）视为待首次设置。"""
    if not account:
        return False
    return str(account.get("origin") or "") not in LEGACY_ORIGINS


def setup_pending() -> bool:
    """是否等待用户在面板中首次设置密码。"""
    init()
    account = _state.get("account") if isinstance(_state.get("account"), dict) else {}
    if _legacy_account(account):
        return True
    return bool(account.get("setup_pending")) or not account.get("hash")


def force_setup(reason: str = "") -> bool:
    """把当前账号置为「待首次设置」（应用设置里的重置开关、忘记密码时用）。

    旧账号文件会改名成 `panel_account.json.reset-<时间戳>` 留档，不做删除；
    邮箱找回配置跟着保留，改完密码仍然可用。
    """
    init()
    path = account_path()
    renamed = False
    if path.exists():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        try:
            path.rename(path.with_name(f"{path.name}.reset-{stamp}"))
            renamed = True
        except OSError as e:
            print(f"[重置] 作废旧账号文件失败：{e}", file=sys.stderr, flush=True)
            return False
    with _lock:
        _write_account("", pending=True, origin="user")
        _state["fresh_password"] = None
    if reason:
        print(f"[重置] 面板密码已置为待设置：{reason}", flush=True)
    return renamed


def fresh_password() -> str | None:
    """返回本次启动由环境变量或应急重置生成的一次性密码；调用后清除内存值。"""
    with _lock:
        value = _state.get("fresh_password")
        if value:
            _state["fresh_password"] = None
        return value


def complete_setup(password: str) -> None:
    """首次设置密码；仅允许在 setup_pending 状态调用。"""
    init()
    if not setup_pending():
        raise ValueError("面板密码已经设置")
    strip = str(password or "").strip()
    validate_password(strip, username())
    with _lock:
        if not setup_pending():
            raise ValueError("面板密码已经设置")
        _write_account(strip, pending=False)
        _remove_password_file()
        _state["fresh_password"] = None
        _state["account"] = _read_account()


def username() -> str:
    init()
    account = _state["account"] or {}
    return str(account.get("username") or _username())


def enabled() -> bool:
    """面板是否要求登录：已完成首次设置才要求；待设置状态由设置接口接管。"""
    init()
    return bool(_state["account"]) and not setup_pending()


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
    if not account or setup_pending():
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


def recovery_config() -> dict | None:
    init()
    account = _state["account"] or {}
    recovery = account.get("recovery")
    return recovery if isinstance(recovery, dict) else None


def recovery_public() -> dict:
    recovery = recovery_config()
    if not recovery:
        return {"enabled": False, "email": "", "configured": False}
    email = str(recovery.get("email") or "")
    return {
        "enabled": True,
        "configured": True,
        "email": email,
        "email_masked": mask_email(email),
        "smtp": {
            "host": str((recovery.get("smtp") or {}).get("host") or ""),
            "port": int((recovery.get("smtp") or {}).get("port") or 0),
            "username": str((recovery.get("smtp") or {}).get("username") or ""),
            "sender": str((recovery.get("smtp") or {}).get("sender") or ""),
            "ssl": bool((recovery.get("smtp") or {}).get("ssl", True)),
            "starttls": bool((recovery.get("smtp") or {}).get("starttls", False)),
            "password_set": bool((recovery.get("smtp") or {}).get("password")),
        },
        "updated_at": recovery.get("updated_at") or "",
    }


def mask_email(email: str) -> str:
    email = str(email or "").strip().lower()
    if "@" not in email:
        return ""
    name, domain = email.split("@", 1)
    if len(name) <= 2:
        masked = name[:1] + "*"
    else:
        masked = name[:2] + "*" * min(4, len(name) - 2)
    return f"{masked}@{domain}"


def save_recovery(email: str, smtp: dict, password: str = "") -> dict:
    """保存邮箱找回配置。password 为空时保留原授权码。"""
    init()
    email = str(email or "").strip().lower()
    if not EMAIL_RE.fullmatch(email):
        raise ValueError("请输入有效的找回邮箱")
    if not isinstance(smtp, dict):
        raise ValueError("SMTP 配置格式不正确")
    host = str(smtp.get("host") or "").strip()
    try:
        port = int(smtp.get("port") or 0)
    except (TypeError, ValueError):
        port = 0
    username = str(smtp.get("username") or "").strip()
    sender = str(smtp.get("sender") or username).strip()
    if not host or not 1 <= port <= 65535:
        raise ValueError("请填写有效的 SMTP 服务器和端口")
    if not username or not sender:
        raise ValueError("请填写 SMTP 账号和发件地址")
    old = recovery_config() or {}
    old_smtp = old.get("smtp") if isinstance(old.get("smtp"), dict) else {}
    secret = str(password or "").strip() or str(old_smtp.get("password") or "")
    if not secret:
        raise ValueError("请填写 SMTP 授权码或密码")
    recovery = {
        "email": email,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "smtp": {
            "host": host,
            "port": port,
            "username": username,
            "password": secret,
            "sender": sender,
            "ssl": bool(smtp.get("ssl", True)),
            "starttls": bool(smtp.get("starttls", False)),
        },
    }
    account = _state["account"] or {}
    account["recovery"] = recovery
    _state["account"] = account
    _persist_account()
    return recovery_public()


def clear_recovery() -> dict:
    init()
    account = _state["account"] or {}
    account.pop("recovery", None)
    _state["account"] = account
    _persist_account()
    return recovery_public()


def _persist_account() -> None:
    account = _state["account"] or {}
    path = account_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    data = dict(account)
    if data.get("recovery"):
        data["recovery"] = _recovery_for_storage(data["recovery"])
    tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def reset_account(password: str = "") -> str:
    """应急重置面板密码。

    显式传入密码或 PANEL_PASSWORD 时直接设置；未提供时生成一次性随机密码，
    并只通过启动日志/命令行输出，不再写入 panel_password.txt。
    """
    global _loaded
    with _lock:
        strip = password.strip()
        if strip:
            validate_password(strip, _username())
        else:
            strip = os.environ.get("PANEL_PASSWORD", "").strip()
            if not strip:
                password_file_env = os.environ.get("PANEL_PASSWORD_FILE", "").strip()
                if password_file_env:
                    try:
                        strip = Path(password_file_env).read_text(encoding="utf-8").strip()
                    except OSError as exc:
                        raise OSError(f"读取 PANEL_PASSWORD_FILE 失败：{exc}") from exc
            if not strip:
                strip = _gen_password()
            validate_password(strip, _username())
        try:
            account_path().unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            raise OSError(f"删除旧账号文件失败：{e}")
        _state["account"] = None
        _state["recovery"] = None
        _loaded = False
        _sessions.clear()
        _recovery_codes.clear()
        # 应急重置会清空账号文件，因此邮箱找回配置也一并失效。
        _write_account(strip, pending=False)
        _remove_password_file()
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


# ---------- 邮箱找回验证码 ----------
_recovery_lock = threading.Lock()
_recovery_codes: dict[str, dict] = {}
_recovery_attempts: dict[str, dict] = {}


def _recovery_gc(now: float) -> None:
    for key, rec in list(_recovery_codes.items()):
        if now >= float(rec.get("expires") or 0):
            _recovery_codes.pop(key, None)
    for key, rec in list(_recovery_attempts.items()):
        if now >= float(rec.get("until") or 0):
            _recovery_attempts.pop(key, None)


def _recovery_resend_allowed_locked(email: str, now: float) -> int:
    rec = _recovery_codes.get(email)
    if not rec:
        return 0
    wait = float(rec.get("resend_after") or 0) - now
    return max(0, int(wait + 0.999))


def recovery_resend_allowed(email: str, now: float | None = None) -> int:
    """返回距可再次发送的秒数；0 表示可发送。"""
    email = str(email or "").strip().lower()
    now = now or time.time()
    with _recovery_lock:
        return _recovery_resend_allowed_locked(email, now)


def _recovery_verify_locked_locked(email: str, now: float) -> int:
    rec = _recovery_attempts.get(email)
    if not rec:
        return 0
    wait = float(rec.get("until") or 0) - now
    return max(0, int(wait + 0.999))


def recovery_verify_locked(email: str, now: float | None = None) -> int:
    email = str(email or "").strip().lower()
    now = now or time.time()
    with _recovery_lock:
        return _recovery_verify_locked_locked(email, now)


def create_recovery_code(email: str, now: float | None = None) -> tuple[str, int]:
    """生成并保存 6 位验证码；返回 (验证码, 距下次可发送秒数)。"""
    email = str(email or "").strip().lower()
    now = now or time.time()
    with _recovery_lock:
        _recovery_gc(now)
        wait = _recovery_resend_allowed_locked(email, now)
        if wait:
            raise ValueError(f"请 {wait} 秒后再试")
        code = f"{secrets.randbelow(1_000_000):06d}"
        _recovery_codes[email] = {
            "code_hash": hashlib.sha256(code.encode("ascii")).hexdigest(),
            "expires": now + RECOVERY_CODE_TTL,
            "resend_after": now + RECOVERY_RESEND_SEC,
            "attempts": 0,
        }
        return code, RECOVERY_RESEND_SEC


def verify_recovery_code(email: str, code: str, now: float | None = None) -> bool:
    email = str(email or "").strip().lower()
    code = re.sub(r"\D", "", str(code or ""))
    now = now or time.time()
    with _recovery_lock:
        _recovery_gc(now)
        locked = _recovery_verify_locked_locked(email, now)
        if locked:
            raise PermissionError(f"验证失败次数过多，请 {locked} 秒后再试")
        rec = _recovery_codes.get(email)
        if not rec:
            return False
        if now >= float(rec.get("expires") or 0):
            _recovery_codes.pop(email, None)
            return False
        expected = hashlib.sha256(code.encode("ascii")).hexdigest()
        if not hmac.compare_digest(expected, str(rec.get("code_hash") or "")):
            rec["attempts"] = int(rec.get("attempts") or 0) + 1
            if rec["attempts"] >= RECOVERY_MAX_ATTEMPTS:
                _recovery_codes.pop(email, None)
                _recovery_attempts[email] = {
                    "until": now + RECOVERY_LOCK_SEC,
                    "count": RECOVERY_MAX_ATTEMPTS,
                }
            return False
        _recovery_codes.pop(email, None)
        _recovery_attempts.pop(email, None)
        return True


def reset_password_by_email(email: str, code: str, new_password: str) -> int:
    """校验邮箱验证码并设置新密码；成功后撤销全部会话。"""
    init()
    email = str(email or "").strip().lower()
    configured = recovery_config() or {}
    if str(configured.get("email") or "").lower() != email:
        raise ValueError("该邮箱未配置找回")
    if not verify_recovery_code(email, code):
        raise ValueError("验证码错误或已过期")
    validate_password(new_password, username())
    _write_account(new_password)
    _remove_password_file()
    return revoke_other_sessions()
