# yun139-downloader · 移动云下载器（单进程直连版，飞牛 fnOS 可用）

`v1.0.1` · AGPL-3.0 · 单容器单进程 · 无第三方网盘后台

[![tests](https://github.com/CFM-tx/yun139-downloader/actions/workflows/test.yml/badge.svg)](https://github.com/CFM-tx/yun139-downloader/actions/workflows/test.yml)

```bash
git clone https://github.com/CFM-tx/yun139-downloader.git
```

**一个容器、一个进程，不依赖 OpenList / AList / aria2 或任何其他网盘软件。**

浏览中国移动云盘（139）目录 → 点文件下载 → 多线程分段下载到 NAS 本地盘，带任务队列、实时速度、暂停/继续、断点续传；分享链接直接粘进来就能浏览、下载；也可以建「同步任务」，按计划把网盘目录增量补到本地。

```
浏览器 ──HTTP──> yun139-downloader（FastAPI 单进程）
                    ├─ 139 直连驱动（登录 / 续期 / 列目录 / 取直链 / 分享 AES）
                    ├─ 下载引擎（分段并发 + .part 续传 + 队列）
                    ├─ 同步调度（目录扫描 + 增量入队）
                    └─ 单页面板（无构建步骤）
                          │
                          └──> /downloads（NAS 本地盘）
```

## 界面预览

演示数据，实际以你的云盘内容为准。

| 网盘文件 | 下载任务 |
|---|---|
| ![网盘文件](docs/screenshots/browse.png) | ![下载任务](docs/screenshots/tasks.png) |

| 网速详情 | 账号管理 |
|---|---|
| ![网速详情](docs/screenshots/speed.png) | ![账号管理](docs/screenshots/account.png) |

| 下载设置 | 登录与密码 |
|---|---|
| ![设置](docs/screenshots/settings.png) | ![登录与密码](docs/screenshots/token.png) |

| 日志与诊断 | 分享链接 |
|---|---|
| ![日志](docs/screenshots/logs.png) | ![分享](docs/screenshots/share.png) |

| 同步任务 | 设置中心 |
|---|---|
| ![同步任务](docs/screenshots/sync.png) | ![设置中心](docs/screenshots/settings-menu.png) |

| 外观设置 |
|---|
| ![外观设置](docs/screenshots/appearance.png) |

移动端：

<img src="docs/screenshots/mobile.png" alt="移动端" width="320">

## 支持范围

| 能力 | 状态 |
|---|---|
| 个人云（新版）列目录、取直链、下载 | ✅ |
| 分享链接：解析、列目录、取直链、下载 | ✅ |
| 授权串登录 + 自动续期（15 天阈值） | ✅ |
| 邮箱 Cookie + 手机号快速登录（SSO 两层 AES） | ✅ |
| 多线程分段、断点续传、暂停/继续、队列并发 | ✅ |
| 同名文件处理、磁盘预留、全局限速、重试策略 | ✅ |
| 同步任务：网盘目录按计划增量下载到本地 | ✅ |
| 设置中心：主题、默认页面、同步默认参数 | ✅ |
| 账号密码登录（PBKDF2 派生值、会话 cookie、可改密与退出） | ✅ |
| 忘记密码重置（删账号文件重启 / 环境变量 / 命令行） | ✅ |
| 日志搜索 / 诊断包下载 | ✅ |
| 授权串与 Cookie 加密落盘 | ✅ |
| 飞牛应用包（.fpk）与桌面入口 | ✅ |
| 家庭云、共享群 | ⛔ 暂未接（接口不同，下一轮可加） |
| 账号密码 + 短信验证码登录 | ⛔ 暂未做（要处理邮箱登录表单、RSA、风控短信，建议先用上面两种方式） |
| 上传 / 转存 / 在线播放 | ⛔ 不做，这是下载器 |

## 同步任务（v2.2.0）

面板「同步任务」把 139 网盘的一个目录按计划补到 NAS 本地，方向和规则都是固定的：

- **单向增量**：只从云端下载到本地，不上传、不删除云端文件。
- **只补缺失**：本地没有的文件才建下载任务；本地已有且大小一致则跳过。
- **不覆盖、不删除**：本地文件大小与云端不一致时只记数并写日志，不替换；本地多出来的文件不动。
- **保留目录层级**：递归云端子目录，按原目录结构落到「本地目录」下。
- **复用下载队列**：同步只负责扫描和入队，实际下载仍走并发、限速、重试、断点续传与磁盘预留。
- **可控批量**：单次最多新建 1–500 个任务（默认 50），没排上的文件下一轮继续。
- **三种执行计划**：固定间隔（5 分钟–7 天）、每天定时（如 03:30）、每周定时（周几 + 时刻）；
  时间一律按下载器时区解释（面板显示 `CST · UTC+08:00`），不是浏览器时区。自定义 Cron 暂不支持。
- **错过补查**：勾「错过计划后补查一次」时，设备恢复运行或重新登录后补一次；不勾且计划点已过，
  加载时自动重排到下一个未来时间。手动暂停的任务不执行。
- **随时停用 / 立即同步**：停用只保留配置，再启用会重排下次检查时间。

新建走三步向导：① 选网盘文件夹（可进入子目录，选中即含全部子文件夹）→ ② 保存位置（相对下载根目录 + 任务名）
→ ③ 检查计划（模式、时刻、补查、首次同步）。第 3 步会实时列出「接下来 3 次检查」的日期与时刻，
首次同步可选「创建后开始」或「暂不开始」。网盘目录按名称逐级解析（例如 `/影视/剧集`），留空表示根目录；
本地目录相对下载根目录，会做路径清理，不能用 `../` 跳出去。

## 设置中心（v2.3.1）

顶栏「设置」不再是直接弹出下载设置，而是一个分组菜单：

- **偏好设置**：外观设置（浅色 / 深色 / 跟随系统、默认打开页面）、下载设置、同步设置、登录与密码。
- **同步设置**：只改新建同步任务的默认间隔、单次上限与默认本地目录；已有任务在各自编辑里改。
- **系统工具**：日志与诊断，顶栏不再单独放「日志」按钮。
- **关于项目**：支持作者、项目主页，底部显示当前版本。

外观偏好保存在浏览器 `localStorage`，不写服务器；同步默认参数写服务器配置，所有设备一致。

## 稳定性改进（v2.3.2）

针对长期挂机暴露的 6 处问题做了收敛，都是「跑得越久越容易踩」的类型：

- **日志落盘**：运行日志写入 `DATA_DIR/app.log`（权限 600，单文件 5MB、滚动保留 2 份），启动时把文件尾部读回内存，
  面板「日志与诊断」重启后仍能看到最近 500 条；诊断包内容不变。清空日志只清当前文件，滚动出的历史保留。
- **同步失败退避**：失败后按 `间隔 × 2^(连续失败次数-1)` 重试，最长 6 小时；连续失败 5 次自动停用任务并写明原因，
  重新启用会清零计数。界面同步列表会显示「连续失败 N 次」。
- **轮询分频**：任务列表只在「下载任务 / 网速详情」页每 2.5 秒刷新，停在文件、同步、分享页时降到 15 秒。
- **令牌失败限速**：同一来源连续 5 次令牌错误后冷却 60 秒，期间返回 429 与 `Retry-After`，正确令牌也要等冷却结束。
- **目录分页**：`/api/browse` 支持 `offset/limit`（默认 500、上限 2000），返回 `total/has_more`；
  面板超出一页时出现「加载更多（已显示 X / 共 Y 项）」。
- **同步扫描上限**：单轮最多遍历 500 个目录、列出 20000 条，超限即截断并在日志提示，剩余部分下一轮继续。

## 系统识别（v2.3.3）

「日志与诊断」的运行环境一栏会显示识别到的 NAS 系统，如 `飞牛 fnOS 1.2 · linux/x86_64 · uid=1000 gid=1001`。

判定顺序与可靠性：

1. **环境变量**：飞牛应用包会带 `FNOS_APP_NAME` / `TRIM_*`，应用包 compose 里也显式写了 `NAS_TYPE=fnos`；
2. **显式覆盖**：`NAS_TYPE=fnos|synology|qnap|truenas|unraid|omv|zspace|ugos`，其他名称按自定义展示；
3. **根目录标记**：`/usr/trim`、`/etc/synoinfo.conf`、`/etc/config/uLinux.conf`、`/etc/unraid-version` 等（裸机部署可见，容器内一般看不到宿主文件）；
4. **内核/主机名**：飞牛内核带 `-trim` 后缀（如 `6.18.18.c1191-trim`），容器内也能读到宿主内核；
5. **DMI 厂商**：群晖、威联通、绿联、极空间等整机。

识别不到时如实显示「通用 Linux」，不猜。识别结果也写进启动日志与诊断包 `runtime.json`；`/api/version` 返回 `nas.id/name/version/label/container`。

## 支持作者与赞赏码（v2.3.6 起）

设置 → 关于项目 → 支持作者，是「微信 / 支付宝」双标签的赞赏码弹窗，微信或支付宝收款码由部署方自己提供：

- 支付宝收款码已内置（`app/static/support-alipay.png`，二维码中心的头像换成了应用图标，改完仍可扫描）；
- 微信赞赏码已内置（`app/static/support-wechat.png`，微信赞赏码原图，仅裁掉导出时的裁切线外框）；
- 用 Docker 部署时，可以挂载覆盖而不重建镜像：`- ./support-wechat.png:/app/app/static/support-wechat.png:ro`；
- 图片缺失时弹窗会显示配置提示，不会出现破图；换图后刷新页面即可（静态资源带版本参数，必要时强制刷新）。

**不要用 AI 生成或重绘收款码**：二维码只要有一个点错位就扫不出来，务必用微信/支付宝导出的原图。

## 更新

面板里 设置 → 系统工具 → 检查更新，会告诉你当前版本和最新版本（只读，不改容器）。
真正换版本有三条路，数据都在挂载卷里，更新不丢配置和任务：

```bash
# 1) Compose 手动更新（compose 里 image 用 :latest 或明确版本号）
docker compose pull && docker compose up -d
```

2) 想要「装一次之后自己升级」：在 compose 里启用 watchtower（`docker-compose.deploy.yml` 里留好了模板，
只更新带 `watchtower.enable=true` 标签的容器）；
3) 飞牛应用中心安装的：应用中心点「升级」，未上架前用新 `.fpk` 覆盖安装。

