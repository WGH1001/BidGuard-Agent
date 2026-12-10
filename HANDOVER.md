# HANDOVER · BidGuard-Agent 交接主文档（V2 活文档）

> 本文件是 `BidGuard-Agent`（投标方标书防废标体检与偏离表生成智能体）唯一主交接文档：
> 任何 AI 或开发人员零上下文进场时，**必须先读本文档 + `AGENTS.md`（工程红线）**，再按任务卡读取
> `需求文档-标书防废标体检智能体PRD.md`、`data/corpus/m0_samples/ground_truth/_README.md` 及对应源码。
>
> **同步纪律（2026-11-07 用户定）**：每完成一个阶段/一张卡，本文档与 `docs/cards/` 必须同步更新，
> 不允许出现"文档停在若干阶段前"的冻结快照状态。
>
> **冷启动口令**（新会话/新 AI 进场标准开场）：
> 「先读取 AGENTS.md 和 HANDOVER.md，然后读 docs/cards/ 里最新一张卡，汇报理解后等我派活。」

---

## 1. 项目定位与技术栈

### 1.1 一句话定位
卖方投标团队的**"封标前最后一道安全锁 + 投前控标雷达"**：上传甲方招标文件与我方投标书正本，几分钟内完成全量废标项体检（资格/符合性/★▲强制条款/报价算术/证照效期/串名穿帮/前后承诺矛盾）、在投标书原位标红批注（附 PDF 总览跳转页），并一键生成填好真实页码的《技术与商务偏离表.docx》；同时支持立项前扫描招标书排他性控标参数、法规库法条三态核验。**严守卖方防废标视角，不碰买方采购寻源。**

### 1.2 五层技术栈（整体继承 Contract-Review-Agent 成熟生产栈）

```text
⑤ 应用展现层    Vue 3 (<script setup lang="ts">) + Vite + Element Plus (深路径按需引入) + ECharts
                 默认工业浅岩灰侧栏（支持浅岩灰/深暖炭褐灰/莫兰迪深青灰三色切换），15 个视图全部落地
④ 异步服务层    FastAPI + Pydantic + Uvicorn + SSE 实时进度流
                 bcrypt 密码哈希、HMAC-SHA256 令牌（含 User.token_version 即时吊销）、多租户部门隔离、写操作审计留痕、
                 单进程 ThreadPoolExecutor 后台任务队列（Redis 7 为扩展预留，当前未消费）、API Key 派生密钥加密落库、
                 静态托管 frontend/dist、13 组路由（含 /api/regulations 法规库、/api/similarity 交叉比对、/api/composer 编制输出）
③ 智能编排层    0 Token 确定性引擎（F1正则/F2算术沙盒/F3证照串名/bid_aligner四阶段双书对齐/E36多标书五维交叉比对/E37正向骨架与Clean定稿）
                 + 受控 LLM 分段核验（F1分段结构化/F4响应与矛盾核验/F6控标雷达/F7 ReAct追问）
                 + quote_verifier 强制原文逐字溯源锁账
                 + E2 混合检索：BM25 三级门控（词面/同义词45组/语义）+ MISSING_EVIDENCE 探针
                 + E4 法规库：法条三态核验（exact_match/fuzzy_hint/unverifiable，LLM 零裁决权）
① 数据存储层    PostgreSQL 16 主库（开发/演示无缝回退 SQLite，14 张表）、Redis 7 扩展预留容器、
                 data/rules/ 招投标法规与废标规则库、data/corpus/ 11份政采真语料三本账 + 法规底表
② 文档解析层    python-docx（Word解析/vMerge去重/OOXML批注/E6 双轨页码）、
                 PyMuPDF（PDF解析/页码换算/坐标高亮/E5 总览页与链接批注）、rapidocr-onnxruntime（扫描件与图片离线OCR缓存）
```

### 1.3 目录结构总览（当前实况，全部已实现）

```text
BidGuard-Agent/
├── HANDOVER.md                          # 本文件：交接主文档（V2 活文档，随阶段滚动更新）
├── AGENTS.md                            # 工程红线与协作纪律（实现 AI 必读）
├── 需求文档-标书防废标体检智能体PRD.md      # v1.3：3 周 / 15 工作日排期
├── 流程图-投标标书.html / 投标原型图.html   # 业务流程图与前端原型
├── README.md / INTERFACE.md / FRONTEND.md / requirements.txt / .env.example
├── docker-compose.yml                   # 四容器编排（nginx:alpine + app + postgres:16 + redis:7）；docker-compose.prod.yml 为生产安全覆写编排
├── Dockerfile                           # Python 3.12-slim（digest 钉死）+ aliyun 源 + rapidocr 离线模型
├── config/
│   ├── models.yaml                      # 模型网关 demo=智谱 / prod=内网私有化
│   └── regulation_sources.yaml          # E4：8 部法律官方 URL（crawl 数据源）
├── core/                                # 26 个功能模块（F1~F8 + 评分预估 + 写作 Skills + 指标库 + 动态排版 + 合规脱敏 + 混合检索 + 法规库 + 交叉比对，逐项状态见 §3）
├── backend/                             # main + models(14表) + schemas + 13 组路由
├── frontend/                            # Vue3 + TS：15 个视图全部落地（含独立排版子组件 BidReformatPanel.vue）
├── tests/                               # 58 个 test_*.py 测试文件（含 __init__.py 共 59 个 .py），全量验收基线 384 项（383 passed, 1 skipped）
├── scripts/                             # build_f1_baseline.py / build_indicator_library.py / eval_f1_llm.py / probe_reasoning_efforts.py
├── data/
│   ├── corpus/m0_samples/               # 11 份语料 + baseline / ground_truth / llm_eval 三本账（§4）
│   ├── corpus/regulations/              # E4：4 部法律 JSON 种子 + originals/ 原文（含 87 号令扫描 PDF）
│   └── rules/                           # law_source/ 法规官方文本 + indicator_library/（E41/E45 常见指标与业务线口径库）
├── deploy/                              # install.sh / ctl.sh / uninstall.sh / .env.docker.example / nginx/nginx.conf
└── docs/                                # DEPLOY.md / 新服务器部署手册_内网Debian12.md / cards/（B1~E45 全套定稿）
```

---

## 2. 当前基线（截至 2026-12-10）

- **开发阶段**：一期（3 周排期 + E1~E45 + P0/P1 安全加固与离线交付）已全部验收入库；二期 **E47（段落型评分守恒）** 已于 `4be9163` 入库，**E48（F3/F4 废标真雷扩展与附条件条款降级及偏离拆码卡）** 已于 `f67d94b` 入库，**E49（F1/F4 极速防卡死与双书传反拦截卡）** 已于 `0454233` 入库，**E46（企业 `.docx` 母版套打）** 已于 `8b26e2f` 入库，**E50（全站一键复制与移动端抽屉自适应）** 已于 `2dc5284` 入库（另含 `03423ab` 登录页无障碍优化与 `d207ea2` 体检详情专家追问直达入口），**E51（查重分组、可视化直跳对照与公开围标规则扩充）** 已于 `aec3f40` 入库，**E52（技术指标图文强绑定与偏离表动态页码卡）** 已于 `96ab468` 入库；**E53（百页合标动态排版引擎卡）** 已完成实现与全量验收，当前停在工作区待确认 commit
- **Git 最新入库 Commit**：`96ab468`（E52 技术指标图文强绑定与偏离表动态页码）← `aec3f40`（E51 查重分组/可视化直跳与围标规则扩充）← `d207ea2`（体检详情新增针对当前标书专家追问入口）← `03423ab`（登录页演示账号预设支持键盘操作与读屏标签）← `2dc5284`（E50 全站高频文本一键复制与移动端抽屉自适应布局）← `8b26e2f`（E46 企业 `.docx` 母版套打）
- **测试基线**：全量回归基线 **384 项（58 个 `test_*.py` 文件实跑 383 passed, 1 skipped，耗时 723.10s）** + `npm --prefix frontend run build`（`vue-tsc && vite build` 1903 模块 `12.39s` 零错误，`components.d.ts` 仅同步补入 `BidReformatPanel`）；1 项 `skipped` 为依赖外部路径的 E41 环境门禁探针
- **模型网关基线**：`config/models.yaml` 当前工作区设为 `default_env: prod`（内网私有网关 `http://10.0.2.81:3000/v1`，`GLM-5.3-Flash`，`timeout: 60`）；并行提供 `demo` 环境（智谱开放平台 `glm-5.3-flash`、`embedding: embedding-3` 激活 L2 混合检索、`timeout: 60`），`LLMClient` 统一控重试与 TUN/私有 IP 报错排查提示
- **运行环境**：本机开发用项目自带 `.venv`（依赖已全量钉死）；生产走 Docker 四容器（本机/手工 `docker compose` 模板默认 `APP_PORT=8000`；一键部署包 `install.sh` 默认写入 `APP_PORT=80`；`POSTGRES_PORT=15432`。如 80 被占用或与合同审查同机双开，改用 8000）
- **快速验收命令**：

```powershell
.venv\Scripts\python -m pytest tests/ -q
# LLM 相关测试为 Mock 离线（0 Token）；真调对账需在 .env 配好 ZHIPU_API_KEY 后运行 scripts/eval_f1_llm.py
```

---

## 3. 核心模块实现清单（`core/` 下 26 个功能文件逐项状态）

