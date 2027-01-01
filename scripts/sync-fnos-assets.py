#!/usr/bin/env python3
"""把应用图标从唯一来源（app/static）同步到飞牛应用包目录。

图标只在 app/static/icon-256.png、app/static/icon-64.png 维护一份，
包内需要的 ICON_256.PNG / ICON.PNG / app/ui/images/icon_{256,64}.png 全部由本脚本生成，
这些生成文件不入库（见 .gitignore），打包前由 scripts/build-fpk.sh 调用。
"""
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "app" / "static"
PKG = ROOT / "fnos" / "yun139-downloader"

# (源文件, 目标路径)：字节级复制，不重采样，避免图标被二次压缩
PAIRS = [
    ("icon-256.png", PKG / "ICON_256.PNG"),
    ("icon-64.png", PKG / "ICON.PNG"),
    ("icon-256.png", PKG / "app" / "ui" / "images" / "icon_256.png"),
    ("icon-64.png", PKG / "app" / "ui" / "images" / "icon_64.png"),
]


def main() -> int:
    for name, dst in PAIRS:
        src = SRC_DIR / name
        if not src.is_file():
            print(f"缺少图标源文件：{src}", file=sys.stderr)
            return 1
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        print(f"{src.relative_to(ROOT)} -> {dst.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
