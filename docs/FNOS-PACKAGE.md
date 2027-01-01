# 飞牛 fnOS 应用包（.fpk）

`fnos/yun139-downloader/` 是按飞牛开发者平台规范整理的 Docker 应用项目，复用同一个镜像，
不复制后端代码。应用包负责 manifest、权限、资源声明、桌面入口和启停检查。

## 结构

包目录 `fnos/yun139-downloader/` 就是 fnpack 的打包根，目录名等于 `manifest.appname`，
里面只放官方规范要求的内容，不放构建脚本和文档。

| 路径 | 作用 |
|---|---|
| `manifest` | 包名、版本、显示名、服务端口、入口 ID |
| `ICON.PNG` / `ICON_256.PNG` | 64 / 256 包图标（生成，不入库） |
| `config/privilege` | `run-as: package`；用户名/用户组不写死，由平台按 `manifest.appname` 生成 |
| `config/resource` | Docker 项目、`yun139-downloader/downloads` + `downloads2` 共享目录（顶级目录用应用名）、平台配置 API Scope |
| `wizard/install` / `wizard/config` | 安装向导只提示默认落点、不收集路径；应用设置里的「主下载目录」默认留空（= 应用共享目录），字段名即注入的环境变量 |
| `cmd/install_init` … `cmd/config_callback` | 官方规定的 9 个生命周期脚本（含 `cmd/main`），目录里不多放文件；共享目录软链逻辑就在 `cmd/install_callback` 里 |
| `cmd/main` | 只回 `start`/`stop`/`status`，启停由平台按 docker-project 托管，`status` 探 `/api/version` |
| `app/docker/docker-compose.yaml` | 镜像、端口、数据卷、fnOS API socket、统一网关 Socket 目录 |
| `app/ui/config` | 桌面主入口走统一网关（`/app/yun139-downloader`），端口 8500 入口保留但 `noDisplay` 隐藏 |
| `app/ui/images/icon_64.png`、`icon_256.png` | 入口图标（生成，不入库） |

仓库侧与之配套的构建工具：

| 路径 | 作用 |
|---|---|
| `scripts/sync-fnos-assets.py` | 把 `app/static/icon-64.png`、`icon-256.png` 复制成包内四份图标（字节级复制，不重采样） |
| `scripts/build-fpk.sh` | 打包入口：先同步图标，再进包目录按 `fnpack` 参数打包 |
| `docker/Dockerfile` | 包内 compose 引用的镜像，由 `.github/workflows/docker.yml` 构建 |

## 数据落点

| 数据 | 路径 |
|---|---|
| 配置、任务、日志、密钥 | `/var/apps/yun139-downloader/var/data`（`${TRIM_PKGVAR}/data`） |
| 下载成品 | 共享空间 `yun139-downloader/downloads`，应用侧挂载点 `/var/apps/yun139-downloader/share/downloads`（文件管理器可见） |
| 第二个下载落点 | `/var/apps/yun139-downloader/share/downloads2`，应用设置里「第二下载目录」可换成任意盘（如 `/vol3/1000/Downloads/yun139`），容器内固定 `/downloads2` |
| 面板端口 | `8500`（`manifest.service_port`） |

v1.0.0 起面板「下载设置 → 下载目录」是下拉框，`GET /api/mounts` 列出容器内挂载点与剩余空间，
`/downloads`、`/downloads2` 直接选即可；填宿主路径会被明确拒绝（「容器内不存在该路径」），
不再出现误导性的 `Permission denied`。

`downloads` 共享目录里文件名冲突、删除等仍由面板控制；卸载应用时是否保留该共享目录，
按 fnOS 应用中心的卸载提示处理。

## 统一网关（v1.2.6 起）

官方 FAQ 建议应用优先接入统一网关，这样桌面入口走 NAS 自己的域名和证书，不用额外开端口。

| 环节 | 落点 |
|---|---|
| 入口声明 | `app/ui/config` 的 `yun139-downloader.gateway`：`gatewayPrefix=/app/yun139-downloader`、`gatewaySocket=app.sock` |
| Socket | `${TRIM_APPDEST}/app.sock`（容器内 `/app/target/app.sock`，compose 把 `${TRIM_APPDEST}` 挂成 `/app/target`） |
| 容器内 | `docker/entrypoint.py` 用线程在同进程里把 Socket 字节转给 uvicorn 端口，一个进程一份内存状态 |
| 应用内 | `app/main.py` 的 `GatewayPrefix` 中间件剥掉前缀，页面全部用相对路径，静态资源与接口都跟着前缀走 |

要点：

- 桌面主入口（`yun139-downloader.main`）就是网关入口；端口入口 `yun139-downloader.port` 保留为兜底并 `noDisplay`，
  网关万一在目标机型上不生效，把两个入口的 `noDisplay` 反过来、`desktop_applaunchname` 改指 `.port` 即可切回。
- Socket 目录不可写（`target` 属主不是包用户时）只告警跳过，端口入口照常工作，不会把应用卡死。
- 前缀剥离发生在鉴权之前，剥完仍然走原来的会话校验，`/app/yun139-downloader/api/*` 未登录一样 401。
- 网关入口与 NAS 同源，`PANEL_FRAME_ANCESTORS` 默认只放 `'self'`；改用端口入口内嵌到 NAS 页面时再补来源。
- `tests/gateway_smoke.py` 覆盖这些点：307 补斜杠、相对路径、静态资源、未登录 401、Socket 全链路、权限 666。