| 序号 | 文件路径 | 所属模块 | 一句话职责说明 | 当前状态与实测验收数据 |
|---|---|---|---|---|
| 1 | `core/interfaces.py` | 基础契约 | `ParsedDoc`、`Clause`、`LLMResponse` 等核心数据类 | 已验收（全模块共用契约） |
| 2 | `core/parser.py` | 文档解析 | Word/PDF/TXT 解析、vMerge 去重、RapidOCR 离线缓存；E5 新增 `build_pdf_page_spans/offset_to_page`；E6 新增 `build_docx_page_spans/offset_to_docx_page`（双轨页码：印刷页 > 物理页估算 > 字符偏移诚实回退）。**E6 验收时偏移权威源已从 lxml 重建改为 python-docx 部件序列（7/7 真语料零漂移）**；**E24 新增** `parse_qa_attachment` 附件低门槛解析（取消 `OCR_MIN_CHARS=100` 报错，复用 RapidOCR 与 `.ocr.txt` 缓存）；**E27 新增** `parse_document(..., ocr_images=True, progress_cb=None)` 与 `_ocr_pdf_text(..., progress_cb=None)` 支持 Stage 1.5 全图与扫描 PDF OCR 进度回调、`.docx` 每 10 张 `.media.ocr.json` 与扫描 `.pdf` 每 5 页 `.ocr.json`（`partial=True` 断点续扫）分批原子落盘；**E29 新增** `.docx` 内嵌图片 OCR 字符区间 `ParsedDoc.media_ocr_spans` 精确挂载 | 已验收（11 份真语料解析零虚增） |
| 3 | `core/splitter.py` | 条款切分 | 条款编号与段落切分，保留精确 `start/end` 偏移 | 已验收 |
| 4 | `core/quote_verifier.py` | 溯源锁账 | `normalize_zh` 中文归一 + `verify_quote` 连续原文子串核验 | 已验收（F1/F4 防幻觉守门员） |
| 5 | `core/llm_gateway.py` | 模型网关 | OpenAI 兼容多环境调用、线程安全用量累加（`self._lock`）、`embed()` 向量接入、原生 `reasoning_effort` 透传；**E22 加固**：组合条件拒绝识别（屏蔽无关 400 误判）、单实例内存熔断记忆（不改 `self.chat_options`）、`chat_stream()` 组合去参重试、`reasoning_effort_map` 配置翻译与内部键隔离；**E24 新增**：PyMuPDF `Pixmap` 真实像素内存缩图 `encode_image_for_vlm`、`supports_vision` 透传/图像 token 占位估算与 `_is_vision_reject`/`_mark_vision_unsupported` 拒图熔断剥图重试；**E27 加固** 读取 `timeout`（默认 60.0s）+ OpenAI `max_retries=0` 与私网 IP TUN 排查提示（`_format_gateway_error_hint`）；**E40 加固** `chat()`/`chat_stream()`/`embed()` 三出口统一挂载 `privacy_sanitizer`（保全 `image_url` 多模态结构、`PRIVACY_SANITIZE_ENABLED` 默认开启、`total_usage()` 记录 `privacy_id_masked`/`privacy_bank_masked`）与 `STRICT_INNER_MODEL_ONLY` + `INNER_MODEL_EXTRA_HOSTS` 内网防外泄锁定（放行私网/`prod`/白名单，禁 `demo` 回退）；**E47 扩展**：`chat(..., temperature: Optional[float] = None)` 默认 `0.2`、显式传入透传 `float(temperature)`，并新增 `_is_temperature_reject` 与 E22 正交隔离自动回退 `0.2` 重试；**E49 扩展**：`chat(..., timeout=None, max_retries=None, retry_on_timeout=True)` 与 `embed(..., timeout=15.0)` 可选控制，默认行为零变化，`retry_on_timeout=False` 时超时不睡不重试并保留 HTTP 400 参数自愈 | 已验收（E12 / E22 / E24 / E27 / E40 / E47 / E49 实测全绿） |
| 6 | `core/tender_extractor.py` | **F1 确定性层** | ★/▲ 分型合并、无标记模式 A/B、资格/符合/评标章定位、表格型评分细则解析（0 Token）；E18 接入统一双轨页码上下文；E23 新增通用 `open_date` 提取；**E26 新增** `extract_required_certificates` 0-Token 提取全书所需企业资质/产品认证/人员证书清单并纳入 `build_review_checklist`（附 `verify_quote` 溯源与"无需提供证明材料"免报护栏）；**E27 新增** `locate_chapters` 防无空格粘连、`classify_invalid_clause_role`（`requirement`/`eval_rule`/`submission_rule`，§2.6 扩展 `6、报价过低` 及残片识别）与 `extract_chapter4_procurement_requirements`（§2.6 新增 `_pick_procurement_chapter` 跳过前文短目录存根、`（1）/(1)/1.` 编号条支持及 Pattern B 先收缩再截断）；**E43 新增** `extract_blind_bid_requirements` 0-Token 提取暗标/盲评要求（过滤“非暗标/不采用暗标”及逗号混合否定句、区分全图禁令 vs Logo 禁令、`verify_quote` 溯源+推荐规则+挂入 `build_review_checklist['blind_bid_info']`）；**E47 新增** `detect_declared_scoring_total`、`extract_prose_price_score`、`suppress_parent_rollup_criteria` 与 `compute_score_conservation`（仅计 `quote_verified is not False`）并接入 `build_review_checklist['score_conservation']`；**E49 升级** `Pattern C` 按子节头/换行句号收口 `<=1800` 字（消 8,443/22,639 字巨块，`>3000` 字兜底标 `need_manual`）并新增 0-Token `detect_tender_bid_role`/`check_tender_bid_role_swap` | **已验收**（14 组正反角色 14/14 准确、Pattern C 收口 <=1800、开标日/E43/E47 全绿） |
| 7 | `core/tender_llm.py` | **F1 LLM 层** | 候选段扩窗吸附、逐段结构化、强制溯源、段落型评分细则抽取；**E23 新增** `extract_open_date_fallback_with_llm`（局部窗开标日兜底 + `verify_quote` 与日期一致性双锁）；**E30 新增** `progress_cb` 供 F1 逐条款实时心跳与 `BaseException` 取消穿透；**E47 精修**：`extract_scoring_with_llm` 经 `_call_scoring_chat` 签名自检锁定 `temperature=0.0`（兼容旧桩）、表格与正文双路径自动拼合缺失价格分、父子汇总去重、仅 `scoring_prose` 非空且不守恒时触发至多 1 次有界定额重抽（更优才采纳，诚实告警不凑分）并返还 `score_conservation`；**E49 升级**：`<=2000` 字语义判定窗囊括全部关键后果句、`>=800` 字免默写直留原文、单条 `except Exception` 精确降级透传 `BaseException`、`BIDGUARD_BATCH_LLM_TIMEOUT`（默认 `45.0s`）+ `retry_on_timeout=False` 及 `>3000` 字 `need_manual` 标记 | **已验收**（召回率/溯源率 100%、E47 / E49 全绿） |
| 8 | `core/price_sandbox.py` | **F2 算术沙盒** | 0 Token 报价核验（全程 Decimal 禁 float）、大写转换、限价比较；**E29 补强** `_normalize_upper` 对以 `'元'` 结尾省写 `'整'` 补 `'整'`，连 `'元'` 都缺保留触发 `UPPER_MISMATCH`；**E31 升级** 零依赖安全解析 `_parse_sandbox_amount`/`_parse_sandbox_qty`（支持逗号/货币前缀/万元/量词及科学计数法 `'3E+5'`）+ `INVALID_PRICE_FORMAT` 结构化降级 | **已验收**（差 1 分钱必报警） |
| 9 | `core/price_extractor.py` | **F2-2 提取层** | 报价表提取、vMerge 去重、万元折算、NEED_MANUAL 降级；E7~E9/E13/E14 迭代覆盖同行多金额护栏、多明细表聚合、元/年×期限、双胞胎去重、汇总行后缀识别与明细豁免；**E27 新增** `_detect_target_package_no` / `_extract_package_specific_cap`（`package_no` 多分包预算限价精准匹配）并支持复用 Stage 1.5 `parsed_doc`；**E29 新增** `'合计'` 列头识别、表前 3 段标题溯源、《开标一览表》横向合并表头跨列多行子标签取值，及 `NEED_MANUAL` 时 LLM 单元格坐标感知 + `verify_quote`/`Decimal` 重解析兜底；**E44 新增** `_extract_bid_letter_total` 精准抓取非目录区《投标函》投标总价并与《开标一览表》`bid_total` 比对，差额 >0 输出 `BID_LETTER_TOTAL_MISMATCH`（`warning` 级，排除招标限价/预算/保证金干扰句） | **已验收**（`price_cap` 命中 **11/11**；北交大 04/02 包实测 02 包精准捕获 140万 vs 139.5万差额、04 包零误报） |
| 10 | `core/qualification_scanner.py` | **F3 证照串名与暗标审计** | 证照效期、社保月份区间、跨项目串名、占位符扫描（0 Token）；E15 补双轨页码与开标日自动提取；**E26 新增** `match_required_certificates_with_ledger` 将招标所需证照与租户企业证照台账做四态保守对账；**E27 升级** `_MONTH_SINGLE_RE` 防日期回溯、新增 `resolve_effective_social_requirement` 动态推导开标日社保窗、局部社保缴费窗隔离防误吸与可选 `client` 受控语义鉴别（过 `verify_quote` 核验）；**E35 升级** `match_required_certificates_with_ledger` 适配 `is_long_term=True` 长期有效证照（恒判 `valid`、`valid_until=None`/`days_remaining=None`、防 `None vs int` 排序异常且长期证照优先排在有限日期前）；**E43 新增** `scan_blind_bid_compliance` 0-Token 暗标合规审计（检测身份线索/自定义词/手机邮箱、`.docx` 页眉页脚/底纹 `w:shd`/粗斜体/高亮/TOC 域，严格全图禁令判 `veto` 而仅禁 Logo 诚实降级 `BLIND_BID_NEED_MANUAL`，输出 `source_module='BLIND_BID'`）；**E48 新增** `extract_tender_buyer_and_sme_policy`、`extract_bidder_company_name` 与 `_scan_declaration_entity_mismatch` 声明函“参加___的___采购活动”实体错填核对（`DECLARATION_ENTITY_MISMATCH`，自填投标人自身恒判 `error`，错填第三方在专门面向中小企业时升级 `error`，`scan_qualifications` 扩展可选 `tender_text`） | **已验收**（E3R / E15 / E26 / E27 / E35 / E43 / E48 全绿） |
| 11 | `core/bid_aligner.py` | 对齐底座 | 双书条款级四阶段 + Stage 3.5 跨块回收对齐、五类要素异动探针 | 已验收（0 Token 底座；E10 防呆优化提速 50×） |
| 12 | `core/response_checker.py` | **F4 双书勾稽** | ★/▲ 逐条响应核验 + 大模型判定 + 自洽扫描；E6 接入 docx 双轨页码；E5 类名符号动态化；E19 升级“阶段 A 按序预定位 + 阶段 B 仅 `client.chat` 并发”双阶段引擎；**E27 升级** `submission_rule` 降级 `info`+`none`、同句复合质保合并与未填下划线提示、L651 `client.chat` 断连单条降级及支持复用 `tender_parsed_doc`/`bid_parsed_doc`；**E29 升级** 定位与自相矛盾跳过目录页与 `media_ocr_spans`/历史合同区、全命中对偏离表正面响应评分择优并顺延截取完整响应；**E30 新增** `progress_cb` 与取消快速撤池 `pool.shutdown(wait=False, cancel_futures=True)`；**E48 升级** 附条件生效条款（“如采购的产品属于强制采购的…”+ 投标“（无）/不适用”）诚实降级 `NEED_MANUAL`（`warning`）、新增 `_check_schedule_t_plus_contradictions` 检出排期 `T+n` 横向及超招标交付期（如 `3个月->T+90`）`CONTRADICTION`（豁免时区/演练时长/钟点/资金清算），并以 `scope='tender_vs_bid'|'bid_internal'` 拆分双书负偏离与内部前后矛盾；**E49 升级** `_compress_f4_prompt_inputs` 消除双拼巨窗并必保 E48 前提条件句、长条款直留已溯源 `raw_req_quote`、`BIDGUARD_F4_CONCURRENCY` 默认提至 `8`、统一读取 `BIDGUARD_BATCH_LLM_TIMEOUT`（默认 `45.0s` + `retry_on_timeout=False`） | **已验收**（默认并发 8；04/02 真标书与 E48 / E49 全绿） |
| 13 | `core/deviation_exporter.py` | **F5 偏离表** | 《技术与商务偏离表.docx》一键生成；E6 位置列升级为"第X页(印刷页Y·估算)"带 @charN 诚实回退；**E27** 传入 `include_submission_rules=False` 过滤纯递交/形式纪律，仅输出实质性技术/商务要求；§2.6 新增 keyword-only `f4_result=None`（`_resolve_f4_star_results` 兼容 `submission_rule` 长度差）支持流水线 0-LLM 预生成；**E48 适配** `NEGATIVE_DEVIATION`（计入响应冲突负偏离）与 `NEED_MANUAL`（标为待人工核实前提适用性，不虚增负偏离） | **已验收**（含 E48 全绿） |
| 14 | `core/rigging_radar.py` | **F6 控标雷达** | 排他性/倾向性控标参数识别（确定性正则 + 大模型④，标注"疑似"）；E18 接入统一双轨页码；**E30 新增** `progress_cb` 接入服务端取消检查 | **已验收**（E3R 修复 import；E18 打通 docx 页码；E30 接取消） |
| 15 | `core/bid_react_agent.py` | **F7 专家追问** | 多轮 ReAct 追问；E4 挂载 `cite_regulation` 第 6 工具；E18 兼容双轨页码与 `list \| dict` 传参；E19 支持三挡 `reasoning_effort`；E21 注入多轮 `history`（最近 6 轮截断+0-Token 逆序回溯）、智谱合法挡位映射与 `ask_bid_expert_stream` 流式事件引擎；E23 新增 `_coerce_action_input` 自动解包字符串化 JSON 与 `recalc_price` 缺失 `total_price` 明确拦截；**E24 扩至 7 工具**（新增 `search_attachment`）、仅当轮按选附 `image_url`、附件逐字 `verify_quote` 强制溯源与纯图视觉降级、`_parse_llm_json(strict=False)` 容错、禁吐残缺工具 JSON 与 `after_offset` 续检；**E31 补强** `recalc_price` 别名+`qty=1` `derived` 推算标注、`_safe_int_offset` 与 `ask_bid_expert_stream` 单工具异常转 `observation.error` 自愈（透传 `BaseException`）；**E32 升级** max-rounds 耗尽后追加 1 次强制收口 LLM 调用（`_FORCED_WRAPUP_PROMPT` 禁再调工具并警示过往历史合同张冠李戴 + `verify_quote` 核验 + `forced_final` 标定及纯文本/异常降级并透传 `BaseException`）；**E33 升级** 单回合最多 4 路工具 `actions` 并发保序调度、挡位上限解耦（`low=7/medium=8/high=12`）与每轮剩余回合预算/偏移桶去重空转提示；**E34 升级** 首轮快速通道（`route='direct_meta'`）+ Python 确定性防偷懒回弹护栏（`MAX_UNGROUNDED_BOUNCE_PER_TURN=1`，防空会话整理绕过与纯文本裸答）及 `grounded/fast_path` 标定 | **已验收**（E21 / E23 / E24 / E31 / E32 / E33 / E34 实测全绿） |
| 16 | `core/redline.py` | 批注回写 | Word OOXML 批注气泡 + PDF 坐标高亮；**E5 升级**：五级降级定位链（L3 标点归一/L4 逐字符 bbox 归一/L5 置信护栏≥60%且≥8字）、总览页（A4 插入 PDF 首部，全部发现编号 N01.. + LINK_GOTO 点击跳转） | **已验收**（E5 卡，111→115 项含 6 新测试） |
| 17 | `core/hybrid_retriever.py` | **E2 混合检索** | BM25 三级门控（词面精确/同义词扩展 45 组/语义兜底）+ MISSING_EVIDENCE 探针；E12 正式激活 L2 向量嵌入重排（带 `.emb.npy` 维度校验失效重算）；**E33 加固** 按 `doc_sha` 分段互斥锁 + 临时文件 `os.replace()` 原子写缓存防并发竞争；**E49 新增** `_EMBED_BATCH_SIZE = 32` 分片发送 L2 向量请求与失败降级 Level 1 | **已验收**（E2 + E12 + E33 + E49 全绿） |
| 18 | `core/regulation_library.py` | **E4 法规库** | 8 部法律条文库：三态核验（exact_match/fuzzy_hint/unverifiable，**LLM 对真伪零裁决权**）、中文/阿拉伯条号归一、张冠李戴降级 fuzzy_hint、四格式导入（json/txt/docx/pdf，content_hash 幂等） | **已验收**（E4 卡，含 crawl 集成测试外网隔离） |
| 19 | `core/regulation_crawler.py` | **E4 法规爬取** | 静态 HTML 适配器，运行时读 `config/regulation_sources.yaml`（8 个官方 URL）；占位源诚实报"源未配置"；超时重试一次转 manual_required；SHA256 条文指纹发现官网修订 | **已验收** |
| 20 | `core/bid_similarity.py` | **E36/E38/E51 多标书交叉比对** | 多维 0-Token 客观查重与公开围标规则排查（`.docx`/`.pdf` 元数据、非通用软件模板与 `w:ins`/`w:del`/`comments.xml` 修订作者碰撞、内嵌图哈希与按需上限 `60` 组落盘、剔除招标底稿与套话后净正文 8-gram Jaccard 及带 ±60 字脱敏上下文 ≥25 字连续长句、自定义敏感词最多 50 词脱敏扫描、主体身份证/手机号前 3 后 4 脱敏、Decimal 规律性报价与豁免免费项的异常零元同步检测、`export_similarity_report_docx`）；支持按 `group_name` 同组配对与单文件组跳过；**E38** 解除 6 份上限并支持 `run_similarity_ai_review`；严禁洗稿/伪造指纹 | **已验收（E36 + E38 + E51 全量回归全绿）** |
| 21 | `core/bid_composer.py` | **E37~E46/E52 F8 正向编制输出** | 统一蓝图 IR（`BidBlueprint`/`BlueprintSection`）+ V1/V2/AI 动态构章撰稿与排版；**E38~E46** 覆盖并发重试、去重附页、指标库、暗标素颜、`compose_scope='section'` 与自有母版套打；**E52 升级**：新增 `bid_role`（`'main'\|'backup'`）、第五部分挂载 `media_candidates`（默认 `selected=False` 防盲插，确定性嵌图带图题或留占位槽，暗标严禁嵌图）、在 `s5_blocks` 构建且完成 `_san()` 脱敏后映射 `s4_blocks` 偏离表目标章节与 `bg_resp_NNN` 书签，以及 `export_composed_bid_docx`/`_export_with_company_template` 扫描 `w:bookmarkStart/End` 最大整型 `w:id` 从 `max_id+1` 注入成对书签、偏离表第 6 列写 `PAGEREF bg_resp_NNN \h` 与 `<w:updateFields w:val="true"/>`（含 `tenant_id`/`media_dir` 隔离透传） | **已验收**（E37~E46 + E52 全绿） |
| 22 | `core/composer_skills.py` | **E38/E41 写作 Skill 规范库** | 内置 5 套标书写作与动态版式 Skill（E38 通用 3 套 + E41 新增`网络安全与数据安全专精版`/`并行MaaS算力服务专精版` 含 `biz_line`）；支持 YAML Frontmatter+Markdown 与 JSON 双格式规范化解析与安全钳位（字号/行距/颜色/目标字数）、SSRF 域名白名单及 GitHub→Gitee 离线优雅降级导入 | **已验收**（E38 + E41 全套单测与 API 全绿） |
| 23 | `core/privacy_sanitizer.py` | **E40/E45 合规脱敏引擎** | 0-Token 确定性等长幂等掩码（默认 18 位 GB 11643 身份证校验 + 语境银行卡/对公账号掩码，排除项目编号/标准号/金额/无关联标签；**E45 新增** `PRIVACY_MASK_CONTACT_ENABLED` 可选 11 位大陆手机号与电子邮箱等长幂等脱敏，默认 `'0'` 保持双键零回归），原物理文件逐字节不改写；`scan_document_file` 强制 `ocr_images=False` 快速扫描计数，`sanitize_chat_messages` 保全 `image_url` 多模态结构 | **已验收**（E40 + E45 单测与实弹探针全绿） |
| 24 | `core/indicator_library.py` | **E41/E45/E52 指标标准应答与图文绑定库** | 0-Token 多业务线（`common`/`security`/`maas`/自定义）标准指标检索引擎，实现 `KnowledgeSnippetProvider` 与 `CompositeKnowledgeSnippetProvider`，内置 `_BID_MONEY_RE` 防造假硬锁与 **E45** 在线 CRUD/终审签批；**E52 扩展** 按 `tenant_id` 严格隔离的图片仓（`data/indicator_media/{tenant_id}/`，`jpeg->jpg` 归一、魔数+20MB/10 张上限、`caption`/`feature_tags` 过 `_BID_MONEY_RE` 锁、`attach_indicator_media`/`list_indicator_media_for_tenant`/`delete_indicator_media`/`purge_indicator_entry_media`/`resolve_indicator_media_file`），`IndicatorLibraryProvider`/概览接口叠加租户配图不泄绝对路径 | **已验收**（E41 + E45 + E52 全绿） |
| 25 | `core/bid_scorer.py` | **E42/E44/E47/E48 标书评分预估与提分诊断** | 评分细则统一抽取（`collect_scoring_criteria_items` 融合 `.docx` 100 分表、`scoring_prose` 与 PDF 括号型/三列尾分型细则，**E44 补全**跨行/公式价格分抽取、大类汇总行防重计与 `_clean_factor_title` 脏前缀剥离；**E47** 共享 `tender_extractor` `detect_declared_scoring_total`/`extract_prose_price_score`/`suppress_parent_rollup_criteria`，补全多包评估边界隔离、连续 `eval_excerpt` 优先于跨包碎片段、`<3` 稀疏片段切换段落行解析与 `_clean_factor_title` 成对括号保留）、三分层评估（`price_formula` 诚实置 `None`、`objective_deduction` `Decimal` 扣减 + **E44 启用 `ocr_images=True` 复用 `.media.ocr.json` 与 ISO 证照同义词识别扫描件**、`subjective_quality` **E44 透传 `client=client` 激活 L2 向量精排 + 目录页/投标函清单隔离 + `.docx` 整表 `cell._tc` 去重与正文章表聚合检索** + `Decimal` 钳位与 `verify_quote` 强制溯源）、F2/F3/F4/E43 `BLIND_BID_*` 一票否决先导聚合（**E48** 同步 `DECLARATION_ENTITY_MISMATCH` 中文标签）与 `.docx` 双免责声明报告导出 | **已验收**（E42/E44/E47/E48 单测、北交大 04/02 包全图 OCR 及亳州 9 项/滁州物业 16 项/梁溪 15 项/滁州托育 12 项均收敛 `100.00`） |
| 26 | `core/doc_formatter.py` | **E53 百页合标动态排版引擎** | 两段式排版引擎：阶段 A（`parse_cn_or_pt_font_size` / `normalize_doc_layout_spec` / `locate_format_spec_windows` / `extract_tender_layout_spec`）从招标 `.docx`/`.pdf`/`.txt`（`ocr_images=False`）局部窗抽取字号/边距/行距并过 `verify_quote` 核验、缺省回退国标/通用预设；阶段 B（`reformat_docx_document`）零 LLM 改写正文、原件逐字节只读、同目录临时文件 `os.replace()` 原子导出副本，剥离 `*Theme` 主题字体、保护封面/横向节/图片段/`w:numPr`/书签与 `PAGEREF`/`TOC` 域（注入 `<w:updateFields w:val="true"/>`）、表格独立小字号+`w:tblHeader`+`w:cantSplit`、两级保守标题识别、无损暗标剥离（严禁删正文/图/既有 TOC 并输出告警）及剔除新插 `TOC` 的自洽 `integrity_check` | **已验收**（E53 5 项单测含 2 份真实政采 `.docx` 探针全绿，128.68s） |

