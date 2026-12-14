# 新服务器部署手册（Debian 12 · 公司内网 · 智标 BidGuard-Agent）

> 适用场景：公司分配一台全新 IP 的最小化 Debian 12 虚拟机/物理机，离线部署 **智标（BidGuard-Agent V1.0）** 四容器应用（一键部署默认 Web 端口 **`80`**；手工复制模板或本机 Docker 默认 **`8000`**；PostgreSQL 映射端口 **`15432`**；生产内网 `models.yaml` 默认模型 **`DeepSeek-V4.1-Flash-1017`**。如与合同审查智能体同机双开，安装时传 `--port 8000` 错开）。
>
> 核心思路：**公司网络外网受限，系统软件源与 Docker 安装走阿里云镜像；应用镜像用离线包带走，不在服务器上联网拉取或构建。** 裸机初始化（第〇~一章）与通用内网规范一致；第二章起全部按智标项目参数定制。

---

## 〇、部署前环境摸底

### 0.1 系统与资源

```bash
cat /etc/os-release | head -2        # 系统与版本号：Debian 12=bookworm、Ubuntu 22.04=jammy
                                     # 镜像源 URL 里的代号需与这里对齐，Ubuntu 需换 ubuntu 源
df -h /                              # 磁盘剩余空间（离线包约 600~700MB，解压载入后需 ≥10GB）
free -h                              # 内存（RapidOCR + 并发流水线建议 ≥4GB，推荐 8GB+）
timedatectl                          # 当前时区与时间（确认是否为 Asia/Shanghai）
```

### 0.2 网络三查（IP / 网关 / DNS）

```bash
ip -4 addr show | grep inet          # 本机 IP（确认和公司分配的一致）
ip route | head -3                   # 默认网关（default via x.x.x.x）
cat /etc/resolv.conf                 # 当前 DNS
```

```bash
# 连通性分段排查：
ping -c 2 <网关IP>                          # ① 网关通不通
ping -c 2 223.5.5.5                         # ② 外网 IP 通不通
getent hosts mirrors.aliyun.com             # ③ 域名解析通不通
curl -I -m 5 https://mirrors.aliyun.com     # ④ HTTPS 出网通不通
```

### 0.3 端口与既有服务（防与合同审查 Agent 等已有服务冲突）

```bash
ss -tlnp | grep -E ':(80|8080|8000|5432|15432)\b'   # 80（一键）/ 8000（手工）与 15432 是否空闲（被占则在 .env 改 APP_PORT / POSTGRES_PORT）
docker ps -a --format 'table {{.Names}}\t{{.Ports}}\t{{.Status}}' 2>/dev/null
```

同机双开对照核查（与合同审查智能体容器名与端口均已天然错开）：
- **合同审查智能体**：`contract-review-agent` / `contract-review-postgres` / `contract-review-redis` / `contract-review-nginx`（默认入口 `80`，Postgres `5432`）
- **智标（BidGuard-Agent）**：`bidguard-app` / `bidguard-postgres` / `bidguard-redis` / `bidguard-nginx`（一键默认入口 `80`，手工/本机模板 `8000`，Postgres `15432`；与合同审查同机双开时安装传 `--port 8000` 错开）

### 0.4 Docker 现状

```bash
docker --version && docker compose version   # 都有输出则跳过第一章第 5 步
```

---

## 一、裸机初始化（全新 Debian 12 必做，约 10 分钟）

> **前置网络条件说明**：本章第 3~5 步依赖机器在初始化阶段临时连通阿里云源或内网 APT 源。**若目标服务器彻底断网（无法访问任何外部/内网 APT 源），请先由运维预装好 Docker Engine >= 20.10 与 `docker-compose-plugin`，或直接从 ESXi 已有 Docker 的模板虚机克隆（见第五章 5.2）**；本离线部署包仅含应用容器镜像，不含 OS 层 `.deb` 安装包。