三条路的细节、回滚、环境变量见 [`docs/UPDATE.md`](docs/UPDATE.md)。

## 飞牛 fnOS 部署

生产环境（非 root、env_file、反代、排障）见 [`docs/DEPLOY-FNOS.md`](docs/DEPLOY-FNOS.md)；
直接可用两套样板：[`docker-compose.deploy.yml`](docker-compose.deploy.yml) + [`.env.example`](.env.example)。

要点：容器建议以 `user: "1000:1001"` 或 `PUID/PGID` 运行，下载目录要对该 UID 可写。
v2.2.0 起面板按「网盘文件 / 下载任务 / 同步任务 / 网速详情 / 分享链接」五个视图组织，设置里可改下载策略与面板密码，顶栏「日志」可查运行事件与导出诊断包。

### 下载目录怎么选（v1.0.0 起）

面板里的下载目录是**容器内路径**，宿主盘必须先在 compose 里挂进来：

```yaml
    volumes:
      - ./data:/data
      - /vol1/1000/下载:/downloads          # 第一个落点
      - /vol3/1000/Downloads/yun139:/downloads2   # 第二个落点（可选）
```

挂好之后「设置 → 下载设置 → 下载目录」是个下拉框，`/downloads`、`/downloads2` 会带剩余空间列出来，选一下就行。
直接填宿主路径（例如 `/vol3/1000/Downloads/yun139`）会得到「容器内不存在该路径 + 当前可写挂载点」的提示，
不会再报容易误解的 `Permission denied`。