---

## 4. 数据资产与"三本账"读写纪律

### 4.1 11 份政采真实招标书语料（`data/corpus/m0_samples/`）
8 份 `.docx` + 3 份 `.pdf`（亳州学院、江苏科技一件事、江苏固废、南京医科大四院病理、无锡梁溪档案、无锡新吴自然资源、徐州智慧文旅、连云港数智公积金、芜湖无为档案、滁州物业维修资金、滁州城职院数智托育），3 份 PDF 均为文本型非扫描件。公告日期与官方 URL 已在 `语料清单.md` 100% 登记。

### 4.2 三本账目录职责与严禁混写铁律

| 账本目录 | 性质 | 读写权限铁律 |
|---|---|---|
| `baseline/` | 机器确定性候选清单（`scripts/build_f1_baseline.py` 产物） | **可随时由脚本重跑覆盖** |
| `ground_truth/` | 人工三轮交叉复核定稿的 F1 验收真值 | **只读圣域：任何自动化脚本严禁写入** |
| `llm_eval/` | F1 LLM 结构化产物 + 评测报告 | 已入库 Git，作为 F4/F5 离线零成本测试桩 |

**提取器升级标准流程**：改正则 → 重跑 `baseline/` → 与 `ground_truth/` 人工 diff → 确认后手动同步 `ground_truth/` 并在 `_README.md` 登记改判原因。

### 4.3 `kind` 三分类消费契约（下游必读）
- `requirement`：实质要求（`structured.consequence` 区分 veto/deduction/bonus/none）→ F1/F4/F5 正常消费；
- `usage_note`：标记使用说明 → F4/F5 必须排除；
- `table_marker`：附表行标记碎片 → F4/F5 必须排除。

### 4.4 法规底座（E4 起新增）
- `data/rules/law_source/`：4 部法规官方文本（87 号令、政府采购法、实施条例、招标投标法）；
- `data/corpus/regulations/`：4 部法律 JSON 种子（招标投标法 68 条等）+ `originals/` 用户提供的原文（含 87 号令 6.4MB 扫描版 PDF）；
- `config/regulation_sources.yaml`：8 个官方 URL 已填齐（commit `fb06a50`）。**注意**：种子中反不正当竞争法与保障中小企业款项支付条例**已是 2025 修订版**（反法 41 条、2025-10-15 施行；支付条例 37 条、2025-06-01 施行，2026-11-24 实机核对 JSON 与 `regulation_laws` 表）；招标投标法实施条例与 74 号令库内本无，待 crawl 新增落库。

---

## 5. 已知局限与遗留待办（Backlog）

