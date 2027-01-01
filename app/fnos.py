"""飞牛 fnOS 开放 API 的最小接入：读取系统语言与版本。

只在以 .fpk 安装、且系统注入了 TRIM_API_TOKEN 时生效；Docker 独立部署会
因为 socket 或 token 不存在而直接跳过，不影响原有功能。
"""

from __future__ import annotations

import itertools
import os
from pathlib import Path

import httpx

SOCKET = Path("/var/run/trim_open_gateway_apiscope.socket")
APP_NAME = os.environ.get("FNOS_APP_NAME", "yun139-downloader")

# 官方要求 reqId 每次调用唯一，便于平台侧串联请求与响应；这里用单调计数拼接前缀，
# 既唯一又不必依赖时间精度（同一毫秒内多次调用也不会撞号）。
_REQ_SEQ = itertools.count(1)


def available() -> bool:
    return bool(os.environ.get("TRIM_API_TOKEN")) and SOCKET.exists()


def platform_config(timeout: float = 5.0) -> dict:
    """调用 trim.system.getPlatformConfig；失败返回带 error 的空结果。"""
    token = os.environ.get("TRIM_API_TOKEN") or ""
    if not token or not SOCKET.exists():
        return {}
    payload = {
        "reqId": f"{APP_NAME}-{next(_REQ_SEQ)}",
        "req": "trim.system.getPlatformConfig",
        "appName": APP_NAME,
        "data": {},
    }
    try:
        transport = httpx.HTTPTransport(uds=str(SOCKET))
        with httpx.Client(transport=transport, timeout=timeout,
                          trust_env=False) as client:
            r = client.post("http://localhost/api/v1/trimapp", json=payload,
                            headers={"Authorization": f"Bearer {token}"})
            r.raise_for_status()
            body = r.json()
        if body.get("code") != 0:
            return {"error": body.get("msg") or f"code={body.get('code')}"}
        data = body.get("data") or {}
        return {
            "system_language": data.get("systemLanguage", ""),
            "system_version": data.get("systemVersion", ""),
        }
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}