```bash
# 1.【可选】修改 root 密码
passwd

# 2. 配置 DNS（最小化 Debian 默认未配 DNS）
echo "nameserver 223.5.5.5" > /etc/resolv.conf

# 3. 换阿里云 apt 源（默认 sources.list 仅含 cdrom）
sed -i 's/^deb cdrom/#deb cdrom/' /etc/apt/sources.list
echo "deb https://mirrors.aliyun.com/debian/ bookworm main contrib non-free non-free-firmware" >> /etc/apt/sources.list
echo "deb https://mirrors.aliyun.com/debian/ bookworm-updates main contrib non-free non-free-firmware" >> /etc/apt/sources.list
apt update

# 4. 时区改上海 + 开启 NTP 自动对时（防证书有效期核算、开标日倒计时与审计日志时间漂移）
timedatectl set-timezone Asia/Shanghai
apt install -y systemd-timesyncd
sed -i 's/^#*NTP=.*/NTP=ntp.aliyun.com/' /etc/systemd/timesyncd.conf
systemctl enable --now systemd-timesyncd
systemctl restart systemd-timesyncd
timedatectl status    # 预期 System clock synchronized: yes

# 5. 安装 Docker（走阿里云 Docker CE 源）
apt install -y ca-certificates curl gnupg
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://mirrors.aliyun.com/docker-ce/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://mirrors.aliyun.com/docker-ce/linux/debian bookworm stable" > /etc/apt/sources.list.d/docker.list
apt update && apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

# 6. 验证
docker run --rm hello-world && docker compose version
```

> 若服务器需解析公司内部域名，在 `/etc/resolv.conf` 追加内网 DNS 行即可；走 IP 直连的网关（如 `http://10.0.2.81:3000/v1`）不受 DNS 影响。

---

## 二、智标（BidGuard-Agent）离线应用部署

### 2.1 离线部署包目录结构

```text
bidguard-agent-deploy-1.0.0/
├── images/                         # docker save + gzip 导出的 4 个离线镜像
│   ├── bidguard-agent-app-1.0.0.tar.gz
│   ├── nginx-alpine.tar.gz
│   ├── postgres-16-alpine.tar.gz
│   └── redis-7-alpine.tar.gz
├── docker-compose.yml              # 离线四容器编排（直接引用加载后的镜像，无 build 段）
├── docker-compose.prod.yml         # 生产安全覆写编排（强制关调试与演示模式、校验强密钥）
├── config/                         # models.yaml（demo/prod 双通道）与 regulation_sources.yaml
├── deploy/
│   ├── .env.docker.example
│   └── nginx/nginx.conf            # SSE 零缓冲 + gzip + CSP/安全头 + /assets/ 30 天强缓存
├── frontend/dist/                  # 预构建 Vue 3 静态产物（已含路由懒加载拆包）
├── data/
│   ├── corpus/regulations/         # 4 部招标投标种子法规
│   └── rules/indicator_library/    # 企业三层指标库（可读写挂载，支持终审台在线写盘）
├── docs/                           # 部署与运维说明文档
├── install.sh                      # 一键导入镜像 -> 生成 .env -> 起容器 -> 健康检查
├── ctl.sh                          # 日常运维：{status|logs|restart|up|down|backup}
└── uninstall.sh                    # 停止并移除四容器（默认保留数据卷与 .env）
```

### 2.2 上传与一键安装

```bash
# 本地上传至目标服务器
scp bidguard-agent-deploy-1.0.0.tar.gz root@<服务器IP>:/opt/

# 服务器解压并执行安装（路径 /opt/ 或 /root/ 均可，后续升级须保持原目录名不变；一键默认对外端口 80；若 80 被占用或需与合同审查同机双开，可传 --port 8000）
cd /opt && tar xzf bidguard-agent-deploy-1.0.0.tar.gz && cd bidguard-agent-deploy-1.0.0
chmod +x install.sh ctl.sh uninstall.sh
./install.sh
```

> 若首次安装就要直接按**生产高安全模式**启动：先参考 2.3 节准备好 `.env`（含随机 `AUTH_SECRET`、强数据库密码、`ADMIN_INITIAL_PASSWORD` 与 `CORS_ORIGINS`），再执行 `./install.sh --prod`（如 80 已被占用，则用 `./install.sh --port 8000 --prod`）。

### 2.3 生产环境配置（`.env` 改动后必须 `--force-recreate app`）

