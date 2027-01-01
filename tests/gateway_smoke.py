"""统一网关冒烟：前缀剥离 / 相对路径页面 / Socket→端口转发。

官方约定（gateway-registration）：网关把 `/app/{appname}` 开头的请求打进
`${TRIM_APPDEST}/app.sock`，转发时带 X-Trim-* 头。这里分两层验证：
1) 应用侧：剥前缀后首页、静态资源、API 都正常，且未登录的接口仍然 401；
2) 传输侧：docker/entrypoint.py 的 Unix Socket 转发器能把字节原样送到端口。

跑法：python tests/gateway_smoke.py
"""

import importlib.util
import os
import socket
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="yun139-gw-"))
os.environ["DATA_DIR"] = str(tmp / "data")
os.environ["DOWNLOAD_ROOT"] = str(tmp / "dl")
os.environ["PANEL_PASSWORD"] = "test-token-1234"
os.environ.pop("FNOS_GATEWAY_PREFIX", None)
Path(os.environ["DATA_DIR"]).mkdir(parents=True)
Path(os.environ["DOWNLOAD_ROOT"]).mkdir(parents=True)

from fastapi.testclient import TestClient  # noqa: E402

from app.main import GATEWAY_PREFIX, app  # noqa: E402

assert GATEWAY_PREFIX == "/app/yun139-downloader", GATEWAY_PREFIX

with TestClient(app) as c:
    plain = c.get("/api/version")
    assert plain.status_code == 200, plain.text

    # 不带尾斜杠必须跳到带斜杠：页面里全是相对路径，否则会解析到 /app/ 下
    r = c.get(GATEWAY_PREFIX, follow_redirects=False)
    assert r.status_code == 307, r.status_code
    assert r.headers["location"].endswith(GATEWAY_PREFIX + "/"), r.headers["location"]
    r = c.get(GATEWAY_PREFIX + "?from=desktop", follow_redirects=False)
    assert r.status_code == 307 and "from=desktop" in r.headers["location"], r.headers
    print("[OK] 网关首页无尾斜杠时 307 到带斜杠，并保留查询串")

    page = c.get(GATEWAY_PREFIX + "/")
    assert page.status_code == 200, page.text
    html = page.text
    assert '="/static/' not in html and '"/static/' not in html, "页面仍有绝对路径，网关下会 404"
    assert "static/app.js" in html and "static/style.css" in html
    print("[OK] 网关首页 200，静态资源与页脚全用相对路径")

    for asset in ("static/style.css", "static/app.js", "static/icon-64.png"):
        r = c.get(f"{GATEWAY_PREFIX}/{asset}")
        assert r.status_code == 200, (asset, r.status_code)
    print("[OK] 网关下静态资源可访问（三个抽样）")

    r = c.get(GATEWAY_PREFIX + "/api/version")
    assert r.status_code == 200 and r.json() == plain.json(), r.text
    assert c.get(GATEWAY_PREFIX + "/api/session").status_code == 200
    print("[OK] 网关下 /api/version、/api/session 与端口入口一致")

    # 关键：前缀剥离发生在鉴权之前，但剥完仍走原来的鉴权
    r = c.get(GATEWAY_PREFIX + "/api/config")
    assert r.status_code == 401, (r.status_code, r.text)
    r = c.get(GATEWAY_PREFIX + "/api/tasks")
    assert r.status_code == 401, (r.status_code, r.text)
    print("[OK] 未登录时网关下的受保护接口仍然 401（没绕过鉴权）")

    # 端口入口不能被中间件影响
    assert c.get("/static/style.css").status_code == 200
    assert c.get("/").status_code == 200
    print("[OK] 端口入口（无前缀）行为不变")

# ---------- 入口脚本：必须是程序内起 uvicorn + Socket 转发 ----------
spec = importlib.util.spec_from_file_location("yun139_entrypoint",
                                              ROOT / "docker" / "entrypoint.py")
ep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ep)
entry_src = (ROOT / "docker" / "entrypoint.py").read_text("utf-8")
assert "uvicorn.Server(" in entry_src, "入口需要程序内起 uvicorn，才能同进程挂 Socket 转发"
assert "execvp" not in entry_src, "exec 会把转发线程一起换掉"
assert "GATEWAY_SOCK" in entry_src and "start_gateway_proxy" in entry_src
print("[OK] docker/entrypoint.py：程序内起 uvicorn + 网关 Socket 转发")

# ---------- 传输侧：真起一个 uvicorn，走 Unix Socket 打进去 ----------
probe = socket.socket()
probe.bind(("127.0.0.1", 0))
port = probe.getsockname()[1]
probe.close()

import httpx  # noqa: E402
import uvicorn  # noqa: E402

srv = uvicorn.Server(uvicorn.Config("app.main:app", host="127.0.0.1", port=port,
                                    log_level="warning", server_header=False))
th = threading.Thread(target=srv.run, daemon=True)
th.start()
deadline = time.time() + 30
while not srv.started and time.time() < deadline:
    time.sleep(0.05)
assert srv.started, "uvicorn 未能在 30s 内启动"

sock_path = tmp / "target" / "app.sock"     # 模拟 ${TRIM_APPDEST}/app.sock
assert ep.start_gateway_proxy(str(sock_path), port), "Socket 监听失败"
assert sock_path.exists()
assert stat.S_IMODE(sock_path.stat().st_mode) == 0o666, "网关进程可能不是同一用户，Socket 要 666"
print("[OK] 网关 Socket 已创建，权限 666")

with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock_path)),
                  timeout=15, trust_env=False) as c:
    r = c.get("http://localhost/app/yun139-downloader/api/version")
    assert r.status_code == 200 and r.json() == plain.json(), r.text
    r = c.get("http://localhost/app/yun139-downloader/")
    assert r.status_code == 200 and "static/app.js" in r.text
    r = c.get("http://localhost/app/yun139-downloader/static/app.js")
    assert r.status_code == 200 and len(r.text) > 1000
    r = c.get("http://localhost/app/yun139-downloader/api/config")
    assert r.status_code == 401, (r.status_code, r.text)
    r = c.get("http://localhost/api/version")     # 网关直接透传，无前缀也照常
    assert r.status_code == 200, r.text
print("[OK] 走 Unix Socket 全链路：首页 / 静态 / API 200，未登录 401")

# 重复启动要能接管残留 Socket 文件（容器重启后旧文件还在）
assert ep.start_gateway_proxy(str(sock_path), port)
print("[OK] 残留 Socket 文件可被接管，不会因 EADDRINUSE 起不来")

srv.should_exit = True
th.join(timeout=15)
print("\n统一网关冒烟全部通过")
