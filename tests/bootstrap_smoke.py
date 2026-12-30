"""首次启动的初始账号：必须自动生成且能登录，已有账号不能被覆盖或重置。"""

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
os.environ.pop("PANEL_RESET_PASSWORD", None)
Path(os.environ["DATA_DIR"]).mkdir(parents=True)
Path(os.environ["DOWNLOAD_ROOT"]).mkdir(parents=True, exist_ok=True)

from app import auth  # noqa: E402


def reset() -> None:
    auth._loaded = False
    auth._state.clear()
    auth._state["account"] = None


reset()
auth.init()
plain = auth.fresh_password()
assert plain and len(plain) >= 12, plain
assert auth.enabled() is True
assert auth.username() == "admin"
assert auth.verify("admin", plain) is True
assert auth.verify("admin", "wrong-password") is False

pw_file = Path(os.environ["DATA_DIR"]) / "panel_password.txt"
assert plain in pw_file.read_text("utf-8")
assert oct(pw_file.stat().st_mode & 0o777) == "0o600", oct(pw_file.stat().st_mode & 0o777)

acc = auth.account_path()
assert acc.exists()
assert oct(acc.stat().st_mode & 0o777) == "0o600", oct(acc.stat().st_mode & 0o777)
assert plain not in acc.read_text("utf-8"), "账号文件里不能出现明文密码"
print("[OK] 首次启动自动生成初始账号 admin + 随机密码，明文只在 panel_password.txt(600)，账号文件只存派生值")

# 二次启动：不覆盖、不重置、不再吐明文
reset()
auth.init()
assert auth.fresh_password() is None
assert auth.verify("admin", plain) is True
assert pw_file.exists(), "未改密码时保留明文文件，方便用户首次查看"
print("[OK] 二次启动不覆盖已有账号，也不再打印明文密码")

# 改密码后明文文件被删除
reset()
auth.set_password("Str0ng-Boot-2026", user="admin")
reset()
assert auth.verify("admin", plain) is False
assert auth.verify("admin", "Str0ng-Boot-2026") is True
assert not pw_file.exists(), "改过密码后应删除初始密码明文"
print("[OK] 改密码后旧密码失效，初始密码明文文件被删除")

# 弱口令被拒
for bad in ("12345678", "password", "admin", "qwertyui", "aaaaaaaa", "abcabcabc", "短abc"):
    try:
        auth.set_password(bad, user="admin")
    except ValueError:
        continue
    raise AssertionError(f"弱口令没有被拒绝：{bad}")
print("[OK] 常见弱口令与等于账号名的密码被拒绝")

# 重置：删账号文件重建，旧密码失效、所有会话清空
sid = auth.create_session("127.0.0.1", "test")
assert auth.session_valid(sid) is True
reset()
auth.reset_account()
new_plain = auth.fresh_password()
assert new_plain and new_plain != "Str0ng-Boot-2026"
assert auth.verify("admin", "Str0ng-Boot-2026") is False
assert auth.verify("admin", new_plain) is True
assert auth.session_valid(sid) is False, "重置后所有会话都应失效"
reset()
auth.init()
assert auth.verify("admin", new_plain) is True
print("[OK] reset_account 重建账号：旧密码失效、所有会话清空、新密码可登录")

print("[DONE] 初始账号与重置逻辑正常")