```bash
vim .env
```

核心关键项说明：

```dotenv
# ── 1. 内网模型网关通道（对应 config/models.yaml 中的 prod）──
MODEL_ENV=prod
PRIVATE_API_KEY=<公司内网网关Key>
# 内网模型硬锁：默认 0 不改变外网/私有配置行为；确有“标书数据绝不出内网”硬要求时改为 1
STRICT_INNER_MODEL_ONLY=0

# ── 2. 生产安全强制项（配合 docker-compose.prod.yml 生效）──
AUTH_SECRET=<openssl rand -hex 32 生成的随机串>
SSO_SECRET=<openssl rand -hex 32 生成的随机串>
ADMIN_INITIAL_PASSWORD=<自定义强密码>
POSTGRES_PASSWORD=<自定义强数据库密码>
DEFAULT_TENANT_NAME=政企系统集成投标部
CORS_ORIGINS=http://<服务器IP>:8000    # 手工模板默认 8000；一键安装默认 80，则写 http://<服务器IP>

DEBUG=0
SEED_DEMO_DATA=0
SHOW_DEMO_LOGIN=0
ENABLE_API_DOCS=0

# ── 3. 并发与 CPU 限流调优（按宿主机核数与内网网关承载力调整）──
BIDGUARD_F1_CONCURRENCY=8
BIDGUARD_F4_CONCURRENCY=4
BIDGUARD_OCR_THREADS=4
```

生效配置（只 `restart` 不会重读 `.env`，必须重建容器）：

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --force-recreate --no-build app
```

> **模型接入三通道说明**：
> ① 智谱外网（`MODEL_ENV=demo` + `ZHIPU_API_KEY`）；
> ② 公司内网私有网关（`MODEL_ENV=prod` + `PRIVATE_API_KEY`，对应 `config/models.yaml` 的 `prod`）；
> ③ 页面「私有模型服务配置」（用户级加密存储于数据库，含对话模型与向量精排模型，支持个人/企业端点覆盖，失效时静默回退系统默认通道；配合 `STRICT_INNER_MODEL_ONLY=1` 可在网关出口拦截公网地址）。

### 2.4 验收四连

```bash
docker ps                                  # ① 4 个容器均 Up / healthy
curl -s http://127.0.0.1/api/health   # ② 返回 {"status":"ok",...,"database":"ok"}（手工模板 8000 时加 :8000）
./ctl.sh logs app                          # ③ 无启动报错
# ④ 浏览器访问 http://<服务器IP>（一键默认 80；手工模板 8000 时加 :8000）：登录 -> 体检 -> 评分预估 -> 编制 -> 多标书比对 -> 批量导出
```

---

## 三、日常运维与版本升级 / 回退

### 3.1 日常运维命令

```bash
./ctl.sh status          # 查看四容器状态
./ctl.sh logs app        # 查看后端实时日志（也可 logs nginx / logs postgres）
./ctl.sh restart app     # 重启后端服务
./ctl.sh backup          # 导出 PostgreSQL 数据库 SQL 备份到当前目录
```

### 3.2 版本升级流程（已有部署的增量更新）

> **与合同审查智能体（`./data` 绑定挂载）的核心架构区别**：
> 智标（BidGuard-Agent）当前采用 **「4 个 Docker 命名卷 + 5 个宿主机绑定挂载」混合架构**，**不能**直接照搬合同审查“解压新目录 + `cp -a data/`”的做法：
> - **Docker 命名卷**（存放在 `/var/lib/docker/volumes/<项目名>_<卷名>/_data`，不随目录拷贝而迁移）：
>   - `pgdata`（PostgreSQL 16 全量数据库，15 张核心表）
>   - `app-data`（上传招标/投标原件、OCR 断点缓存、证照扫描件、指标绑定配图）
>   - `app-output`（导出偏离表、批注/Clean 定稿、批量交付 ZIP、排版副本）
>   - `redis-data`（Redis 7 持久化）
> - **宿主机绑定挂载**（在部署目录内）：`./config`（含 `models.yaml`、`regulation_sources.yaml`，只读）、`./data/corpus/regulations`（只读）、`./data/rules/indicator_library`（**可读写**，在线终审落盘）、`./frontend/dist`（只读）、`./deploy/nginx/nginx.conf`（只读）。
> - **三条额外约束**：① `docker-compose.yml` 未写死 `name:`，项目名默认取**目录名**——若解压到不同名目录直接启动，会自动新建空命名卷（看起来像数据全丢）；② 当前包名与顶层目录名仍为 `bidguard-agent-deploy-1.0.0/`，直接在 `/root/` 或 `/opt/` 解压会原地覆盖 `config/` 和线上指标库；③ `app` 镜像标签固定为 `bidguard-agent-app:latest`，`docker load` 会覆盖旧 `:latest`，须先 `docker tag` 留退路。

#### 3.2.1 路线选择：A 空库起步 / B 带数据原地升级

- **路线 A · 空库起步**（仅限演示/测试数据可丢弃）：停旧容器释放固定 `container_name` 与端口（如需连旧命名卷一并清空再加 `-v`，**生产严禁加 `-v`**）→ 解压新包 → 按 2.2/2.3 重新启动并配置 `.env`。
- **路线 B · 带数据原地升级（推荐，`10.0.2.97` 等已有部署适用）**：**先备份并给旧镜像打回退 tag → 新包解压到临时目录 → 核对 `config/models.yaml` → 导新镜像并仅同步代码挂载文件 → 保留原 `.env` 与线上指标库 → 原地重建容器**。

```bash
# 0. 进入原部署目录（以服务器实际路径为准，如 /root/bidguard-agent-deploy-1.0.0 或 /opt/bidguard-agent-deploy-1.0.0）
DEPLOY_DIR=/root/bidguard-agent-deploy-1.0.0
cd "$DEPLOY_DIR"
df -h /                                                # 确认磁盘余量 ≥ 5 GB
grep -E '^(APP_PORT|POSTGRES_PORT|MODEL_ENV)=' .env    # 记录原对外端口
docker inspect bidguard-app --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -E '^(DEBUG|SHOW_DEMO_LOGIN|ENABLE_API_DOCS|MODEL_ENV)='
docker volume ls | grep pgdata                         # 确认当前命名卷前缀（即 COMPOSE_PROJECT_NAME）

