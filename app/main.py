"""yun139-downloader 后端：单进程直连中国移动云盘，不再依赖 OpenList。"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import ipaddress
import os
import platform
import re
import shutil
import smtplib
import ssl
import sys
import tempfile
import time
import zipfile
from contextlib import asynccontextmanager
from email.message import EmailMessage
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__, auth, fnos, logs, preflight, sync_tasks, sysinfo, update
from . import config as cfgmod
from .downloader import Downloader
from .yun139 import Yun139Client, Yun139Error

STATIC_DIR = Path(__file__).parent / "static"
APP_ROOT = Path(__file__).resolve().parent.parent
state: dict = {"dl": None, "cfg": None, "client": None, "sync": None,
               "download_root_fallback": None}
# 启动自检结果，/healthz 直接读它，避免每次探活都写探针文件
PREFLIGHT: dict = {"ok": False, "checks": [], "uid": ""}


# 分享链接有两种形态：
#   旧：https://yun.139.com/w/#/share/<linkID>
#   新：https://yun.139.com/shareweb/#/w/i/<linkID>（2026 年起分享页改用 shareweb）
LINK_RE = re.compile(r"(?:/share/|/w/i/)([A-Za-z0-9_\-]{1,})")
# 提取码可以写在输入框，也可以拼在链接里：?pwd=abcd / &password=abcd
PWD_RE = re.compile(r"[?&#](?:pwd|password|passwd)=([A-Za-z0-9]{1,16})")


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = cfgmod.load()
    cfg["_data_dir"] = str(cfgmod.DATA_DIR)
    # 日志落盘：重启后仍能在「日志与诊断」里回看最近事件
    logs.init(cfgmod.DATA_DIR / "app.log")
    # 先自检目录与权限：非 root 运行 + 卷属主不对是最常见的部署故障
    # 下载目录可能指向一个已经消失的授权目录（用户在应用设置里撤销了授权）：
    # 先按当前挂载点校正，再跑自检，免得每次重启都报「目录不存在」
    mounts = preflight.list_mounts()
    root, replaced = preflight.pick_download_root(cfg["download_root"], mounts)
    if replaced:
        cfg["download_root"] = root
        cfgmod.save(cfg)
        logs.add("warn", "下载目录不可用，已自动回退",
                 f"{replaced} 不在容器里（授权可能被撤销），已改用 {root}；可在「设置 → 下载目录」重新选")
        print(f"[启动] 下载目录 {replaced} 不可用，已回退到 {root}", file=sys.stderr, flush=True)
    state["download_root_fallback"] = {"from": replaced, "to": root} if replaced else None

    report = preflight.run(cfgmod.DATA_DIR, Path(cfg["download_root"]), APP_ROOT)
    PREFLIGHT.clear()
    PREFLIGHT.update(report)
    msg = preflight.format_report(report)
    if msg:
        print(msg, file=sys.stderr, flush=True)
    if not report["ok"]:
        # v1.0.0 曾在自检不过时 os._exit(2)：属主不一致会导致容器无限重启，
        # 用户只看到「反复重启」看不到原因。现在降级启动——服务起来，诊断写进日志
        # 并显示在面板上；人能看见问题才修得了。需要旧行为时设 STRICT_PREFLIGHT=1。
        fatal = [c for c in report["checks"] if not c["ok"] and c["level"] == preflight.FATAL]
        reason = "；".join(f'{c.get("name", "")}：{c.get("detail", "")}'.strip("：") for c in fatal) or "请查看「日志与诊断」"
        print(f"[启动] 自检未通过：{reason}\n"
              "[启动] 已降级启动（数据目录不可写时设置无法保存）。修正目录属主后重启即可；"
              "如需保持旧行为，设置 STRICT_PREFLIGHT=1。", file=sys.stderr, flush=True)
        logs.add("error", "启动自检未通过", f"{reason}（已降级启动）")
        if (os.environ.get("STRICT_PREFLIGHT") or "").strip() in ("1", "true", "yes"):
            print(f"[启动] yun139-downloader v{__version__} 自检未通过，进程退出（STRICT_PREFLIGHT=1）。",
                  file=sys.stderr, flush=True)
            sys.stderr.flush()
            os._exit(2)
    # 面板一律要求账号密码登录（没有「关闭验证」的开关）
    if (os.environ.get("PANEL_RESET_PASSWORD") or "").strip().lower() in ("1", "true", "yes"):
        # 忘记密码时的应急开关：设一次、启动一次即重置，重置后请把变量去掉
        reset_pw = auth.reset_account()
        logs.add("warn", "面板密码已按 PANEL_RESET_PASSWORD 重置",
                 "重置开关生效一次；请记下新密码后移除该环境变量，避免每次重启都重置。")
        print(f"[启动] 已按 PANEL_RESET_PASSWORD 重置面板密码：{reset_pw}\n"
              "[启动] 请立即登录并修改密码，随后移除 PANEL_RESET_PASSWORD。",
              flush=True)
    # 应用设置里的「忘记密码时重置面板密码」开关（wizard 的 switch，值即环境变量）。
    # 只在开关从「关」变到「开」的那一次生效：把账号置为待设置，网页上重新设一次即可。
    _switch = (os.environ.get("wizard_reset_panel_password") or "").strip().lower()
    _marker = cfgmod.DATA_DIR / ".panel-reset-switch"
    try:
        _seen = _marker.read_text("utf-8").strip() if _marker.exists() else ""
    except OSError:
        _seen = ""
    if _switch in ("1", "true", "yes", "on"):
        if _switch != _seen:
            auth.force_setup("应用设置里的重置开关已打开")
            logs.add("warn", "面板密码已按应用设置里的开关重置",
                     "打开面板会引导重新设置密码；设置完成后把重置开关关掉即可。")
            print("[启动] 已按「忘记密码时重置面板密码」开关把账号置为待设置；"
                  "打开面板重新设置密码后，请把这个开关关掉。", flush=True)
        try:
            _marker.write_text(_switch, "utf-8")
        except OSError as e:
            print(f"[启动] 记录重置开关状态失败：{e}", file=sys.stderr, flush=True)
    elif _seen:
        try:
            _marker.write_text("", "utf-8")
        except OSError:
            pass
    auth.init()
    new_password = auth.fresh_password()
    if new_password:
        logs.add("warn", "面板密码已初始化",
                 f"账号 {auth.username()}，密码来自 PANEL_PASSWORD 或应急重置；请登录后修改。")
        print(f"[启动] 面板账号 {auth.username()}，当前密码：{new_password}\n"
              "[启动] 请立即登录并修改密码。", flush=True)
    if auth.setup_pending():
        logs.add("warn", "等待首次设置面板密码",
                 "账号尚未设置密码；打开面板后按引导设置。未完成设置前，业务接口不会开放。")
        print("[启动] 面板尚未设置密码，请打开网页完成首次设置。", flush=True)
    elif not auth.enabled():
        logs.add("error", "面板账号未就绪",
                 "账号文件写入失败（数据目录不可写？），面板将拒绝所有接口访问。")
        print("[启动] 错误：面板账号文件不可用，接口会被拒绝；请检查数据目录权限。",
              file=sys.stderr, flush=True)
    else:
        logs.add("info", "面板登录已启用", f"账号 {auth.username()}，账号文件 {auth.account_path()}")
    print(f"[启动] yun139-downloader v{__version__} 就绪：数据目录={cfgmod.DATA_DIR}，"
          f"下载目录={cfg['download_root']}，进程={report['uid']}，"
          f"面板登录={'已启用（' + auth.username() + '）' if auth.enabled() else '未启用'}", flush=True)
    logs.add("success", "服务启动完成",
             f"v{__version__}，下载目录 {cfg['download_root']}，"
             f"并发 {cfg['max_tasks']}，线程 {cfg['threads']}，进程 {report['uid']}")
    logs.add("info", "系统环境识别", sysinfo.describe())
    state["cfg"] = cfg
    state["client"] = _make_client(cfg)
    state["dl"] = Downloader(cfg, resolver=state["client"].resolve_link)
    state["dl"].pump()
    state["sync"] = sync_tasks.SyncManager(cfg, lambda: state["client"], state["dl"])
    await state["sync"].start()
    yield
    await state["sync"].stop()
    await state["dl"].shutdown()
    await state["client"].close()


app = FastAPI(title="移动云下载器", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# 允许被哪些页面用 iframe 嵌入：默认只允许同源。
# 飞牛应用包需要在 fnOS 桌面（不同源）里嵌入，由 compose 通过该变量放开到 NAS 域名；
# 未设置时仍然发送 X-Frame-Options: DENY，避免公网被任意站点套框。
FRAME_ANCESTORS = os.environ.get("PANEL_FRAME_ANCESTORS", "").strip()
# 无需登录即可访问的接口：登录页要拿版本号、判断登录状态、提交账号密码
PUBLIC_API = {
    "/api/version", "/api/session", "/api/setup", "/api/login", "/api/reset-help",
    "/api/recovery/start", "/api/recovery/verify",
}


def _client_ip(request: Request) -> str:
    """反代（frp/nginx）后面要认 X-Forwarded-For 的第一跳，否则永远只看到 127.0.0.1。"""
    xff = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if xff:
        return xff
    return request.client.host if request.client else ""


def _is_lan(ip: str) -> bool:
    """判断是否内网来源。解析不出来的（例如测试客户端的 "testclient"）按内网处理，
    宁可放过也不要把面板锁死在自己机器外面。"""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return True
    return addr.is_private or addr.is_loopback or addr.is_link_local


# 带会话 cookie 的写请求必须是 JSON：跨站表单提交（text/plain、form-data）拿不到这个头，
# 配合 SameSite=Lax 一起挡 CSRF。GET 不受影响。
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api") and path not in PUBLIC_API:
        if not auth.enabled():
            # 账号文件不可用（数据目录不可写）：拒绝，别让面板裸奔
            logs.add("warn", "接口被拒绝：面板账号未就绪", f"来源 {_client_ip(request)}")
            return JSONResponse(
                {"detail": "面板账号文件不可用（数据目录不可写？），请查看应用日志",
                 "code": "account_unavailable"},
                status_code=401)
        sid = request.cookies.get(auth.SESSION_COOKIE) or ""
        if not auth.session_valid(sid):
            return JSONResponse({"detail": "请先登录", "code": "login_required"}, status_code=401)
        if request.method not in SAFE_METHODS:
            # 带 body 的写请求必须是 JSON（跨站表单拿不到这个头）
            clen = (request.headers.get("content-length") or "").strip()
            has_body = clen not in ("", "0") or bool(request.headers.get("transfer-encoding"))
            ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
            if has_body and ctype != "application/json":
                return JSONResponse({"detail": "请求格式不对（需要 JSON）", "code": "bad_content_type"},
                                    status_code=415)
            # 浏览器带 Origin 时必须是本站（反代下按 Host 比对）
            origin = (request.headers.get("origin") or "").strip()
            host = (request.headers.get("host") or "").strip()
            if origin and host and origin.split("://")[-1].split("/")[0] != host:
                logs.add("warn", "跨站写请求被拒绝", f"来源 {_client_ip(request)} origin={origin}")
                return JSONResponse({"detail": "跨站请求被拒绝", "code": "cross_site"},
                                    status_code=403)
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    if path.startswith("/api"):
        # 接口响应可能是配置/日志/任务，别让浏览器或中间层缓存下来
        resp.headers.setdefault("Cache-Control", "no-store")
    scheme = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower() \
        or request.url.scheme
    if scheme == "https":
        # 反代成 HTTPS 时加 HSTS，避免降级回明文
        resp.headers.setdefault("Strict-Transport-Security", "max-age=15552000")
    if not FRAME_ANCESTORS:
        resp.headers.setdefault("X-Frame-Options", "DENY")
    # 面板页面使用内联 style 与 onclick，script/style 需保留 unsafe-inline；
    # 其余资源全部收敛到本站，避免公网反代下被注入外部脚本
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; connect-src 'self'; "
        "frame-ancestors " + (FRAME_ANCESTORS or "'none'") + "; "
        "base-uri 'none'; form-action 'self'")
    return resp


# 飞牛统一网关：网关会把 /app/{appname} 开头的请求转发到应用自己的 Socket，
# 应用只需要在内部路由上再服务一份同样的页面，所以这里先把前缀剥掉，再交给
# 鉴权与路由处理。前缀按官方要求「版本之间保持稳定」，不要随意改。
GATEWAY_PREFIX = (os.environ.get("FNOS_GATEWAY_PREFIX") or "/app/yun139-downloader").rstrip("/")


class GatewayPrefix:
    """剥掉统一网关前缀，并保证页面始终带尾斜杠（页面里用的是相对路径）。"""

    def __init__(self, app, prefix: str):
        self.app = app
        self.prefix = prefix

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and self.prefix:
            path = scope.get("path") or ""
            if path == self.prefix:
                # 不带尾斜杠时相对路径会解析到 /app/ 下，先跳到带斜杠的地址
                qs = (scope.get("query_string") or b"").decode()
                target = self.prefix + "/" + (f"?{qs}" if qs else "")
                await RedirectResponse(target, status_code=307)(scope, receive, send)
                return
            if path.startswith(self.prefix + "/"):
                rest = path[len(self.prefix):]
                scope = dict(scope)
                scope["path"] = rest
                scope["raw_path"] = rest.encode()
                scope["fnos_gateway"] = True
        await self.app(scope, receive, send)


# 必须最后注册：后注册的中间件在最外层，鉴权中间件才能看到剥完前缀的路径
app.add_middleware(GatewayPrefix, prefix=GATEWAY_PREFIX)


def _bind_saver(client: Yun139Client, cfg: dict) -> Yun139Client:
    """把续期回调绑到“完整配置”上，避免用临时配置回写导致 config.json 被重置。"""
    def on_auth(auth: str):
        cfg["authorization"] = auth
        try:
            cfgmod.save(cfg)
        except Exception:  # noqa: BLE001,S110
            pass

    client.save_cb = on_auth
    return client


def _make_client(cfg: dict) -> Yun139Client:
    return _bind_saver(Yun139Client(cfg), cfg)


def dl() -> Downloader:
    return state["dl"]


def syncer() -> sync_tasks.SyncManager:
    return state["sync"]


def cfg() -> dict:
    return state["cfg"]


def _mask_user(value: str) -> str:
    """手机号/账号出口一律脱敏：前 3 位 + **** + 后 4 位。"""
    v = (value or "").strip()
    return v[:3] + "****" + v[-4:] if len(v) >= 8 else v


def enc_share(link: str, password: str, node: str) -> str:
    payload = json.dumps({"kind": "share", "link": link, "pass": password, "co": node},
                         ensure_ascii=False).encode()
    return "s:" + base64.urlsafe_b64encode(payload).decode().rstrip("=")


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/healthz")
async def healthz(strict: int = 0):
    """探活：默认只看进程是否还活着（liveness）。

    v1.0.0 里自检不过就返回 503，容器被标成 unhealthy，平台上看着像「应用崩了」，
    但实际服务是好的、只是目录权限不对——那属于要修的环境问题，不该让编排层反复判死。
    需要严格模式时用 /healthz?strict=1，自检不过会返回 503。
    """
    fatal_ok = all(c["ok"] for c in PREFLIGHT.get("checks", []) if c["level"] == preflight.FATAL)
    ok = bool(PREFLIGHT.get("ok")) and fatal_ok
    body = {
        "ok": ok,
        "version": __version__,
        "uid": PREFLIGHT.get("uid", ""),
        "checks": [{"name": c["name"], "ok": c["ok"], "level": c["level"],
                    "detail": c["detail"]} for c in PREFLIGHT.get("checks", [])],
    }
    return JSONResponse(body, status_code=200 if (ok or not strict) else 503)


@app.get("/api/version")
async def version():
    nas = sysinfo.summary()
    return {"version": __version__, "python": platform.python_version(),
            "platform": platform.system().lower() + "/" + platform.machine(),
            "uid": PREFLIGHT.get("uid", ""),
            "nas": {"id": nas["id"], "name": nas["name"], "version": nas["version"],
                    "label": nas["label"], "container": nas["container"]},
            "preflight_ok": bool(PREFLIGHT.get("ok"))}


# ---------- 面板登录 ----------
def _session_cookie_kwargs(request: Request, max_age: int) -> dict:
    """反代到公网时（HTTPS）要加 Secure，否则浏览器可能拒收或明文传输。"""
    fwd = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    secure = fwd == "https" or request.url.scheme == "https"
    return {"httponly": True, "samesite": "lax", "path": "/",
            "max_age": max_age, "secure": secure}


@app.get("/api/session")
async def session_state(request: Request):
    """登录页用它判断要不要显示账号密码框。"""
    sid = request.cookies.get(auth.SESSION_COOKIE) or ""
    ok = auth.session_valid(sid)
    setup_pending = auth.setup_pending()
    return {"authenticated": ok, "username": auth.username() if ok else "",
            "account_ready": auth.enabled(), "version": __version__,
            "recovery": auth.recovery_public(),
            "setup_pending": setup_pending,
            # 兼容旧前端字段：1.2.5 起不再生成明文密码文件。
            "initial_password_pending": setup_pending}


@app.get("/api/reset-help")
async def reset_help():
    """忘记密码时该怎么做：给登录页展示，只说明操作，不提供任何绕过入口、也不暴露安装路径。"""
    recovery = auth.recovery_public()
    steps = [
        "打开「应用中心 → 139 下载器 → 设置」，把「忘记密码时重置面板密码」开关打开并保存，"
        "应用会重启并把账号置为待设置；再打开面板就按页面引导重新设置密码，设完记得把开关关掉。",
        "也可以打开飞牛「文件管理」，进入应用数据目录 data（应用中心 → 139 下载器 → 应用文件，"
        "里面的 panel_account.json 就是账号文件）。",
        "删除 panel_account.json，然后在应用中心把 139 下载器「重启」。",
        "重启后打开面板，按页面引导重新设置密码；不会再生成 panel_password.txt。",
        "若已配置邮箱找回，可直接使用「忘记密码」接收验证码，无需操作 NAS 文件。",
    ]
    return {
        "username": auth.username(),
        "recovery_enabled": recovery.get("enabled"),
        "recovery_email": recovery.get("email_masked"),
        "steps": steps,
        "note": "未配置邮箱找回时，重置必须能操作 NAS 上的文件或应用设置（等同于管理员权限），面板本身不提供无验证的找回入口。",
    }


def _send_recovery_email(email: str, code: str) -> None:
    recovery = auth.recovery_config() or {}
    smtp = recovery.get("smtp") or {}
    host = str(smtp.get("host") or "")
    port = int(smtp.get("port") or 0)
    username = str(smtp.get("username") or "")
    password = str(smtp.get("password") or "")
    sender = str(smtp.get("sender") or username)
    msg = EmailMessage()
    msg["Subject"] = "139 下载器面板密码找回验证码"
    msg["From"] = sender
    msg["To"] = email
    msg.set_content(
        "你正在重置 139 下载器面板密码。\n\n"
        f"验证码：{code}\n"
        f"有效期：{auth.RECOVERY_CODE_TTL // 60} 分钟。\n\n"
        "如果不是你本人操作，请忽略本邮件，密码不会被修改。"
    )
    context = ssl.create_default_context()
    if bool(smtp.get("ssl", True)):
        with smtplib.SMTP_SSL(host, port, timeout=15, context=context) as server:
            server.login(username, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=15) as server:
            if bool(smtp.get("starttls", False)):
                server.starttls(context=context)
            server.login(username, password)
            server.send_message(msg)


@app.post("/api/recovery/start")
async def recovery_start(request: Request, payload: dict = Body(...)):  # noqa: B008
    """未登录发起邮箱验证码。只允许已配置的找回邮箱，不回显完整邮箱。"""
    ip = _client_ip(request)
    wait = auth.client_cooldown(ip)
    if wait:
        raise HTTPException(429, f"操作过于频繁，请 {wait} 秒后再试",
                            headers={"Retry-After": str(int(wait))})
    email = str(payload.get("email") or "").strip().lower()
    recovery = auth.recovery_config()
    if not recovery:
        raise HTTPException(400, "尚未配置邮箱找回，请使用 NAS 文件重置")
    if str(recovery.get("email") or "").lower() != email:
        # 不暴露邮箱是否存在；统一返回相同提示，避免枚举。
        raise HTTPException(400, "邮箱与已配置的找回邮箱不一致")
    try:
        code, resend = auth.create_recovery_code(email)
    except ValueError as e:
        raise HTTPException(429, str(e), headers={"Retry-After": "60"})
    try:
        send_recovery_email = globals()["_send_recovery_email"]
        await asyncio.to_thread(send_recovery_email, email, code)
    except Exception as e:  # noqa: BLE001
        logs.add("error", "找回验证码邮件发送失败", f"来源 {ip}：{e}")
        raise HTTPException(502, f"邮件发送失败，请检查 SMTP 配置：{type(e).__name__}")
    logs.add("info", "已发送密码找回验证码", f"邮箱 {auth.mask_email(email)}，来源 {ip}")
    return {"ok": True, "email_masked": auth.mask_email(email), "resend_after": resend}


@app.post("/api/recovery/verify")
async def recovery_verify(request: Request, payload: dict = Body(...)):  # noqa: B008
    """校验验证码并设置新密码；成功后撤销全部会话。"""
    ip = _client_ip(request)
    wait = auth.client_cooldown(ip)
    if wait:
        raise HTTPException(429, f"操作过于频繁，请 {wait} 秒后再试",
                            headers={"Retry-After": str(int(wait))})
    email = str(payload.get("email") or "").strip().lower()
    code = str(payload.get("code") or "").strip()
    new_password = str(payload.get("new_password") or "")
    confirm = str(payload.get("confirm_password") or new_password)
    if new_password != confirm:
        raise HTTPException(400, "两次输入的新密码不一致")
    try:
        kicked = auth.reset_password_by_email(email, code, new_password)
    except PermissionError as e:
        raise HTTPException(429, str(e), headers={"Retry-After": "900"})
    except ValueError as e:
        raise HTTPException(400, str(e))
    except OSError as e:
        raise HTTPException(500, f"账号文件写入失败：{e.strerror or e}")
    logs.add("success", "通过邮箱验证码重置面板密码",
             f"邮箱 {auth.mask_email(email)}，来源 {ip}，撤销会话 {kicked} 个")
    return {"ok": True, "kicked": kicked}


@app.post("/api/setup")
async def panel_setup(request: Request, payload: dict = Body(...)):  # noqa: B008
    """首次使用：在未设置密码时创建面板密码并直接建立会话。"""
    ip = _client_ip(request)
    if not auth.setup_pending():
        raise HTTPException(409, "面板密码已经设置")
    password = str(payload.get("password") or "")
    confirm = str(payload.get("confirm_password") or password)
    if password != confirm:
        raise HTTPException(400, "两次输入的密码不一致")
    try:
        auth.complete_setup(password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except OSError as e:
        raise HTTPException(500, f"账号文件写入失败：{e.strerror or e}")
    sid = auth.create_session(ip, request.headers.get("user-agent") or "")
    logs.add("success", "首次面板密码设置完成", f"账号 {auth.username()}，来源 {ip}")
    resp = JSONResponse({"ok": True, "username": auth.username()})
    resp.set_cookie(auth.SESSION_COOKIE, sid,
                    **_session_cookie_kwargs(request, auth.SESSION_ABS_SEC))
    return resp


@app.post("/api/login")
async def panel_login(request: Request, payload: dict = Body(...)):  # noqa: B008
    ip = _client_ip(request)
    user = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")
    if auth.setup_pending():
        raise HTTPException(409, "请先完成首次密码设置")
    if not auth.enabled():
        raise HTTPException(503, "面板账号文件不可用，请检查数据目录权限后重启应用")
    wait = auth.client_cooldown(ip)
    if wait:
        raise HTTPException(429, f"密码错误次数过多，请 {wait} 秒后再试",
                            headers={"Retry-After": str(int(wait))})
    if not auth.verify(user, password):
        locked = auth.note_failure(ip)
        logs.add("warn", "面板登录失败",
                 f"账号 {user or '（空）'}，来源 {ip}" + ("，已暂停该来源 60 秒" if locked else ""))
        raise HTTPException(401, "账号或密码不正确")
    auth.note_success(ip)
    old = request.cookies.get(auth.SESSION_COOKIE) or ""
    auth.revoke_session(old)
    sid = auth.create_session(ip, request.headers.get("user-agent") or "")
    logs.add("success", "面板登录成功", f"账号 {auth.username()}，来源 {ip}")
    resp = JSONResponse({"ok": True, "username": auth.username()})
    # cookie 按最长有效期下发；「30 分钟无操作失效」由服务端会话表判定
    resp.set_cookie(auth.SESSION_COOKIE, sid, **_session_cookie_kwargs(request, auth.SESSION_ABS_SEC))
    return resp


@app.post("/api/logout")
async def panel_logout(request: Request):
    sid = request.cookies.get(auth.SESSION_COOKIE) or ""
    auth.revoke_session(sid)
    logs.add("info", "面板已退出登录", f"来源 {_client_ip(request)}")
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.SESSION_COOKIE, path="/")
    return resp


@app.post("/api/panel-password")
async def change_panel_password(request: Request, payload: dict = Body(...)):  # noqa: B008
    """改密码：要已登录，并且必须填对当前密码。改完把其它设备踢下线。"""
    old = str(payload.get("old_password") or "")
    new = str(payload.get("new_password") or "").strip()
    confirm = str(payload.get("confirm_password") or new)
    if not auth.verify(auth.username(), old):
        raise HTTPException(403, "当前密码不正确")
    if not (auth.MIN_LEN <= len(new) <= auth.MAX_LEN):
        raise HTTPException(400, f"新密码长度需要 {auth.MIN_LEN}–{auth.MAX_LEN} 位")
    if new != confirm:
        raise HTTPException(400, "两次输入的新密码不一致")
    if new == old:
        raise HTTPException(400, "新密码不能和当前密码相同")
    try:
        auth.set_password(new)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except OSError as e:
        raise HTTPException(500, f"账号文件写入失败：{e.strerror or e}")
    kicked = auth.revoke_other_sessions(keep=request.cookies.get(auth.SESSION_COOKIE) or "")
    logs.add("success", "面板密码已修改",
             f"账号 {auth.username()}，已让其它 {kicked} 个登录会话失效")
    return {"ok": True, "kicked": kicked, "username": auth.username()}


@app.get("/api/recovery")
async def get_recovery():
    """登录后读取邮箱找回配置；授权码只返回是否已设置。"""
    return auth.recovery_public()


@app.put("/api/recovery")
async def save_recovery(request: Request, payload: dict = Body(...)):  # noqa: B008
    """登录后保存 SMTP 与找回邮箱。授权码留空表示沿用原授权码。"""
    email = str(payload.get("email") or "").strip()
    smtp = payload.get("smtp") if isinstance(payload.get("smtp"), dict) else {}
    password = str(payload.get("password") or "")
    try:
        data = auth.save_recovery(email, smtp, password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except OSError as e:
        raise HTTPException(500, f"账号文件写入失败：{e.strerror or e}")
    logs.add("success", "已保存邮箱找回配置", f"邮箱 {auth.mask_email(email)}")
    return {"ok": True, "recovery": data}


@app.delete("/api/recovery")
async def delete_recovery():
    auth.clear_recovery()
    logs.add("info", "已关闭邮箱找回")
    return {"ok": True, "recovery": auth.recovery_public()}


# ---------- 版本检查 ----------
@app.get("/api/update")
async def check_update(force: bool = False):
    """只读查一次最新版本；force=1 跳过 30 分钟缓存。"""
    info = update.status(force=force)
    if info["has_update"]:
        logs.add("info", f"发现新版本 {info['latest']}",
                 f"当前 {info['current']}，更新方式见面板「检查更新」")
    return info


# ---------- 日志与诊断 ----------
@app.get("/api/logs")
async def get_logs(limit: int = 500, q: str = "", level: str = ""):
    return logs.snapshot(limit=limit, query=q, level=level)


@app.delete("/api/logs")
async def clear_logs():
    logs.clear()
    logs.add("info", "日志已清空", "由面板操作")
    return {"ok": True}


@app.get("/api/diagnostics.zip")
async def download_diagnostics():
    c = dict(cfg())
    safe_cfg = {k: v for k, v in c.items() if k not in ("_data_dir", "recent_shares")}
    safe_cfg["authorization"] = "已配置" if c.get("authorization") else ""
    safe_cfg["mail_cookies"] = "已配置" if c.get("mail_cookies") else ""
    runtime = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "version": __version__,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "uid": PREFLIGHT.get("uid", ""),
        "data_dir": str(cfgmod.DATA_DIR),
        "panel_login_enabled": auth.enabled(),
        "panel_username": auth.username(),
        "panel_sessions": auth.session_count(),
        "preflight_ok": bool(PREFLIGHT.get("ok")),
        "fnos": fnos.platform_config() if fnos.available() else {},
        "nas": sysinfo.summary(),
        "sync_tasks": len(syncer().list_views()),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("runtime.json", json.dumps(runtime, ensure_ascii=False, indent=2))
        z.writestr("config.redacted.json", json.dumps(safe_cfg, ensure_ascii=False, indent=2))
        z.writestr("preflight.json", json.dumps(PREFLIGHT, ensure_ascii=False, indent=2))
        z.writestr("tasks.json", json.dumps(dl().list_views(), ensure_ascii=False, indent=2))
        z.writestr("syncs.json", json.dumps(syncer().list_views(), ensure_ascii=False, indent=2))
        z.writestr("logs.json", json.dumps(logs.snapshot(500)["items"], ensure_ascii=False, indent=2))
    filename = f"yun139-diagnostics-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    logs.add("info", "已生成诊断包", f"{filename}，包含运行信息、脱敏配置、任务与日志")
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# ---------- 配置 ----------
@app.get("/api/config")
async def get_config():
    c = dict(cfg())
    c.pop("_data_dir", None)
    c.pop("recent_shares", None)  # 分享记录单独走 /api/shares，不在这里回传
    c["authorization_set"] = bool(c.get("authorization"))
    c["mail_cookies_set"] = bool(c.get("mail_cookies"))
    c["authorization"] = ""
    c["mail_cookies"] = ""
    c["panel_username"] = auth.username()
    tz = time.strftime("%Z") or ""
    # 没设 TZ 时 glibc 会返回 "+08" 这种，前端只保留偏移量就够了
    c["timezone"] = "" if tz[:1] in "+-0123456789" else tz
    off = -time.timezone if not time.localtime().tm_isdst else -time.altzone
    hh, mm = divmod(abs(off) // 60, 60)
    c["timezone_offset"] = f"UTC{'+' if off >= 0 else '-'}{hh:02d}:{mm:02d}"
    c["panel_sessions"] = auth.session_count()
    return c


@app.get("/api/mounts")
async def api_mounts():
    """容器内真实可选的目录，供面板下拉——避免把宿主路径填进容器。"""
    return {"mounts": preflight.list_mounts(),
            "storage": preflight.storage_health(),
            "uid": f"{os.getuid()}:{os.getgid()}",
            "note": "列出容器内可写的挂载点，以及在应用设置里授权过的目录"}


@app.get("/api/storage")
async def api_storage():
    """下载落点体检：面板点「重新检测」调这个，走一次真实写探针。"""
    return preflight.storage_health()


@app.post("/api/config")
async def set_config(payload: dict = Body(...)):  # noqa: B008
    # 先改副本再统一写回：直接在 cfg() 上改会让「校验失败」的非法值留在内存里，
    # 影响正在跑的下载器（真实踩过：一次 400 之后 download_root 变成下载不进去的路径）。
    c = dict(cfg())
    if payload.get("download_root"):
        c["download_root"] = str(payload["download_root"]).strip()
    for key, cap in (("max_tasks", 8), ("threads", 32)):
        if payload.get(key) not in (None, ""):
            try:
                c[key] = max(1, min(cap, int(payload[key])))
            except (TypeError, ValueError):
                raise HTTPException(400, f"{key} 必须是数字")
    for key, cap in (("reserve_gb", 100000), ("retry_count", 20),
                     ("retry_interval", 3600), ("max_history", 5000)):
        if payload.get(key) not in (None, ""):
            try:
                c[key] = max(0, min(cap, int(payload[key])))
            except (TypeError, ValueError):
                raise HTTPException(400, f"{key} 必须是数字")
    if payload.get("sync_interval_min") not in (None, ""):
        try:
            c["sync_interval_min"] = max(5, min(10080, int(payload["sync_interval_min"])))
        except (TypeError, ValueError):
            raise HTTPException(400, "sync_interval_min 必须是数字")
    if payload.get("sync_max_per_run") not in (None, ""):
        try:
            c["sync_max_per_run"] = max(1, min(500, int(payload["sync_max_per_run"])))
        except (TypeError, ValueError):
            raise HTTPException(400, "sync_max_per_run 必须是数字")
    if payload.get("sync_local_dir") not in (None, ""):
        c["sync_local_dir"] = sync_tasks.normalize_local_dir(payload["sync_local_dir"])
    if payload.get("speed_limit_mbps") not in (None, ""):
        try:
            c["speed_limit_mbps"] = max(0.0, min(10000.0, float(payload["speed_limit_mbps"])))
        except (TypeError, ValueError):
            raise HTTPException(400, "speed_limit_mbps 必须是数字")
    if payload.get("name_conflict") not in (None, ""):
        value = str(payload["name_conflict"])
        if value not in ("rename", "overwrite", "skip"):
            raise HTTPException(400, "name_conflict 只能是 rename / overwrite / skip")
        c["name_conflict"] = value
    if "notify_browser" in payload:
        c["notify_browser"] = bool(payload["notify_browser"])
    if "auto_start" in payload:
        c["auto_start"] = bool(payload["auto_start"])
    # 先确认新目录真的可写再落盘，防止把不可写路径写进 config.json，重启即告警。
    # 注意：这里绝不隐式 mkdir——容器里没挂载的宿主路径（如 /vol3/...）不存在，
    # mkdir 只会得到 EACCES，把「没挂载」误报成「没权限」。
    root = Path(c["download_root"])
    if not root.is_absolute():
        raise HTTPException(400, f"下载目录要填容器内的绝对路径，例如 /downloads，当前是 {root}")
    if not root.exists():
        writable = "、".join(m["path"] for m in preflight.list_mounts() if m["writable"])
        raise HTTPException(
            400,
            f"容器内不存在该路径：{root}。当前可写挂载点：{writable or '（无）'}。"
            "宿主路径（如 /vol3/...）不会自动出现在容器里，要先把目录挂进来再选；"
            "挂载点下的子目录也可以，但需要先建好",
        )
    if not root.is_dir():
        raise HTTPException(400, f"{root} 不是目录")
    try:
        fd, probe_path = tempfile.mkstemp(prefix=".write-test-", dir=str(root))
        os.close(fd)
        os.unlink(probe_path)
    except PermissionError:
        raise HTTPException(
            400,
            f"无权写入 {root}（属主 {preflight.owner_of(root)}，当前进程 "
            f"uid={os.getuid()} gid={os.getgid()}）。改 compose 的 PUID/PGID，"
            "或在宿主上把目录 chown 给这个 uid 再重试",
        )
    except OSError as e:
        raise HTTPException(
            400,
            f"目录存在但写入失败：{e.strerror or e}（属主 {preflight.owner_of(root)}）",
        )
    cfgmod.save(c)
    # 就地写回原 dict：SyncManager / Downloader 都持有这个对象，整体替换会让它们看不到新值
    live = cfg()
    live.clear()
    live.update(c)
    dl().cfg = live
    logs.add("info", "设置已更新",
             f"目录 {c['download_root']}，并发 {c['max_tasks']}，线程 {c['threads']}，"
             f"同名 {c['name_conflict']}，预留 {c['reserve_gb']}GB，"
             f"限速 {c['speed_limit_mbps'] or '不限'}MB/s，"
             f"同步默认 {c['sync_interval_min']} 分钟/次、单次 {c['sync_max_per_run']} 个")
    checks = PREFLIGHT.setdefault("checks", [])
    for i, item in enumerate(checks):
        if item["name"] == "下载目录":
            checks[i] = preflight.probe_writable(root, "下载目录", preflight.WARN)
    return {"ok": True}


@app.post("/api/yun139-setup")
async def setup(payload: dict = Body(...)):  # noqa: B008
    """两种登录：粘贴授权串，或用邮箱 Cookie + 手机号快速登录。"""
    c = cfg()
    mode = payload.get("mode") or ("authorization" if payload.get("authorization") else "cookies")
    # 面板留空表示沿用已保存的凭据，避免每次改下载设置都要重新抓一遍
    tmp_cfg = {
        "authorization": str(payload.get("authorization") or "").strip()
        or (c.get("authorization") or ""),
        "mail_cookies": Yun139Client.normalize_mail_cookies(
            str(payload.get("mail_cookies") or "")) or (c.get("mail_cookies") or ""),
        "username": str(payload.get("username") or "").strip()
        or (c.get("username") or ""),
    }
    # 用临时凭据做验证，但续期回调写回完整配置 c，不能写 tmp_cfg
    client = _bind_saver(Yun139Client(tmp_cfg), c)
    try:
        if mode == "cookies":
            if not tmp_cfg["mail_cookies"] or not tmp_cfg["username"]:
                raise Yun139Error("邮箱 Cookie 和手机号都要填")
            await client.fast_login()
        if not client.authorization:
            raise Yun139Error("没有可用的授权串")
        await client.ensure_ready()
        items = await client.list_personal("root")
    except Yun139Error as e:
        await client.close()
        logs.add("warn", "账号登录失败", str(e))
        return JSONResponse({"ok": False, "message": str(e)}, status_code=400)

    c["authorization"] = client.authorization
    c["mail_cookies"] = tmp_cfg["mail_cookies"]
    c["username"] = tmp_cfg["username"]
    cfgmod.save(c)

    logs.add("success", "账号登录成功", f"账号 {client.account or '未知'}，根目录 {len(items)} 项")
    old = state.get("client")
    state["client"] = client
    dl().resolver = client.resolve_link
    if old is not None and old is not client:
        try:
            await old.close()
        except Exception:  # noqa: BLE001,S110
            pass
    return {"ok": True, "account": client.account, "root_items": len(items)}


@app.get("/api/status")
async def status(fallback: int = 0):
    c = cfg()
    # 回退提示只在面板主动问（?fallback=1）时给一次，之后清空：
    # 否则页面轮询/重开设置都会重复弹「原下载目录不可用」。
    fb = None
    if fallback:
        fb = state.get("download_root_fallback")
        state["download_root_fallback"] = None
    info = {"download_root": c["download_root"], "max_tasks": c["max_tasks"],
            "threads": c["threads"], "ready": False, "account": "",
            "username": _mask_user(c.get("username") or ""),
            "download_root_fallback": fb}
    client = state["client"]
    try:
        await client.ensure_ready()
        info["ready"] = True
        acct = client.account
        info["account"] = acct[:3] + "****" + acct[-4:] if len(acct) >= 7 else acct
    except Exception as e:  # noqa: BLE001
        info["error"] = str(e)
    try:
        du = shutil.disk_usage(c["download_root"])
        info["disk"] = {"total": du.total, "used": du.used, "free": du.free}
    except OSError:
        info["disk"] = None
    return info


@app.get("/api/account")
async def account():
    """账号卡片数据：脱敏手机号、授权到期、下载盘空间。

    139 云的容量/VIP 需要额外的用户域接口（userDomainId 只在 Cookie 登录里才有），
    授权串登录拿不到，所以这里只给本机下载盘，不回传凭据本身。
    """
    c = cfg()
    client = state["client"]
    acct = ""
    ready = False
    err = ""
    try:
        await client.ensure_ready()
        ready = True
        acct = client.account
    except Exception as e:  # noqa: BLE001
        err = str(e)
    masked = acct[:3] + "****" + acct[-4:] if len(acct) >= 7 else acct
    expiry = int(getattr(client, "_expiry_ms", 0) or 0)
    days_left = None
    if expiry:
        days_left = max(0, int((expiry - time.time() * 1000) / 86400000))
    disk = None
    try:
        du = shutil.disk_usage(c["download_root"])
        disk = {"total": du.total, "used": du.used, "free": du.free}
    except OSError:
        pass
    return {
        "ready": ready,
        "account": masked,
        "expiry_ms": expiry,
        "days_left": days_left,
        "download_root": c["download_root"],
        "disk": disk,
        "error": err,
        "version": __version__,
    }


# ---------- 浏览 ----------
BROWSE_DEFAULT_LIMIT = 500
BROWSE_MAX_LIMIT = 2000

# 下载目录里的文件名索引：列表标「已在本地」用。60 秒缓存，避免每次翻页都扫盘。
LOCAL_INDEX_TTL = 60.0
LOCAL_INDEX_MAX_FILES = 20000
LOCAL_INDEX_MAX_DEPTH = 3
_LOCAL_INDEX: dict = {"ts": 0.0, "root": "", "mtime": 0.0, "names": {}}


def _local_index(root: str) -> dict:
    """扫下载目录（最多 3 层、2 万个文件），建「文件名 → 大小」索引。

    缓存 60 秒，但目录 mtime 一变就重建——刚下完的文件要立刻能标成「已在本地」。
    """
    now = time.time()
    try:
        mtime = os.stat(root).st_mtime
    except OSError:
        mtime = 0.0
    if (_LOCAL_INDEX["root"] == root and now - _LOCAL_INDEX["ts"] < LOCAL_INDEX_TTL
            and _LOCAL_INDEX["mtime"] == mtime):
        return _LOCAL_INDEX["names"]
    names: dict[str, int] = {}
    if root and os.path.isdir(root):
        base_depth = root.rstrip("/").count("/")
        try:
            for dirpath, dirnames, filenames in os.walk(root):
                if dirpath.count("/") - base_depth >= LOCAL_INDEX_MAX_DEPTH:
                    dirnames[:] = []
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                for fn in filenames:
                    if fn.endswith(".part") or fn.startswith("."):
                        continue
                    names.setdefault(fn, -1)
                    try:
                        size = os.path.getsize(os.path.join(dirpath, fn))
                    except OSError:
                        continue
                    if size > names[fn]:
                        names[fn] = size
                    if len(names) >= LOCAL_INDEX_MAX_FILES:
                        raise StopIteration
        except (OSError, StopIteration):
            pass
    _LOCAL_INDEX.update({"ts": now, "root": root, "mtime": mtime, "names": names})
    return names


def _mark_local(rows: list[dict], root: str) -> None:
    """给目录行标出本地状态：done=同名同大小、partial=同名但大小不同。"""
    if not rows:
        return
    names = _local_index(root)
    if not names:
        return
    for r in rows:
        if r.get("is_dir"):
            continue
        sid = names.get(r.get("name") or "")
        if sid is None:
            continue
        size = int(r.get("size") or 0)
        # 网盘给的大小可能为 0（文件夹或未取到），此时只认同名
        r["local"] = "done" if (sid < 0 or not size or sid == size) else "partial"
        if sid >= 0:
            r["local_size"] = sid


def _page(rows: list[dict], offset: int, limit: int) -> dict:
    """分页切片：大目录不再一次性塞给前端，返回 total/has_more 供「加载更多」。"""
    total = len(rows)
    off = max(0, int(offset or 0))
    lim = max(1, min(int(limit or BROWSE_DEFAULT_LIMIT), BROWSE_MAX_LIMIT))
    page = rows[off:off + lim]
    return {"items": page, "total": total, "offset": off, "limit": lim,
            "has_more": off + len(page) < total}


@app.get("/api/browse")
async def browse(id: str = "", link: str = "", password: str = "",
                 offset: int = 0, limit: int = BROWSE_DEFAULT_LIMIT):
    client = state["client"]
    root = cfg()["download_root"]
    try:
        # id 优先：分享子目录只带 id（s:<base64>），同时带 link 时不能被 link 分支抢走
        if id:
            info = client.decode_id(id)
            if info.get("kind") == "share":
                items = await client.list_share(info["link"], info.get("pass", ""), info.get("co", "root"))
                rows = _share_items(items, info["link"], info.get("pass", ""))
                out = _page(rows, offset, limit)
                _mark_local(out["items"], root)
                return {"id": id, **out}
            items = await client.list_personal(id)
            items.sort(key=lambda x: (not x["is_dir"], x["name"] or ""))
            out = _page(items, offset, limit)
            _mark_local(out["items"], root)
            return {"id": id, **out}
        if link:
            # 允许直接粘完整分享链接：list_share 只认 linkID，不解析会 502
            link = parse_share_link(link) or link
            root_id = enc_share(link, password, "root")
            items = await client.list_share(link, password, "root")
            rows = _share_items(items, link, password)
            out = _page(rows, offset, limit)
            _mark_local(out["items"], root)
            return {"id": root_id, **out}
        items = await client.list_personal("root")
        items.sort(key=lambda x: (not x["is_dir"], x["name"] or ""))
        out = _page(items, offset, limit)
        _mark_local(out["items"], root)
        return {"id": "root", **out}
    except Yun139Error as e:
        raise HTTPException(502, str(e))


def _share_items(items: list[dict], link: str, password: str) -> list[dict]:
    out = []
    for it in items:
        node = it["id"].split(":", 1)[1]
        out.append({"id": enc_share(link, password, node), "name": it["name"],
                    "size": it["size"], "is_dir": it["is_dir"], "modified": it["modified"]})
    out.sort(key=lambda x: (not x["is_dir"], x["name"] or ""))
    return out


# ---------- 分享 ----------
def parse_share_link(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return ""
    m = LINK_RE.search(raw)
    if m:
        return m.group(1)
    if raw.startswith("http"):
        for key in ("shareId=", "linkId="):
            if key in raw:
                return raw.split(key, 1)[1].split("&")[0]
        return ""
    return re.sub(r"[^A-Za-z0-9_\-]", "", raw)[:200]


@app.post("/api/share")
async def add_share(payload: dict = Body(...)):  # noqa: B008
    raw_link = str(payload.get("link") or "")
    link = parse_share_link(raw_link)
    if not link:
        raise HTTPException(400, "分享链接格式不对，应形如 https://yun.139.com/shareweb/#/w/i/xxxx "
                                 "或 https://yun.139.com/w/#/share/xxxx")
    password = str(payload.get("password") or "").strip()
    if not password:
        m_pwd = PWD_RE.search(raw_link)
        if m_pwd:
            password = m_pwd.group(1)
    client = state["client"]
    try:
        items = await client.list_share(link, password, "root")
    except Yun139Error as e:
        logs.add("warn", "分享解析失败", f"{link}：{e}")
        raise HTTPException(502, str(e))
    logs.add("success", "分享解析成功", f"{link}，共 {len(items)} 项")
    recent = cfg().setdefault("recent_shares", [])
    if not any(s.get("link") == link for s in recent):
        recent.insert(0, {"link": link, "password": password, "count": len(items)})
        cfg()["recent_shares"] = recent[:20]
        cfgmod.save(cfg())
    return {"ok": True, "id": enc_share(link, password, "root"),
            "items": _share_items(items, link, password)}


@app.get("/api/shares")
async def list_shares():
    # 不回传提取码本身，只告诉前端有没有；打开时由服务端取
    return [{"link": s.get("link", ""), "count": s.get("count", 0),
             "has_password": bool(s.get("password"))}
            for s in (cfg().get("recent_shares") or [])]


@app.post("/api/shares/{index}/open")
async def open_share(index: int):
    recent = cfg().get("recent_shares") or []
    if not (0 <= index < len(recent)):
        raise HTTPException(404, "分享记录不存在")
    link = recent[index].get("link") or ""
    password = recent[index].get("password") or ""
    try:
        items = await state["client"].list_share(link, password, "root")
    except Yun139Error as e:
        raise HTTPException(502, str(e))
    return {"ok": True, "id": enc_share(link, password, "root"),
            "items": _share_items(items, link, password)}


@app.delete("/api/shares")
async def drop_share(index: int = 0):
    recent = cfg().get("recent_shares") or []
    if 0 <= index < len(recent):
        recent.pop(index)
        cfgmod.save(cfg())
    return {"ok": True}


# ---------- 任务 ----------
@app.get("/api/tasks")
async def list_tasks():
    return dl().list_views()


@app.post("/api/tasks")
async def create_tasks(payload: dict = Body(...)):  # noqa: B008
    files = payload.get("files") or []
    if isinstance(files, str):
        files = [{"file_id": files}]
    if not isinstance(files, list) or not files:
        raise HTTPException(400, "files 不能为空")
    clean = []
    for item in files:
        if not isinstance(item, dict) or not item.get("file_id"):
            raise HTTPException(400, "每个文件都需要 file_id")
        try:
            size = max(0, int(item.get("size") or 0))
        except (TypeError, ValueError):
            size = 0
        clean.append({"file_id": str(item["file_id"]),
                      "name": str(item.get("name") or ""),
                      "size": size})
    # 目标目录固定为配置里的 download_root，不接受客户端传来的任意路径
    try:
        views = await dl().add(clean)
    except Yun139Error as e:
        # 目录不可写等可读错误回 400，别用 500 把栈糊到前端
        raise HTTPException(400, str(e))
    if not views:
        logs.add("warn", "重复下载已忽略", f"{len(clean)} 个文件已在队列中")
        raise HTTPException(409, "这些文件已经在任务队列里了")
    return {"ok": True, "tasks": views}


# ---------- 同步任务 ----------
@app.get("/api/syncs")
async def list_syncs():
    return syncer().list_views()


@app.post("/api/syncs")
async def create_sync(payload: dict = Body(...)):  # noqa: B008
    try:
        return await syncer().create(payload)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Yun139Error as e:
        raise HTTPException(400, str(e))


@app.patch("/api/syncs/{sid}")
async def update_sync(sid: str, payload: dict = Body(...)):  # noqa: B008
    try:
        return await syncer().update(sid, payload)
    except KeyError:
        raise HTTPException(404, "同步任务不存在")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Yun139Error as e:
        raise HTTPException(400, str(e))


@app.post("/api/syncs/{sid}/run")
async def run_sync(sid: str):
    try:
        return syncer().start_run(sid)
    except KeyError:
        raise HTTPException(404, "同步任务不存在")
    except RuntimeError as e:
        raise HTTPException(409, str(e))


@app.delete("/api/syncs/{sid}")
async def delete_sync(sid: str):
    try:
        await syncer().remove(sid)
    except KeyError:
        raise HTTPException(404, "同步任务不存在")
    return {"ok": True}


@app.post("/api/tasks/{tid}/{action}")
async def task_action(tid: str, action: str, purge: bool = False):
    try:
        if action == "pause":
            return await dl().pause(tid)
        if action == "resume":
            return await dl().resume(tid)
        if action == "cancel":
            return await dl().cancel(tid)
        if action == "delete":
            await dl().delete(tid, purge=purge)
            return {"ok": True}
    except KeyError:
        raise HTTPException(404, "任务不存在")
    raise HTTPException(400, f"未知操作 {action}")


@app.post("/api/tasks/clear-finished")
async def clear_finished():
    for tid, t in list(dl().tasks.items()):
        if t["status"] in ("completed", "canceled", "skipped"):
            await dl().delete(tid, purge=False)
    return {"ok": True}


@app.post("/api/tasks/retry-failed")
async def retry_failed():
    """把失败的任务一次性重新排队：网盘直链过期、临时断网时不用一个个点。"""
    d = dl()
    retried, failed = 0, []
    for tid, t in list(d.tasks.items()):
        if t["status"] not in ("failed",):
            continue
        try:
            await d.resume(tid)
            retried += 1
        except (KeyError, RuntimeError):
            failed.append(t.get("name") or tid)
    if retried:
        logs.add("info", "批量重试", f"{retried} 个失败任务重新排队")
    return {"ok": True, "retried": retried, "skipped": failed}
