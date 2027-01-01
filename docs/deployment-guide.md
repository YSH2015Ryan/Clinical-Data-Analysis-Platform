# 部署操作手册（T8.5；面向非技术人员）

> 目标：按本手册逐步执行，即可在一台服务器上把平台跑起来。全程复制粘贴命令即可，无需编程知识。
> 技术细节（架构、K8s 形态）见 [21-Deployment](21-Deployment.md)；本手册是「照做就行」的操作版。
>
> 本手册与 `deploy/` 目录下的 `docker-compose.yml`、`Caddyfile`、`.env.example` 一一对应。
> 如果三者有改动，请同步修订本手册（`RELEASE_CHECKLIST.md` R4）。

## 0. 你需要准备什么

| 项 | 要求 |
|---|---|
| 服务器 | 1 台 Linux 服务器（院内物理机/虚拟机/云主机均可），建议 **8 核 CPU / 32GB 内存 / 200GB 磁盘**（最低 4C16G 仅适合小数据量试用；worker 默认限 6GB、若启用本地 LLM 的 ollama 容器另限 8GB） |
| 操作系统 | Ubuntu 22.04 / Debian 12 / CentOS 7+ 等常见 Linux 均可 |
| 软件 | **Docker 24+** 与 **Docker Compose v2**（安装方法见第 1 步） |
| 网络 | 部署阶段需能访问互联网（拉取镜像与依赖）；运行阶段纯内网可用 |
| 权限 | 能使用 `sudo` 的账号 |
| **域名** | **见下方「选择部署形态」**——不同形态对域名的要求不同 |

> Windows 服务器请安装 Docker Desktop 并启用 WSL2，命令同样适用（在 PowerShell 中执行）。

### 选择部署形态（先读这一节）

平台入口由 Caddy 承担，对外只开放 **80 / 443** 两个端口。`deploy/docker-compose.yml` 要求 `.env` 里
必须填写 `PUBLIC_DOMAIN` 和 `STORAGE_DOMAIN` 两个值（不填 compose 会拒绝启动），**但这两个值填什么，取决于你选哪种形态**：

| 形态 | 适用场景 | 需要什么 | 访问地址 | 怎么做 |
|---|---|---|---|---|
| **A. 公网域名 + HTTPS**（推荐） | 服务器有公网 IP，且能解析两个域名 | 两个 DNS 记录：`cdap.你的域名` → 服务器，`storage.你的域名` → 服务器；80/443 可达 | `https://cdap.你的域名` | 第 3 步填真实域名，其余照做。Caddy 自动申请并续期证书 |
| **B. Tailscale Funnel** | 服务器在内网、没有公网 IP，或不想对公网开放 | 一个 Tailscale 账号（个人版免费），服务器安装 Tailscale 并开启 Funnel | `https://机器名.你的tailnet.ts.net:8443` | 第 3 步按 §B 填写，启动命令要带两个 `-f`（见 §B） |
| **C. 纯内网 HTTP**（试用/演示） | 只在院内网临时访问，不在意加密 | 无需域名，但需要**修改 Caddyfile** | `http://服务器IP` | 见 §C。**生产环境不建议**：登录 cookie 和上传数据明文传输 |

报告的预览与下载走对象存储的预签名链接，链接里的主机名就是 `STORAGE_DOMAIN`。**这个值填错不会导致启动失败，但会让上传后的预览/下载报 404**（已踩过的坑，见 `deploy/TROUBLESHOOTING.md`）。

## 1. 安装 Docker（约 5 分钟）

**Ubuntu/Debian：**

```bash
curl -fsSL https://get.docker.com | sudo bash
sudo usermod -aG docker $USER   # 免 sudo 用 docker；执行后注销重新登录生效
```

验证（两条命令都有版本号输出即成功）：

```bash
docker --version
docker compose version
```

**CentOS：** 参考 Docker 官方文档安装 `docker-ce` 与 `docker-compose-plugin`，验证命令相同。

## 2. 获取平台代码

方式一（服务器有 git）：

```bash
git clone <平台仓库地址> Clinical-Data-Analysis-Platform
cd Clinical-Data-Analysis-Platform/deploy
```

方式二（离线/拷包）：把项目压缩包拷到服务器，解压后进入 `deploy` 目录：

