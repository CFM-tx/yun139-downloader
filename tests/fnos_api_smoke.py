"""飞牛开放 API 冒烟：假 apiscope Socket，核对请求体、鉴权头与响应映射。

官方约定（api-calling）：
- 后端 `POST /api/v1/trimapp`，打到 `/var/run/trim_open_gateway_apiscope.socket`
- 头 `Authorization: Bearer <TRIM_API_TOKEN>`
- 体 `{reqId, req, appName, data}`，`reqId` 每次唯一
- 响应 `code == 0` 才算成功

跑法：python tests/fnos_api_smoke.py
"""

import json
import os
import socketserver
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="yun139-apiscope-"))
sock_path = tmp / "trim_open_gateway_apiscope.socket"

from app import fnos  # noqa: E402

CALLS: list[dict] = []
REPLY: dict = {"code": 0, "msg": "ok",
               "data": {"systemLanguage": "zh-CN", "systemVersion": "1.2.1200"}}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):  # noqa: N802
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        CALLS.append({
            "path": self.path,
            "auth": self.headers.get("Authorization") or "",
            "ctype": self.headers.get("Content-Type") or "",
            "body": json.loads(raw or b"{}"),
        })
        payload = json.dumps(REPLY).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *a):  # 静音
        pass


class UnixServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


assert not sock_path.exists()
srv = UnixServer(str(sock_path), Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
while not sock_path.exists():
    time.sleep(0.02)

# 指向假 socket：正式环境里这是 /var/run/trim_open_gateway_apiscope.socket
fnos.SOCKET = sock_path

# 没 token 就不该发请求
os.environ.pop("TRIM_API_TOKEN", None)
assert fnos.available() is False
assert fnos.platform_config() == {} and CALLS == []
print("[OK] 没注入 TRIM_API_TOKEN 时不发请求（独立部署不触发）")

os.environ["TRIM_API_TOKEN"] = "tok-test-123"
assert fnos.available() is True
cfg = fnos.platform_config()
assert cfg == {"system_language": "zh-CN", "system_version": "1.2.1200"}, cfg
assert len(CALLS) == 1, CALLS
c = CALLS[0]
assert c["path"] == "/api/v1/trimapp", c["path"]
assert c["auth"] == "Bearer tok-test-123", c["auth"]
assert c["ctype"].startswith("application/json"), c["ctype"]
assert set(c["body"]) == {"reqId", "req", "appName", "data"}, c["body"]
assert c["body"]["req"] == "trim.system.getPlatformConfig", c["body"]
assert c["body"]["appName"] == "yun139-downloader", c["body"]
assert c["body"]["data"] == {}, c["body"]
print("[OK] 请求体/鉴权头/路径与官方约定一致")

fnos.platform_config()
fnos.platform_config()
ids = [x["body"]["reqId"] for x in CALLS]
assert len(ids) == 3 and len(set(ids)) == 3, ids
assert all(i.startswith("yun139-downloader-") for i in ids), ids
print("[OK] reqId 每次唯一：", ids)

# code != 0 要如实带回错误，不能假装成功
REPLY = {"code": 403, "msg": "app not authorized", "data": {}}
bad = fnos.platform_config()
assert bad == {"error": "app not authorized"}, bad
print("[OK] 平台返回 code!=0 时透出错误，不静默成功")

# socket 不存在（非飞牛环境）时直接跳过，不报错
REPLY = {"code": 0, "data": {}}
fnos.SOCKET = tmp / "missing.socket"
assert fnos.available() is False and fnos.platform_config() == {}
print("[OK] Socket 不存在时降级为空结果，不影响面板启动")

# token 不得进日志/响应：只是确认不会被写进返回结构
fnos.SOCKET = sock_path
os.environ["TRIM_API_TOKEN"] = "tok-test-123"
out = json.dumps(fnos.platform_config(), ensure_ascii=False)
assert "tok-test-123" not in out
print("[OK] 返回值里不含 token")

srv.shutdown()
print("\n飞牛开放 API 冒烟全部通过")
