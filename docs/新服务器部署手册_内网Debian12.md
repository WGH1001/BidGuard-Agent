# 新服务器部署手册（Debian 12 · 公司内网 · 智标 BidGuard-Agent）

> 适用场景：公司分配一台全新 IP 的最小化 Debian 12 虚拟机/物理机，离线部署 **智标（BidGuard-Agent V1.0）** 四容器应用（一键部署默认 Web 端口 **`80`**；手工复制模板或本机 Docker 默认 **`8000`**；PostgreSQL 映射端口 **`15432`**。如与合同审查智能体同机双开，安装时传 `--port 8000` 错开）。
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

# 服务器解压并执行安装（一键默认对外端口 80；手工复制模板默认 8000；若 80 被占用或需与合同审查同机双开，可传 --port 8000）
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

### 3.2 版本升级（推荐双目录并存，升级前先备份）

1. **备份当前库与指标库**：
   ```bash
   cd /opt/bidguard-agent-deploy-1.0.0
   ./ctl.sh backup
   tar czf /opt/bidguard-volumes-$(date +%m%d).tgz data/ config/ .env
   ```
2. **新版本解压到新目录**（如 `/opt/bidguard-agent-deploy-1.0.1/`），复制旧目录 `.env` 与 `data/rules/indicator_library/`（保留人工终审后的指标库），执行：
   ```bash
   cd /opt/bidguard-agent-deploy-1.0.0 && docker compose down
   cd /opt/bidguard-agent-deploy-1.0.1 && ./install.sh --prod
   ```
3. **同 Docker 命名卷继承**：`docker-compose.yml` 中的 `pgdata`、`app-data`、`app-output`、`redis-data` 为 Docker 命名卷（注意保持同一 compose project 名称或显式备份恢复 SQL），切勿执行 `docker compose down -v`。
4. **注意 bind mount**：替换 `frontend/dist/` 或 `data/rules/indicator_library/` 内文件时**只覆盖目录内容，不要删掉目录本身**，否则需 `docker compose up -d --force-recreate --no-build nginx app` 重挂。

### 3.3 快速回退

新目录停止容器，切回旧目录拉起旧镜像（`--no-build`）即可秒级恢复：

```bash
cd /opt/bidguard-agent-deploy-1.0.1 && docker compose down
cd /opt/bidguard-agent-deploy-1.0.0 && docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --no-build
```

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

---

## 五、在 ESXi 上创建新虚拟机（参考公司 `10.0.2.13` 环境）

1. **ESXi 管理台**：`https://10.0.2.13`（默认业务网段 `10.0.2.0/24`，网关 `10.0.2.1`；开新机前先检查存储余量）。
2. **推荐克隆现有已配好 Docker 的模板虚机**：克隆开机后修改 `/etc/network/interfaces` 中的静态 IP 避免冲突并 `systemctl restart networking`，随后直接跳过第一章，从第二章部署智标离线包即可。
3. **全新安装 Debian 12**：引导选项务必选 **BIOS**（勿选 EFI），CPU 建议 ≥4 核、内存 ≥8GB、系统盘 ≥50GB，安装软件只勾 SSH 与标准系统工具，装完配置静态 IP、`/etc/resolv.conf`（`223.5.5.5`）与 `sshd_config` 后按第一章 → 第二章执行。
