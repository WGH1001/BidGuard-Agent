# 新服务器部署手册（Debian 12 · 公司内网 · 智标 BidGuard-Agent）

> 适用场景：公司分配一台全新 IP 的最小化 Debian 12 虚拟机/物理机，离线部署 **智标（BidGuard-Agent v1.0.2）** 四容器应用（一键部署默认 Web 端口 **`80`**；手工复制模板或本机 Docker 默认 **`8000`**；PostgreSQL 映射端口 **`15432`**；生产内网 `models.yaml` 默认模型 **`DeepSeek-V4.1-Flash-1214`**。如与合同审查智能体同机双开，安装时传 `--port 8000` 错开）。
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
bidguard-agent-deploy-1.0.2/
├── images/                         # docker save + gzip 导出的 4 个离线镜像
│   ├── bidguard-agent-app-1.0.2.tar.gz
│   ├── nginx-alpine.tar.gz
│   ├── postgres-16-alpine.tar.gz
│   └── redis-7-alpine.tar.gz
├── docker-compose.yml              # 四容器编排（v1.0.1：name 固定 bidguard-agent，数据目录全部改为 ./data 绑定挂载）
├── docker-compose.prod.yml         # 生产安全覆写编排（强制关调试与演示模式、校验强密钥）
├── config/                         # models.yaml（demo/prod 双通道）与 regulation_sources.yaml
├── deploy/
│   ├── .env.docker.example
│   └── nginx/nginx.conf            # SSE 零缓冲 + gzip + CSP/安全头 + /assets/ 30 天强缓存
├── frontend/dist/                  # 预构建 Vue 3 静态产物（已含路由懒加载拆包）
├── data/
│   ├── corpus/regulations/         # 4 部招标投标种子法规（只读挂载）
│   ├── rules/indicator_library/    # 企业三层指标库（可读写挂载，支持终审台在线写盘）
│   └── pgdata/ redis-data/ app-data/ app-output/   # 运行期持久化数据（v1.0.1 起为绑定目录，安装时自动创建）
├── docs/                           # 部署与运维说明文档
├── install.sh                      # 一键导入镜像 -> 生成 .env -> 建数据目录 -> 起容器 -> 健康检查
├── ctl.sh                          # 日常运维：{status|logs|restart|up|down|backup}
└── uninstall.sh                    # 停止并移除四容器（默认保留 ./data 数据目录与 .env）
```

### 2.2 上传与一键安装

```bash
# 本地上传至目标服务器
scp bidguard-agent-deploy-1.0.2.tar.gz root@<服务器IP>:/opt/

# 服务器解压并执行安装（路径 /opt/ 或 /root/ 均可；v1.0.1 起项目名固定 bidguard-agent，换目录不再影响数据；一键默认对外端口 80；若 80 被占用或需与合同审查同机双开，可传 --port 8000）
cd /opt && tar xzf bidguard-agent-deploy-1.0.2.tar.gz && cd bidguard-agent-deploy-1.0.2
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

### 3.2 版本升级流程（v1.0.1 起与合同审查一致：换目录 + 拷 data/ 与 .env）

> **v1.0.1 架构变更（数据目录绑定化）**：
> - 4 个持久化目录 `pgdata` / `redis-data` / `app-data` / `app-output` 由 Docker 命名卷改为 `./data/` 下的绑定挂载目录；
> - `docker-compose.yml` 顶部固定 `name: bidguard-agent`（项目名不再随目录名变化）；
> - app 镜像 tag 随版本号（如 `bidguard-agent-app:1.0.2`，不再占用 `:latest`）。
>
> **全部数据都在部署目录 `./data/` 内**：升级 = 停旧容器 → 解压新包到新目录 → 拷 `data/` 与 `.env` → `./install.sh`，与合同审查智能体完全一致，换目录名不再有“新建空卷/数据全变空”的问题。
> 绑定挂载清单：`./data/pgdata`（PostgreSQL 16，15 张核心表）、`./data/redis-data`（Redis AOF）、`./data/app-data`（上传原件/OCR 缓存/证照/指标配图）、`./data/app-output`（导出偏离表/交付包）、`./data/corpus/regulations`（只读）、`./data/rules/indicator_library`（可读写，在线终审落盘）、`./config`（只读）、`./frontend/dist`（只读）、`./deploy/nginx/nginx.conf`（只读）。