```bash
unzip Clinical-Data-Analysis-Platform.zip
cd Clinical-Data-Analysis-Platform/deploy
```

## 3. 配置密钥（只需做一次）

复制配置模板：

```bash
cp .env.example .env
```

**共 5 个值必须是随机串**（compose 对它们做了「不得为空」检查，缺一个就起不来）：

```bash
openssl rand -hex 24    # → PG_PASSWORD（数据库）
openssl rand -hex 24    # → REDIS_PASSWORD（队列/缓存）
openssl rand -hex 24    # → MINIO_ROOT_PASSWORD（对象存储管理员）
openssl rand -hex 24    # → MINIO_APP_PASSWORD（对象存储应用账号）
openssl rand -hex 32    # → JWT_SECRET（登录令牌签名）
```

再加一个 **Fernet 密钥**（用于加密管理员「AI 设置」页里的云端 API Key；`ENVIRONMENT=prod` 时为空会**拒绝启动**）：

```bash
docker run --rm python:3.11-slim python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# → SETTINGS_ENCRYPTION_KEY
```

用编辑器打开 `.env`（如 `nano .env`），把上面 6 个值填进去，并按所选形态填写域名：

```ini
# ---- 5 个随机密码 + 1 个 Fernet 密钥 ----
PG_PASSWORD=（第 1 串）
REDIS_PASSWORD=（第 2 串）
MINIO_ROOT_USER=cdap-admin
MINIO_ROOT_PASSWORD=（第 3 串）
MINIO_APP_USER=cdap-storage
MINIO_APP_PASSWORD=（第 4 串）
JWT_SECRET=（第 5 串）
SETTINGS_ENCRYPTION_KEY=（Fernet 密钥，形如 ABC...=）

# ---- 以下保持默认即可 ----
ENVIRONMENT=prod
ACCESS_TOKEN_EXPIRE_MINUTES=30        # 生产环境上限 30，填更大值会拒绝启动
LOG_LEVEL=INFO
MAX_UPLOAD_MB=200                     # 改大时需同步改 frontend/nginx.conf 的 client_max_body_size（见 FAQ）
PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple   # 国内服务器保留；海外可删

# ---- 域名：按第 0 节选择的形态填写 ----
```

**形态 A（公网域名）填写：**

```ini
PUBLIC_DOMAIN=cdap.你的域名
STORAGE_DOMAIN=storage.你的域名
```

**形态 B（Tailscale）填写**（主机名换成你自己的，`tailscale status` 可查）：

```ini
TAILSCALE_HOSTNAME=机器名.你的tailnet.ts.net
PUBLIC_DOMAIN=机器名.你的tailnet.ts.net:8443
STORAGE_DOMAIN=机器名.你的tailnet.ts.net:10000
```

**形态 C（纯内网 HTTP）填写：**

```ini
PUBLIC_DOMAIN=cdap.local
STORAGE_DOMAIN=storage.local
```

> `MINIO_ROOT_USER` / `MINIO_APP_USER` 两个用户名保持模板默认即可。
> 没有 openssl 时，可用 `cat /dev/urandom | tr -dc A-Za-z0-9 | head -c 48` 生成随机串（Fernet 密钥除外，它有固定格式）。
> `.env` 就是本平台的「钥匙串」，请妥善保管、不要发给无关人员；它已被 git 屏蔽，不会进代码仓库。

## 4. 启动平台

**形态 A：**

```bash
docker compose up -d --build
```

**形态 B（必须同时指定两个 compose 文件，否则 Caddy 会和 Tailscale 抢 443 端口）：**

```bash
# 首次：让 Tailscale 把本机端口发布到公网（只需执行一次；机器重启后需重做）
tailscale funnel --bg --https 8443 http://127.0.0.1:8080
tailscale funnel --bg --https 10000 http://127.0.0.1:9000

docker compose -f docker-compose.yml -f docker-compose.tailscale.yml up -d --build
```

**形态 C：** 先按 §C 修改 Caddyfile，再用形态 A 的命令。

首次构建约 10–20 分钟（取决于网速）。完成后查看状态：

```bash
docker compose ps
```

**8 个常驻容器应为 `running`/`healthy`**：`caddy`、`frontend`、`api`、`worker`、`beat`、`postgres`、`redis`、`minio`。
另外两个一次性容器 `migrate`、`minio-init` 显示 `exited (0)` 是**正常的**——它们分别在启动时自动建表和初始化存储桶，跑完即退出。

