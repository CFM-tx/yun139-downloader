"""首次启动与账号初始化：等待用户自定义密码，已有账号不能被覆盖或重置。"""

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
assert auth.setup_pending() is True
assert auth.enabled() is False
assert auth.fresh_password() is None
assert auth.verify("admin", "anything") is False

pw_file = Path(os.environ["DATA_DIR"]) / "panel_password.txt"
assert not pw_file.exists(), "首次启动不应生成明文密码文件"

acc = auth.account_path()
assert acc.exists()
assert oct(acc.stat().st_mode & 0o777) == "0o600", oct(acc.stat().st_mode & 0o777)
print("[OK] 首次启动进入待设置状态，不生成随机密码或 panel_password.txt")

# 首次设置后，二次启动不覆盖、不重置。
auth.complete_setup("Str0ng-Boot-2026")
assert auth.setup_pending() is False
assert auth.enabled() is True
assert auth.verify("admin", "Str0ng-Boot-2026") is True
reset()
auth.init()
assert auth.fresh_password() is None
assert auth.verify("admin", "Str0ng-Boot-2026") is True
assert not pw_file.exists()
print("[OK] 首次设置后二次启动保留账号，不再进入待设置状态")

# 弱口令被拒
for bad in ("12345678", "password", "admin", "qwertyui", "aaaaaaaa", "abcabcabc", "短abc"):
    try:
        auth.set_password(bad, user="admin")
    except ValueError:
        continue
    raise AssertionError(f"弱口令没有被拒绝：{bad}")
print("[OK] 常见弱口令与等于账号名的密码被拒绝")

# 应急重置：显式密码或随机密码都只在内存/日志中输出，不写明文文件。
sid = auth.create_session("127.0.0.1", "test")
assert auth.session_valid(sid) is True
reset()
auth.reset_account("Reset-Boot-2026")
assert auth.verify("admin", "Reset-Boot-2026") is True
assert auth.session_valid(sid) is False, "重置后所有会话都应失效"
assert not pw_file.exists()
reset()
auth.init()
assert auth.verify("admin", "Reset-Boot-2026") is True
print("[OK] reset_account 重建账号：旧密码失效、会话清空，且不写明文文件")

# PANEL_PASSWORD_FILE 可用于无人值守初始化，且不会生成明文密码文件。
reset()
acc.unlink()
secret_file = tmp / "panel-secret.txt"
secret_file.write_text("File-Secret-2026\n", encoding="utf-8")
os.environ["PANEL_PASSWORD_FILE"] = str(secret_file)
auth.init()
assert auth.setup_pending() is False
assert auth.verify("admin", "File-Secret-2026") is True
assert not pw_file.exists()
print("[OK] PANEL_PASSWORD_FILE 初始化成功，不生成 panel_password.txt")

print("[DONE] 首次设置与重置逻辑正常")