#### 3.2.1 常规升级（已是绑定目录架构的机器，如 1.0.1 → 后续版本）

```bash
# 0. 进入旧部署目录，备份数据库（保命）
cd /root/bidguard-agent-deploy-1.0.1             # 以实际目录为准
./ctl.sh backup && mv backup_bidguard_*.sql /root/

# 1. 停旧容器释放固定容器名与端口（切勿加 -v）
docker compose -f docker-compose.yml -f docker-compose.prod.yml down    # 非 prod 机器：docker compose down

# 2. 解压新包到新目录（目录名随版本号）
cd /root && tar xzf bidguard-agent-deploy-1.0.2.tar.gz && cd bidguard-agent-deploy-1.0.2

# 3. 仅拷贝 4 个运行期数据目录与 .env（切勿整目录覆盖 data/，以免用旧版法规种子覆盖新版 data/corpus/regulations/）
mkdir -p data/pgdata data/redis-data data/app-data data/app-output
for v in pgdata redis-data app-data app-output; do
  cp -a "/root/bidguard-agent-deploy-1.0.1/data/$v/." "data/$v/"
done
#    线上指标库保留已有终审内容（新包新增的默认 JSON 文件会保留，已有同名文件沿用旧版终审内容）
cp -a /root/bidguard-agent-deploy-1.0.1/data/rules/indicator_library/. data/rules/indicator_library/
cp -a /root/bidguard-agent-deploy-1.0.1/.env .env

# 4. 启动（.env 已存在时 install.sh 跳过生成并沿用其 APP_PORT；prod 机器带 --prod）
./install.sh --prod            # 非 prod 机器： ./install.sh
#    需改用别的端口时显式传 --port <端口>

# 5. 验收
docker compose ps
APP_PORT_CUR="$(grep '^APP_PORT=' .env | tail -1 | cut -d= -f2- | sed 's/[[:space:]]*#.*$//' | tr -d "\r\"'" | xargs || true)"
curl -fsS "http://127.0.0.1:${APP_PORT_CUR:-8000}/api/health"    # version 应为新版本号
```
> 旧目录与旧镜像保留作回退，确认稳定后再删；改配置（`.env` / `config/models.yaml`）后 `docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --force-recreate --no-build app` 即可生效。

#### 3.2.2 一次性迁移：从 v1.0.0（命名卷）迁移到 v1.0.2（绑定目录）

> 仅适用于此前按 v1.0.0 部署过的机器（如 `10.0.2.97`）。迁移完成后按 3.2.1 升级即可。
> 迁移前先确认原部署模式：`docker inspect bidguard-app --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -E '^(DEBUG|APP_PORT|MODEL_ENV)='`（`DEBUG=0` 即 prod 模式）。

