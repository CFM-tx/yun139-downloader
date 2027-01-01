"""面板账号初始化：旧版账号自动回到首次设置、应用设置里的重置开关。

覆盖点：
- 全新安装（没有账号文件）→ setup_pending，登录接口 409，/api/setup 设置后可直接用
- 旧版账号（没有 origin 标记、密码是旧版随机生成的）→ 升级后自动进入首次设置，
  用户不需要找文件、不需要看日志就能自己设一次密码
- `origin=env`（PANEL_PASSWORD 部署）不被强制重置
- auth.force_setup()（应用设置里「忘记密码时重置面板密码」开关的落地实现）
  → 旧账号文件改名留档、回到待设置、邮箱找回配置保留
"""

import base64
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="yun139-boot-"))
os.environ["DATA_DIR"] = str(tmp / "data")
os.environ["DOWNLOAD_ROOT"] = str(tmp / "dl")
os.environ.pop("PANEL_PASSWORD", None)
os.environ.pop("PANEL_PASSWORD_FILE", None)
DATA = Path(os.environ["DATA_DIR"])
DATA.mkdir(parents=True)
Path(os.environ["DOWNLOAD_ROOT"]).mkdir(parents=True)

LEGACY_PASSWORD = "Legacy-Random-2026"
salt = b"0123456789abcdef"
dk = hashlib.pbkdf2_hmac("sha256", LEGACY_PASSWORD.encode(), salt, 200000)

# 旧版本账号文件：有 hash、有邮箱找回，但没有 origin 字段
(DATA / "panel_account.json").write_text(json.dumps({
    "username": "admin",
    "created_at": "2026-12-20 10:00:00",
    "updated_at": "2026-12-20 10:00:00",
    "algo": "pbkdf2_sha256",
    "iter": 200000,
    "salt": base64.b64encode(salt).decode(),
    "hash": base64.b64encode(dk).decode(),
    "recovery": {"email": "me@example.com", "updated_at": "2026-12-20 10:00:00", "smtp": {}},
}, ensure_ascii=False), "utf-8")

from fastapi.testclient import TestClient  # noqa: E402

from app import auth  # noqa: E402
from app.main import app  # noqa: E402

NEW_PASSWORD = "Str0ng-2027pass"

with TestClient(app) as c:
    s = c.get("/api/session").json()
    assert s["setup_pending"] is True, s          # 旧版账号 → 待首次设置
    assert s["account_ready"] is False, s
    # 旧密码（用户本来也不知道）已经不能用来登录
    r = c.post("/api/login", json={"username": "admin", "password": LEGACY_PASSWORD})
    assert r.status_code in (409, 401), r.text
    # 直接按页面引导设置自己的密码
    r = c.post("/api/setup", json={"password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD})
    assert r.status_code == 200, r.text
    assert c.get("/api/config").status_code == 200
    data = json.loads((DATA / "panel_account.json").read_text("utf-8"))
    assert data["origin"] == "user", data

# 配好邮箱找回，验证后续「重置开关」不会把它清掉
auth.save_recovery("me@example.com", {"host": "smtp.example.com", "port": 465, "username": "me@example.com",
                                      "sender": "me@example.com", "ssl": True}, "smtp-secret")

# 之后的登录走正常账号密码
with TestClient(app) as c:
    r = c.post("/api/login", json={"username": "admin", "password": NEW_PASSWORD})
    assert r.status_code == 200, r.text

# 应用设置里的重置开关：把账号置为待设置，旧文件改名留档
assert auth.force_setup("smoke") is True
backups = sorted(p.name for p in DATA.glob("panel_account.json.reset-*"))
assert backups, "旧账号文件应当改名留档而不是直接删掉"
data = json.loads((DATA / "panel_account.json").read_text("utf-8"))
assert data.get("setup_pending") is True and "hash" not in data, data
assert data.get("recovery", {}).get("email") == "me@example.com", data
assert auth.setup_pending() is True

with TestClient(app) as c:
    assert c.get("/api/session").json()["setup_pending"] is True
    r = c.post("/api/login", json={"username": "admin", "password": NEW_PASSWORD})
    assert r.status_code == 409, r.text
    r = c.post("/api/setup", json={"password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD})
    assert r.status_code == 200, r.text

# origin=env（部署时 PANEL_PASSWORD 注入）不该被强制重置
auth.force_setup("smoke again")
auth._write_account("Env-Preset-2027", pending=False, origin="env")
assert auth.setup_pending() is False
assert auth.verify("admin", "Env-Preset-2027") is True

print("[OK] 旧版账号自动回到首次设置；重置开关改名留档、保留邮箱找回；env 账号不误重置")
