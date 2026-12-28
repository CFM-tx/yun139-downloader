"""飞牛应用包静态校验：manifest/权限/资源/入口/启停/图标保持一致。"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "fnos" / "yun139-downloader"

manifest = dict(
    line.split("=", 1) for line in (PKG / "manifest").read_text().splitlines()
    if "=" in line and not line.startswith("#")
)
version = re.search(r'__version__ = "([^"]+)"', (ROOT / "app" / "__init__.py").read_text()).group(1)
assert manifest["appname"] == "yun139-downloader"
assert manifest["version"] == version, (manifest["version"], version)
assert manifest["service_port"] == "8500"
assert manifest["desktop_applaunchname"] == "yun139-downloader.main"
assert manifest["desktop_uidir"] == "ui"
print("[OK] manifest：", manifest["display_name"], manifest["version"])

privilege = json.loads((PKG / "config" / "privilege").read_text())
# 生命周期脚本要以 root 给数据/下载目录 chown，容器本身仍按 /data 属主降权
assert privilege["defaults"]["run-as"] == "root"
assert privilege["username"] == "docker-yun139-downloader"
for cb in ("install_callback", "upgrade_callback", "config_callback"):
    assert (PKG / "cmd" / cb).exists(), cb
assert (PKG / "cmd" / "grant_acl.sh").exists(), "目录授权要复用 grant_acl.sh"
for cb in ("install_callback", "upgrade_callback", "config_callback"):
    body = (PKG / "cmd" / cb).read_text()
    assert "grant_acl.sh" in body, f"{cb} 要走 grant_acl.sh"
    # 递归 chown 会把用户自己目录里的文件全改成包用户（实测 775 → 705），只允许对 /data 递归
    for line in body.splitlines():
        if "chown -R" in line:
            assert "TRIM_PKGVAR" in line or "data" in line, f"{cb} 不许递归 chown 用户目录: {line.strip()}"
print("[OK] privilege：root 生命周期脚本 + 授权走 grant_acl.sh，不递归 chown")

resource = json.loads((PKG / "config" / "resource").read_text())
# 容器改由 cmd/main 自己管（要用授权目录生成 override），不能再声明 docker-project，
# 否则应用中心会用自己的 compose 拉起容器，动态挂载永远不生效
assert "docker-project" not in resource, resource
assert [s["name"] for s in resource["data-share"]["shares"]] == ["downloads", "downloads2"]
assert resource["api-scope"] == ["trim.system.getPlatformConfig"]
assert (PKG / "cmd" / "storage.sh").exists()
assert manifest.get("disable_authorization_path", "").lower() == "false", "要显式声明可访问文件"
print("[OK] resource：无 docker-project、双共享、授权目录设置已声明")

for wiz in ("install", "config"):
    steps = json.loads((PKG / "wizard" / wiz).read_text())
    fields = [i["field"] for st in steps for i in st["items"] if "field" in i]
    assert fields == ["wizard_download_dir", "wizard_download_dir2"], (wiz, fields)
print("[OK] wizard：安装/配置都有主目录与第二目录")

ui = json.loads((PKG / "app" / "ui" / "config").read_text())[".url"]["yun139-downloader.main"]
assert ui["port"] == manifest["service_port"] and ui["type"] == "iframe"
print("[OK] 桌面入口：", ui["title"], "port", ui["port"])

compose = (PKG / "app" / "docker" / "docker-compose.yaml").read_text()
assert f"yun139-downloader:{version}" in compose
assert "container_name: yun139-downloader" in compose
assert "${TRIM_SERVICE_PORT:-8500}:8500" in compose
assert "${wizard_download_dir:-/var/apps/yun139-downloader/shares/downloads}:/downloads" in compose
assert "${wizard_download_dir2:-/var/apps/yun139-downloader/shares/downloads2}:/downloads2" in compose
assert "TRIM_DATA_ACCESSIBLE_PATHS" in compose, "授权目录要透传进容器，面板才能识别"
assert "PUID: \"${PUID:-}\"" in compose and "1000:1001" not in compose
assert "/var/run/trim_open_gateway_apiscope.socket" in compose
print("[OK] compose：镜像版本、端口、双下载目录、授权目录透传、无写死 PUID")

main = (PKG / "cmd" / "main").read_text()
assert "CONTAINER_NAME=\"yun139-downloader\"" in main
assert "State.Running" in main and "exit 3" in main
assert "storage.sh" in main, "启动前必须先跑 storage.sh 生成挂载"
assert "compose.override.yaml" in main
assert (PKG / "cmd" / "main").stat().st_mode & 0o111
assert (PKG / "cmd" / "storage.sh").stat().st_mode & 0o111
print("[OK] cmd/main：自己 up 容器、启动前生成 override")

for name, size in (("ICON.PNG", 64), ("ICON_256.PNG", 256)):
    raw = (PKG / name).read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    assert int.from_bytes(raw[16:20], "big") == size
print("[OK] 图标：64 / 256 PNG")

import shutil
import subprocess

fnpack = shutil.which("fnpack")
if fnpack:
    out = subprocess.run([fnpack, "build", "--nosign"], cwd=PKG,
                         capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr
    assert (PKG / "yun139-downloader.fpk").exists()
    print("[OK] fnpack 构建通过")
else:
    print("[SKIP] 未安装 fnpack，跳过实际打包")

print("\n飞牛应用包校验全部通过")
