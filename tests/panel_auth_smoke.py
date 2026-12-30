"""面板登录：账号密码、会话 cookie、改密码、退出、忘记密码重置、失败限速。

覆盖点：
- 未登录 401（不再接受 x-panel-key 这类口令头）
- 账号/密码错误 401，正确登录 200 且下发 HttpOnly 会话 cookie
- 会话可用、登出后立即失效
- 改密码：旧密码错 403；弱口令 400；两次不一致 400；改成功后其它会话被踢
- 账号文件只存 PBKDF2 派生值、权限 600，明文密码不落盘（改过密码后 panel_password.txt 被删除）
- 忘记密码：CLI 重置后旧会话失效、新密码可登录
- 失败限速：连续 5 次后 429
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="yun139-login-"))
os.environ["DATA_DIR"] = str(tmp / "data")
os.environ["DOWNLOAD_ROOT"] = str(tmp / "dl")
os.environ["PANEL_PASSWORD"] = "test-panel-123"
Path(os.environ["DATA_DIR"]).mkdir(parents=True)
Path(os.environ["DOWNLOAD_ROOT"]).mkdir(parents=True)

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

USER = "admin"
INITIAL = "test-panel-123"


def login(c: TestClient, password: str = INITIAL, user: str = USER):
    return c.post("/api/login", json={"username": user, "password": password})


with TestClient(app) as c:
    r = c.get("/api/config")
    assert r.status_code == 401, r.text
    assert r.json()["code"] == "login_required", r.text
    print("[OK] 未登录访问接口 401（code=login_required）")

    r = c.get("/api/config", headers={"x-panel-key": INITIAL})
    assert r.status_code == 401, r.text
    print("[OK] 旧的口令请求头（x-panel-key）不再被接受")

    assert c.get("/api/version").status_code == 200
    assert c.get("/api/session").json()["authenticated"] is False
    assert c.get("/api/reset-help").json()["steps"]
    print("[OK] 版本 / 会话状态 / 忘记密码说明可匿名读取，且不含密码信息")

    assert login(c, "wrong-password").status_code == 401
    assert login(c, INITIAL, user="root").status_code == 401
    print("[OK] 密码错误、账号不存在均 401（提示不区分）")

    r = login(c)
    assert r.status_code == 200, r.text
    assert r.json()["username"] == USER
    sid1 = c.cookies.get("panel_session")
    assert sid1, c.cookies
    ck = r.headers.get("set-cookie", "")
    assert "panel_session=" in ck and "HttpOnly" in ck, ck
    assert "samesite=lax" in ck.lower(), ck
    print("[OK] 登录成功，下发 HttpOnly + SameSite=Lax 会话 cookie")

    r = c.get("/api/config")
    assert r.status_code == 200, r.text
    assert r.json()["panel_username"] == USER
    assert "panel_sessions" in r.json()
    assert INITIAL not in json.dumps(r.json()), "配置接口不许回传密码"
    print("[OK] 会话可用，配置接口不回传任何密码")

    r = c.post("/api/panel-password",
               json={"old_password": "nope", "new_password": "Str0ng-2026pass",
                     "confirm_password": "Str0ng-2026pass"})
    assert r.status_code == 403, r.text
    r = c.post("/api/panel-password",
               json={"old_password": INITIAL, "new_password": "12345678",
                     "confirm_password": "12345678"})
    assert r.status_code == 400 and "常见" in r.json()["detail"], r.text
    r = c.post("/api/panel-password",
               json={"old_password": INITIAL, "new_password": "Str0ng-2026pass",
                     "confirm_password": "Str0ng-2026other"})
    assert r.status_code == 400, r.text
    print("[OK] 改密码：旧密码错 403、弱口令 400、两次不一致 400")

    # 另一台设备（模拟）：可以并存，改密码时才被踢
    import app.auth as authmod0

    sid_other = authmod0.create_session("10.0.0.9", "other-device")
    assert sid_other != sid1
    assert c.get("/api/config").json()["panel_sessions"] >= 2
    c.cookies.set("panel_session", sid_other, domain="testserver.local")
    assert c.get("/api/config").status_code == 200, "另一台设备的会话应可用"
    assert c.get("/api/config").json()["panel_sessions"] >= 2
    print("[OK] 同一账号可多设备同时登录")

    c.cookies.set("panel_session", sid1, domain="testserver.local")
    r = c.post("/api/panel-password",
               json={"old_password": INITIAL, "new_password": "Str0ng-2026pass",
                     "confirm_password": "Str0ng-2026pass"})
    assert r.status_code == 200, r.text
    assert r.json()["kicked"] >= 1, r.text
    c.cookies.set("panel_session", sid_other, domain="testserver.local")
    assert c.get("/api/config").status_code == 401, "改密码后其它设备会话应失效"
    c.cookies.set("panel_session", sid1, domain="testserver.local")
    assert c.get("/api/config").status_code == 200, "改密码的这台设备应保持登录"
    print("[OK] 改密码后其它设备会话失效，当前设备保持登录")

    assert login(c, INITIAL).status_code == 401, "旧密码不能再登录"
    print("[OK] 旧密码失效")

    assert c.post("/api/logout", json={}).status_code == 200
    assert c.get("/api/config").status_code == 401
    print("[OK] 退出登录后会话立即失效")

acc = Path(os.environ["DATA_DIR"]) / "panel_account.json"
assert acc.exists(), acc
assert oct(acc.stat().st_mode & 0o777) == "0o600", oct(acc.stat().st_mode & 0o777)
raw = acc.read_text("utf-8")
assert "Str0ng-2026pass" not in raw and INITIAL not in raw
data = json.loads(raw)
assert data["algo"] == "pbkdf2_sha256" and data["iter"] >= 100000
assert data["username"] == USER
assert not (Path(os.environ["DATA_DIR"]) / "panel_password.txt").exists(), "改过密码后不该留着初始密码明文"
print("[OK] 账号文件 600 且只存 PBKDF2 派生值；改过密码后初始密码文件已删除")

env = {k: v for k, v in os.environ.items() if k != "PANEL_PASSWORD"}
env["DATA_DIR"] = os.environ["DATA_DIR"]
code = (
    f"import sys;sys.path.insert(0,{str(ROOT)!r});from app import auth;auth.init();"
    "print(auth.verify('admin','Str0ng-2026pass'), auth.verify('admin','test-panel-123'), auth.enabled())"
)
out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True,
                     text=True, timeout=90, check=False)
assert out.returncode == 0, out.stderr
assert out.stdout.strip() == "True False True", out.stdout
print("[OK] 重启（新进程、无环境变量）后新密码仍生效，旧密码无效")

code = (
    f"import sys;sys.path.insert(0,{str(ROOT)!r});from app import reset_password as r;"
    "raise SystemExit(r.main(['reset','Reset-ByCLI-2026']))"
)
out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True,
                     text=True, timeout=90, check=False)
assert out.returncode == 0, out.stderr
assert "Reset-ByCLI-2026" in out.stdout, out.stdout
assert (Path(os.environ["DATA_DIR"]) / "panel_password.txt").exists()
print("[OK] 忘记密码：python -m app.reset_password 生成新密码并写回 panel_password.txt")

code = (
    f"import sys;sys.path.insert(0,{str(ROOT)!r});from app import auth;auth.init();"
    "print(auth.verify('admin','Str0ng-2026pass'), auth.verify('admin','Reset-ByCLI-2026'))"
)
out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True,
                     text=True, timeout=90, check=False)
assert out.returncode == 0, out.stderr
assert out.stdout.strip() == "False True", out.stdout
print("[OK] 重置后旧密码失效、新密码可登录")

# 失败限速：同一来源连续错 5 次后 60 秒冷却
import importlib  # noqa: E402

import app.auth as authmod  # noqa: E402

authmod._loaded = False
authmod._state["account"] = None
authmod.init()
assert authmod.verify(USER, "Reset-ByCLI-2026")
authmod._fails.clear()
with TestClient(app) as c:
    for _ in range(5):
        assert login(c, "bad").status_code == 401, "前 5 次应是普通 401"
    r = login(c, "Reset-ByCLI-2026")
    assert r.status_code == 429, r.text
    assert r.headers.get("Retry-After"), r.headers
    assert "秒后再试" in r.json()["detail"], r.text
    print("[OK] 连续错 5 次进入", authmod.COOLDOWN_SEC, "秒冷却，正确密码也先返回 429")

    authmod._fails.clear()
    assert login(c, "Reset-ByCLI-2026").status_code == 200
    print("[OK] 冷却记录清掉后可正常登录")

# ---------- 登录页状态：初始密码提示与写死版本号 ----------
STATIC = ROOT / "app" / "static"
html = (STATIC / "index.html").read_text("utf-8")
import re as _re
_hard = _re.findall(r'id="(verBadge|menuVer|footVer)">v\d', html)
assert not _hard, f"这些版本号不该写死在 HTML 里，{_hard}"
print("[OK] 页面不写死版本号，交由 /api/version 填充")

authmod._loaded = False
authmod._state["account"] = None
authmod._fails.clear()
authmod.init()
with TestClient(app) as c:
    st = c.get("/api/session").json()
    assert st["initial_password_pending"] is True, st
    assert st["authenticated"] is False
    print("[OK] 未改密码时提示仍在初始密码文件上")

    authmod.reset_account()          # 回到「刚部署、还没改过密码」的状态
    init_pw = authmod.fresh_password()
    assert init_pw, "重置后应有一份初始明文"
    assert c.get("/api/session").json()["initial_password_pending"] is True
    assert login(c, init_pw).status_code == 200
    r = c.post("/api/panel-password", json={
        "old_password": init_pw,
        "new_password": "Pending-Flag-2026z", "confirm_password": "Pending-Flag-2026z"})
    assert r.status_code == 200, r.text
    assert not authmod.password_file().exists(), "改密后明文文件必须删除"
    st = c.get("/api/session").json()
    assert st["initial_password_pending"] is False, st
    print("[OK] 改密后状态翻转，登录页不再指出去看已删除的文件")

print("\n面板登录测试全部通过")