```bash
# 0. 进入旧部署目录，精确反查旧命名卷前缀（避免同机双开误抓合同审查的 *_pgdata 卷）
cd /root/bidguard-agent-deploy-1.0.0             # 以实际旧目录为准
OLD_DIR="$PWD"
OLD_PG_VOL="$(docker inspect bidguard-postgres --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}' 2>/dev/null || true)"
OLD_PREFIX="${OLD_PG_VOL%_pgdata}"
if [ -z "$OLD_PREFIX" ]; then
  OLD_PREFIX="$(docker volume ls --format '{{.Name}}' | grep -i bidguard | sed -n 's/_pgdata$//p' | head -1)"
fi
echo "旧卷前缀 = $OLD_PREFIX"
[ -n "$OLD_PREFIX" ] && [ -f "/var/lib/docker/volumes/${OLD_PREFIX}_pgdata/_data/PG_VERSION" ] || { echo "[X] 未找到有效的旧 bidguard pgdata 卷，请先核实 docker volume ls"; exit 1; }
grep -E '^(APP_PORT|POSTGRES_PORT|MODEL_ENV)=' .env

# 1. 备份数据库、配置与指标库（保命）
BK_DIR="/root/backup_bidguard_migrate_$(date +%Y%m%d_%H%M%S)"; mkdir -p "$BK_DIR"
./ctl.sh backup && mv backup_bidguard_*.sql "$BK_DIR/"
cp -a .env config data/rules/indicator_library "$BK_DIR/"

# 2. 停旧容器（切勿加 -v：旧命名卷保留作回退）
docker compose -f docker-compose.yml -f docker-compose.prod.yml down    # 非 prod 机器：docker compose down

# 3. 解压 v1.0.2 包并进入新目录
cd /root && tar xzf bidguard-agent-deploy-1.0.2.tar.gz && cd bidguard-agent-deploy-1.0.2

# 4. 建绑定目录，把 4 个旧命名卷数据原样拷入（cp -a 保留属主/权限，须 root 执行）
mkdir -p data/pgdata data/redis-data data/app-data data/app-output
for v in pgdata redis-data app-data app-output; do
  cp -a "/var/lib/docker/volumes/${OLD_PREFIX}_${v}/_data/." "data/$v/"
done
#    线上终审指标库一并迁入（不覆盖新版 data/corpus/regulations/）
cp -a "$OLD_DIR/data/rules/indicator_library/." data/rules/indicator_library/

# 5. 沿用旧 .env；如线上 models.yaml 曾定制（网关地址/单价/模型名），先比对合并
cp "$OLD_DIR/.env" .env
diff -u "$OLD_DIR/config/models.yaml" config/models.yaml || true

# 6. 启动（prod 机器带 --prod；端口自动沿用 .env 的 APP_PORT）
./install.sh --prod            # 非 prod 机器： ./install.sh

# 7. 验收（version 应为 1.0.2；15 张表含 llm_usage_logs；浏览器 Ctrl+F5 后业务数据齐全）
docker compose ps
PG_USER="$(grep '^POSTGRES_USER=' .env | cut -d= -f2)"; PG_DB="$(grep '^POSTGRES_DB=' .env | cut -d= -f2)"
APP_PORT_CUR="$(grep '^APP_PORT=' .env | cut -d= -f2)"
curl -fsS "http://127.0.0.1:${APP_PORT_CUR:-8000}/api/health"
docker compose exec -T postgres psql -U "${PG_USER:-bidguard}" -d "${PG_DB:-bidguard}" -c '\dt'

# 8. 验证旧数据完好并稳定运行数日后再清理旧命名卷（保留期间可随时回退）
docker volume ls | grep "$OLD_PREFIX"
# docker volume rm ${OLD_PREFIX}_pgdata ${OLD_PREFIX}_redis-data ${OLD_PREFIX}_app-data ${OLD_PREFIX}_app-output
```

> **为什么迁移无损**：`cp -a` 保留原卷内文件属主与权限（PostgreSQL 数据目录在 `postgres:16-alpine` 中属 uid 70，Redis 属 redis 用户），新版容器直接挂 `./data/<目录>`，库、上传件、导出包与终审指标库原样可用；启动时 `init_db()` 仍会自动补齐缺失列/新表。
> **迁移自检**：`ls data/pgdata/PG_VERSION` 必须存在；若 `data/` 下 4 个目录为空，说明第 4 步路径不对（旧卷前缀或 `/var/lib/docker/volumes` 路径错误），先别启动，查明后再执行。
> **回退到 1.0.0**：停掉 1.0.2 容器后，回旧目录执行 `docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --no-build`（旧命名卷未删即可用）。注意回退后 1.0.2 期间新写入的数据不会自动回到旧命名卷，如需保留先用 `./ctl.sh backup` 导出 SQL。

### 3.3 快速回退（v1.0.1 起）

v1.0.1 起镜像 tag 随版本号（如 `bidguard-agent-app:1.0.2`），旧镜像不再被 `docker load` 覆盖；回退 = 停新版本、起旧目录：

```bash
# 1. 停新版本（切勿加 -v）
cd /root/bidguard-agent-deploy-1.0.2
docker compose -f docker-compose.yml -f docker-compose.prod.yml down
# 2. 回到旧目录启动（1.0.1 旧目录，或 1.0.0 旧目录/旧命名卷）
cd /root/bidguard-agent-deploy-1.0.1
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --no-build
```
> 回退使用旧目录内当时的数据（新架构如此，旧 1.0.0 命名卷亦然）；回退期间如需保留新版本产生的数据，先用新目录 `./ctl.sh backup` 导出 SQL 并在回退后导入。

---

## 四、常见问题速查