1. **~~F1 段落型评分细则抽取精修（已立卡：`E47`）~~ 已验收交付（工作区待确认 commit）**：见 [E47](docs/cards/E47-段落型非表格评分细则提取精修卡.md)——实现 `temperature=0.0`（`_is_temperature_reject` 隔离 E22 防御并兼容旧桩）、表格与正文价格分自动拼合、父子汇总确定性去重、至多 1 次有界定额重抽（`Decimal` + `verify_quote` 诚实告警不凑分），及 `bid_scorer.py` 多包边界/连续评估正文优先与成对括号修补。实测：专项 5 组 37 项全绿；真实语料亳州（9 项）、滁州物业（16 项）、无锡梁溪（15 项）、滁州托育（12 项）、北交大 04/02 包（9 项）均收敛 `100.00` 且 `score_scale_warning=None`。
2. ~~F2-2 剩余 2 份语料的 `price_cap` 特殊措辞适配~~ **已解决（E7 顺带修复）**：E7 调用点分层改造后 `price_cap` 命中提升为 **11/11**（江苏科技 390,000 与江苏固废 3,700,000 均正确命中，已对照独立来源核实）。
3. **两处语法不可分的人工改判保护**：芜湖 `▲中共无`、南京病理 `★（二）商务要求`——提取器保守不硬判，靠 ground_truth 人工锁死（M0 人工终审红线）。
4. **~~E4 法规 crawl 实弹验证未跑~~ 已实弹通过（2026-11-23 用户确认）**：`config/regulation_sources.yaml` 中 8 个官方 URL 的真实 crawl 爬取验证已全部通过（内网彻底断网部署时改走离线种子 + 管理员手工上传同步）。
5. **~~仿真投标语料制作中~~ 已收官（11/11 全验收放行）**：见 `data/corpus/sim_bids/_README.md`——含连云港（62▲/56.8万字）、滁州物业（E13 修复后放行）、芜湖无为（E14 修复后 0 error/0 warning 收官）在内的 11 份仿真投标书全部验收通过，全套语料零返工。
6. **~~F7 问答工作台布局与并发增强（E28）~~ 已交付（主体 `1ba30e0` 已入库；重命名与 F1 概览条网格补强待确认 commit）**：在 `dff8855` 入库后按 `AGENTS.md` §三.4 串行完成 `QaChatView.vue` 多会话 `cachedRuntimes` Map 并发流式生成、同会话单流令牌约束、Antigravity 风格 `Pinned Conversations`（`localStorage` 按用户名隔离）与 `Projects` 树形侧栏、`.stream-grid-spinner` 活跃指示、`backend/routers/qa.py` `_QA_DB_WRITE_LOCK` 串行落库及 `backend/models.py` `PRAGMA busy_timeout=5000`，并追加 `PATCH /api/qa/sessions/{id}` 重命名、首问自动命名与 `ExtractView.vue` F1 概览条 3×2 Grid 对齐。
7. **F2-2 / F2 阶段七/八已交付**：E7（`891b3ab`）、E8（`d56a9af`）、E9（`2137047`）、E13（`38bb1d1`）、E14（`e8d1465`）均已验收入库，11 份仿真语料相关算术盲区已清零。
8. **~~E34 · F7 快速通道判定卡~~ 已验收入库（`7da711a`）**：元问题与基于 `prior_history` 的整理类请求首轮直出 `final (route="direct_meta")`，配 Python 确定性领域关键词单次回弹护栏（`MAX_UNGROUNDED_BOUNCE_PER_TURN = 1`）及全链路 `grounded=False / fast_path=True` 微标签持久化呈现。
9. **~~E35 · 管理增强与部署诚实化卡~~ 已验收入库（`c913e40`）**：生产空库 `SEED_DEMO_DATA=0` 分层保底建 `'默认机构'`/`admin`/中性规则且零演示泄漏、`401 USER_NOT_FOUND` 鉴权补漏、部门与账号 `username` 重命名 + 禁用账号隐藏、证照 OCR 来源标注 + 去假日期 + 长期有效全链路闭环。
10. **~~E36 · 多标书防雷同对比与合规清标体检卡~~ 已验收入库（`caef678`）**：`core/bid_similarity.py` 五维 0-Token 交叉比对引擎（剔除招标公共文本+脱敏+Decimal规律报价）+ `similarity_reports` 第 12 表 + `/api/similarity` 第 12 组路由 + `SimilarityCheckView.vue` 中性UI（严锁禁洗稿/禁篡改指纹）。
11. **~~E37 · 标书编制输出与无损修订交付卡~~ 已验收入库（`caef678`）**：`core/bid_composer.py`（V1 正向骨架+台账/限价锁+V2 方案库可插拔槽位与回退）+ `core/redline.py::export_clean_revised_docx`（Run 级保样替换并清零 `w:comment*`/`comments*.xml`）+ `bid_compose_drafts` 第 13 表 + `/api/composer` 第 13 组路由 + `/api/reports/{id}/clean-bid`（`.pdf` 422 拦截）+ `BidComposerView.vue`（`/composer`）与详情/交付快捷入口。
12. **~~E38 · F8 写作 Skills 与 AI 动态编排及 E36 异步深层研判卡~~ 已验收入库（`7b7d511`）**：新增 `core/composer_skills.py`（3 套预设+GitHub→Gitee 降级+本地上传）与第 14 表 `composer_skills`、F8 AI 动态构章撰稿（防覆盖遗漏与防金钱幻觉锁+独立封面/原生 Heading/TOC+修复 Part 4 `eval_rule` 串行+紧凑待填抽屉）、E36 解除 6 份上限+AI 语义深层复核及两模块后台异步队列/取消/重启复位/`<keep-alive>` 切页不中断。
13. **~~E39 · F8 初稿质量精修与资格证明逐项附页增强卡~~ 已验收入库（`c196c84`）**：并发单章失败自动重试 2 次、剔除 AI 冗余重复章标题、过滤目录与投标须知/澄清/计分方法噪音并提取 PDF 评分细则、解除 4 处截断（偏离表分批覆盖全量条款）、第二部分证照带角色合并去重并改造为「2.0 总览索引表 + 2.1~2.N 逐项独立附页（自动嵌台账图片原件并清洗 DB/API 宿主路径）」。
14. **~~F8 二期 · 企业自有 `.docx` 投标母版上传与样式套打（已立卡：`E46`）~~ 已验收入库（`8b26e2f`）**：见 [E46](docs/cards/E46-F8企业自有docx母版上传与样式套打卡.md)——支持企业母版按租户隔离 1MB 分块流式上传、`PK\x03\x04` 与 0-OCR `inspect_docx_template` 校验、跨 `<w:r>` 保样替换（正文/`cell._tc` 去重表格/全部 Section 6 类页眉页脚，缺省回退 `[待人工填报：...]` 无裸花括号）、`{{BIDGUARD_*}}` 原位防重插与无锚点文末分页追加，以及与暗标素颜模式/单章专项补写前后端双端 `422` 硬互斥。
15. **~~E40 · 合规底座双锁卡~~ 已验收入库（`377e37d`）**：全局 `core/privacy_sanitizer.py` + `core/llm_gateway.py` 三出口（`chat`/`chat_stream`/`embed`）统一脱敏（仅限 GB 11643 18 位身份证与语境银行卡/对公账号，原文件逐字节不改写）、上传接口零 OCR `privacy_stats` 回显，以及 `STRICT_INNER_MODEL_ONLY` 内网模型防外泄双锁（拦截公网 `422 MODEL_HOST_FORBIDDEN`、放行私网/`prod`/白名单并忽略存量公网配置）。
16. **~~E41 · 双业务线专精 Skills 与常见指标标准应答库卡~~ 已验收入库（`960c995`）**：落实领导【重点】需求 3（常见指标与对应内容自动化输出）+ 需求 5（不同业务线核心指标、评分标准自动化输出与参考）。新增 `core/indicator_library.py` 三层检索与 `scripts/build_indicator_library.py` 0-Token 抽提脚本、`data/rules/indicator_library/` 三库（`review_status: pending_human_review`，实测安易 04/02 口径纠偏与槽位护栏）、扩充 `网络安全与数据安全专精版`/`并行MaaS算力服务专精版` 内置预设与 `composer_skills.biz_line` 平滑迁移、`GET /api/composer/indicators` 与非 V2 模式接线及前端评分参考预览卡片。
17. **~~E43 · 暗标信号识别与暗标防废标双模式卡~~ 已验收入库（`093013d`）**：F1 0-Token 提取暗标/盲评禁令（过滤否定句与混合否定从句，严格区分全图禁令 vs 仅禁 Logo），体检流水线以 `source_module='BLIND_BID'` 输出违规与诚实 `NEED_MANUAL` 图像核查提示；F8 增加「按通用方式 vs 按暗标生成」双模式与 6 项屏蔽规则+自定义词+OOXML 素颜渲染（零 `w:shd`/粗斜体/高亮/页眉页脚/禁止目录 `TOC`/扫描图片）。
18. **~~E42 · 标书评分预估与提分建议卡~~ 已验收入库（`c31ae91`）**：落实领导业务 2「标书评分预估（根据标书正文质量进行评估）」。新增 `core/bid_scorer.py`（统一 `.docx`/`.pdf` 评分细则并诚实输出 `score_scale_warning`，按 `price_formula`/`objective_deduction`/`subjective_quality` 三分层评估，`Decimal` 钳位与 `verify_quote` 强制溯源，聚合 F2/F3/F4/E43 `BLIND_BID_*` 一票否决预警与 Top-5 提分抓手，导出封面与页眉双免责声明 `.docx` 报告）、`BidCheckTask.score_estimate_json` 平滑加列（14 表不变）、`/api/checks/{task_id}/score-estimate*` 三端点（含重启遗留态懒收敛）及 `CheckDetailView.vue` 常驻免责声明诊断面板。
19. **~~E44 · E42 评分精度精修、Rerank 向量通道与跨页任务完成通知卡~~ 已验收入库（`c5811d8`）**：真标书（北交大 04/02 包）实测驱动的精度闭环与体验升级。① `core/bid_scorer.py` 修复五大硬伤（PDF 跨行价格分 30 分补全至 9 项=100.00、`ocr_images=True` 复用 `.media.ocr.json` + ISO 证照同义词使 04/02 包 ISO9001 正确出分 `1.00/3.00`、目录页/投标函清单隔离 + `.docx` 整表 `cell._tc` 去重与章表结构化聚合使 `Table 5`/`10.3` 合同 OCR/`Table 9`/`Table 18` 精准入窗、脏前缀清洗与标题优先分类）并透传 `client=client` 打通 L2 Rerank；② 方案 A 贯通 `user_model_configs.model_embedding`（14 表不变、复用主网关 URL/Key 与 E40 内网脱敏同锁、非阻断 `/test` `embedding_ok` 探活与 `worker` 注入）；③ `core/price_extractor.py` 增补 `BID_LETTER_TOTAL_MISMATCH` 捕获 02 包 140万 vs 139.5万差额（04 包零误报）；④ 全站新增 `stores/notifications.ts` + `App.vue` 顶栏 `<el-popover>`/`<el-badge>` 通知中心与 `ElNotification` 跨页直达提醒（贯通五大耗时任务）；并完成 `07054bb` UI 收敛（评分/耗时面板可收起、左侧台账双行防截断+快捷筛选、去除界面内部卡号）。
20. **~~E45 · 企业指标库终审工作台、F8 单章专项补写与合规脱敏扩展卡~~ 已验收入库（`25b5aaf`）**：① `core/indicator_library.py` + `backend/routers/composer.py` + `RulesAndCertsView.vue` 第 ④ 页签打通企业指标库与自定义业务线在线 CRUD 及 `approve` 人工终审签批（所有在线新增/编辑字段强制经过 `_BID_MONEY_RE` 防造假锁自动转为 `[待人工填报：...]` 槽位，已终审库发生内容改动自动打回 `pending_human_review`，保持 14 表不变）；② `core/bid_composer.py` + `BidComposerView.vue` + `CheckDetailView.vue` 打通 WPS 风格单章节专项补写 `compose_scope='section'`（从评分面板 Top-5 提分抓手一键携带 `topic`/`guidance` 直达，跳过整书封面/资格/报价/偏离表，支持多参考附件与企业指标库双源协同、暗标 `blind_bid_mode=True` 叠加、`density_preset`/`table_density` 档位与「招标评分细则要点原文对照」折叠栏）；③ `core/privacy_sanitizer.py` + `core/llm_gateway.py` 新增 `PRIVACY_MASK_CONTACT_ENABLED` 可选手机号/邮箱等长幂等脱敏（默认 `'0'` 保持 E40 零回归）。
21. **~~E50 · 全站高频文本一键复制与移动端抽屉自适应卡~~ 已验收交付**：见 [E50](docs/cards/E50-全站一键复制与移动端抽屉自适应卡.md)——新增 HTTP 内网/HTTPS 双兼容 `copyText` 与轻量 `CopyActionBtn.vue` 覆盖 6 类高频场景，抽离单源 `SidebarNavContent.vue` 并在 `<=768px` 切换顶栏菜单 + `<el-drawer>`（`>768px` 零变化），补齐 `QaChatView`（`<=900px` 抽屉会话栏）及各核心视图/弹窗（`.el-dialog`）窄屏自适应。

---

## 6. 全栈交付记录（阶段 × Commit，替代旧"待开发规划"）

