"""应用设置里的「忘记密码时重置面板密码」开关：真起服务验证只生效一次。

流程：
1. 先造一个已完成设置的账号（origin=user）；
2. 带 wizard_reset_panel_password=1 启动 → 账号被置为待设置，旧文件改名留档；
3. 网页上重新设置密码；
4. 开关还开着再启动一次 → 不允许把刚设好的密码又重置掉（只认「关→开」那一次）；
5. 开关关掉再启动 → 状态标记清空，账号保持不变。
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
tmp = Path(tempfile.mkdtemp(prefix="yun139-switch-"))
DATA = tmp / "data"
DATA.mkdir(parents=True)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def wait_up(base: str, timeout: float = 25.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(base + "/api/version", timeout=1).read()
            return
        except Exception:
            time.sleep(0.3)
    raise RuntimeError("服务没有起来")


def start(switch: str | None) -> tuple[subprocess.Popen, str]:
    env = dict(os.environ)
    env.update({
        "DATA_DIR": str(DATA),
        "DOWNLOAD_ROOT": str(tmp / "dl"),
        "PYTHONPATH": str(ROOT),
    })
    env.pop("PANEL_PASSWORD", None)
    env.pop("PANEL_PASSWORD_FILE", None)
    env.pop("PANEL_RESET_PASSWORD", None)
    if switch is None:
        env.pop("wizard_reset_panel_password", None)
    else:
        env["wizard_reset_panel_password"] = switch
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    wait_up(base)
    return proc, base


def post(base: str, path: str, payload: dict) -> tuple[int, dict]:
    req = urllib.request.Request(base + path, data=json.dumps(payload).encode(),
                                headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def get(base: str, path: str) -> dict:
    with urllib.request.urlopen(base + path, timeout=5) as resp:
        return json.loads(resp.read())


def stop(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


PASSWORD = "Str0ng-2027pass"

# 1) 先用正常流程建一个已设置好的账号
proc, base = start(None)
code, _ = post(base, "/api/setup", {"password": PASSWORD, "confirm_password": PASSWORD})
assert code == 200, code
assert get(base, "/api/session")["setup_pending"] is False
stop(proc)

# 2) 打开重置开关启动 → 回到待设置
proc, base = start("1")
assert get(base, "/api/session")["setup_pending"] is True
assert sorted(p.name for p in DATA.glob("panel_account.json.reset-*")), "旧账号应改名留档"
assert (DATA / ".panel-reset-switch").read_text("utf-8").strip() == "1"
code, _ = post(base, "/api/setup", {"password": PASSWORD, "confirm_password": PASSWORD})
assert code == 200, code
stop(proc)

# 3) 开关仍开着再启动 → 不能把刚设好的密码又清掉
proc, base = start("1")
assert get(base, "/api/session")["setup_pending"] is False, "开关没变化时不应重复重置"
code, _ = post(base, "/api/login", {"username": "admin", "password": PASSWORD})
assert code == 200, code
stop(proc)

# 4) 关掉开关再启动 → 标记清空、账号可用
proc, base = start("0")
assert get(base, "/api/session")["setup_pending"] is False
assert (DATA / ".panel-reset-switch").read_text("utf-8").strip() == ""
code, _ = post(base, "/api/login", {"username": "admin", "password": PASSWORD})
assert code == 200, code
stop(proc)

print("[OK] 重置开关：打开→待设置并留档；不改开关不重复重置；关掉后标记清空")
