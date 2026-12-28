# 更新方式

三种部署形态，更新方式不一样，但**数据都在挂载卷里，换镜像不会丢配置、任务、日志**。

| 部署方式 | 更新动作 | 要不要重装 |
|---|---|---|
| Docker Compose（自建） | `docker compose pull && docker compose up -d` | 不用 |
| 同上 + watchtower | 什么都不用做，自动 pull + 重启 | 不用 |
| 飞牛应用中心（.fpk） | 应用中心点「升级」 | 上架后不用；未上架时用新 fpk 覆盖安装 |

## 面板里的「检查更新」

设置 → 系统工具 → 检查更新，会读一次 GitHub / GHCR 上的版本标签，显示当前版本、最新版本和有没有新版。
它**只读**：不改容器、不拉镜像、不写文件。

- 结果缓存 30 分钟，点「重新检查」强制刷新（`GET /api/update?force=1`）；
- 启动时静默查一次，有新版本只在「设置」菜单里提示，不弹窗；
- 面板没有出网权限时显示「没查到版本信息」，不影响下载功能。

相关环境变量：

| 变量 | 默认 | 说明 |
|---|---|---|
| `UPDATE_CACHE_TTL` | `1800` | 版本检查缓存秒数 |
| `UPDATE_IMAGE` | `ghcr.io/cfm-tx/yun139-downloader` | 只用于文案，告诉你去更新哪个镜像 |

## 一、Compose 手动更新（最稳）

```bash
cd <你的 compose 目录>
docker compose pull
docker compose up -d
```

前提是 compose 里写的是浮动标签，不是钉死的旧版本号：

```yaml
services:
  puller:
    image: ghcr.io/cfm-tx/yun139-downloader:latest   # 或 2.3.8 这样的明确版本
```

`docker-compose.deploy.yml` 已经按 `:latest` 写好。

## 二、Watchtower 自动更新（装一次就不用管）

仓库的 `docker-compose.deploy.yml` 里留了一段注释掉的 watchtower 服务，取消注释即可：

```yaml
services:
  puller:
    image: ghcr.io/cfm-tx/yun139-downloader:latest
    labels:
      - com.centurylinklabs.watchtower.enable=true

  watchtower:
    image: containrrr/watchtower:1.7.1
    restart: unless-stopped
    command: --label-enable --cleanup --interval 3600
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
```

- `--label-enable`：只更新带 `watchtower.enable=true` 标签的容器，不会动 NAS 上别的服务；
- `--interval 3600`：每小时查一次；想更快就调小，想只在凌晨更新可以换成 `--schedule "0 0 4 * * *"`；
- `--cleanup`：更新后删掉旧镜像，省空间；
- 代价是多一个容器、以及 `/var/run/docker.sock` 的访问权。介意的话用第一种手动更新。

更新完成后刷新面板，版本号就是新版本；如果还是旧号，说明 watchtower 还没跑到或镜像标签没动。

## 三、飞牛应用中心（.fpk）

- 已在应用中心上架的版本：应用中心里出现新版本直接点「升级」，`/var/apps/yun139-downloader/var/data` 不动；
- 还没上架时：下载新 `.fpk`，应用中心手动安装覆盖，同样保留数据；
- 应用包内 compose 用的是钉死版本号（例如 `:2.3.8`），所以**fpk 不更新时容器不会自己变版本**，
  这是为了避免应用中心里显示 2.3.8、实际跑着 2.3.9 的错位。

## 回滚

镜像都带版本标签，回滚就是把 compose 里的 tag 改回旧版本再 `up -d`：

```bash
docker compose pull        # 拉回旧 tag 的镜像
docker compose up -d
```

数据文件带有版本兼容逻辑（配置、任务队列都有默认值兜底），从新版本退回旧版本时，
旧版本会忽略它不认识的新字段，不会崩。
