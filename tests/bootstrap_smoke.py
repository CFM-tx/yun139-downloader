"""令牌自动生成冒烟：首次启动必须默认启用，已有配置不能被覆盖。"""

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
Path(os.environ["DATA_DIR"]).mkdir(parents=True)
Path(os.environ["DOWNLOAD_ROOT"]).mkdir(parents=True, exist_ok=True)

from app import auth  # noqa: E402


def reset() -> None:
    auth._loaded = False
    auth._state.update({"stored": None, "plain": "", "settings": None})


reset()
token = auth.bootstrap_default()
assert token and len(token) == 12, token
assert auth.enabled() is True
assert auth.source() == "settings"
assert auth.verify(token) is True
assert auth.verify("wrong-token") is False
key_file = Path(os.environ["DATA_DIR"]) / "panel_key.txt"
assert key_file.read_text().strip() == token
mode = oct(key_file.stat().st_mode & 0o777)
assert mode == "0o600", mode
assert auth.settings_path().exists()
print("[OK] 首次启动自动生成并启用令牌，明文落 panel_key.txt(600)")

# 已有配置：不覆盖，也不再返回明文
reset()
assert auth.bootstrap_default() is None
assert auth.enabled() is True
assert auth.verify(token) is True
print("[OK] 二次启动不覆盖已有令牌")

# 显式停用后：bootstrap 不复活令牌（尊重用户选择）
reset()
auth.set_enabled(False, current_token=token)
reset()
assert auth.bootstrap_default() is None
assert auth.enabled() is False
assert auth.source() == "settings-disabled"
print("[OK] 显式停用后不强行重新启用")

print("[DONE] 令牌默认启用")