| 阶段 | 内容 | 关键 Commit | 验收线 |
|---|---|---|---|
| M0+内核 | 语料三本账 + F1/F2/F2-2/F3/F4 | `98d4928` 止 | 60 项测试 |
| B1 | 数据层：9 表 ORM + 鉴权 | B1 卡 | pytest 全绿 |
| B2 | 路由层：10 组 API + SSE 流水线 | B2 卡 | pytest 全绿 |
| C1~C3 | 前端 8 视图 + 三色主题 | C3 收尾卡 | vue-tsc + build |
| D1 | Docker 四容器封版（Dockerfile/compose/nginx/DEPLOY） | `b0745a3` | 四容器 healthy |
| E1 | 确定性战力：评分表 100 分守恒、跨格预算、内嵌图 OCR | `632e58d` | 91 项 |
| E2 | 混合检索 + MISSING_EVIDENCE 探针 | `e32bfdf` | 96 项 |
| E3/E3R | 体验修复 6 项 + Gemini 交叉复查 3 实锤 | `d50c8ef` | 99 项 |
| E4 | 法规库：2 表 + 三端点 + cite_regulation 第 6 工具 + 前端第三页签 | `1cf95bf` | 105 项 |
| E5 | PDF 总览页 + LINK_GOTO 跳转 + 五级定位链 + F4 符号动态化 | `15a7ee3` | 111 项 |
| E6 | Word 双轨页码（印刷页/物理页/字符偏移）全链路 | `95237ee` | 115 项 |
| E7 | F2 开标一览表提取鲁棒性（限价剔除/同行多金额护栏/主源优先） | `891b3ab` | 121 项 |
| E8 | F2 多明细表小计聚合与汇总表纵向合并去重 | `d56a9af` | 127 项 |
| E10 | 全页面历史列表/回放/二次确认删除闭环 + 大盘 F1 统计归零 + 长文本对齐 50× 加速防 CPU 空转 + SSE 退避重连 + Toast 去重 | `c2a2d5b` | 128 项 |
| E9 | F2 明细行全量收集（多字量词/子序号/纵向合并下探）+ 元/年×租赁期限定价 + 父子表多重集防重 | `2137047` | 131 项 |
| E12 | L2 混合检索激活（LLMClient.embed() + models.embedding 配置 + 降级守卫）+ Gemini 交叉复查加固（缓存维度失配作废重算/requests timeout） | `f2e1952`→`fca119d` | 146 项 |
| E13 | F2 双胞胎明细表去重（金额多重集主键 + DUPLICATE_DETAIL_TABLE 提示 + 非双胞胎兜底） | `38bb1d1` | 146 项 |
| E11 | 体检任务五阶段耗时统计（started_at/finished_at/duration_json + 老库平滑加列 + 前端最慢阶段高亮） | `b62887a` | 149 项 |
| E14 | F2 汇总行后缀识别 + 前后缀明细算术豁免护栏 + 页/条/卷量词扩充（Gemini 首版→Antigravity 返工一次过） | `e8d1465` | 151 项 |
| E15 | F3/自定义红线双轨页码 + F2 三级防重名锚定页码 + 开标日期自动回填（消 2026-11-05 硬编码） | `f1c77ec` | 155 项 |
| E16 | 交付中心四大件独立下载 + signoff 端点 + 批量打包内容自选（含 TS 强类型修复 `e08c42b`） | `bdb36f7`→`e08c42b` | 155 项 |
| E18 | F1/F6/F7 三处 PDF 硬编码统一接入双轨页码上下文（docx 页码从恒 None 到全非空，F7 形参 list\|dict 兼容） | `87bde93` | 157 项 |
| E19 | 六子项合并单卡三 Commit：F1 本地时区/多文件拖拽/局部 loading/超时放宽 + 在途秒表（UTC 补 `Z`）+ F7 三挡推理深度 + SSE 断线轮询对齐 + F4 两阶段并发提速（默认 4 路；含 `worker` 对单条 `error_fallback` 暴露 `LLM_FALLBACK` 提示级发现） | `85f0ddd` / `f64b3b6` / `b8f3403` / `b468c35` | 161 项 + `vue-tsc` |
| E20 | F5 偏离表五维分类筛选与统计卡片联动、F6 去旧文本框+多文件拖拽批量+本地时区、F1 历史单行横向滚动/搜索下拉+5MB `localStorage` LRU 淘汰、`docker-compose.yml` Postgres 宿主机端口变量化（`${POSTGRES_PORT:-15432}:5432` 与老项目双开共存） | `df9f74a` | 166 项 + `vue-tsc` |
| E21 | F7 多轮会话 `history` 注入与 0-Token 历史回溯、智谱 `glm-5.3-flash` 合法三挡映射（`low/high/max` 仅调思考深度，三挡均开放 `max_rounds=7` 支持 6 工具+1 收口）、`ask_bid_expert_stream` + `POST /api/qa/sessions/{id}/ask/stream` ReAct 思考轨迹 SSE 直播与流式打字（含 `getStoredToken` 鉴权/`get_session_factory` 写库/0-Token 回溯 3 项验收修补） | `69ad261` / `4f52878` | 167 项 + `vue-tsc` + `vite build` |
| E22 | LLM 网关思考参数防御加固：`_is_thinking_reject` 组合识别（防 `unsupported image type` 误判）、`chat`/`chat_stream` 共用单实例内存熔断与流式 `stream_options` 组合重试补漏、`chat_options.reasoning_effort_map` 配置映射与内部键隔离、内网手动实弹探针 `scripts/probe_reasoning_efforts.py` | `a8ab61f` | 184 项 |
| E23 | 开标日期全链路 11/11 精准提取（含通用锚点同义词、中文大写日期、正则未命中局部窗 LLM 兜底 + `verify_quote` 双锁、手填强校验 `INVALID_OPEN_DATE`、双向 `OPEN_DATE_MISMATCH` 预警及 `open_date_source` 前后端全链路来源可观测）、F1/F6 开标日透出、大盘倒计时优先有日期项+类型徽标、F5 去全白遮罩、顶栏 44px 瘦身+F7 高屏占比与发送旁深度选择器、`_coerce_action_input` 工具 JSON 解包与 `total_price` 校验 | **已验收**（`59b410e`） | 211 项 + `vue-tsc` + `vite build` |
| E24 | F7 标书专家多文件与图片附件问答双轨落地（`parse_qa_attachment` 取消 100 字门禁、`.ocr.txt` 缓存、20MB/10 个/100MB 配额与 `DELETE` 级联清盘、老库双表自动加列、`supports_vision` 三处设置与网关 PyMuPDF 真实像素缩图/拒图单实例熔断、`search_attachment` 第 7 工具 + `INVALID_ATTACHMENT_ID` 拒收 + `verify_quote` 反幻觉与纯图降级、`_parse_llm_json(strict=False)` 容错/禁吐工具 JSON/`after_offset` 续检、前端上传勾选与视觉参考标记） | **已验收**（`a166973` / `29e5d56`） | 218 项 + `vue-tsc` + `vite build` |
| E25 | 全链路工作流与台账运维补强：F5 下拉防锁死/在途 `409 CHECK_TASK_RUNNING`/重跑清旧偏离表；F6 单条 `rescan` 与全站开标日显化/未识别降级；F7 上下文 `suggested_questions`（含备证清单兜底提示）；法规单条删除并重算主表哈希；审计日志 UTF-8 BOM CSV 导出；企业证照可选 PDF/图片 OCR 预填与原件上传下载解绑 | **已验收（工作区待确认 commit）** | 223 项 + `vue-tsc` + `vite build` |
| E26 | 招标所需证照清单 0-Token 确定性提取与企业台账自动对账：`extract_required_certificates` 提取资格门槛/产品强制认证/评分资质/人员证书（带 `verify_quote` 溯源、"无需提供证明材料"免报护栏与品目清单节能产品证书捕获）并接入 `build_review_checklist`；`match_required_certificates_with_ledger` 按租户 `CompanyCertificate` 台账做四态对账（`valid`/`expiring_soon`/`expired`/`not_in_ledger`，以开标日为优先参照）；F1 前端第 ⑤ 页签与台账快捷补录联动 | **已归档（`4af8c66` / `1087a49`）** | 227 项 + `vue-tsc` + `vite build` |
| E27 | 真标书实战排障与交互体验深化：F3 社保动态窗口推导与局部语境防误拼 + 受控 LLM 语义鉴别（强过 `verify_quote`）与按 `code` 专属建议；模型网关可控 `timeout=60` / `max_retries=0` 与 TUN 诊断提示、F4 `check_bid_self_contradictions` L651 断连降级、F7 新增 `DELETE /api/qa/sessions/{id}/last-turn` 撤回本轮 + 重新生成/停止生成 + `/ask` `502 QA_GATEWAY_ERROR` 防污染；`clause_role`（`requirement`/`eval_rule`/`submission_rule`/`technical_or_commercial`）分层与第四章采购需求补齐、同句复合质保合并与未填下划线提示；分包预算限价精准匹配 + Stage 1.5 全图/扫描 PDF OCR 独立 `f_parse_ms`、`.docx` 10 图 `.media.ocr.json` 与扫描 `.pdf` 5 页 `.ocr.json`（`partial=True` 断点续扫）及冷启动 `cached_hits=0` 进度播报修复；F2–F4 台账 `.task-rail` 吸顶常驻、3 行瘦身与折叠；§2.6 验收回补 F4 后置 0-LLM 预生成 F5 偏离表与 `<keep-alive>`/`appStore.activeTaskId` 记忆/知识库双栏吸顶/真实 PDF 第四章短目录避让与长评标段先收缩后截断 | **已验收入库（`3dc8f65` / `4707f88` / `dff8855`）** | 241 项 + `vue-tsc` + `vite build` |
| E28 | F7 多会话并发与项目树形侧栏卡（多会话 `cachedRuntimes` Map 并发流式 + `Pinned Conversations`/`Projects` 树形侧栏 + `_QA_DB_WRITE_LOCK` / `PRAGMA busy_timeout=5000`；追加 `PATCH /api/qa/sessions/{id}` 重命名、`"{task.title} · 专家追问"` 首问自动命名、侧栏/顶栏行内编辑与 F1 概览条通栏+3×2 Grid 对齐） | **已验收入库（`1ba30e0` / `67b95ac`）** | 245 项 + `vue-tsc` + `vite build` |
| E29 | 感知层升级与真标书 F2/F4/OCR 实战排障卡：`ParsedDoc.media_ocr_spans` 精准区间挂载；F4 跳过目录行与内嵌历史合同图片 OCR + 全命中评分择优；`PriceSandbox._normalize_upper` 补 `'元'` 尾 `'整'` 保留缺 `'元'` 拦截；F2 增补 `'合计'` 列、表前 3 段标题、《开标一览表》横向合并表头多行子标签取值及 `NEED_MANUAL` 时 LLM 单元格坐标感知 + Python `verify_quote`/`Decimal` 重解析；Worker Stage 1.5 全缓存/零帧 OCR 进度播报与 `stats_payload` 透出；`PriceManualDialog.vue` 清除假数据改用真实预填 | **已验收入库（`063e497`）** | 250 项 + `vue-tsc` + `vite build` |
| E30 | 可中断流水线与活性心跳卡：`_PipelineCancelled(BaseException)` + `BidTaskWorker._cancel_flags` 协作式取消穿透 F1 fallback/Stage 1.5 OCR/F4 并发撤池与 `POST /api/checks/{id}/cancel`；F1 逐条款心跳进度帧（`"已判定 X / Y 条"` + `updated_at`）与前端 `>120s` 无响应判活预警；`recover_stale_tasks()` 服务启动遗留 `running` 任务自动复位；F6 控标雷达接入服务端 `_cancel_flags` 消灭僵尸 `checking` 与 `ExtractView.vue` `AbortController` 队列取消 | **已验收入库（`0756c2a`）** | 256 项 + `vue-tsc` + `vite build` |
| E31 | F7 算术沙盒容错、ReAct 工具异常自愈与体检任务重命名卡：`PriceSandbox` 零依赖解析带逗号/单位/万元/量词/科学计数法金额数量与 `INVALID_PRICE_FORMAT` 降级；`recalc_price` 别名+`qty=1` `derived` 推算标注；`ask_bid_expert_stream` 单工具 `try/except Exception` 自愈（透传 `BaseException`）与 `_safe_int_offset`；前后端 `error_type`（`gateway` vs `tool_or_internal`）精准归类；`PATCH /api/checks/{task_id}` 体检任务重命名、联动默认 `QaSession` 标题与台账/详情行内编辑 | **已验收入库（`10a63eb`）** | 260 项 + `vue-tsc` + `vite build` |
| E32 | F7 轮数耗尽强制收口、登录页安全脱敏与轻量管理员用户管理卡：`core/bid_react_agent.py` 达到 `max_rounds` 后追加 1 次强制收口 LLM 调用（`_FORCED_WRAPUP_PROMPT` 防历史合同张冠李戴 + 强制 `verify_quote` + `forced_final` 与异常优雅降级透传 `BaseException`）；`/api/health` 与 `/api/auth/health` 下发 `show_demo_login`（联动 `SHOW_DEMO_LOGIN`+`SEED_DEMO_DATA`）+ `LoginView.vue` fail-closed 隐藏演示账号；新增 6 个 `require_admin` 部门/用户管理端点（`422 INVALID_ROLE` 白名单、`409 LAST_ADMIN_PROTECTED` 先于 `CANNOT_MODIFY_SELF` 防自锁双护栏、禁用即时 `401 USER_DISABLED` 与脱敏审计）+ `UserProfileOut.tenant_name` 动态部门显示 + `UsersManageView.vue`（`/users`） | **已验收入库（`804c45b`）** | 272 项 + `vue-tsc` + `vite build` |
| E33 | F7 自主检索与并行工具调度卡：`core/bid_react_agent.py` 新增 `_extract_round_actions` 支持同轮批量 `actions`（上限 `MAX_PARALLEL_ACTIONS_PER_ROUND=4`）、`_dispatch_single_tool` + `ThreadPoolExecutor` 并发保序执行（单工具自愈 + `BaseException` 快速撤池透传）、`_EFFORT_UPSTREAM_MAP` 与 `max_rounds: Optional[int] = None` 解耦为 `low=7/medium=8/high=12`（兼容 E21 显式断言）及每轮剩余预算与偏移桶同源空转去重提示；`core/hybrid_retriever.py` 按 `doc_sha` 分段加锁+原子 `os.replace()` 写缓存；`backend/schemas.py` `QaAskRequest.max_rounds` 放宽至 `le=12`；前端 `types.ts`/`QaChatView.vue`/`ReActSteps.vue`/`QaMessageList.vue` 区分思考回合与执行步数并展示并行微标 | **已验收入库（`72cac30`）** | 280 项 + `vue-tsc` + `vite build` |
| E34 | F7 快速通道判定卡：`core/bid_react_agent.py` 扩展 `_REACT_SYSTEM_PROMPT` 放行三类无须查标书的直答并置入 Python 确定性单次回弹护栏（`MAX_UNGROUNDED_BOUNCE_PER_TURN=1`，覆盖首轮 `final` 与纯文本裸答、要求 `bool(formatted_history)` 防空会话整理绕过、`r_idx < limit` 边界与带图附件免回弹），done 帧新增 `grounded/fast_path/route`；`backend/schemas.py` `QaAskResponseOut` 与 `backend/routers/qa.py`（`/ask`、`/ask/stream` 与 `messages_json` 持久化）全链路透传；前端 `types.ts`/`QaChatView.vue`/`QaMessageList.vue` 仅对 `grounded === false` 展示「未检索标书原文 · 仅供参考」徽标 | **已验收入库（`7da711a`）** | 286 项 + `vue-tsc` + `vite build` |
| E35 | 管理增强与部署诚实化卡：`backend/database.py` 拆分 `ensure_bootstrap_admin()` 与 `seed_demo_data()`（`SEED_DEMO_DATA=0` 仅创建 `DEFAULT_TENANT_NAME` 默认 `'默认机构'` + `admin` + 中性空规则，零演示数据）；`backend/auth.py` 补齐 `get_current_user` 查库空用户即抛 `401 USER_NOT_FOUND`；新增 `PATCH /api/auth/tenants/{tenant_id}`（`rename_tenant` 审计）与 `PATCH /api/auth/users/{user_id}` 扩展 `username` 改名（`409`/`422`/`old_username`/`new_username` 审计）；`backend/models.py` 为 `CompanyCertificate` 新增 `is_long_term`、`ensure_company_certificates_e35_columns` 与 `auto_commit=False` `after_create` 事务修补；`backend/routers/rules.py`、`dashboard.py` 与 `core/qualification_scanner.py` 实现文件名兜底标注（`cert_name_source`）、长期 hint 正则及 `is_long_term` 全链路（哨兵 `9999-12-31` 对外屏蔽 `valid_until=None`）；前端 `UsersManageView.vue` / `RulesAndCertsView.vue` / `ExtractView.vue` 与部署模板/文档同步完成 | **已验收入库（`c913e40`）** | 298 项 + `vue-tsc` + `vite build` |
| E36 | 多标书交叉比对与相似度分析卡（防异常一致排查）：`core/bid_similarity.py` 五维 0-Token 引擎（docx/pdf 元数据与内嵌图哈希、剔除招标底稿 12-gram 与公文套话后 8-gram Jaccard 及连续 ≥25 字原句溯源、非标错名与身份证/手机号前 3 后 4 全链路脱敏、`Decimal` 规律性报价比例/差额与等差探测、导出《多标书交叉比对与相似度分析报告.docx》）；`similarity_reports` 第 12 表 + `/api/similarity` 第 12 组路由 + `SimilarityCheckView.vue`（`/similarity`）中性界面与全链路禁洗稿/禁篡改合规锁 | **已验收入库（`caef678`）** | **303 项** + `vue-tsc` + `vite build` |
| E37 | 标书编制输出与无损修订交付卡（正向骨架 V1 + V2 方案库槽位 & Clean 定稿导出）：新增 `core/bid_composer.py` 统一蓝图 IR（封面与投标函、企业长期/常规证照台账对齐、`Decimal` 限价下的 `[待人工填报金额...]` 报价锁、★/▲ 实质性偏离表预制、按评分细则生成方案大纲及 V2 可插拔 `KnowledgeSnippetProvider` 并支持无资料回退 `outline_stub`）与 `export_composed_bid_docx`；`core/redline.py` 提取共享 `_locate_and_split_quote_runs` 并新增 `export_clean_revised_docx`（Run 级保样替换并清零全文及 ZIP 内 `w:comment*`/`comments*.xml`，漏应答诚实归入 `manual_pending_items`）；`bid_compose_drafts` 第 13 表 + `/api/composer` 第 13 组路由 + `/api/reports/{task_id}/clean-bid`（`.pdf` 返回 `422 PDF_CLEAN_EXPORT_UNSUPPORTED`）；前端 `BidComposerView.vue`（`/composer`）与详情/交付快捷入口全链路打通 | **已验收入库（`caef678`）** | **307 项** + `vue-tsc` + `vite build` |
| E38 | F8 写作 Skills 与 AI 动态编排及 E36 异步深层研判卡：新增 `core/composer_skills.py`（3 套内置预设、YAML/MD 与 JSON 解析、SSRF 白名单及 GitHub→Gitee 离线降级导入）与第 14 表 `composer_skills`；升级 `core/bid_composer.py`（LLM 动态构章+并发撰稿、覆盖率兜底+防金钱/合同幻觉锁、剥离 Part 4 `eval_rule` 串行污染、独立居中封面/原生 Heading 1-3/TOC 域与 `append_checklist_at_end` 分离）；升级 `core/bid_similarity.py`（解除 6 份上限、新增 `run_similarity_ai_review` 双侧 `verify_quote` 与禁洗稿锁）；`backend/worker.py::submit_background_job` + `recover_stale_tasks` + `composer`/`similarity` 异步队列/中断及老库加列迁移；前端 `<keep-alive>` 纳入双视图、Skill 管理弹窗、紧凑待填抽屉、无限份数与 AI 复核开关全链路收尾 | **已验收入库（`7b7d511`）** | **312 项** + `vue-tsc` + `vite build` |
| E39 | F8 初稿质量精修与资格证明逐项附页增强卡：`core/bid_composer.py` 新增单章瞬时失败最多 2 次自动重试（`PipelineCancelled` 直通穿透）、`_strip_duplicate_leading_title` 剥离重复章标题首行、`_is_procedural_topic` / `_extract_pdf_scoring_items` 过滤目录与投标须知/澄清/计分方法噪音并精准抓取 PDF 评分细则、解除章节/主题/表行与偏离表（分批 ≤12 条覆盖全量待核对条目）四处截断；第二部分同名证照按角色合并去重（`必交资格 / 加分参考`）并改造为「2.0 总览索引表 + 2.1~2.N 逐项独立附页（自动居中嵌入台账 PNG/JPG 原件扫描图，PDF 示装订框，缺省示 A4 全幅粘贴框）」；`backend/routers/composer.py` 持久化 `blueprint_json` 前清洗宿主 `attachment_path`；`BidComposerView.vue` 第二部分增加角色级别与附页形态预览 | **已验收入库（`c196c84`）** | **317 项** + `vue-tsc` + `vite build` |
| E40 | 合规底座双锁卡：新增 `core/privacy_sanitizer.py`（18 位 GB 11643 身份证校验与语境银行账号/分组等长幂等掩码、`scan_document_file` 强制 `ocr_images=False`）；在 `core/llm_gateway.py` `chat()`/`chat_stream()`/`embed()` 三出口统一挂载脱敏（保全 `image_url` 多模态、`PRIVACY_SANITIZE_ENABLED` 开关、`total_usage()` 记录脱敏计数）与 `STRICT_INNER_MODEL_ONLY` + `INNER_MODEL_EXTRA_HOSTS` 内网锁定（放行私网/`prod`/白名单、禁 `demo` 回退、拒接公网 `UserModelConfig`）；`model_config.py` 公网拦截 `422 MODEL_HOST_FORBIDDEN`；`worker.py::resolve_effective_llm_client` 忽略存量公网配置告警回退 `prod`；`/api/checks`、`/api/extract`、`/api/qa/sessions/{id}/attachments` 与前端 `CheckTaskList.vue`/`ExtractView.vue`/`QaChatView.vue` 透传并展示只读 `privacy_stats` 且原文件字节零改动 | **已验收入库（`377e37d`）** | **321 项** + `vue-tsc` + `vite build` |
| E41 | 双业务线专精 Skills 与常见指标标准应答库卡：新增 `core/indicator_library.py`（`common/security/maas` 三层叠加与严格跨线隔离、`IndicatorLibraryProvider` 0-Token BM25/同义词三级门控、`CompositeKnowledgeSnippetProvider` 指标优先+历史库互补、`get_biz_line_indicator_overview` 评分参考透出及 `_BID_MONEY_RE` 禁具体报价硬锁）；新增 `data/rules/indicator_library/{common,security,maas}_indicators.json`（含 `scoring_ref` 与 `review_status: pending_human_review`）及 `scripts/build_indicator_library.py` 0-Token 草稿抽提脚本；`core/composer_skills.py` 扩至 5 套内置预设并支持 `biz_line`；`core/bid_composer.py` 放行显式 `knowledge_provider` 于非 V2 模式生效、透传 `notice`/`scoring_ref`；`backend/models.py` 为 `composer_skills` 新增 `biz_line` 与 `ensure_composer_skills_columns`；`backend/routers/composer.py` 幂等补种存量租户新 Skill、新增 `GET /api/composer/indicators` 及 `/generate` `use_indicator_library` 接线；前端 `types.ts`/`index.ts`/`BidComposerView.vue` 同步业务线徽标、开关与典型评分标准预览卡片 | **已验收入库（`960c995`）** | **325 项** + `vue-tsc` + `vite build` |
| E43 | 暗标信号识别与暗标防废标双模式卡：`core/tender_extractor.py` 新增 0-Token `extract_blind_bid_requirements`（过滤否定句与混合否定从句、区分全图禁令 vs 仅禁 Logo、强制 `verify_quote` 并接入 `build_review_checklist['blind_bid_info']`）；`core/qualification_scanner.py` 新增 `scan_blind_bid_compliance`（全图禁令判 `BLIND_BID_IDENTITY_LEAK` `veto`、仅禁 Logo 诚实降级 `BLIND_BID_NEED_MANUAL`，含 `.docx` 页眉页脚/底纹 `w:shd`/粗斜体/高亮/TOC 域扫描）；`backend/worker.py` 在 Stage 3 以专属 `source_module='BLIND_BID'` 入库发现并更新 `stats_payload`；`core/bid_composer.py` 为 `compose_bid_blueprint`/`export_composed_bid_docx` 新增双模式与 6 项规则+自定义屏蔽词、保守 `_apply_blind_bid_sanitization` 及 `_strip_docx_ooxml_special_styles` 素颜输出（去装饰封面/页眉页脚/底纹/粗斜体/禁止目录 `TOC`/扫描图片）；`backend/schemas.py`、`extract.py`、`composer.py`（审计日志仅记屏蔽词计数不记明文）与前端 `types.ts`/`index.ts`/`ExtractView.vue`/`BidComposerView.vue` 全链路闭环（零新增 Element Plus 组件） | **已验收入库（`093013d`）** | **330 项** + `vue-tsc` + `vite build` |
| E42 | 标书评分预估与提分建议卡：`core/bid_composer.py` 为 `_extract_pdf_scoring_items` 扩展 `include_price: bool = False`；新增 `core/bid_scorer.py`（`collect_scoring_criteria_items` 统一 `.docx` 评分表、`scoring_prose` 与 PDF 括号型/三列尾分型评分细则并输出 `score_scale_warning`；`estimate_bid_score` 三分层质量评估 + `Decimal` `[0, max_score]` 钳位 + `verify_quote` 强制溯源 + `client=None` 0-Token 降级 + `veto_alerts` 聚合 F2/F3/F4/E43 `BLIND_BID_*` 一票否决 + `top_priorities` Top-5 提分抓手；`export_score_estimate_docx` 封面与页眉双重标注「AI 质量自评预估（非最终评委实际打分）」）；`backend/models.py` 为 `BidCheckTask` 新增 `score_estimate_json` 与 `ensure_bid_check_tasks_e42_columns`（14 表不变）；`backend/schemas.py` + `backend/routers/checks.py` 新增 `POST/GET /api/checks/{task_id}/score-estimate`（含 `409 CHECK_TASK_RUNNING`/`SCORE_ESTIMATE_RUNNING` 与重启遗留态懒收敛）与 `GET /api/checks/{task_id}/score-estimate/export`；前端 `types.ts`/`index.ts`/`CheckDetailView.vue` 新增常驻免责声明的评分预估与提分诊断面板（零新增 Element Plus 组件） | **已验收入库（`c31ae91`）** | **334 项** + `vue-tsc` + `vite build` |
| E44 | E42 评分精度精修、Rerank 向量通道与跨页任务完成通知卡：`core/bid_scorer.py` 修复真标书五大硬伤（PDF 跨行/公式价格分补全使 04/02 包抽出 9 项=100.00、脏前缀清洗与标题优先分类、启用 `ocr_images=True` 复用 `.media.ocr.json` + ISO 证照同义词使 ISO9001 正确出分 `1.00/3.00`、目录页/投标函清单隔离 + `.docx` 整表 `cell._tc` 去重与章表聚合使业绩表/10.3 合同 OCR/故障表/进度表完整入窗）并透传 `client=client` 打通 L2 Rerank；`core/price_extractor.py` 增补 `_extract_bid_letter_total` 捕获 02 包投标函 140万 vs 开标一览表 139.5万 `BID_LETTER_TOTAL_MISMATCH`（04 包零误报）；方案 A 贯通 `user_model_configs.model_embedding`（14 表不变、老库平滑加列、复用主 URL/Key 与 E40 内网脱敏同锁、非阻断 `/test` 探活与 `worker` 注入、`models.yaml` `prod` 注释占位）；前端新增 `stores/notifications.ts`、`App.vue` 顶栏 `<el-popover>`/`<el-badge>` 通知中心与右上角 `ElNotification` 跨页提醒（贯通体检/评分/编制/查重/雷达五大耗时任务）及 `ModelSettingsView.vue` 向量精排配置（`components.d.ts` 仅增 `ElBadge`/`ElPopover`）；并完成 `07054bb` UI 顺手收敛 | **已验收入库（`c5811d8` / `07054bb`）** | **338 项（337 passed, 1 skipped）** + `vue-tsc` + `vite build`（1881 模块） |
| E45 | 企业指标库终审工作台、F8 单章专项补写与合规脱敏扩展卡：`core/indicator_library.py` 新增 `list_indicator_lines`/`create_indicator_line`/`upsert_indicator_entry`/`delete_indicator_entry`/`approve_indicator_line`（全字段强制经 `_BID_MONEY_RE` 防造假锁自动槽位化、原子写盘、已终审库变更自动打回 `pending_human_review`）；`core/bid_composer.py` 新增 `compose_scope='full'\|'section'`、`target_section_topic`、`target_section_guidance`、`density_preset`、`table_density` 与 `tender_scoring_focus`（单章模式仅输出 `[sec_section_anchor, sec_scoring, sec_appendix]`，兼容暗标素颜与多参考附件+企业指标库双源注入）；`core/privacy_sanitizer.py` + `core/llm_gateway.py` 新增 `PRIVACY_MASK_CONTACT_ENABLED` 可选 11 位大陆手机号与邮箱等长幂等脱敏（默认 `'0'` 零回归）；`backend/routers/composer.py` + `schemas.py` 新增 6 个 `require_admin` 指标库管理端点并扩展 `/api/composer/generate`；前端 `RulesAndCertsView.vue` 新增第 ④ 页签指标库终审台、`CheckDetailView.vue` Top-5 提分抓手一键带参跳转、`BidComposerView.vue` 新增 WPS 风格单章专项补写与篇幅/表格密度/评分对照面板 | **已验收入库（`25b5aaf`）** | **341 项（340 passed, 1 skipped）** + `vue-tsc` + `vite build`（1881 模块） |
| 体验精修 | 品牌更名「智标」、全站 UI 精修、流水线防卡死与评分面板完善（Q1~Q5 + 二轮排查）：① `index.html`/`router`/`App.vue`/`LoginView.vue` 更名为 **「智标 · 标书合规审查与智能编制 Agent」**（浏览器标签页 `智标 · 标书合规审查智能体`）、接入 `<el-config-provider :locale="zhCn">`、把「修改登录密码/退出当前账号」收归顶栏右上角用户下拉菜单、左栏 12 项菜单补全 15×15 单色线框 SVG 图标、副标题单行收口及新设计「暖砂 `#efece6` / 晴岚 `#e6eef3`」两套低饱和柔和主题；② 全站清理内部工程代号并修复 `DashboardView` 负倒计时、`DeviationView`/`ReportsAndAuditView`/`SimilarityCheckView` 布局、`QaChatView`/`QaMessageList`/`ReActSteps` 树形会话栏与工作台顶栏升级；③ `worker.py`（`mark_deleted` / `_is_current_run` / 先 `commit` 再落缓存 / 取消重跑接管锁）+ `checks.py`（在途 `409` 防重入）+ `CheckDetailView.vue`/`api/index.ts`（解除 `listLoading`+`detailLoading` 嵌套阻塞、`selectReqSeq` 序号守卫、删前停流停轮询）根治中断后重跑/删除卡死；④ 全站 `<el-dialog>` 补 `append-to-body` 修复新建体检弹窗被粘性层叠遮挡、`.score-est-card` 横向滚动防溢出、界面与 `bid_scorer.py` Word 诊断报告同步新增 **综合预估总分参考区间**（已评非价格分+待开标价格分）及消除 `0.00 分待人工确认` 误导并全量中文化；⑤ `tender_extractor.py`/`qualification_scanner.py` 修复暗标误判 | **已验收交付** | **342 项（341 passed, 1 skipped）** + E30 竞态专项第 7 项 + `vue-tsc` + `vite build`（1885 模块） |
| chore | requirements 全量钉死（`59e6b64`）、基础镜像 digest 钉死、弹窗会话记忆、指标库 Docker 挂载与 `.dockerignore` 放行（`1c39475`/`3389725`） | `3389725` | — |
| 安全加固与运维优化 | 第一/二批修复（不另占卡号）：① `backend/main.py` 修复 `/api/files` 跨租户越权（按 `deviation`/`redline`/`score`/`composer`/`similarity`/`deliver` 分目录严格校验租户与数据库归属）、500 兜底异常补 `logger.exception` 堆栈、`lifespan` 启动校验 `get_auth_secret()` 与过期批量包清理；② `backend/routers/reports.py` 修复 `batch-zip` 下载 404（按租户隔离写入 `output/deliver/batch/{tenant_id}/`）并新增 `_cleanup_expired_batch_zips`（24h TTL）；③ `backend/models.py`/`database.py`/`auth.py`/`routers/auth.py` 新增 `User.token_version`（含 `ensure_users_columns` 平滑加列）于改密/重置密码/禁用/角色部门用户名变更后即时 `401 TOKEN_REVOKED` 吊销旧令牌；④ `/api/health` 与 `/api/auth/health` 增加数据库 `SELECT 1` 探活（异常 503）；⑤ `backend/utils/uploads.py` 落地全站 1MB 分块流式上传限流并在超限时即时中止清理；⑥ `deploy/nginx/nginx.conf` 补齐安全响应头/Gzip/静态资源缓存、`frontend/src/router/index.ts` 全量视图路由懒加载、新增 `docker-compose.prod.yml` 生产安全覆写，并同步全站文档与 `tests/test_security_hardening_and_batch_fix.py`（另含 `rules.py` 证照 `.uploading` 临时路径修复） | `f53ac5f` | **351 项（350 passed, 1 skipped）** + `vue-tsc` + `vite build` |
| 离线交付与文档收口 | 补齐内网离线脚本 `deploy/{install,ctl,uninstall}.sh`、新增 `docs/新服务器部署手册_内网Debian12.md`、`docker-compose.yml` 补 `image:` 标签及线程透传、`docker-compose.prod.yml` 透传 `STRICT_INNER_MODEL_ONLY=${STRICT_INNER_MODEL_ONLY:-0}`、`docs/DEPLOY.md` 与测试断言同步；导出离线部署包与纯净源码包 | `7869528` / `aad9966` | **352 项（351 passed, 1 skipped）** + `vue-tsc` + `vite build`（1886 模块） |
| E47 | 段落型非表格评分细则提取精修卡：`core/llm_gateway.py` 为 `LLMClient.chat` 扩展可选 `temperature` 与 `_is_temperature_reject` 防误抢退避；`core/tender_extractor.py` 新增 `detect_declared_scoring_total`/`extract_prose_price_score`/`suppress_parent_rollup_criteria`/`compute_score_conservation` 并接入 `build_review_checklist['score_conservation']`；`core/tender_llm.py` `extract_scoring_with_llm` 锁定 `temperature=0.0`（签名自检兼容旧桩）、表内外价格分自动拼合、父子汇总防重计与至多 1 次有界定额重抽（诚实告警不凑分）；`core/bid_scorer.py` 复用共享辅助并修复多包边界/跨包碎片段/稀疏片段与成对括号保留；新增 `tests/test_e47_prose_scoring_conservation.py` | **已验收入库（`4be9163`）** | **356 项（355 passed, 1 skipped，495.53s）** + 5 份真语料 `100.00` |
| E48 | F3/F4 废标真雷扩展与附条件条款降级及偏离拆码卡：`core/qualification_scanner.py` 新增 `extract_tender_buyer_and_sme_policy`、`extract_bidder_company_name` 与声明函单位实体错填核对 `DECLARATION_ENTITY_MISMATCH`（自填恒判 `error`，错填第三方在专门面向中小企业时升级 `error`）；`core/response_checker.py` 新增附条件强制节能/进口/联合体条款 `(无)/不适用` `NEED_MANUAL`（`warning`）诚实降级、进度/里程碑表 `T+n` 横向与跨书超招标交付期交叉比对 `CONTRADICTION`（豁免时区/演练时长/钟点/清算）及 `scope` 拆分；`core/deviation_exporter.py` 兼容 `NEGATIVE_DEVIATION`/`NEED_MANUAL`；`backend/worker.py` 落库拆码并分流 `resolve_f3_suggestion`/`resolve_f4_category_and_suggestion`；前端 `RiskCard.vue`/`CheckDetailView.vue` 与 `bid_scorer.py` 同步标签与双栏摘录框标题；新增 `tests/test_e48_f3_f4_precision_and_true_bombs.py` | **已验收入库（`f67d94b`）** | **360 项（359 passed, 1 skipped，518.30s）** + `vue-tsc` + `vite build`（1886 模块 14.23s） |
| E49 | F1/F4 极速防卡死（截断窗+心跳+退避+向量批控）与双书传反拦截卡：`core/tender_extractor.py` 对 `Pattern C` 按子节头/换行句号收口 `<=1800` 字（江苏固废 `8443->1027`、徐州文旅 `22639->1795`）并新增 0-Token `detect_tender_bid_role`/`check_tender_bid_role_swap`（14 组正反样本 14/14）；`core/tender_llm.py` 判定窗 `<=2000` 字涵盖全部后果句、`>=800` 字免默写直留原文、单条降级透传 `BaseException`、`>3000` 字标 `need_manual`；`core/llm_gateway.py` 扩展 `chat`/`embed` 可选超时重试（隔离 E40 三出口并保 E22/E24/E47 自愈）；`core/response_checker.py` 消双拼压缩 Prompt 并必保 E48 前提条件句、长条款直留 `raw_req_quote`、`BIDGUARD_F4_CONCURRENCY` 默认提至 `8`、F1/F4 统一读取 `BIDGUARD_BATCH_LLM_TIMEOUT`（默认 `45.0s` + `retry_on_timeout=False`）；`core/hybrid_retriever.py` 增加 `batch_size=32` 向量分片；`backend/worker.py` 补 `_on_f4_progress` 5 秒心跳与 F1 `NEED_MANUAL` 落库；`backend/routers/checks.py` 新增 `ignore_role_check` 与 `422 ROLE_REVERSED`；前端 `types.ts`/`index.ts`/`CheckTaskList.vue` 接入一键互换（零模板新组件）；新增 `tests/test_e49_f1_f4_speed_and_role_guard.py` | **已验收入库（`0454233`）** | **369 项（368 passed, 1 skipped，542.69s）** + `vue-tsc` + `vite build`（1886 模块 12.24s） |
| E46 | F8 企业自有 `.docx` 母版上传与样式套打卡：`core/bid_composer.py` 新增 0-OCR `inspect_docx_template`（正文/`cell._tc` 去重表格/6 类页眉页脚）、`_replace_placeholders_in_paragraph` 跨 `<w:r>` 保样替换与 `[待人工填报：...]` 兜底、`_render_blueprint_section`/`_export_with_company_template`（双锚点防重插/分块锚点/无锚点文末分页追加/缺省样式兜底）及 `blind_bid_mode`/`compose_scope='section'` 互斥守卫；`backend/schemas.py` + `backend/routers/composer.py` 新增 `/api/composer/templates` CRUD（1MB 分块 50MB 限流/`PK\x03\x04` 校验/租户目录隔离/`manifest.json` 原子写盘）与 `/generate` `template_id` 双端 `422` 硬互斥；前端 `types.ts`/`index.ts`/`BidComposerView.vue` 完成母版管理与互斥联动（`components.d.ts` 零改动）；新增 `tests/test_e46_composer_template_docx.py` | **已验收入库（`8b26e2f`）** | **372 项（371 passed, 1 skipped，576.79s）** + `vue-tsc` + `vite build`（1886 模块 9.74s） |
| E50 | 全站高频文本一键复制与移动端抽屉自适应卡：新增 `utils/clipboard.ts`（HTTPS Clipboard + HTTP 内网 `execCommand('copy')` 降级）、`components/CopyActionBtn.vue`（inline SVG + `el-tooltip`，零新 npm 依赖）、`components/SidebarNavContent.vue` 单源侧栏；`App.vue` + `main.css` 实现 `<=768px` 顶栏菜单 + `<el-drawer>`（`>768px` 零变化）及 `.el-dialog` 窄屏适配；覆盖 `RiskCard`/`QaMessageList`/`BidComposerView`/`ExtractView`/`RadarView`/`SimilarityCheckView`/`DeviationView`/`RulesAndCertsView` 6 类一键复制并补齐 `QaChatView`（`<=900px` 会话抽屉）/`CheckDetailView`/`DashboardView` 等移动端断点（后经 `03423ab`/`d207ea2` 补齐登录读屏与体检专家追问直达入口） | **已验收入库（`2dc5284` / `03423ab` / `d207ea2`）** | `vue-tsc && vite build`（1900 模块 `9.76s`）+ pytest **371 passed, 1 skipped**（`d207ea2` `720.69s`） |
| E51 | 查重分组、可视化直跳对照与公开围标规则扩充卡：`core/bid_similarity.py` 扩展纯只读 `extract_file_fingerprint`（`jpeg->jpg` 统一小写、`.emf`/`.wmf`/`.tiff` `previewable=False`、尺寸/PDF 多页/`docx r:embed` 偏移、`app.xml template` 与 `w:ins`/`w:del`/`comments.xml` 修订残留）、`analyze_bid_similarity`（`group_name` 同组配对+单文件组跳过、自定义敏词最多 50 词脱敏检索、`media_output_dir` 命中 `SAME_EMBEDDED_IMAGE` 后按需落盘上限 `60` 组+`truncated`、`CUSTOM_KEYWORD_COLLISION`/`SAME_DOC_TOOL_PRODUCER`/`SAME_REVISION_AUTHOR`/`ABNORMAL_ZERO_PRICE_SYNC` 护栏、`_find_shared_passages` 增补 ±60 字脱敏上下文）与 `export_similarity_report_docx`；`backend/models.py` 为 `SimilarityReport` 新增 `custom_keywords_json` 与 `analysis_meta_json` 并同步 `ensure_similarity_reports_columns` 与 `apply_sqlite_pragmas`；`backend/routers/similarity.py` + `schemas.py` 在 `db.flush()` 与写盘前拦截 `422 NO_COMPARABLE_GROUP`、`/rerun` 保留配置并清理旧 `media/`、`/export` 完整透传、`GET /media/{image_key}` 严格鉴权与路径穿越防护、`DELETE` 级联清盘；前端 `types.ts`/`index.ts`/`SimilarityCheckView.vue` 完成 `webkitdirectory` 目录批量导入（`.docx`/`.pdf`/`.txt`）、分组敏感词上传、5 联总览直跳卡片、左右重复原图弹窗对照（鉴权 Blob + 非网页图占位下载）与双栏文本高亮联动对照 | **已验收入库（`aec3f40`）** | **376 项（375 passed, 1 skipped，622.11s）** + `vue-tsc && vite build`（1900 模块 `12.93s`，`components.d.ts` 零变更） |
| E52 | 技术指标图文强绑定与偏离表动态页码卡：`core/indicator_library.py` 新增租户隔离指标配图库（`data/indicator_media/{tenant_id}/`，`jpeg->jpg` 归一、魔数校验、`_BID_MONEY_RE` 护栏及 `attach`/`list`/`delete`/`purge`/`resolve` 助手）；`core/bid_composer.py` 新增 `bid_role`（`main`/`backup`）、第五部分 `media_candidates`（默认 `selected=False` 防盲插，`.webp` 兼容，暗标隐图）、在 `s5_blocks` 构建与 `_san()` 脱敏后完成偏离表章节与 `bg_resp_NNN` 书签映射，扫描正文+页眉页脚最大 `w:bookmarkStart/End` 整型 `w:id` 从 `max_id+1` 注入成对书签、偏离表第 6 列写 `PAGEREF` 域及 `<w:updateFields w:val="true"/>`（支持 `tenant_id`/`media_dir` 与 E46 母版不冲突）；`backend/routers/composer.py` + `schemas.py` 开放登录态成员指标传删拉图、管理员全局删条清理全租户孤儿图、草稿 `PUT /media-selections`（深拷贝+`flag_modified`+清缓存）及 `/download` 重导内存回填 `CompanyCertificate.attachment_path`（保 E39 证照图不写 DB）；前端 `RulesAndCertsView.vue`/`BidComposerView.vue` 完成自助截图绑定、主副标定位、选图确认与偏离表正文引用跳转；新增 `tests/test_e52_indicator_media_and_pageref.py` | **已验收入库（`96ab468`）** | **379 项（57 个 `test_*.py` 实跑 378 passed, 1 skipped，640.50s）** + `vue-tsc && vite build`（1900 模块 `10.77s`，`components.d.ts` 零变更） |
| E53 | 百页合标动态排版引擎卡：新增 `core/doc_formatter.py`（阶段 A：`CN_FONT_SIZE_PT_MAP`/`FORMAT_PRESETS`/`parse_cn_or_pt_font_size`/`normalize_doc_layout_spec`/`locate_format_spec_windows`/`extract_tender_layout_spec`，`.docx`/`.pdf`/`.txt` 禁同步 OCR 抽取与 `verify_quote` 溯源回退；阶段 B：`reformat_docx_document` 零 LLM 改写正文、原件逐字节只读、同目录临时文件 `os.replace()` 原子导出，剥离 `<w:rFonts>` `*Theme` 属性并跳过图片/公式/域节点、七重高危版式保护与两级保守标题识别、非破坏性 `blind_mode_strip` 合规告警、`w:tblHeader`/`w:cantSplit` 表格独立字号隔离及剔除新插 `TOC` 的自洽 `integrity_check` 与 `elapsed_ms`）；`backend/schemas.py` + `backend/routers/composer.py` + `backend/main.py` 挂载零建表 `/api/composer/format/*` 6 端点（`extract-spec` / `apply` 严格 `.docx` `PK\x03\x04` 校验 / 倒序 `jobs` / `download` / `delete`、24h TTL 与 `lifespan` 清理、`AuditLog`）；前端 `types.ts`/`index.ts` 与独立子组件 `BidReformatPanel.vue`（挂载于 `BidComposerView.vue` 第 3 页签，`components.d.ts` 同步声明）；新增 `tests/test_e53_doc_formatter.py` | **已验收（工作区待确认 commit）** | **384 项（58 个 `test_*.py` 实跑 383 passed, 1 skipped，723.10s）** + `vue-tsc && vite build`（1903 模块 `12.39s`，`components.d.ts` 同步补入 `BidReformatPanel`） |

