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
# 官方：username/groupname 省略时按 manifest.appname 生成，不要自己另起名字
assert "username" not in privilege and "groupname" not in privilege, privilege
assert "join-groups" not in privilege["defaults"], "没有 GPU/设备组需求就不要声明"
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
assert [s["name"] for s in resource["data-share"]["shares"]] == \
    ["yun139-downloader/downloads", "yun139-downloader/downloads2"], resource["data-share"]
assert resource["api-scope"] == ["trim.system.getPlatformConfig"]
assert manifest.get("disable_authorization_path", "").lower() == "true", "下载目录走向导，不再显示授权目录入口"
print("[OK] resource：docker-project 由平台托管、双共享目录、api-scope 与实现一致")

# 安装向导：不收集任何值（官方：只询问安装/运行必需的信息，默认能自动处理就不要问），
# 长路径不再出现在安装页，直接点「确定」。
steps = json.loads((PKG / "wizard" / "install").read_text())
fields = [i["field"] for st in steps for i in st["items"] if "field" in i]
assert fields == [], fields
tips = [i["helpText"] for st in steps for i in st["items"] if i.get("type") == "tips"]
assert any("无需填写任何路径" in t for t in tips), tips

# 应用设置：主下载目录可改但默认留空（留空 = 应用共享目录），另外带一个忘记密码时用的重置开关
steps = json.loads((PKG / "wizard" / "config").read_text())
items = [i for st in steps for i in st["items"]]
fields = [i["field"] for i in items if "field" in i]
assert fields == ["wizard_download_dir", "wizard_reset_panel_password"], fields
text_item = [i for i in items if i.get("field") == "wizard_download_dir"][0]
assert text_item.get("initValue") == "", text_item
assert not any(r.get("required") for r in text_item["rules"]), text_item["rules"]
allow_empty = [r["pattern"] for r in text_item["rules"] if r.get("pattern")][0]
for ok in ("", "/vol2/1000/Downloads/139"):
    assert re.match(allow_empty, ok), (allow_empty, ok)
for bad in ("relative/dir", "/var/apps/x y"):
    assert not re.match(allow_empty, bad), (allow_empty, bad)
reset_item = [i for i in items if i.get("field") == "wizard_reset_panel_password"][0]
assert reset_item["type"] == "switch", reset_item
assert reset_item.get("initValue") == "false", reset_item  # fnpack 只接受字符串初值
tips = [i["helpText"] for st in steps for i in st["items"] if i.get("type") == "tips"]
assert any("留空" in t for t in tips), tips
assert any("忘记密码" in t for t in tips), tips
print("[OK] wizard：安装页不问路径，设置页留空即默认，另带忘记密码重置开关")

urls = json.loads((PKG / "app" / "ui" / "config").read_text())[".url"]
assert set(urls) == {"yun139-downloader.main", "yun139-downloader.port"}, urls
main_ui, port_ui = urls["yun139-downloader.main"], urls["yun139-downloader.port"]
# 官方建议优先接入统一网关：桌面默认走网关入口
assert manifest["desktop_applaunchname"] == "yun139-downloader.main"
assert main_ui["gatewayPrefix"] == "/app/" + manifest["appname"], main_ui
assert main_ui["gatewaySocket"] == "app.sock", main_ui
assert "port" not in main_ui and main_ui["protocol"] == "", "网关入口的 port/protocol 不参与路由"
# 端口入口保留为兜底，但不在桌面重复出现
assert port_ui["port"] == manifest["service_port"] and port_ui["type"] == "iframe"
assert port_ui.get("noDisplay") is True, port_ui
assert all(u.get("icon") == "images/icon_{0}.png" for u in urls.values())
print("[OK] 入口：桌面默认走统一网关，端口入口作为隐藏兜底")

compose = (PKG / "app" / "docker" / "docker-compose.yaml").read_text()
assert f"yun139-downloader:{version}" in compose
assert "container_name: yun139-downloader" in compose
assert "${TRIM_SERVICE_PORT:-8500}:8500" in compose
assert "${wizard_download_dir:-/var/apps/yun139-downloader/share/downloads}:/downloads" in compose
assert "${wizard_download_dir2:-/var/apps/yun139-downloader/share/downloads2}:/downloads2" in compose
assert "shares/" not in compose, "挂载路径要用官方 share 软链"
assert 'PUID: "${PUID:-}"' in compose and "1000:1001" not in compose
# 重置开关必须真的注入容器，否则应用设置点了等于没点
assert 'wizard_reset_panel_password: "${wizard_reset_panel_password:-0}"' in compose, "重置开关没有注入环境变量"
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
assert not (PKG / "cmd" / "prepare_share.sh").exists(), "cmd/ 不放额外脚本，共享目录逻辑已并入 install_callback"
assert "ensure_share_path downloads" in (PKG / "cmd" / "install_callback").read_text()
print("[OK] cmd/main：只做 status，启停交平台")

