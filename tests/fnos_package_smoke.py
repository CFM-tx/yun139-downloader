"""飞牛应用包静态校验：按官方开发文档（Docker 应用范式）核对包结构与启停模型。"""

import json
import re
import shutil
import subprocess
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
# 官方 FAQ：run-as=root 的应用不能上架；容器身份不由 privilege 决定，所以这里是 package
assert privilege["defaults"]["run-as"] == "package", privilege
assert privilege["username"] == "docker-yun139-downloader"
for cb in ("install_callback", "upgrade_callback", "config_callback"):
    assert (PKG / "cmd" / cb).exists(), cb
    body = "\n".join(
        ln for ln in (PKG / "cmd" / cb).read_text().splitlines()
        if not ln.strip().startswith("#")
    )
    assert "trimacl" not in body and "chown" not in body, cb
    assert "docker compose" not in body and "docker-compose" not in body, cb
assert not (PKG / "cmd" / "grant_acl.sh").exists(), "不能依赖未公开的 trimacl"
assert not (PKG / "cmd" / "storage.sh").exists(), "不能自己生成 compose override"
print("[OK] privilege：package 运行，回调无 trimacl/chown/自管容器")

resource = json.loads((PKG / "config" / "resource").read_text())
assert resource["docker-project"]["projects"] == [{"name": "yun139-downloader", "path": "docker"}], resource
assert [s["name"] for s in resource["data-share"]["shares"]] == ["downloads", "downloads2"]
assert resource["api-scope"] == ["trim.system.getPlatformConfig"]
assert manifest.get("disable_authorization_path", "").lower() == "true", "下载目录走向导，不再显示授权目录入口"
print("[OK] resource：docker-project 由平台托管、双共享目录、api-scope 与实现一致")

for wiz in ("install", "config"):
    steps = json.loads((PKG / "wizard" / wiz).read_text())
    fields = [i["field"] for st in steps for i in st["items"] if "field" in i]
    # 安装页只留一个必填项，用户不用做任何选择，直接点确定
    assert fields == ["wizard_download_dir"], (wiz, fields)
    init = {i["field"]: i.get("initValue") for st in steps for i in st["items"] if "field" in i}
    assert init["wizard_download_dir"] == "/var/apps/yun139-downloader/share/downloads", init
    tips = [i["helpText"] for st in steps for i in st["items"] if i.get("type") == "tips"]
    assert any("不用改" in t for t in tips), tips
print("[OK] wizard：只有主下载目录一项，默认值可直接提交")

ui = json.loads((PKG / "app" / "ui" / "config").read_text())[".url"]["yun139-downloader.main"]
assert ui["port"] == manifest["service_port"] and ui["type"] == "iframe"
print("[OK] 桌面入口：", ui["title"], "port", ui["port"])

compose = (PKG / "app" / "docker" / "docker-compose.yaml").read_text()
assert f"yun139-downloader:{version}" in compose
assert "container_name: yun139-downloader" in compose
assert "${TRIM_SERVICE_PORT:-8500}:8500" in compose
assert "${wizard_download_dir:-/var/apps/yun139-downloader/share/downloads}:/downloads" in compose
assert "${wizard_download_dir2:-/var/apps/yun139-downloader/share/downloads2}:/downloads2" in compose
assert "shares/" not in compose, "挂载路径要用官方 share 软链"
assert 'PUID: "${PUID:-}"' in compose and "1000:1001" not in compose
assert "/var/run/trim_open_gateway_apiscope.socket" in compose
print("[OK] compose：镜像版本、端口、双下载目录、无写死 PUID")

main = (PKG / "cmd" / "main").read_text()
main_code = "\n".join(
    ln for ln in main.splitlines() if not ln.strip().startswith("#")
)
assert ("docker compose" not in main_code and "docker-compose" not in main_code), "Docker 应用由平台启停，cmd/main 不许自己起容器"
assert "api/version" in main or "/dev/tcp" in main, "status 用端口/健康端点探测"
assert "exit 3" in main
assert (PKG / "cmd" / "main").stat().st_mode & 0o111
assert (PKG / "cmd" / "prepare_share.sh").exists()
print("[OK] cmd/main：只做 status，启停交平台")

for name, size in (("ICON.PNG", 64), ("ICON_256.PNG", 256)):
    raw = (PKG / name).read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    assert int.from_bytes(raw[16:20], "big") == size
print("[OK] 图标：64 / 256 PNG")

for page in ("privacy.html", "terms.html"):
    assert (ROOT / "app" / "static" / page).exists(), page
print("[OK] 隐私政策与用户协议页面存在")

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
