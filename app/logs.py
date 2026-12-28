"""面板运行日志：内存环形 + 落盘滚动，最多保留 500 条在内存。

只放运行事件，不记录授权串、Cookie 或完整令牌；诊断包也只导出脱敏配置。
落盘（DATA_DIR/app.log，600，单文件 5MB、保留 2 个历史）用于重启后回看，
启动时会把文件尾部读回内存，所以面板里的日志不再是「重启就清零」。
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

MAX_ITEMS = 500
MAX_BYTES = 5 * 1024 * 1024
BACKUPS = 2
TAIL_BYTES = 256 * 1024

_items: deque[dict] = deque(maxlen=MAX_ITEMS)
_lock = threading.Lock()
_seq = 0
_path: Path | None = None


def init(path: Path | str) -> None:
    """绑定日志文件：创建目录、修正权限，并把文件尾部读回内存。"""
    global _path
    p = Path(path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.exists():
            p.touch()
        os.chmod(p, 0o600)
    except OSError:
        # 数据目录不可写时退化成纯内存模式，不影响主流程
        _path = None
        return
    _path = p
    _load_tail()


def file_path() -> Path | None:
    return _path


def _load_tail() -> None:
    """读最后 TAIL_BYTES 字节，重建最近 MAX_ITEMS 条，避免重启后一片空白。"""
    global _seq
    if not _path:
        return
    try:
        size = _path.stat().st_size
        with _path.open("rb") as fh:
            if size > TAIL_BYTES:
                fh.seek(size - TAIL_BYTES)
                fh.readline()  # 丢掉被截断的首行
            raw = fh.read()
    except OSError:
        return
    rows = []
    for line in raw.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict) or "title" not in item:
            continue
        item.setdefault("level", "info")
        item.setdefault("detail", "")
        item.setdefault("ts", 0)
        item.setdefault("time", "")
        item.setdefault("id", 0)
        rows.append(item)
    if not rows:
        return
    with _lock:
        _items.clear()
        _items.extend(rows[-MAX_ITEMS:])
        _seq = max(int(r.get("id") or 0) for r in rows)


def _rotate() -> None:
    """超过单文件上限就滚动：app.log → app.log.1 → app.log.2。"""
    if not _path:
        return
    try:
        if _path.stat().st_size < MAX_BYTES:
            return
        oldest = _path.with_name(f"{_path.name}.{BACKUPS}")
        oldest.unlink(missing_ok=True)
        for i in range(BACKUPS - 1, 0, -1):
            src = _path.with_name(f"{_path.name}.{i}")
            dst = _path.with_name(f"{_path.name}.{i + 1}")
            if src.exists():
                src.rename(dst)
        _path.rename(_path.with_name(f"{_path.name}.1"))
        _path.touch()
        os.chmod(_path, 0o600)
    except OSError:
        pass


def add(level: str, title: str, detail: str = "") -> dict:
    """level: info / success / warn / error。同时写内存与文件。"""
    global _seq
    level = level if level in ("info", "success", "warn", "error") else "info"
    with _lock:
        _seq += 1
        item = {
            "id": _seq,
            "ts": time.time(),
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "level": level,
            "title": str(title)[:200],
            "detail": str(detail)[:2000],
        }
        _items.append(item)
        if _path:
            try:
                _rotate()
                with _path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(item, ensure_ascii=False) + "\n")
            except OSError:
                pass
        return item


def snapshot(limit: int = MAX_ITEMS, query: str = "", level: str = "") -> dict:
    q = (query or "").strip().lower()
    with _lock:
        rows = list(_items)
    if level:
        rows = [r for r in rows if r["level"] == level]
    if q:
        rows = [r for r in rows if q in (r["title"] + " " + r["detail"]).lower()]
    total = len(rows)
    return {"items": rows[-max(1, min(limit, MAX_ITEMS)):], "total": total}


def clear() -> None:
    """清空内存与当前日志文件；滚动出的 .1/.2 历史保留，便于事后追查。"""
    with _lock:
        _items.clear()
        if _path:
            try:
                _path.write_text("", "utf-8")
                os.chmod(_path, 0o600)
            except OSError:
                pass


def export(path: Path) -> None:
    with _lock:
        rows = list(_items)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), "utf-8")