---

## 7. 协作纪律与工程红线（完整版见 `AGENTS.md`）

1. **一卡一验、全绿入库**：每张卡跑通全量 pytest 零回归方可 commit；当前验收基线已演进至 **384 项**（58 个 `test_*.py` 测试文件实跑 383 passed + 1 外部路径门禁 skipped）。
2. **凡能算的绝不进大模型（0 Token 优先）**；金额全程 `Decimal` 禁 `float`（ROUND_HALF_UP 量化 0.01）。
3. **LLM 只吃局部窗口 + 强制 `quote_verifier` 溯源**；严禁整本标书直塞。
4. **宁缺毋滥显式降级**：无法对齐必返回 NEED_MANUAL；找不到位置绝不乱锚（E5 五级定位链 + 置信护栏）；页码诚实回退字符偏移并标"不一定准确"。
5. **账本隔离**：ground_truth 只读；docx 表格按 `cell._tc` 本体去重。
6. **LLM 对法条真伪零裁决权**（E4）：三态核验纯确定性底表对账。
7. **跨平台卫生**：统一 utf-8 + newline='\n'；库模块静默；PowerShell 5.1 不支持 `&&`。
8. **状态断言必实数**（2026-11-07 新增）："N 个 commit 未推送""剩余 X 项"这类状态必须当场跑命令核实，严禁凭记忆转述。
9. **产出物入盘必机检**（2026-11-07 新增）：Gemini/外部 AI 产出粘贴落盘前先机检 `](http`、`\vert{}`、markdown 围栏、行数对比，粘错文件整文件回退基线再补增量。