| 症状 | 原因 | 解法 |
|---|---|---|
| `docker compose up` 试图联网 build | 离线包 `docker-compose.yml` 保留了 `build:` 段，未加 `--no-build` | 启动时统一使用 `./install.sh` 或显式加 `--no-build` |
| 改了 `.env` 不生效 | 只执行了 `restart` | 必须 `docker compose up -d --force-recreate --no-build app` |
| `docker-compose.prod.yml` 启动报错 | `.env` 漏填必填生产密码/密钥/CORS | 按提示补齐 `AUTH_SECRET`、`POSTGRES_PASSWORD`、`ADMIN_INITIAL_PASSWORD`、`CORS_ORIGINS` |
| 第四页签「企业指标库」空白 | 指标库目录被删建或未挂入容器 | 确认 `./data/rules/indicator_library` 下有 3 个 JSON 且非 `:ro` 挂载 |
| 容器时钟快慢几分钟导致证照/审计异常 | 最小化 Debian 未启用 NTP | 按第一章第 4 步装 `systemd-timesyncd` 并核对 `timedatectl status` |
| 80 / 8000 / 15432 端口冲突 | 宿主机已有服务占用 | `.env` 修改 `APP_PORT` / `POSTGRES_PORT` 后 `--force-recreate` |
| 200+ 红线大标书 F1/F4 耗时偏长 | 默认并发偏保守 | 视内网网关承受力调大 `.env` 中 `BIDGUARD_F1_CONCURRENCY` 与 `BIDGUARD_F4_CONCURRENCY` |
| `rm -rf` 旧部署目录后数据还在吗 / 与合同审查区别 | v1.0.1 起数据全部在 `./data` 绑定目录（与合同审查一致）；旧版 1.0.0 才用命名卷 | 会随目录一起删除且不可恢复；升级/换目录前先 `./ctl.sh backup` 并备份 `data/` 与 `.env` |
| 从 v1.0.0 旧版（命名卷）升级后数据不见了 | 旧版数据在 Docker 命名卷，v1.0.1 改用 `./data` 绑定目录，须迁移一次 | 按 3.2.2 一次性迁移（把 4 个旧卷拷入 `data/`）；迁移后换目录升级不再丢数据 |
| 升级跑 `./install.sh` 后旧端口（如 `8000`）变成 `80` | 旧版 install.sh 固定 `PORT=80` 并通过命令行环境变量覆盖 `.env` | v1.0.1 起已修复：检测到已有 `.env` 时自动沿用其中 `APP_PORT`；仍可用 `--port <端口>` 显式覆盖 |
| 升级后旧个人模型 API Key 解不开 / 会话失效 | 未保留原 `.env` 导致 `AUTH_SECRET` 重新生成 | 拷回原 `.env` 并执行 `docker compose ... up -d --force-recreate --no-build app` |
| 起新版报 `container_name` 或端口冲突 | 旧目录容器尚未停（四容器名固定） | 先在旧目录 `docker compose down`（**勿加 `-v`**）后再启动新版 |
| 生产模式用 `./ctl.sh up` 后出现演示登录/调试模式 | 旧版 `ctl.sh up` 未叠加 `docker-compose.prod.yml` | v1.0.1 起 `ctl.sh up` 检测到 `.env` 中 `DEBUG=0` 会自动叠加 `docker-compose.prod.yml`；仍建议显式 `docker compose -f ...` 命令 |

---

## 五、在 ESXi 上创建新虚拟机（参考公司 `10.0.2.13` 环境）

1. **ESXi 管理台**：`https://10.0.2.13`（默认业务网段 `10.0.2.0/24`，网关 `10.0.2.1`；开新机前先检查存储余量）。
2. **推荐克隆现有已配好 Docker 的模板虚机**：克隆开机后修改 `/etc/network/interfaces` 中的静态 IP 避免冲突并 `systemctl restart networking`，随后直接跳过第一章，从第二章部署智标离线包即可。
3. **全新安装 Debian 12**：引导选项务必选 **BIOS**（勿选 EFI），CPU 建议 ≥4 核、内存 ≥8GB、系统盘 ≥50GB，安装软件只勾 SSH 与标准系统工具，装完配置静态 IP、`/etc/resolv.conf`（`223.5.5.5`）与 `sshd_config` 后按第一章 → 第二章执行。
