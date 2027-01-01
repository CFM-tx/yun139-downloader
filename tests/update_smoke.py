"""版本检查冒烟：版本比较、上游失败降级、/api/update 返回结构与缓存。"""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="yun139-update-"))
os.environ["DATA_DIR"] = str(tmp / "data")
os.environ["DOWNLOAD_ROOT"] = str(tmp / "dl")
os.environ["PANEL_PASSWORD"] = "test-token-1234"
os.environ["UPDATE_CACHE_TTL"] = "1800"
Path(os.environ["DATA_DIR"]).mkdir(parents=True, exist_ok=True)
Path(os.environ["DOWNLOAD_ROOT"]).mkdir(parents=True, exist_ok=True)

from fastapi.testclient import TestClient  # noqa: E402

import app.update as up  # noqa: E402
from app import __version__  # noqa: E402
from app.main import app  # noqa: E402

ok = 0


def check(name, cond, detail=""):
    global ok
    if not cond:
        print(f"[FAIL] {name} {detail}")
        raise SystemExit(1)
    ok += 1
    print(f"[OK] {name}")


# ---------- 纯函数 ----------
check("parse v 前缀", up.parse_version("v2.3.8") == (2, 3, 8))
check("parse 无前缀", up.parse_version("2.3.8") == (2, 3, 8))
check("parse 预发布忽略", up.parse_version("v2.3.8-rc1") is None)
check("parse 垃圾输入", up.parse_version("latest") is None)
check("同主版本更高算新", up.is_newer("v1.0.1", "1.0.0"))
check("跨主版本不算新（2.x 是内部测试）", up.is_newer("v2.3.10", "1.0.0") is False)
check("2.3.8 不比 2.3.8 新", not up.is_newer("v2.3.8", "2.3.8"))
check("2.4.0 比 2.3.99 新", up.is_newer("2.4.0", "2.3.99"))


# ---------- 上游行为（把网络换成本地假数据） ----------
real_gh, real_ghcr = up._tags_from_github, up._tags_from_ghcr


def fake_tags(tags):
    return lambda timeout: list(tags)


# 不要写死版本号：每次抬版本后这里要自然跟着走，否则一发布测试就红
_v = [int(x) for x in __version__.split(".")]
NEWER = f"v{_v[0]}.{_v[1]}.{_v[2] + 1}"

up._tags_from_github = fake_tags(["v1.0.0", NEWER, "v2.3.9", "v2.3.10", "nightly"])
up._tags_from_ghcr = fake_tags(["1.0.5"])
info = up.status(force=True)
check("取到同主版本最高", info["latest"] == NEWER, info)
check("2.x 内部测试 tag 被忽略", info["latest"] != "v2.3.10", info)
check("识别出新版本", info["has_update"] is True)
check("来源标注 github", info["source"] == "github-tags", info)

# 缓存：把 gh 改成会炸的函数，非 force 时必须还读缓存
up._tags_from_github = lambda timeout: (_ for _ in ()).throw(RuntimeError("boom"))
cached = up.status()
check("非 force 走缓存", cached["latest"] == NEWER, cached)

# GitHub 挂掉时降级到 GHCR
cached = up.status(force=True)
check("降级到 ghcr", cached["source"] == "ghcr-tags", cached)
check("降级版本可比", up.parse_version(cached["latest"]) == (1, 0, 5))

# 两边都挂：不抛异常，只留错误信息
up._tags_from_ghcr = lambda timeout: (_ for _ in ()).throw(RuntimeError("boom"))
dead = up.status(force=True)
check("上游全挂不崩", dead["latest"] == "" and dead["has_update"] is False, dead)
check("上游全挂带错误", "失败" in dead["error"], dead)

# ---------- HTTP 接口 ----------
up._tags_from_github = fake_tags([f"v{__version__}"])
up._tags_from_ghcr = fake_tags([])
with TestClient(app) as c:
    r = c.post("/api/login", json={"username": "admin",
                                   "password": os.environ["PANEL_PASSWORD"]})
    assert r.status_code == 200, r.text
    r = c.get("/api/update?force=1")
    check("GET /api/update 200", r.status_code == 200, r.text)
    body = r.json()
    for key in ("current", "latest", "has_update", "source", "checked_at",
                "image", "releases_url", "self_update"):
        check(f"字段 {key}", key in body, body)
    check("current 与包版本一致", body["current"] == __version__)
    check("同版本不提示更新", body["has_update"] is False, body)

up._tags_from_github, up._tags_from_ghcr = real_gh, real_ghcr
print(f"\n版本检查冒烟全部通过（{ok} 项）")
