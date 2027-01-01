"""仓库目录规范校验：按飞牛开发者平台规范约束包结构，并守住仓库的分层。

跑法：python tests/layout_smoke.py
"""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "fnos" / "yun139-downloader"

# ---------- 仓库根：只允许约定的入口文件与分层目录 ----------
root_files = {
    ".dockerignore", ".env.example", ".gitattributes", ".gitignore",
    "CHANGELOG.md", "LICENSE", "README.md",
    "docker-compose.yml", "docker-compose.deploy.yml",
    "requirements.txt",
}
root_dirs = {".github", "app", "docker", "docs", "fnos", "scripts", "tests"}

actual = {p.name for p in ROOT.iterdir() if p.name != ".git"}
extra = actual - root_files - root_dirs
assert not extra, f"根目录出现了不该放的东西：{sorted(extra)}"
missing = (root_files | root_dirs) - actual
assert not missing, f"根目录缺少约定项：{sorted(missing)}"
print("[OK] 根目录只有约定入口文件与分层目录，无散装文件")

# 历史发布说明只放 docs/releases/
stray_releases = [p.name for p in ROOT.glob("v*-*.md")]
assert not stray_releases, f"发布说明不应待在根目录：{stray_releases}"
releases = sorted((ROOT / "docs" / "releases").glob("v*-*.md"))
assert len(releases) >= 6, releases
print(f"[OK] 发布说明归档到 docs/releases/（{len(releases)} 份）")

# 镜像与入口脚本只在 docker/
assert (ROOT / "docker" / "Dockerfile").is_file()
assert (ROOT / "docker" / "entrypoint.py").is_file()
assert not (ROOT / "Dockerfile").exists(), "Dockerfile 应只在 docker/ 下"
assert not (ROOT / "docker-entrypoint.py").exists(), "入口脚本应只在 docker/ 下"
dockerfile = (ROOT / "docker" / "Dockerfile").read_text("utf-8")
assert "COPY docker/entrypoint.py ./docker-entrypoint.py" in dockerfile
print("[OK] 镜像构建集中在 docker/（Dockerfile + entrypoint.py）")

# 构建脚本只在 scripts/
build_sh = ROOT / "scripts" / "build-fpk.sh"
sync_py = ROOT / "scripts" / "sync-fnos-assets.py"
assert build_sh.is_file() and os.access(build_sh, os.X_OK), "打包脚本缺失或不可执行"
assert sync_py.is_file()
for legacy in (ROOT / "fnos" / "build.sh", ROOT / "fnos" / "sync-assets.py"):
    assert not legacy.exists(), f"构建脚本不该留在 fnos/：{legacy}"
body = build_sh.read_text("utf-8")
assert "scripts/sync-fnos-assets.py" in body and "fnos/yun139-downloader" in body
print("[OK] 打包与资产脚本集中在 scripts/")

# 包目录 = 唯一 appname 目录，且与 manifest 一致
manifest = dict(
    line.split("=", 1) for line in (PKG / "manifest").read_text().splitlines()
    if "=" in line and not line.startswith("#")
)
assert {p.name for p in (ROOT / "fnos").iterdir()} == {manifest["appname"]}, "(fnos 下只应有 appname 目录)"
print("[OK] fnos/ 下只有包目录，名字与 manifest.appname 一致：", manifest["appname"])

# ---------- 包根：官方规范列出的条目 ----------
pkg_entries = {p.name for p in PKG.iterdir() if p.name != "yun139-downloader.fpk"}
allowed_pkg = {"manifest", "ICON.PNG", "ICON_256.PNG", "app", "cmd", "config", "wizard"}
assert pkg_entries <= allowed_pkg, f"包根出现规范外条目：{sorted(pkg_entries - allowed_pkg)}"
assert allowed_pkg - pkg_entries == set(), f"包根缺少规范条目：{sorted(allowed_pkg - pkg_entries)}"
print("[OK] 包根只有 manifest / ICON*.PNG / app / cmd / config / wizard")

lifecycle = {
    "install_init", "install_callback", "main",
    "upgrade_init", "upgrade_callback",
    "uninstall_init", "uninstall_callback",
    "config_init", "config_callback",
}
cmd_entries = {p.name for p in (PKG / "cmd").iterdir()}
assert lifecycle <= cmd_entries, f"缺少生命周期脚本：{sorted(lifecycle - cmd_entries)}"
assert cmd_entries == lifecycle, f"cmd/ 必须恰好是官方 9 个生命周期脚本：多出 {sorted(cmd_entries - lifecycle)}，缺少 {sorted(lifecycle - cmd_entries)}"
for name in sorted(lifecycle):
    assert os.access(PKG / "cmd" / name, os.X_OK), f"cmd/{name} 不可执行"
print("[OK] cmd/ = 官方 9 个生命周期脚本，全部可执行，没有多余文件")

assert {p.name for p in (PKG / "config").iterdir()} == {"privilege", "resource"}
assert {p.name for p in (PKG / "wizard").iterdir()} <= {"install", "upgrade", "uninstall", "config"}
assert {p.name for p in (PKG / "app").iterdir()} == {"docker", "ui"}
assert {p.name for p in (PKG / "app" / "ui").iterdir()} == {"config", "images"}
print("[OK] config/、wizard/、app/ 下没有多余文件")

# ---------- 引用一致性：CI 与 compose 都指向 docker/Dockerfile ----------
workflow = (ROOT / ".github" / "workflows" / "docker.yml").read_text("utf-8")
assert "file: ./docker/Dockerfile" in workflow, "CI 未指定 docker/Dockerfile"
for compose in ("docker-compose.yml", "docker-compose.deploy.yml"):
    text = (ROOT / compose).read_text("utf-8")
    assert "dockerfile: docker/Dockerfile" in text, f"{compose} 未指向 docker/Dockerfile"
print("[OK] CI 与两套 compose 都指向 docker/Dockerfile")

# ---------- 图标：一份来源，四份生成 ----------
before = {p: (PKG / p).read_bytes() for p in ("ICON.PNG", "ICON_256.PNG")}
out = subprocess.run([sys.executable, str(sync_py)], capture_output=True, text=True, check=False)
assert out.returncode == 0, out.stderr
for name, size in (("ICON.PNG", 64), ("ICON_256.PNG", 256)):
    raw = (PKG / name).read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    assert int.from_bytes(raw[16:20], "big") == size, name
    assert raw == before[name], "同步脚本应字节级复制、不重采样"
src = (ROOT / "app" / "static" / "icon-64.png").read_bytes()
assert (PKG / "ICON.PNG").read_bytes() == src
assert (PKG / "app" / "ui" / "images" / "icon_64.png").read_bytes() == src
print("[OK] 图标唯一来源在 app/static，包内四份由脚本生成且字节一致")

print("\n仓库目录规范校验通过")