## 开放 API

只声明实际用到的 `trim.system.getPlatformConfig`。容器通过只读挂载访问
`/var/run/trim_open_gateway_apiscope.socket`，读取 `TRIM_API_TOKEN`，在诊断包的
`runtime.json` 里写入 `fnos.system_language` / `fnos.system_version`。

没有声明文件授权类 Scope：下载器只写自己的 `downloads` 共享，不读取用户其他目录。
如果以后要加“在 fnOS 里选择任意目录”，再按开放 API 文档增加 `trim.file.userAccess`、
前端 SDK 与路径校验，不能只加 Scope 不加实现。

## 本地构建（无签名）

```bash
# 安装 fnpack（Linux x86 示例）
curl -fsSL -o fnpack https://static2.fnnas.com/fnpack/fnpack-1.3.4-linux-amd64
chmod +x fnpack && sudo mv fnpack /usr/local/bin/fnpack

./scripts/build-fpk.sh --nosign
```

`scripts/build-fpk.sh` 会先调 `scripts/sync-fnos-assets.py` 从 `app/static` 生成包内图标，再进包目录调用 `fnpack`，
所以图标只需要在 `app/static/icon-256.png`、`app/static/icon-64.png` 维护一份；
直接用 `fnpack build` 也可以，但目录里必须先有这些生成文件。

产物：`yun139-downloader.fpk`。`--nosign` 只能本地手动安装，不能提交上架。

## 镜像

`.github/workflows/docker.yml` 在推送 `v*` 标签或手动触发时构建
`linux/amd64` + `linux/arm64`，推送到：

```
ghcr.io/cfm-tx/yun139-downloader:1.2.6
ghcr.io/cfm-tx/yun139-downloader:latest
```

首次发布后需要在 GitHub 的 Package 设置里把可见性改为 **Public**，否则 fnOS 拉取镜像会失败。
镜像 tag 由 `docker/metadata-action` 按 git tag 生成（`v1.2.6` → `1.2.6`），workflow 不再写死版本号；
发新版本时同步修改两处：`app/__init__.py` 的 `__version__` 与 `fnos/yun139-downloader/manifest` 的 `version`，
再同步 `fnos/yun139-downloader/app/docker/docker-compose.yaml` 里的 image tag。

## 权限与目录属主（v1.0.1 起）

飞牛按 `manifest.appname` 生成包用户（`config/privilege` 不写 username，交给平台命名），uid/gid 因机器而异（实测 `960:955`），
所以 **compose 里不要写死 `PUID`/`PGID`**：留空时容器入口会读 `/data` 的属主并自动降权到该身份。
这里用 `run-as: package`（官方建议的最小权限形态），生命周期脚本以包用户身份运行，
所以回调里不做 `chown`、也不调未公开的 `trimacl`：共享目录的 ACL 由平台创建时授好。

`data-share` 里声明的 `downloads`、`downloads2` 由平台自动创建并授 ACL；回调只把它们在应用目录下
准备成稳定软链供 compose 挂载。下载目录指到用户自己的数据卷时，只做存在性提示 —— 包用户没有权限
替用户建目录，容器启动后按 `/data` 属主降权，面板里仍可改目录。

## 正式签名与上架

```bash
openssl req -new -newkey rsa:2048 -nodes -keyout developer.key -out developer.csr \
  -subj "/CN=fnOS Development/O=CFM-tx/OU=P1"
# 开发者中心上传 developer.csr，下载 developer.crt
fnpack cert import -key ./developer.key -crt ./developer.crt
fnpack cert status
fnpack build
```

私钥不要进仓库、不要打进 `.fpk`。签名后的包先在 fnOS 测试设备完成安装、启动、下载、
停止/启动、升级、卸载验证，再到开发者中心提交审核。

## 安装后验证清单

1. 应用中心手动安装 `.fpk`，确认镜像能拉取、容器状态为 running。
2. 桌面入口能打开 `139 下载器`，端口 8500 可访问。
3. 登录后下载一个小文件，确认成品落在 `downloads` 共享目录。
4. 应用中心停止/启动，`cmd/main status` 返回正确状态。
5. 诊断包里 `runtime.json` 出现 `fnos` 字段；没有该字段说明 token 或 socket 未注入。
6. 桌面入口与服务端口都通；如启用网关入口，确认 `/app/yun139-downloader/` 能打开。
7. 卸载/升级后 `/var/apps/yun139-downloader/var/data` 配置与密钥仍在。

## 已知边界

- 应用包依赖 GHCR 镜像；镜像未公开或目标架构未构建时，安装后容器起不来。
- 端口入口直接暴露 8500，公网访问仍需反代 + HTTPS，并把面板初始密码改掉（账号密码登录，密码只存 PBKDF2 派生值）。
- 应用包没有做文件选择器；能选的下载目录就是 compose 里挂进来的 `/downloads`、`/downloads2`，
  想把成品放到别的存储空间，改 `YUN139_DL2_HOST` 指向那个盘的目录，再重装/重启应用。
- 未签名包只用于本地测试，正式分发必须用当前开发者证书签名。