v1.0.3 起启动会做自检：数据目录不可写直接打印中文诊断并以退出码 2 退出；下载目录不可写则继续启动，
在面板里换目录即可，同时 `/healthz` 会带上逐项检查结果。

快速跑：

```bash
# 把项目放到 /vol1/1000/docker/yun139-downloader，改 compose 里的下载目录：
#   - /vol1/1000/下载:/downloads
cd /vol1/1000/docker/yun139-downloader
docker compose up -d --build
```

打开 `http://飞牛IP:8500`，设置里登录即可。只有一个服务、一个端口，不需要再去配第二个后台。

### 作为飞牛应用包安装

仓库内 `fnos/yun139-downloader/` 是按飞牛开发者平台规范整理的 Docker 应用项目，
打包后可在应用中心手动安装，桌面入口、`downloads` 数据共享、启停状态检查都已声明：

```bash
./scripts/build-fpk.sh --nosign   # 先同步图标再调 fnpack；本地测试包，不能提交上架
```

镜像发布、正式签名、上架流程和安装后验证清单见 [`docs/FNOS-PACKAGE.md`](docs/FNOS-PACKAGE.md)。

也可以只跑镜像：

```bash
docker build -f docker/Dockerfile -t yun139-downloader .
docker run -d --name yun139-downloader --restart unless-stopped \
  -p 8500:8500 \
  -e PANEL_PASSWORD=你的面板初始密码 \
  -e PUID=1000 -e PGID=1001 \
  -v /vol1/1000/docker/puller-data:/data \
  -v /vol1/1000/下载:/downloads \
  yun139-downloader
```

