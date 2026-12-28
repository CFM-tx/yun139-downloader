"""配置来源的冒烟测试：环境变量只做首次默认，面板保存的值优先。

旧行为是每次加载都用 env 覆盖 config.json，导致面板改完一重启就变回去，
而且 save() 还会把 env 值写回配置。

运行：python tests/config_env_smoke.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="cfg-env-smoke-"))
os.environ["DATA_DIR"] = str(tmp)
os.environ["DOWNLOAD_ROOT"] = "/downloads2"
os.environ["MAX_TASKS"] = "5"

failed = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("[OK] " if cond else "[FAIL] ") + name + ("" if cond else f" {extra}"))
    if not cond:
        failed.append(name)


from app import config as cfgmod  # noqa: E402

# 1) 首次安装：没有 config.json，env 生效
cfg = cfgmod.load()
check("首次加载使用 env 默认值", cfg["download_root"] == "/downloads2" and cfg["max_tasks"] == 5, cfg)

# 2) 用户在面板里改过并保存：之后 env 不再覆盖
cfg["download_root"] = "/mnt/auth0"
cfg["max_tasks"] = 3
cfgmod.save(cfg)
os.environ["DOWNLOAD_ROOT"] = "/downloads"
os.environ["MAX_TASKS"] = "1"
cfg2 = cfgmod.load()
check("面板保存的值优先于 env", cfg2["download_root"] == "/mnt/auth0", cfg2["download_root"])
check("数值型同样不被 env 覆盖", cfg2["max_tasks"] == 3, cfg2["max_tasks"])

# 3) 配置文件里缺这个键时，env 仍然能补上（升级后新增字段的场景）
stored = json.loads((tmp / "config.json").read_text("utf-8"))
stored.pop("download_root", None)
(tmp / "config.json").write_text(json.dumps(stored), "utf-8")
cfg3 = cfgmod.load()
check("缺失键回落到 env", cfg3["download_root"] == "/downloads", cfg3["download_root"])

# 4) 密文字段仍然解密（save 后能读回）
cfg3["authorization"] = "Basic-demo-token"
cfgmod.save(cfg3)
cfg4 = cfgmod.load()
check("授权串加密后可读回", cfg4["authorization"] == "Basic-demo-token", repr(cfg4["authorization"]))
check("磁盘上不是明文", "Basic-demo-token" not in (tmp / "config.json").read_text("utf-8"))

print()
shutil.rmtree(tmp, ignore_errors=True)
if failed:
    print(f"失败 {len(failed)} 项：", ", ".join(failed))
    sys.exit(1)
print("配置来源校验全部通过")