---

## 8. 文档体系与冷启动流程

| 文档 | 职责 | 更新纪律 |
|---|---|---|
| `HANDOVER.md`（本文件） | 交接主文档：基线、模块清单、交付记录、Backlog | **每阶段/每卡完成后立即同步** |
| `AGENTS.md` | 工程红线、协作纪律、冷启动口令 | 新铁律沉淀时立即更新 |
| `INTERFACE.md` | core↔backend 契约锁死 | 涉签名改动时同步 |
| `FRONTEND.md` | 前端架构说明 | 前端结构变化时同步 |
| `docs/DEPLOY.md` / `新服务器部署手册_内网Debian12.md` | 本机直跑 + Linux Docker/离线/裸机 + Debian 12 内网部署手册 | 部署变化时同步 |
| `docs/cards/` | 任务卡归档（B1~E45 全套定稿与验收记录） | 每立卡/收卡时归档 |
| `.workbuddy/memory/`（不入库） | 架构侧 AI 工作日志 | 每日实质工作后追加 |

**冷启动口令**（新会话开场）：「先读取 AGENTS.md 和 HANDOVER.md，然后读 docs/cards/ 里最新一张卡，汇报理解后等我派活。」

---

## 9. 本文档信息来源

1. `docs/cards/` B1~E45 全部任务卡与验收记录；`派发归档/` 各阶段派发包全文
2. Git 提交链（`git log --oneline`，含 `d207ea2`、`aec3f40`、`96ab468` 及工作区 E53）与全量验收记录（58 个 `test_*.py` 共 **384 项** pytest 实跑 **383 passed / 1 skipped**，耗时 `723.10s`；`vue-tsc` + `vite build` 1903 模块 `12.39s`）
3. `data/corpus/m0_samples/` 三本账 + `语料清单.md`、`data/corpus/sim_bids/_README.md`；`data/corpus/regulations/` 法规种子
4. `E:\agent\Contract-Review-Agent\HANDOVER_V2.md`（文档骨架参照）