`PUID/PGID` 让容器内进程降权到这两个 ID，下载文件属主就是它们；不设则沿用镜像默认用户（root）。

## 登录：两种方式

### A. 授权串（最快）

1. 浏览器打开 `https://yun.139.com` 并登录；
2. F12 → 网络 → 刷新 → 找任意一个 `file/list` 请求；
3. 请求头 `Authorization` 形如 `Basic cGM6MTM4...`，复制 **Basic 后面那段 base64**；
4. 面板「账号管理 → 授权串登录」粘贴 → 登录并保存。

授权串里自带账号与过期时间，过期前程序会自动调 `authTokenRefresh` 续期，续期结果写回 `/data/config.json`。

### B. 邮箱登录 URL / Cookie + 手机号

1. 浏览器打开 `https://mail.10086.cn` 登录，最终会跳到 `appmail.mail.10086.cn`；
2. **推荐**：直接复制地址栏完整 URL，面板「登录后完整 URL」粘贴。URL 里的 `sid` 就是 `Os_Sso_Sid`，配合 `RMKEY` 即可；
3. 也可以 F12 复制完整 `Cookie`（需含 `Os_Sso_Sid` 与 `RMKEY`），或只粘 `sid=…; RMKEY=…`；
4. 面板填手机号 → 登录并保存。

> `Os_Sso_Sid` 是 `mail.10086.cn` 的 host-only Cookie，在 `appmail` 域下看不到；
> 从登录跳转 URL 的 `sid` 还原是最省事的方式。后端也会自动归一化这三种输入。

程序会用这两个 Cookie 换 artifact，再走 139 的单点登录（两层 AES）拿授权串，之后同 A 一样自动续期。

> 两种方式都不需要密码和短信。Cookie 失效时重新抓一次即可。

## 下载怎么用

- **网盘文件**：进目录 → 每个文件点「下载」。文件夹点「进入」，顶部面包屑可回上级；搜索只过滤当前目录。
- **分享链接**：粘贴 `https://yun.139.com/w/#/share/xxxx`（+ 提取码）→ 自动列目录 → 点文件下载；最近的分享会留在列表里。
- **下载任务**：卡片显示进度、速度、剩余时间；按状态给暂停 / 继续 / 重试 / 取消 / 删除记录。面板重启后 `.part` 与分段进度都在，继续即可续传。
- **删除记录不删文件**：点「删除记录」只清任务和 `.parts` 临时分段，已下载的成品保留；要连文件一起删，调接口时带 `?purge=true`。
- **下载设置**：同名文件可改名 / 覆盖 / 跳过；可设磁盘预留、全局 MB/s 限速、重试次数与间隔、浏览器通知；历史任务超过上限会自动清记录，不删成品。
- **日志与诊断**：顶栏「日志」查看运行事件，支持搜索、级别筛选和诊断包下载；诊断包会脱敏授权串与 Cookie。

## 面板登录：首次自定义密码（v1.2.5 起）

