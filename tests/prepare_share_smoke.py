"""共享目录准备脚本的冒烟测试（不依赖飞牛）：软链指向平台共享目录，缺失时自建。"""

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
    script = f"""
    APP_ROOT="{root}"
    SHARE_ROOT="{root}/share"
    say() {{ echo "[t] $*" >>"$TRIM_TEMP_LOGFILE"; }}
    . "{CMD}/prepare_share.sh"
    ensure_share_path downloads
    ensure_share_path downloads2
    """
    return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)


tmp = Path(tempfile.mkdtemp())
platform_dir = tmp / "vol1" / "@appshare"
(platform_dir / "downloads").mkdir(parents=True)
(platform_dir / "downloads2").mkdir(parents=True)

res = run(tmp, f"{platform_dir}/downloads:{platform_dir}/downloads2")
check("脚本执行成功", res.returncode == 0, res.stderr)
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

print("\n共享目录准备校验通过" if not FAILED else f"\n失败项：{FAILED}")
sys.exit(1 if FAILED else 0)
