"""版本检查：让面板自己知道有没有新版本，不用每次去翻 release 页。

只做只读查询，不碰容器、不碰镜像，也不写任何文件：

- 首选 GitHub tags 接口（`/repos/.../tags`），匿名可用、无 token；
- GitHub 抽风或限流时退回 GHCR 的 tag 列表（`/v2/<repo>/tags/list`）；
- 结果在进程内缓存 30 分钟，面板反复刷新不会把接口刷爆；
- 任何失败都不抛异常，只把原因写进 `error` 字段，面板照常显示「检查失败」。
"""

from __future__ import annotations

import os
import re
import time

import httpx

from . import __version__

REPO = "cfm-tx/yun139-downloader"
GITHUB_TAGS = f"https://api.github.com/repos/{REPO}/tags?per_page=30"
GHCR_API = "https://ghcr.io"
CACHE_TTL = int(os.environ.get("UPDATE_CACHE_TTL", "1800") or 1800)
# 允许自建镜像仓库：只影响「怎么更新」的提示文案，不影响版本比较
IMAGE = os.environ.get("UPDATE_IMAGE", f"ghcr.io/{REPO}").strip()
RELEASES_URL = f"https://github.com/{REPO}/releases"

_TAG_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_cache: dict = {"at": 0.0, "data": None}


def parse_version(text: str) -> tuple[int, int, int] | None:
    """把 `v2.3.8` / `2.3.8` 解析成元组，其它形态（预发布、带后缀）一律返回 None。"""
    m = _TAG_RE.match((text or "").strip())
    if not m:
        return None
    return tuple(int(x) for x in m.groups())  # type: ignore[return-value]


def is_newer(candidate: str, current: str = __version__) -> bool:
    c, n = parse_version(candidate), parse_version(current)
    if not c or not n:
        return False
    # 只跟同一主版本比较：1.0.0 是首个正式版，2.x 全部是内部测试 tag，
    # 不应该让正式版用户被提示「可以更新到 2.3.9」。
    if c[0] != n[0]:
        return False
    return c > n


def _tags_from_github(timeout: float) -> list[str]:
    with httpx.Client(timeout=timeout, follow_redirects=True,
                      headers={"Accept": "application/vnd.github+json",
                               "User-Agent": "yun139-downloader"}) as cli:
        resp = cli.get(GITHUB_TAGS)
        resp.raise_for_status()
        return [str(item.get("name", "")) for item in resp.json() if isinstance(item, dict)]


def _tags_from_ghcr(timeout: float) -> list[str]:
    with httpx.Client(timeout=timeout, follow_redirects=True,
                      headers={"User-Agent": "yun139-downloader"}) as cli:
        tok = cli.get(f"{GHCR_API}/token",
                      params={"scope": f"repository:{REPO}:pull"})
        tok.raise_for_status()
        token = tok.json().get("token") or tok.json().get("access_token") or ""
        resp = cli.get(f"{GHCR_API}/v2/{REPO}/tags/list",
                       headers={"Authorization": f"Bearer {token}"})
        resp.raise_for_status()
        return [str(t) for t in resp.json().get("tags", [])]


def latest_version(force: bool = False, timeout: float = 8.0) -> dict:
    """返回 {latest, source, error}。失败时 latest 为空字符串，不抛异常。"""
    now = time.time()
    if not force and _cache["data"] and now - _cache["at"] < CACHE_TTL:
        return _cache["data"]

    result = {"latest": "", "source": "", "error": ""}
    current = parse_version(__version__)
    major = current[0] if current else None
    for name, fetch in (("github-tags", _tags_from_github), ("ghcr-tags", _tags_from_ghcr)):
        try:
            versions = [(parse_version(t), t) for t in fetch(timeout)]
            # 只认同主版本：1.x 是正式线，2.x 是早期内部测试 tag，不能拿来提示升级
            versions = [v for v in versions if v[0] and v[0][0] == major]
            if versions:
                best = max(versions, key=lambda v: v[0])
                result = {"latest": best[1], "source": name, "error": ""}
                break
            result["error"] = f"{name} 没有与当前主版本（{major}）匹配的版本标签"
        except Exception as exc:  # 网络/限流/解析，一律降级
            result["error"] = f"{name} 失败：{type(exc).__name__}"

    _cache.update({"at": now, "data": result})
    return result


def status(force: bool = False) -> dict:
    info = latest_version(force=force)
    latest = info["latest"]
    has_update = is_newer(latest)
    return {
        "current": __version__,
        "latest": latest,
        "has_update": has_update,
        "source": info["source"],
        "error": info["error"],
        "checked_at": int(_cache["at"] or time.time()),
        "image": IMAGE,
        "releases_url": RELEASES_URL,
        "self_update": False,  # 面板不改容器，只给更新方式和命令
    }