形态 B 下 `caddy` 不启动（被 overlay 禁用），`frontend` 和 `minio` 改为只监听本机 `127.0.0.1` 的 8080 / 9000 端口。

## 5. 创建管理员账号（只需做一次）

数据库表已由 `migrate` 容器自动建好，**不需要**手动执行 `alembic upgrade head`。只需创建账号：

```bash
# 创建管理员账号（换成你科室的邮箱和登录密码）
docker compose exec api python -m app.scripts.create_user \
    --email admin@hospital.local --password '你的登录密码' --role admin --display-name 管理员
```

再为科室同事创建普通账号（researcher 可上传和分析；viewer 只能查看）：

```bash
docker compose exec api python -m app.scripts.create_user \
    --email doctor.zhang@hospital.local --password '初始密码' --role researcher --display-name 张医生
```

形态 B 下 `exec` 同样要带两个 `-f` 参数。

## 6. 验证部署成功

1. 浏览器打开第 0 节表格里对应形态的访问地址 → 出现登录页，用第 5 步的管理员账号登录成功 ✅
2. 命令行健康检查（在服务器上执行；API 经前端代理，因此用 `docker compose exec` 从容器内检查最可靠）：

```bash
docker compose exec api python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:8000/api/v1/healthz').read().decode())"
# {"status":"ok"}
docker compose exec api python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:8000/api/v1/readyz').read().decode())"
# database / redis / storage 均为 "ok"
```

3. **上传一个小文件并点开预览**——这一步专门验证 `STORAGE_DOMAIN` 填对了。如果上传成功但预览/下载报 404，回到第 3 步检查 `STORAGE_DOMAIN`。

到此部署完成，日常使用见 [user-manual.md](user-manual.md)。

### （可选）启用本地 AI 解读

平台的大模型解读功能默认关闭云端（`LLM_CLOUD_ENABLED=false`）。如需本地模型，额外启动 ollama 容器并拉取模型（需要约 10GB 磁盘和 8GB 内存）：

```bash
docker compose --profile llm up -d ollama
docker compose exec ollama ollama pull qwen2.5:7b
```

之后由管理员在网页「AI 设置」页开启各功能开关。不启用不影响任何分析功能，报告解读段落会退回为模板文字。

## 7. 日常运维

形态 B 下把 `docker compose` 替换为 `docker compose -f docker-compose.yml -f docker-compose.tailscale.yml`。

| 操作 | 命令（在 deploy 目录执行） |
|---|---|
| 启动 | `docker compose up -d` |
| 停止 | `docker compose down`（数据保留在卷中，不会丢） |
| 查看日志 | `docker compose logs -f api` / `... worker` / `... caddy` |
| 重启单个服务 | `docker compose restart api` |
| 磁盘占用 | `docker system df`；清理废弃镜像 `docker image prune` |

## 8. 备份（建议每日，可放 crontab）

```bash
mkdir -p backup

# 数据库（最重要：项目、数据集元数据、分析结果、管理员设置都在这里）
docker compose exec postgres pg_dump -U cdap cdap | gzip > backup/cdap-$(date +%F).sql.gz

# 文件存储（上传的原始数据、报告文件）：直接备份 docker 卷
docker run --rm -v cdap_miniodata:/data -v $PWD/backup:/b alpine \
    tar czf /b/minio-$(date +%F).tar.gz -C /data .
```

**同时备份 `.env` 文件**：`SETTINGS_ENCRYPTION_KEY` 丢失后，数据库里已加密的云端 API Key 将无法解密，只能重新填写。

建议保留最近 30 天，备份文件请拷贝到另一台机器或院内 NAS。

## 9. 升级版本

```bash
git pull
docker compose up -d --build              # 重建并滚动重启；migrate 容器会自动应用数据库变更
```

回滚：切回旧代码版本重新 `up -d --build`（数据库结构向下兼容期内可直接回滚；跨大版本请先备份）。

## 10. 常见问题（FAQ）