# ① 备份数据库、配置、.env、线上指标库，并给现有 app 镜像打回退标签（保命底气）
BK_DIR="/root/backup_bidguard_$(date +%Y%m%d_%H%M%S)"
mkdir -p "$BK_DIR"
./ctl.sh backup
mv backup_bidguard_*.sql "$BK_DIR/"
cp -a .env config data/rules/indicator_library "$BK_DIR/"
docker tag bidguard-agent-app:latest bidguard-agent-app:prev-backup

# ② 将新包 bidguard-agent-deploy-1.0.0.tar.gz 传至 /root/ 后解压到临时目录（切勿在原父目录直接解压覆盖！）
rm -rf /root/bidguard_new_tmp && mkdir -p /root/bidguard_new_tmp
tar xzf /root/bidguard-agent-deploy-1.0.0.tar.gz -C /root/bidguard_new_tmp
NEW="/root/bidguard_new_tmp/bidguard-agent-deploy-1.0.0"

# ③ 对比线上 config/models.yaml 与新版差异（新版 prod 已切换为 DeepSeek-V4.1-Flash-1017 并带参考单价）
#    若线上曾做过定制（如内网网关地址或自定义单价），先人工合并到 "$NEW/config/models.yaml" 再往下走
diff -u config/models.yaml "$NEW/config/models.yaml" || true

# ④ 加载新版 app 镜像（离线不联网；若 nginx/postgres/redis 镜像未变，只加载 app 包即可提速）
gzip -dc "$NEW/images/bidguard-agent-app-1.0.0.tar.gz" | docker load