for name, size in (("ICON.PNG", 64), ("ICON_256.PNG", 256)):
    raw = (PKG / name).read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    assert int.from_bytes(raw[16:20], "big") == size
print("[OK] 图标：64 / 256 PNG")

# 图标规范（官方 icon 页）：RGBA、四角留白、圆角矩形主体、≤1024KB、两档同一视觉
from PIL import Image  # noqa: E402

for name, size, radius in (("ICON.PNG", 64, 14), ("ICON_256.PNG", 256, 56)):
    f = PKG / name
    assert f.stat().st_size <= 1024 * 1024, f"{name} 超过 1024KB"
    im = Image.open(f)
    assert im.format == "PNG" and im.mode == "RGBA", (im.format, im.mode)
    assert im.size == (size, size), im.size
    corners = [(0, 0), (size - 1, 0), (0, size - 1), (size - 1, size - 1)]
    assert all(im.getpixel(p)[3] == 0 for p in corners), f"{name} 四角没有留白（圆角没做）"
    # 圆角半径按对角线首个半透明以上的像素估：r(1-1/√2)，允许 ±2px
    first = next(d for d in range(size // 2) if im.getpixel((d, d))[3] >= 128)
    want = radius * (1 - 1 / 2 ** 0.5)
    assert abs(first - want) <= 2.5, (name, first, want)
    # 主体不能贴边满铺：顶边中点要实心，说明不是整图缩了一圈
    assert im.getpixel((size // 2, 0))[3] == 255, f"{name} 顶边中点不实心"
print("[OK] 图标规范：RGBA / 四角留白 / 圆角≈22% / 单张 <1024KB")

# 包内四处图标必须字节一致，避免入口图标和包图标是两个版本
ui_imgs = PKG / "app" / "ui" / "images"
for pkg_icon, ui_icon in (("ICON.PNG", "icon_64.png"), ("ICON_256.PNG", "icon_256.png")):
    assert (PKG / pkg_icon).read_bytes() == (ui_imgs / ui_icon).read_bytes(), (pkg_icon, ui_icon)
print("[OK] 包图标与入口图标字节一致")

# 统一网关入口：prefix 必须是 /app/{appname}，socket 只写文件名
gw = main_ui
assert gw["gatewaySocket"] == "app.sock" and "/" not in gw["gatewaySocket"], gw
assert gw["url"] == gw["gatewayPrefix"] + "/", gw
assert gw["type"] == "iframe" and gw["allUsers"] is True, gw
assert "noDisplay" not in gw, "网关入口是桌面主入口，不能被隐藏"
assert "${TRIM_APPDEST}:/app/target:rw" in compose, "网关 Socket 要落在安装目录里，必须挂进容器"
assert "GATEWAY_SOCK: /app/target/app.sock" in compose, "容器内 Socket 路径要与挂载对应"
print("[OK] 统一网关入口：prefix/socket/挂载/环境变量对齐")

# 生命周期脚本禁用硬编码 /var/apps（官方 environment-variables 页明确要求用 TRIM_*）
for script in sorted((PKG / "cmd").glob("*")):
    if not script.is_file():
        continue
    for ln in script.read_text("utf-8").splitlines():
        code = ln.split("#", 1)[0]
        assert "/var/apps/" not in code, f"{script.name} 里写死了应用目录：{ln.strip()}"
print("[OK] cmd/ 脚本全部用 TRIM_* 变量定位目录，无硬编码 /var/apps")

# wizard 字段名不能撞 TRIM_ 前缀（会被平台变量覆盖）
for wf in ("install", "config"):
    text = (PKG / "wizard" / wf).read_text("utf-8")
    for field in re.findall(r'"?name"?\s*:\s*"([^"]+)"', text):
        assert not field.upper().startswith("TRIM_"), f"{wf} 字段 {field} 撞了平台变量前缀"
print("[OK] wizard 字段名不占用 TRIM_ 前缀")

# api-scope 只声明真正会调用的接口
scope = json.loads((PKG / "config" / "resource").read_text())
assert scope["api-scope"] == ["trim.system.getPlatformConfig"], scope["api-scope"]
fnos_src = (ROOT / "app" / "fnos.py").read_text("utf-8")
assert '"trim.system.getPlatformConfig"' in fnos_src
assert "Bearer" in fnos_src and "TRIM_API_TOKEN" in fnos_src
assert "reqId" in fnos_src and 'f"{APP_NAME}-{next(_REQ_SEQ)}"' in fnos_src, "reqId 需要每次唯一"
print("[OK] api-scope 与 app/fnos.py 调用一致，reqId 每次唯一")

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