- 面板只接受**账号 + 密码**登录，默认账号 `admin`。没有访问令牌，也没有能拼进 URL 或请求头的共享口令。
- 首次打开面板时进入设置页，由用户自定义密码；设置成功后自动登录。系统不再随机生成密码，也不再写 `panel_password.txt`。
- 无人值守部署可通过 `PANEL_PASSWORD` 直接初始化；该变量只用于首次创建或应急重置，后续以 `/data/panel_account.json` 为准。
- 账号文件 `/data/panel_account.json` 只存 PBKDF2-HMAC-SHA256（20 万次迭代）+ 随机盐的派生值，不存明文密码。
- 会话用 HttpOnly + SameSite=Lax 的 cookie，30 分钟无操作失效、最长 7 天；应用重启后需要重新登录。
  同一账号可以在手机和电脑同时登录，改密码会把其它设备踢下线。
- 密码策略：8–200 位、首尾无空格、不等于账号名、不在常见弱口令表、至少 4 种不同字符。
- 登录失败同一来源连续 5 次会冷却 60 秒；接口响应不缓存；HTTPS 反代下 cookie 自动加 `Secure` 并下发 HSTS。

### 忘记密码

已配置邮箱找回时：

1. 在「设置 → 登录与密码 → 邮箱找回」填写找回邮箱和 SMTP 信息。
2. 登录页点「忘记密码？」，输入已配置邮箱并获取验证码。
3. 输入验证码和新密码；成功后所有会话失效，需要用新密码重新登录。

未配置邮箱时，只能通过具备 NAS 管理员权限的本地方式重置：

1. **文件方式**：文件管理里删掉 `data/panel_account.json` → 应用中心「重启」→ 打开面板重新设置密码。
2. **环境变量方式**：应用设置里临时加 `PANEL_RESET_PASSWORD=1` 重启一次（密码取 `PANEL_PASSWORD`，为空则随机生成并输出到启动日志）；重置完把变量删掉。
3. **命令行方式**：容器内执行 `python -m app.reset_password`（生成 12 位随机密码）或 `python -m app.reset_password 你的新密码`。

本地重置会清除账号文件、登录会话、邮箱验证码和邮箱找回配置；重置后的一次性密码只显示在启动日志或命令行输出中，不写入明文文件。
登录页的「忘记密码?」会根据邮箱配置展示对应步骤。

### 升级到 1.2.5 时

已有账号的用户可继续使用原密码登录；旧版遗留的 `panel_password.txt` 会在启动、改密或重置时清理。
旧版的 `access_token_settings.json` / `panel_auth.json` 是单向哈希，无法换成密码，启动时会改名为
`.migrated-<时间戳>` 停用；若没有可用账号，面板会进入首次设置流程。
- 授权串与 `mail_cookies` 在 `config.json` 里是 AES-256-GCM 密文，密钥单独存 `/data/.config_key`（600）。只拷走 `config.json` 拿不到凭据；但能同时读到密钥文件的 root 仍可解密，这是自托管的能力边界。
- 备份 `/data` 时请把 `config.json` 与 `.config_key` 一起备份，否则恢复后需要重新登录。
- 分享记录接口不再回传提取码，只返回 `has_password`，打开时由服务端取。
- 响应头带 CSP（`default-src 'self'`、`frame-ancestors 'none'`），面板只允许加载本站资源。
- `/data/config.json` 与 `/data/.config_key` 都是 `600`；`tasks.json` 同样 `600`，且**不落盘下载直链**（直链带鉴权参数，只在内存里用）。
- 建议只监听内网 / 通过反代加 HTTPS，不要把 8500 直接映射到公网。

## 参数

环境变量（也可在面板里改）：

