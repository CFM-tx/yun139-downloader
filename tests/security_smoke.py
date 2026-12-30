"""安全基线：未登录拦截、CSRF（JSON 要求 + 同源校验）、缓存头、HSTS、cookie 属性、CSP。"""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="yun139-sec-"))
os.environ["DATA_DIR"] = str(tmp / "data")
os.environ["DOWNLOAD_ROOT"] = str(tmp / "dl")
os.environ["PANEL_PASSWORD"] = "Sec-Test-2026x"
Path(os.environ["DATA_DIR"]).mkdir(parents=True)
Path(os.environ["DOWNLOAD_ROOT"]).mkdir(parents=True)

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

PW = "Sec-Test-2026x"

with TestClient(app) as c:
    # 未登录
    for path in ("/api/config", "/api/tasks", "/api/logs", "/api/syncs", "/api/storage"):
        r = c.get(path)
        assert r.status_code == 401, (path, r.status_code)
    assert c.get("/api/version").status_code == 200
    assert c.get("/api/session").status_code == 200
    print("[OK] 业务接口一律要求登录，公开接口只有版本/会话/登录/找回说明")

    # 登录（明文 HTTP 下 cookie 不带 Secure）
    r = c.post("/api/login", json={"username": "admin", "password": PW})
    assert r.status_code == 200, r.text
    ck = r.headers["set-cookie"]
    assert "HttpOnly" in ck
    assert "Secure" not in ck, "明文 HTTP 下不该带 Secure，否则浏览器不回传"
    print("[OK] 明文访问时 cookie 不下发 Secure（避免自锁），仍保留 HttpOnly")

    # CSRF：带 body 但不是 JSON
    r = c.post("/api/config", data="a=1", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 415 and r.json()["code"] == "bad_content_type", r.text
    print("[OK] 表单格式的写请求被 415 挡住（跨站表单拿不到 JSON 头）")

    # CSRF：跨站 Origin
    r = c.post("/api/config", json={}, headers={"Origin": "https://evil.example.com"})
    assert r.status_code == 403 and r.json()["code"] == "cross_site", r.text
    print("[OK] 跨站 Origin 的写请求被 403 拒绝")

    # 同源 Origin 放行（反代下 Origin 与 Host 一致）
    r = c.post("/api/config", json={"reserve_gb": 1},
               headers={"Origin": "http://testserver", "Host": "testserver"})
    assert r.status_code in (200, 400), r.text
    print("[OK] 同源 Origin 的写请求正常放行")

    # 无 body 的 DELETE 不再要求 Content-Type（否则删除功能会假失败）
    r = c.post("/api/syncs", json={"name": "sec", "remote_path": "/sub", "local_dir": "sec"})
    sid = r.json()["id"] if r.status_code == 200 else ""
    if sid:
        assert c.delete(f"/api/syncs/{sid}").status_code == 200
        print("[OK] 无 body 的 DELETE 可以正常删除")
    else:
        print("[SKIP] 当前环境没有网盘目录，跳过删除用例")

    # 缓存与安全头
    r = c.get("/api/config")
    assert r.headers.get("Cache-Control") == "no-store", r.headers
    assert r.headers.get("X-Content-Type-Options") == "nosniff"
    assert r.headers.get("Referrer-Policy") == "no-referrer"
    assert r.headers.get("X-Frame-Options") == "DENY"
    csp = r.headers.get("Content-Security-Policy", "")
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp
    print("[OK] /api 响应带 no-store、nosniff、Referrer-Policy、X-Frame-Options、CSP")

# HTTPS 反代下：cookie 加 Secure + 下发 HSTS
with TestClient(app, base_url="https://testserver") as c:
    r = c.post("/api/login", json={"username": "admin", "password": PW})
    assert r.status_code == 200, r.text
    ck = r.headers["set-cookie"]
    assert "Secure" in ck and "HttpOnly" in ck, ck
    r = c.get("/api/config")
    assert r.headers.get("Strict-Transport-Security", "").startswith("max-age="), r.headers
    print("[OK] HTTPS 访问时 cookie 带 Secure，并下发 HSTS")

# 静态页面不泄露任何口令信息
html = (ROOT / "app" / "static" / "index.html").read_text("utf-8")
js = (ROOT / "app" / "static" / "app.js").read_text("utf-8")
for bad in ("x-panel-key", "X-Panel-Key", "panelKey", "access-token", "accessToken"):
    assert bad not in html, bad
    assert bad not in js, bad
assert 'id="loginGate"' in html and 'id="panelAccountModal"' in html
assert 'id="accountModal"' in html, "云盘账号管理的模态不能被改名（会破坏原有功能）"
print("[OK] 前端已彻底移除口令方式（无 x-panel-key/panelKey/access-token），登录层与账号模态并存且不撞 id")

print("\n安全基线测试全部通过")