| 现象 | 排查 |
|---|---|
| `docker compose up` 立刻报错 `set PUBLIC_DOMAIN to your HTTPS domain` / `need SETTINGS_ENCRYPTION_KEY` | `.env` 里对应的值为空或仍是 `change-me-...` 占位符，按第 3 步填齐 5 个随机值 + Fernet 密钥 + 两个域名 |
| api 容器反复重启，日志出现 `ENVIRONMENT=prod 必须…` | 生产环境保护生效：检查 `.env` 中 `ACCESS_TOKEN_EXPIRE_MINUTES` 是否 ≤30、`JWT_SECRET` 是否仍为默认样式、`SETTINGS_ENCRYPTION_KEY` 是否为空 |
| 浏览器打不开 | `docker compose ps` 看 `caddy`/`frontend` 是否 running；服务器防火墙/安全组放行 **80 和 443**（形态 B 不需要，走 Tailscale） |
| 登录一直转圈/502 | `docker compose logs api` 看 api 是否启动；`docker compose ps` 确认 `migrate` 为 `exited (0)`——若为非 0 说明数据库迁移失败，看 `docker compose logs migrate` |
| 上传大文件失败 | 上限默认 200MB。改大分两处：`deploy/.env` 设 `MAX_UPLOAD_MB=500`，并把 `frontend/nginx.conf` 的 `client_max_body_size` 改为 `501m` 后 `docker compose up -d --build api frontend`；磁盘不足时 `docker system df` 清理；大文件需更多 worker 内存 |
| **上传成功，但预览/下载报 404 或 "Failed to fetch"** | `STORAGE_DOMAIN` 填错了（最常见是填了 `localhost`）。预签名链接里的主机名必须是**浏览器能访问到**的对象存储地址：形态 A 填 `storage.你的域名`，形态 B 填 `机器名.ts.net:10000`。改完 `docker compose up -d api worker beat` |
| 分析卡住不动 | `docker compose logs -f worker` 看任务日志；单模型超时会自动标记失败（默认 15 分钟），不影响其他模型 |
| 忘记管理员密码 | 用第 5 步命令**新建**一个 admin 账号登录即可（旧账号可由新管理员禁用） |
| MinIO 文件管理台 | 控制台端口 9001 **默认不对外发布**（安全考虑）。需要时：`docker compose exec minio mc` 或临时 `docker compose port minio 9001` 后用 SSH 端口转发查看 |
| 形态 B 重启后访问不了 | Tailscale Funnel 配置不持久，机器重启后需重新执行第 4 步的两条 `tailscale funnel` 命令 |

## 11. 安全基线（务必遵守）

1. 6 个密钥全部使用随机值，**不要**用 `123456` / 科室简称之类弱口令（`ENVIRONMENT=prod` 时默认密钥会被拒绝启动）。
2. 形态 C（纯 HTTP）仅限内网试用；对外访问一律使用形态 A 或 B 的 HTTPS。
3. 平台仅部署于院内网络或经 Tailscale 访问；如需直接对公网开放，前置 Nginx + HTTPS 并限制来源 IP。
4. 上传数据前完成伦理审查与脱敏（去除姓名、身份证号、手机号、病历号等直接标识）。
5. 定期执行第 8 节备份并做恢复演练；`.env` 与备份分开存放。

## 附录

### §C 纯内网 HTTP 形态的额外步骤

`Caddyfile` 默认会对 `{$PUBLIC_DOMAIN}` 站点申请公网证书。内网没有公网 DNS 时，Caddy 会反复重试并写错误日志（不影响 `:80` 站点的正常服务，但会刷日志）。若想干净地只走 HTTP，把 `deploy/Caddyfile` 改为：

```
:80 {
    encode gzip
    reverse_proxy frontend:80
}

{$STORAGE_DOMAIN} {
    tls internal
    reverse_proxy minio:9000
}
```

并把 `api` 服务环境变量里的 `S3_PUBLIC_ENDPOINT` 改为 `http://${STORAGE_DOMAIN}`（需要同时改 `docker-compose.yml` 第 53 行以及 `COOKIE_SECURE`，后者为 `true` 时浏览器不会在 HTTP 下发送登录 cookie）。**这意味着要改 compose 文件本身**，升级时要记得合并。没有特殊理由请优先选形态 B。

### 相关文档

- `deploy/TROUBLESHOOTING.md`：部署故障排查集
- `deploy/TAILSCALE_SETUP.md`：Tailscale 形态的操作记录
- `docs/21-Deployment.md`：架构与技术细节