| 变量 | 默认 | 说明 |
|---|---|---|
| `DOWNLOAD_ROOT` | `/downloads` | 落盘目录 |
| `MAX_TASKS` | 2 | 同时下载任务数 |
| `THREADS` | 8 | 单任务分段线程（建议 4–8） |
| `PANEL_PASSWORD` | 空 | 无人值守首次初始化或应急重置时使用；未设置时由面板首次设置页自定义。改过密码后以 `/data/panel_account.json` 为准 |
| `PANEL_PASSWORD_FILE` | 空 | 从文件读初始密码（compose secrets / docker secret），优先于明文变量；只用于初始化，不生成明文密码文件 |
| `PANEL_USERNAME` | `admin` | 面板账号名 |
| `PANEL_RESET_PASSWORD` | 空 | 设为 `1` 时启动即重置一次密码（忘记密码用），重置后请删掉该变量 |
| `PUID` / `PGID` | 空 | 以 root 启动时降权到该 UID:GID；已在 compose 写了 `user:` 时忽略 |
| `PORT` | 8500 | 容器内监听端口 |
| `FORWARDED_ALLOW_IPS` | 127.0.0.1 | 信任的代理 IP（反代后日志记真实来源），反代同机可设 `*` |
| `YUN139_AUTHORIZATION` | 空 | 直接注入授权串，省得面板里填 |
| `YUN139_MAIL_COOKIES` / `YUN139_USERNAME` | 空 | 直接注入 Cookie 与手机号 |
| `DATA_DIR` | `/data` | 配置与任务状态目录 |

## 性能与限制

- 分段策略：每段取 `文件大小 / (线程×4)`，夹在 4–64MB；48MB 文件按 6 线程切成 12 段。线程建议 4–8，太高容易被风控。
- 直链有时效，每次开跑和失败重试都会重新取链；单条流不支持 Range 时无法断点续传，只能重下。
- 目录一次最多翻 200 页（约 2 万项），防止异常目录把接口拖死。
- 同一文件在队列里只允许一个任务，避免两个任务抢同一个 `.parts`。
- 历史任务默认保留 200 条，超出按创建时间清理记录（不删成品），可在设置里改；0 表示不限制。
- 总限速按 256KB 分块在全任务之间共享；设置过低会拉长暂停响应时间。

## 已验证内容（本地假服务，未碰真实账号）

`tests/e2e_local.py` 启动一个假的 139 服务，**会逐请求校验 `mcloud-sign` 签名**，覆盖：

- 授权串 → 路由 → 个人云列表 → 取直链（签名错了直接 403）
- 分享接口 AES-CBC 请求加密 / 响应解密 → 列目录 → 取直链
- 邮箱 Cookie 快速登录：artifact → 单点登录 → 两层 AES 解出 authToken
- 下载引擎：48MB 文件分段下载 SHA-256 一致、暂停/继续一致、分享文件一致
- 任务状态持久化

`tests/preflight_smoke.py` 覆盖启动自检：正常目录、路径被文件占用、源码缺失、修复建议文案；
容器层面实测过三种场景（正常启动 / 数据目录不可写 / 下载目录不可写）与 SIGTERM 优雅关闭。

`tests/api_smoke.py` 覆盖面板 API：登录、浏览、建任务、完成落盘、分享解析、状态、首页、配置字段、同名跳过、日志、诊断包、密文落盘、登录 400。
`tests/panel_auth_smoke.py` 覆盖账号密码登录：未登录 401、口令头被拒、错密码 401、登录下发会话 cookie、
改密码（旧密码核对 / 弱口令 / 两次不一致）与踢其它设备、退出登录、PBKDF2 落盘 600、重启后仍生效、重置后旧密码失效、失败限速 429。
`tests/layout_smoke.py` 覆盖仓库目录规范：根目录白名单、`fnos/` 唯一包目录、包根与 `cmd/` 白名单、
CI 与 compose 指向 `docker/Dockerfile`、图标单源生成。
`tests/fnos_package_smoke.py` 按官方规范核对应用包：manifest 字段、`privilege` 为 package、`resource` 的
docker-project / data-share / api-scope、wizard 字段、图标圆角与留白、桌面与网关入口、`cmd/` 脚本不写死 `/var/apps`，
装了 fnpack 时再实际打一次包。
`tests/gateway_smoke.py` 覆盖统一网关：`/app/yun139-downloader` 的 307 补斜杠、页面全用相对路径、
静态资源与 API 走前缀、未登录仍 401，并真起 uvicorn + Unix Socket 转发验证全链路（含 Socket 权限 666）。
`tests/security_smoke.py` 覆盖安全基线：未登录拦截、表单写请求 415、跨站 Origin 403、同源放行、无 body 的 DELETE、
no-store / HSTS / CSP / X-Frame-Options，以及前端已彻底移除口令方式。

