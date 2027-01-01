"""安装回调的共享目录冒烟（不依赖飞牛）：软链指向平台共享目录，缺失时自建。"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CMD = ROOT / "fnos" / "yun139-downloader" / "cmd"
FAILED = []


def check(name, cond, extra=""):
    print(("[OK] " if cond else "[FAIL] ") + name + ("" if cond else f" {extra}"))
    if not cond:
        FAILED.append(name)


def run(tmp: Path, share_env: str) -> subprocess.CompletedProcess:
    root = tmp / "apps" / "yun139-downloader"
    root.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({
        "TRIM_APPDEST": str(root / "target"),
        "TRIM_DATA_SHARE_PATHS": share_env,
        "TRIM_TEMP_LOGFILE": str(tmp / "log"),
    })
    # cmd/ 只有官方 9 个生命周期脚本，共享目录逻辑已并入 install_callback
    return subprocess.run(["bash", str(CMD / "install_callback")], env=env,
                          capture_output=True, text=True)


tmp = Path(tempfile.mkdtemp())
platform_dir = tmp / "vol1" / "@appshare"
(platform_dir / "downloads").mkdir(parents=True)
(platform_dir / "downloads2").mkdir(parents=True)

res = run(tmp, f"{platform_dir}/downloads:{platform_dir}/downloads2")
check("安装回调执行成功", res.returncode == 0, res.stderr)
link = tmp / "apps" / "yun139-downloader" / "share" / "downloads"
check("downloads 软链指向平台共享目录", link.is_symlink() and link.resolve() == (platform_dir / "downloads").resolve(), str(link))
link2 = tmp / "apps" / "yun139-downloader" / "share" / "downloads2"
check("downloads2 软链建立", link2.exists())
check("软链目录可用（写入测试）", (lambda p: (p / "probe.txt").write_text("x") or True)(link))

# 平台没给共享路径时：退化为自建目录，不报错
tmp2 = Path(tempfile.mkdtemp())
res2 = run(tmp2, "")
check("无共享路径时不失败", res2.returncode == 0, res2.stderr)
selfdir = tmp2 / "apps" / "yun139-downloader" / "share" / "downloads"
check("无共享路径时自建可写目录", selfdir.is_dir() and os.access(selfdir, os.W_OK))

# 已存在的软链不重复创建（幂等）
res3 = run(tmp, f"{platform_dir}/downloads:{platform_dir}/downloads2")
check("重复执行幂等", res3.returncode == 0 and link.is_symlink())

# docker 自动建出来的空目录（属主不是包用户，容器里写不进去）要换成共享目录软链
tmp3 = Path(tempfile.mkdtemp())
share3 = tmp3 / "apps" / "yun139-downloader" / "share"
(share3 / "downloads").mkdir(parents=True)
res4 = run(tmp3, f"{platform_dir}/downloads:{platform_dir}/downloads2")
link3 = share3 / "downloads"
check("空目录被替换成软链", link3.is_symlink() and link3.resolve() == (platform_dir / "downloads").resolve(), str(link3))

# 已经有文件的自建目录不能被改成软链（否则用户文件在共享目录里"消失"）
tmp4 = Path(tempfile.mkdtemp())
share4 = tmp4 / "apps" / "yun139-downloader" / "share"
(share4 / "downloads").mkdir(parents=True)
(share4 / "downloads" / "keep.txt").write_text("data", encoding="utf-8")
res5 = run(tmp4, f"{platform_dir}/downloads:{platform_dir}/downloads2")
link4 = share4 / "downloads"
check("有内容的目录保持原样", link4.is_dir() and not link4.is_symlink())
check("有内容的目录文件未丢", (link4 / "keep.txt").read_text("utf-8") == "data")

# 软链指向的旧共享目录（换存储卷后失效）要更新到新目标
tmp5 = Path(tempfile.mkdtemp())
share5 = tmp5 / "apps" / "yun139-downloader" / "share"
share5.mkdir(parents=True)
stale = tmp5 / "vol0" / "@appshare" / "downloads"
stale.mkdir(parents=True)
(share5 / "downloads").symlink_to(stale)
res6 = run(tmp5, f"{platform_dir}/downloads:{platform_dir}/downloads2")
link5 = share5 / "downloads"
check("旧目标软链被更新", link5.is_symlink() and link5.resolve() == (platform_dir / "downloads").resolve(), str(link5))

# data-share 名是「应用名/子目录」，平台也可能把真实目录放在 <应用目录>/share/<应用名>/ 下
tmp6 = Path(tempfile.mkdtemp())
nested = tmp6 / "apps" / "yun139-downloader" / "share" / "yun139-downloader" / "downloads"
nested.mkdir(parents=True)
(tmp6 / "apps" / "yun139-downloader" / "share" / "yun139-downloader" / "downloads2").mkdir()
res7 = subprocess.run(["bash", str(CMD / "install_callback")],
                      env={**os.environ,
                           "TRIM_APPDEST": str(tmp6 / "apps" / "yun139-downloader" / "target"),
                           "TRIM_APPNAME": "yun139-downloader",
                           "TRIM_TEMP_LOGFILE": str(tmp6 / "log")},
                      capture_output=True, text=True)
link6 = tmp6 / "apps" / "yun139-downloader" / "share" / "downloads"
check("带应用名一层的共享目录也能定位",
      res7.returncode == 0 and link6.is_symlink() and link6.resolve() == nested.resolve(),
      str(link6) + " / " + res7.stderr)

print("\n共享目录准备校验通过" if not FAILED else f"\n失败项：{FAILED}")
sys.exit(1 if FAILED else 0)