# ⑤ 同步新包挂载与编排文件（严禁覆盖 .env；严禁删除 frontend/dist 或 indicator_library 目录本身！）
cp -a "$NEW/frontend/dist/." frontend/dist/
cp -a "$NEW/deploy" "$NEW/docker-compose.yml" "$NEW/docker-compose.prod.yml" "$NEW/install.sh" "$NEW/ctl.sh" "$NEW/uninstall.sh" .
chmod +x install.sh ctl.sh uninstall.sh
#    确认第 ③ 步差异已核对/合并后再同步 config/
cp -a "$NEW/config/." config/
#    法规种子只补不删（不影响库内已有法规）；指标库仅补缺省新文件，不覆盖线上终审内容
cp -rn "$NEW/data/corpus/regulations/." data/corpus/regulations/ 2>/dev/null || true
cp -rn "$NEW/data/rules/indicator_library/." data/rules/indicator_library/ 2>/dev/null || true

# ⑥ 按第 0 步查出的原模式原地重建（直接读 .env 的 APP_PORT，避免 ./install.sh 默认 PORT=80 覆盖旧端口；不碰任何命名卷）
#    - 若第 0 步看到 DEBUG=0（原为 --prod 生产模式），执行这一行：
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --no-build
#    - 若第 0 步看到 DEBUG=1（普通模式），改执行这一行：
# docker compose up -d --no-build