真实 139 的返回体、签名是否放行、Cookie 换取流程，只能你用自己的账号实测；接口来自网页端，**139 改版后有失效风险**。

## 目录结构

```
yun139-downloader/
├── app/                    # 面板源码（后端 + 单页前端）
│   ├── yun139.py           # 139 直连驱动：登录、续期、路由、列表、直链、分享 AES
│   ├── downloader.py       # 分段并发下载、断点续传、队列
│   ├── main.py             # FastAPI：配置、浏览、任务、分享
│   ├── config.py           # /data/config.json（敏感字段加密）
│   ├── auth.py             # 面板账号密码、会话、密码策略、登录限速、邮箱找回
│   ├── reset_password.py   # 忘记密码：命令行重置
│   ├── secretbox.py        # AES-256-GCM 配置字段加解密
│   ├── logs.py             # 500 条环形运行日志
│   ├── preflight.py        # 启动自检：目录权限、源码可读、磁盘余量
│   ├── sysinfo.py          # NAS 类型识别
│   ├── sync_tasks.py       # 同步任务与计划
│   ├── update.py           # 检查更新
│   └── static/             # 单页面板、图标、隐私与协议页
├── docker/                 # 镜像构建
│   ├── Dockerfile
│   └── entrypoint.py       # PUID/PGID 降权、端口与反代真实 IP、统一网关 Socket 转发
├── docker-compose.yml      # 本地/自建部署样板
├── docker-compose.deploy.yml  # 生产部署样板（env_file + watchtower 模板）
├── fnos/                   # 飞牛应用包（fnpack 打包根，只放 appname 目录）
│   └── yun139-downloader/  # manifest / ICON*.PNG / app / cmd / config / wizard
├── scripts/
│   ├── build-fpk.sh        # 打包入口：先同步图标，再调 fnpack
│   └── sync-fnos-assets.py # 从 app/static 生成包内四份图标（不入库）
├── docs/
│   ├── releases/           # 各版本发布说明归档
│   ├── screenshots/        # README 截图
│   ├── DEPLOY-FNOS.md      # 飞牛上的生产部署与排障
│   ├── FNOS-PACKAGE.md     # 飞牛应用包结构、构建、签名与上架
│   └── UPDATE.md           # 更新与回滚
├── tests/                  # 冒烟与端到端脚本
├── requirements.txt
├── CHANGELOG.md
└── LICENSE                 # AGPL-3.0
```

目录约定：`fnos/yun139-downloader/` 的结构与飞牛官方规范一一对应，
不放构建脚本或文档；Docker 只认 `docker/Dockerfile`；历史发布说明只放 `docs/releases/`，根目录不放散装文件。

## 许可与来源

本项目的 139 驱动行为（接口地址、请求头、签名算法、AES 材料、分享协议）参考自
OpenList 的 `139Yun` 驱动（AGPL-3.0），并用 Python 重写实现，因此整体以
**AGPL-3.0** 发布，见 `LICENSE`。

只用于下载自己有权访问的文件；不要批量抓取、公开分发或商用中转。接口非官方公开，
高频多连接容易触发风控，建议线程 ≤ 8、任务 ≤ 2。

## 本地自测

```bash
pip install -r requirements.txt
python tests/preflight_smoke.py
python tests/e2e_local.py
python tests/api_smoke.py
python tests/panel_auth_smoke.py
python tests/gateway_smoke.py
python tests/fnos_package_smoke.py
uvicorn app.main:app --reload --port 8500
```

## 免责声明

- 本项目非中国移动官方产品，接口来自 139 网页端/App 端，**官方随时可能改版导致失效，不承诺修复**。
- 仅用于下载你自己账号有权访问的文件；不得用于批量抓取、公开分发、商用中转或绕过任何付费/权限限制。
- 使用产生的账号风控、限速、封禁等后果由使用者自行承担；建议线程 ≤ 8、并发任务 ≤ 2。
- 代码以 AGPL-3.0 提供，不附带任何担保。
