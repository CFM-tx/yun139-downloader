"""系统识别冒烟：飞牛、群晖、Unraid、内核线索、显式覆盖与未知兜底。"""

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import sysinfo

tmp = Path(tempfile.mkdtemp(prefix="yun139-os-"))


def fake_root(name: str, files: dict[str, str] | None = None, dirs: tuple = ()) -> Path:
    base = tmp / name
    for rel, text in (files or {}).items():
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, "utf-8")
    for rel in dirs:
        (base / rel).mkdir(parents=True, exist_ok=True)
    base.mkdir(parents=True, exist_ok=True)
    return base


# 1) 未知环境：没有环境变量、没有标记、通用内核 → 通用 Linux，不瞎猜
r = sysinfo.detect(root=fake_root("empty"), kernel="6.6.0-30-generic",
                   hostname="box", env={})
assert r["id"] == "generic" and r["name"] == "通用 Linux" and r["signals"] == [], r
print("[OK] 无任何线索时如实返回「通用 Linux」")

# 2) 飞牛应用包注入的环境变量
r = sysinfo.detect(root=fake_root("empty"), kernel="6.18.18.c1191-trim",
                   hostname="nas", env={"FNOS_APP_NAME": "yun139-downloader"})
assert r["id"] == "fnos", r
assert any("FNOS_APP_NAME" in s for s in r["signals"]), r
print("[OK] FNOS_APP_NAME 环境变量识别为飞牛 fnOS")

# 3) 容器里看不到宿主文件，只能靠内核 -trim 后缀
r = sysinfo.detect(root=fake_root("empty"), kernel="6.18.18.c1191-trim",
                   hostname="fnOS-device", env={})
assert r["id"] == "fnos" and "内核" in r["signals"][0], r
print("[OK] 内核串带 -trim 时识别为飞牛 fnOS")

# 4) 裸机 / 宿主目录可见：/usr/trim
r = sysinfo.detect(root=fake_root("fnos", dirs=("usr/trim",)),
                   kernel="6.12.18-trim", hostname="device", env={})
assert r["id"] == "fnos" and "/usr/trim" in r["signals"][0], r
print("[OK] 存在 /usr/trim 识别为飞牛 fnOS")

# 5) 群晖：/etc.defaults/VERSION 取版本号
r = sysinfo.detect(root=fake_root("dsm", {
    "etc.defaults/VERSION": 'majorversion="7"\nminorversion="2"\nproductversion="7.2.2"\n',
    "etc/synoinfo.conf": "unique=synology\n"}),
    kernel="4.4.302+", hostname="DiskStation", env={})
assert r["id"] == "synology" and r["version"] == "7.2" and r["label"] == "群晖 DSM 7.2", r
print("[OK] 群晖 DSM 识别与版本提取：", r["label"])

# 6) Unraid
r = sysinfo.detect(root=fake_root("unraid", {"etc/unraid-version": 'version="6.12.10"\n'}),
                   kernel="6.6.78-Unraid", hostname="tower", env={})
assert r["id"] == "unraid" and r["version"] == "6.12.10" and r["label"] == "Unraid 6.12.10", r
print("[OK] Unraid 识别与版本提取：", r["label"])

# 7) 显式覆盖优先于一切猜测
r = sysinfo.detect(root=fake_root("dsm2", {"etc/synoinfo.conf": "x\n"}),
                   kernel="4.4.302+", hostname="DiskStation",
                   env={"NAS_TYPE": "qnap"})
assert r["id"] == "qnap" and r["signals"][0].startswith("环境变量"), r
print("[OK] NAS_TYPE 显式覆盖生效（", r["name"], "）")

r = sysinfo.detect(root=fake_root("custom", dirs=(".dockerenv",)),
                   kernel="6.1.0", hostname="vps", env={"NAS_TYPE": "极空间-Z4"})
assert r["id"] == "custom" and r["name"] == "极空间-z4" and r["container"] is True, r
print("[OK] 未知类型按自定义名称展示，并识别出容器环境")

# 8) describe() 一行描述
line = sysinfo.describe(r)
assert "极空间" in line and "容器" in line, line
print("[OK] 一行描述：", line)

# 9) 真实环境自检：至少有 id 与 label
real = sysinfo.detect()
assert real["id"] and real["label"], real
print("[OK] 当前环境：", sysinfo.describe(real))

print("\n系统识别测试全部通过")