# ⑦ 验收（确认健康、表齐、老数据完好；浏览器按 Ctrl+F5 强刷）
docker compose ps
docker compose logs --tail=50 app
APP_PORT_CUR="$(grep '^APP_PORT=' .env | cut -d= -f2)"
curl -fsS "http://127.0.0.1:${APP_PORT_CUR:-8000}/api/health"
PG_USER="$(grep '^POSTGRES_USER=' .env | cut -d= -f2)"
PG_DB="$(grep '^POSTGRES_DB=' .env | cut -d= -f2)"
docker compose exec -T postgres psql -U "${PG_USER:-bidguard}" -d "${PG_DB:-bidguard}" -c '\dt'
```

> **为什么升级无损 & 自动迁移**：新旧版本锁定 PG16，命名卷 `pgdata` / `app-data` / `app-output` 原位保留；启动时 `init_db()` 自动幂等建出 E54 第 15 张表 `llm_usage_logs`，`after_create` 自动补齐历史表缺失列（如 E51 的 `custom_keywords_json`、`analysis_meta_json`），法规/账号/证照/业务数据零丢失。注意：E54 上线前的历史任务没有记录过 Token 明细，无法追溯补账，新调用从升级启动后开始记入 `llm_usage_logs`。
> **若一定要改用不同目录名升级（如未来 `1.0.1` 包名）**：先停旧目录容器，再在新目录 `.env` 中显式追加 `COMPOSE_PROJECT_NAME=<第 0 步查出的旧卷名前缀>`（如 `bidguard-agent-deploy-100`），即可在新目录继续挂回原有 4 个命名卷；若不指定项目名，新目录会新建空卷。
> **若需清理临时目录**：验收通过后再执行 `rm -rf /root/bidguard_new_tmp`；备份目录 `$BK_DIR` 建议至少保留数日。
> **提醒**：`./ctl.sh up` 不带 `-f docker-compose.prod.yml`，生产模式机器（`DEBUG=0`）启停请直接用第 ⑥ 步带 `-f docker-compose.prod.yml` 的命令。

### 3.3 快速回退

因 `docker-compose.yml` 固定引用 `bidguard-agent-app:latest`，回退时只需将升级前打标留存的 `bidguard-agent-app:prev-backup` 恢复为 `:latest`，并还原备份配置后重建 `app`（本次 E54 仅增表不删列，旧版代码可兼容运行；若遇破坏性库变更则再恢复 `$BK_DIR/backup_bidguard_*.sql`）：

```bash
cd "$DEPLOY_DIR"
docker tag bidguard-agent-app:prev-backup bidguard-agent-app:latest
cp -a "$BK_DIR/config/." config/
# 按原模式重建（DEBUG=0 生产模式加 -f docker-compose.prod.yml，否则去掉）
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --force-recreate --no-build app
```

*(如升级前未打 `prev-backup` 标签，也可从留档的旧版 `.tar.gz` 部署包重新 `docker load` 旧 `app` 镜像后再执行以上重建。)*

---

## 四、常见问题速查

| 症状 | 原因 | 解法 |
|---|---|---|
| `docker compose up` 试图联网 build | 离线包使用了含 `build:` 而未去 `build:` 的 compose | 确保使用包内离线版 `docker-compose.yml` 并加 `--no-build` |
| 改了 `.env` 不生效 | 只执行了 `restart` | 必须 `docker compose up -d --force-recreate --no-build app` |
| `docker-compose.prod.yml` 启动报错 | `.env` 漏填必填生产密码/密钥/CORS | 按提示补齐 `AUTH_SECRET`、`POSTGRES_PASSWORD`、`ADMIN_INITIAL_PASSWORD`、`CORS_ORIGINS` |
| 第四页签「企业指标库」空白 | 指标库目录被删建或未挂入容器 | 确认 `./data/rules/indicator_library` 下有 3 个 JSON 且非 `:ro` 挂载 |
| 容器时钟快慢几分钟导致证照/审计异常 | 最小化 Debian 未启用 NTP | 按第一章第 4 步装 `systemd-timesyncd` 并核对 `timedatectl status` |
| 80 / 8000 / 15432 端口冲突 | 宿主机已有服务占用 | `.env` 修改 `APP_PORT` / `POSTGRES_PORT` 后 `--force-recreate` |
| 200+ 红线大标书 F1/F4 耗时偏长 | 默认并发偏保守 | 视内网网关承受力调大 `.env` 中 `BIDGUARD_F1_CONCURRENCY` 与 `BIDGUARD_F4_CONCURRENCY` |
| `rm -rf` 旧部署目录后数据还在吗 / 与合同审查区别 | 智标用 Docker 命名卷（合同审查用 `./data` 绑定挂载） | `rm -rf` 旧目录会删 `.env` 与 `indicator_library/`，但 `pgdata`/`app-data`/`app-output` 命名卷仍在；只有 `docker compose down -v` 才会彻底清空命名卷（若曾改密码重装须防旧卷密码冲突） |
| 换新目录升级后“数据库和文件全变空” | Compose 默认按目录名拼命名卷前缀，新建了空卷 | 切回原目录升级；若必须换目录名，在 `.env` 显式写 `COMPOSE_PROJECT_NAME=<旧卷前缀>` |
| 升级跑 `./install.sh` 后旧端口（如 `8000`）变成 `80` | `install.sh` 默认 `PORT=80` 并命令行透传覆盖 `.env` | 升级优先用 `docker compose ... up -d --no-build` 直接读 `.env`；若走 `install.sh`，旧端口非 80 时必须加 `--port <原端口>` |
| 升级后旧个人模型 API Key 解不开 / 会话失效 | 未保留原 `.env` 导致 `AUTH_SECRET` 重新生成 | 拷回原 `.env` 并执行 `docker compose ... up -d --force-recreate --no-build app` |
| 起新版报 `container_name` 或端口冲突 | 旧目录容器尚未停（四容器名固定） | 先在旧目录 `docker compose down`（**勿加 `-v`**）后再启动新版 |
| 生产模式用 `./ctl.sh up` 后出现演示登录/调试模式 | `ctl.sh up` 未叠加 `docker-compose.prod.yml` | 生产环境（`DEBUG=0`）请执行 `docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --no-build` |

---

## 五、在 ESXi 上创建新虚拟机（参考公司 `10.0.2.13` 环境）

1. **ESXi 管理台**：`https://10.0.2.13`（默认业务网段 `10.0.2.0/24`，网关 `10.0.2.1`；开新机前先检查存储余量）。
2. **推荐克隆现有已配好 Docker 的模板虚机**：克隆开机后修改 `/etc/network/interfaces` 中的静态 IP 避免冲突并 `systemctl restart networking`，随后直接跳过第一章，从第二章部署智标离线包即可。
3. **全新安装 Debian 12**：引导选项务必选 **BIOS**（勿选 EFI），CPU 建议 ≥4 核、内存 ≥8GB、系统盘 ≥50GB，安装软件只勾 SSH 与标准系统工具，装完配置静态 IP、`/etc/resolv.conf`（`223.5.5.5`）与 `sshd_config` 后按第一章 → 第二章执行。
