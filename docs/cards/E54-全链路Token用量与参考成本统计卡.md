# E54 · 全链路 Token 用量与参考成本统计卡

> 状态：**已验收（工作区待确认 commit · 已纳入并发写锁/短重试、`db_bind` 预绑与三终态回填、`passive_deletes`、`Decimal(str)` 深拷贝锁与 `chat_stream` 估算时机、`call_resolve_effective_llm_client` 兼容桩、`<=768px` 移动端断点及 `tmp_path` WAL 测试契约）** ｜ 代码基线：`1dd8baa`（含 E53 及后续 `16b035a`/`475532a`/`1dd8baa` 模型与计价更新；全量 pytest 383 passed, 1 skipped；前端构建 1903 模块通过） ｜ 串行约束：**涉及 `core/llm_gateway.py`（仅新增只读计量与可选回调，严禁改动 E40 脱敏与内网锁逻辑）、`backend/models.py`（扩容至 15 张表）、`frontend/src/api/types.ts`、`frontend/src/api/index.ts`、`frontend/src/components.d.ts` 与 `INTERFACE.md`，必须单卡串行实施**

---

## 1. 核心目标与克制边界

打通底层已有 `LLMClient` 计量与前端可视化之间的最后一公里，实现**全链路 Token 用量自动记账、多维度参考成本聚合与按角色分层展示**：

1. **统一入口无侵入记账**：保持 `core/llm_gateway.py` 零反向依赖 `backend/`；在 `LLMClient` 暴露可选 `usage_hook` 回调，由 `backend/worker.py` 的 `resolve_effective_llm_client()` 统一注入落库钩子，一次性覆盖双书体检（F1/F4/评分）、招标提取、控标雷达（F6）、专家追问（F7）、多标书查重 AI 复核（E36/E51）、标书编制（F8）与排版规范抽取（E53）。
2. **全 `Decimal` 精算与未定价诚实降级**：遵循 `AGENTS.md` 金额铁律，成本折算全程 `Decimal`（`ROUND_HALF_UP`）；单价表取自 `config/models.yaml`（大小写不敏感匹配），未命中单价的模型严格记录 `pricing_matched=False`、`estimated_cost=None`，前端诚实标注「未配置单价」且所有费用统一冠以「参考估算」口径。
3. **补齐单任务账本落库**：修复 `backend/worker.py` 仅将 `{'llm_status': ...}` 写入 `task.llm_usage_json` 的现状，完整写入本次体检汇总的 Token、调用次数与参考成本。
4. **轻量展示、角色分层、零新一级菜单**：
   - 体检详情页（`CheckDetailView.vue`）耗时角标旁增加轻量 Token 角标（普通成员仅见 Token 数，避免使用心理负担；管理员可见参考估算金额）；
   - 复用「封标交付中心与审计」（`ReportsAndAuditView.vue`）新增第 ③ 个仅 `admin` 可见页签「Token 用量与参考成本」，抽离独立子组件 `UsageCostPanel.vue`，支持按时间范围、本部门/全部门对比、按模块与模型聚合及防公式注入 CSV 导出。

---

## 2. 技术设计明细

### §2.1 统一网关 `Decimal` 计量与可选回调（`core/llm_gateway.py`）

   - 新增只读定价表与大小写不敏感匹配：
     - 新增模块级只读辅助 `get_effective_pricing_catalog() -> dict[str, Any]`：从 `config/models.yaml` 合并读取各环境 `pricing` 字典（`prod` 优先覆盖同名键，忽略 `currency` 键，异常读取兜底返回空表不报错），单价一律经 `Decimal(str(val))` 转换（禁止 `Decimal(float)` 引入二进制精度尾差），返回 `{'currency': 'CNY', 'models': {model_name: {'prompt': str, 'completion': str}}}`（单位：每千 Tokens 单价）。
     - 新增内部 `_resolve_model_pricing(pricing_map: dict, model_name: str) -> tuple[Optional[Decimal], Optional[Decimal], bool, str]`：先按精确键与小写键查找实例 `self.pricing`，若 `self.pricing` 为空（如 `build_client_from_user_config`）则尝试回查 `get_effective_pricing_catalog()`；命中返回 `(Decimal(str(prompt)), Decimal(str(completion)), True, currency)`，未命中返回 `(None, None, False, currency)`。
2. **实例级可选回调与全 `Decimal` 累加**：
   - `LLMClient.__init__(self, env_config: dict, api_key: str, usage_hook: Optional[Callable[[dict[str, Any]], None]] = None)`（保持老签名兼容）并提供 `set_usage_hook(cb)`（在 `self._lock` 内赋值）；
   - 升级 `_calc_and_record_usage(self, model_name: str, prompt_tokens: int, completion_tokens: int, *, call_type: str = 'chat', usage_estimated: bool = False) -> float`：
     - 命中单价时用 `Decimal` 计算：`((Decimal(prompt_tokens) * p_in + Decimal(completion_tokens) * p_out) / Decimal('1000')).quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP)`；未命中时本次 `cost_dec = None`、`cost_float = 0.0`；
     - 在 `self._lock` 内更新 `self._usage`：保持既有 `'prompt_tokens'`、`'completion_tokens'`、`'cost'`（`float`，保向后兼容）、`'calls'`、`'privacy_*'` 字段，新增 `'total_tokens'`、`'cost_decimal'`（`str`）、`'currency'`、`'priced_calls'`、`'unpriced_calls'`、`'by_model'`（各模型 `{calls, prompt_tokens, completion_tokens, total_tokens, cost_decimal, pricing_matched}`），并在锁内提取局部引用 `hook = self._usage_hook`；
     - **`total_usage(self)` 线程安全深拷贝**：在 `with self._lock:` 内拷贝并返回 `by_model` 深副本，防止多线程并发下外部序列化迭代触发 `dictionary changed size`；
     - 释放锁后，若 `hook` 非空，在 `try...except Exception: pass` 保护内回调单次事件字典；
   - `chat()`（兼容 `getattr(usage, ..., 0) or 0`）、`chat_stream()`（必须在用字符估算覆盖 `None` 之前记录 `usage_estimated = (prompt_tokens is None) or (completion_tokens is None)`）与 `embed()`（传 `call_type='embed'`）分别透传对应标记；**严禁修改脱敏出口 `_apply_outgoing_privacy` 与 `STRICT_INNER_MODEL_ONLY` 硬锁逻辑**。

单次回调事件字典结构：

    {
        'model_name': model_name,
        'call_type': call_type,          # 'chat' | 'chat_stream' | 'embed'
        'prompt_tokens': int(prompt_tokens),
        'completion_tokens': int(completion_tokens),
        'total_tokens': int(prompt_tokens + completion_tokens),
        'estimated_cost': str(cost_dec) if cost_dec is not None else None,
        'currency': currency,
        'pricing_matched': matched,
        'usage_estimated': bool(usage_estimated),
    }

### §2.2 数据模型扩容与老库零侵入建表（`backend/models.py` & `backend/database.py`）

1. **新增第 15 张表 `LlmUsageLog`（`__tablename__ = 'llm_usage_logs'`）**：
   - `id`: Integer PK autoincrement
   - `tenant_id`: Integer, ForeignKey `'tenants.id'` (`ondelete='CASCADE'`), nullable=False, index=True
   - `user_id`: Integer, ForeignKey `'users.id'` (`ondelete='SET NULL'`), nullable=True, index=True
   - `module`: String(32), nullable=False, index=True（枚举口径：`'check' | 'extract' | 'radar' | 'qa' | 'similarity' | 'composer' | 'format' | 'deviation' | 'other'`）
   - `target_id`: String(64), nullable=True, index=True（如 `'task:12'`、`'draft:5'`、`'similarity:3'`、`'qa:8'`）
   - `call_type`: String(16), nullable=False, default=`'chat'`（`'chat' | 'chat_stream' | 'embed'`）
   - `model_name`: String(128), nullable=False, index=True
   - `prompt_tokens`: Integer, nullable=False, default=0
   - `completion_tokens`: Integer, nullable=False, default=0
   - `total_tokens`: Integer, nullable=False, default=0
   - `estimated_cost`: Numeric(12, 6), nullable=True（未命中单价时存 `NULL`，绝不存假 `0`）
   - `currency`: String(12), nullable=False, default=`'CNY'`
   - `pricing_matched`: Boolean, nullable=False, default=False
   - `usage_estimated`: Boolean, nullable=False, default=False
   - `created_at`: DateTime, nullable=False, default=`_utc_now`, index=True
2. **关系与导出同步**：
   - `Tenant` 新增 `llm_usage_logs = relationship('LlmUsageLog', back_populates='tenant', cascade='all, delete-orphan', passive_deletes=True)`；
   - `backend/database.py` 导入并导出 `LlmUsageLog`，并同步更新 `init_db()` docstring 为「15 张表」；老库启动 `init_db()` 时由 `Base.metadata.create_all` 自动幂等建表，不破坏旧表数据。

### §2.3 统一记账注入与任务账本回填（`backend/worker.py` + 各业务路由）

1. **扩展 `resolve_effective_llm_client` 签名（向后兼容）**：

    def resolve_effective_llm_client(
        session: Session,
        user_id: Optional[int] = None,
        *,
        tenant_id: Optional[int] = None,
        module: str = 'other',
        target_id: Optional[str] = None,
    ) -> tuple[Any, str]:

   - 成功构建 `client` 后确定 `eff_tenant_id`（优先取显式 `tenant_id`，否则在 `user_id` 非空时查 `User.tenant_id`）；
   - 提前在函数内提取 `db_bind = session.get_bind()` 构造独立 `usage_session_factory = sessionmaker(bind=db_bind, autocommit=False, autoflush=False, expire_on_commit=False)`，**严禁在 `usage_hook` 闭包内引用外层可能已关闭的 `session`（如 SSE 流式问答）**；
   - 在 `backend/worker.py` 新增 `_USAGE_DB_WRITE_LOCK = threading.Lock()`：**仅在 SQLite 方言的独立短 Session 写入（`add + commit`）临界区加锁**，遇到 `OperationalError`（`locked`/`busy`）做最多 2 次短退避重试（`20ms / 50ms`），PostgreSQL 不加全局锁，绝不包住 HTTP 调用；外层捕获剩余异常记 `logger.debug(...)` 保证主流程不中断。
2. **各业务入口补传 `tenant_id` / `module` / `target_id`**：
   - `backend/worker.py`（体检流水线：传 `tenant_id=task.tenant_id`, `module='check'`, `target_id=f'task:{task.id}'`）：`_reset_task_for_rerun()` 同步重置 `task.llm_usage_json = None`；在 `delivered` / `_PipelineCancelled`（用户中断）/ `failed` 三条终态收尾均安全写入 `task.llm_usage_json`（对简陋 Mock 返回 `total_usage()` 做 `.get(...)` 容错防御，保留 `'llm_status'` 与 `'calls'`/`'prompt_tokens'`/`'completion_tokens'`/`'total_tokens'`/`'estimated_cost'`/`'currency'`/`'pricing_matched'`/`'unpriced_calls'`/`'by_model'`）；
   - `backend/routers/checks.py`（评分重跑：`module='check'`）、`extract.py`（`module='extract'`）、`radar.py`（`module='radar'`）、`qa.py`（`module='qa'`）、`similarity.py`（`module='similarity'`）、`composer.py`（编制 `module='composer'`、排版抽规范 `module='format'`）、`deviation.py` & `reports.py`（L228 补传 `tenant_id=tenant_id if tenant_id is not None else task.tenant_id`, `module='deviation'`）。

### §2.4 管理员汇总统计与导出接口（`backend/schemas.py` & `backend/routers/reports.py`）

挂载于现有 `/api/reports` 路由组（全部 `Depends(require_admin)`，普通成员返回 `403`）：

1. **`GET /api/reports/usage-summary`**：
   - Query 参数：`days: int = Query(default=30, ge=0, le=365)`（`0` 表示全部历史）、`scope: Literal['tenant', 'all'] = Query(default='tenant')`（默认本部门，可选全系统跨部门对比）、`module: Optional[str] = Query(default=None)`；
   - 返回 `LlmUsageSummaryOut`（所有费用均为 `Decimal` 格式化字符串，保留 `0.01` 与 `0.0001` 两档精度，不用 `float` 累加）：
     - 汇总指标：`scope`、`days`、`total_calls`、`prompt_tokens`、`completion_tokens`、`total_tokens`、`estimated_cost`（`str`，2 位小数）、`estimated_cost_exact`（`str`，4 位小数）、`currency`、`priced_calls`、`unpriced_calls`、`estimated_token_calls`；
     - 分组明细：`by_tenant`（含 `tenant_id`, `tenant_name`, `calls`, `prompt_tokens`, `completion_tokens`, `total_tokens`, `estimated_cost`, `unpriced_calls`）、`by_module`（附中文模块名映射）、`by_model`（附当前单价与 `pricing_matched` 标识）、`daily_trend`（按日升序 `YYYY-MM-DD`）；
     - 口径声明：`pricing_catalog` 与 `pricing_disclaimer`（“费用基于 config/models.yaml 公开或内部参考单价估算，未配置单价的模型仅统计 Token，实际以网关账单为准”）。
2. **`GET /api/reports/usage-logs/export`**：
   - Query 参数同 `days`、`scope`、`module`；
   - 导出 UTF-8 BOM CSV（单次上限 `10,000` 条，全部文本列经现有 `_sanitize_csv_cell()` 防 Excel 公式注入），记录 `AuditLog(action='export_llm_usage')`。

### §2.5 前端轻量展示（`frontend/`）

1. **`frontend/src/api/types.ts` & `frontend/src/api/index.ts`**：
   - 补强 `TaskLlmUsageSummary`（扩展 `BidTaskOut.llm_usage_json` 兼容联合类型）与全套 `LlmUsageSummaryOut` / 分组明细类型；
   - 统一挂在 `reportsApi`：`getUsageSummary(params)` 与 `exportUsageCsv(params)`。
2. **`frontend/src/views/CheckDetailView.vue`（单任务轻展示）**：
   - 导入 `useAuthStore` 判定角色权限，按 `!isRunningTask && taskLlmUsage` 独立渲染（不强绑定 `isTerminalTaskWithDuration`），在顶部标签组追加 1 枚轻量 Token 徽标（当 `total_tokens > 0` 时显示）：
     - 普通成员显示：`Tokens：{{ formatCompactTokens(usage.total_tokens) }}`；
     - 管理员显示：`Tokens：{{ formatCompactTokens(usage.total_tokens) }} · {{ usage.pricing_matched ? '参考 ¥' + usage.estimated_cost : '未配单价' }}`；
     - 悬停 tooltip 展示输入/输出 Token 与调用次数明细，并为 `.cwt-meta .sev-pill` 增加 `max-width: 100%; overflow: hidden; text-overflow: ellipsis;` 防止超窄屏横向溢出。
3. **新增独立子组件 `frontend/src/components/UsageCostPanel.vue` 并挂载至 `frontend/src/views/ReportsAndAuditView.vue`**：
   - 在 `ReportsAndAuditView.vue` 新增第 ③ 个页签「③ Token 用量与参考成本」（`name="usage"`，非 `admin` 展示权限说明，`handleTabChange` 拆为 `'deliver' | 'audit' | 'usage'` 三分支互不误触发）；
   - 为 `ReportsAndAuditView.vue` 与 `UsageCostPanel.vue` 补齐 E50 `<=768px` 移动端响应式断点（缩减卡片内边距、过滤工具栏自动换行 + `100%` 宽输入框、KPI 卡片网格重排、明细表横向滚动兜底），零新 npm 依赖。

---

## 3. 文件改动白名单（严格受控）

- `core/llm_gateway.py`
- `backend/models.py`
- `backend/database.py`
- `backend/schemas.py`
- `backend/worker.py`
- `backend/routers/reports.py`
- `backend/routers/checks.py`
- `backend/routers/composer.py`
- `backend/routers/deviation.py`
- `backend/routers/extract.py`
- `backend/routers/qa.py`
- `backend/routers/radar.py`
- `backend/routers/similarity.py`
- `frontend/src/api/types.ts`
- `frontend/src/api/index.ts`
- `frontend/src/components/UsageCostPanel.vue`（新建）
- `frontend/src/views/CheckDetailView.vue`
- `frontend/src/views/ReportsAndAuditView.vue`
- `frontend/src/components.d.ts`（`vite build` 自动注册 `UsageCostPanel`）
- `tests/test_backend_models.py`（同步预期表清单含 `llm_usage_logs`、表数 `15`）
- `tests/test_e42_bid_score_estimation.py`（同步 `len(Base.metadata.tables) == 15`）
- `tests/test_e44_scorer_precision_and_notifications.py`（同步 `len(Base.metadata.tables) == 15`）
- `tests/test_e54_llm_usage_and_cost.py`（新建）
- `INTERFACE.md`
- `HANDOVER.md`
- `docs/cards/E54-全链路Token用量与参考成本统计卡.md`（新建）

---

## 4. 验收测试清单

新增 `tests/test_e54_llm_usage_and_cost.py`（并发与 API 集成测试统一使用 `tmp_path` 文件型 WAL SQLite）并叠加全量回归：

1. **网关 `Decimal` 计价、大小写兼容与未定价降级**：
   - 验证 `GLM-5.3-Flash` / `glm-5.3-flash` / `DeepSeek-V4.1-Flash-1017` 按 `Decimal` 精算；
   - 验证未知私有模型（如 `Custom-Local-7B`）调用后 `pricing_matched=False`、`estimated_cost=None`、`unpriced_calls == 1`；
   - 验证 `usage_hook` 抛出异常时被安全隔离，`chat()`/`chat_stream()`/`embed()` 正常返回不中断。
2. **统一记账钩子、并发安全与体检 `llm_usage_json` 回填**：
   - Mock `LLMClient` 经 `resolve_effective_llm_client(..., tenant_id=..., module='check', target_id='task:1')` 并发触发多次 `chat` + `embed`，断言 `llm_usage_logs` 准确落盘且不干扰调用方事务；
   - 验证体检流水线完成后 `task.llm_usage_json` 包含真实 `prompt_tokens`、`completion_tokens`、`total_tokens`、`estimated_cost` 与 `llm_status`。
3. **管理员统计接口、多租户隔离与 CSV 导出防注入**：
   - 验证普通 `member` 请求 `/api/reports/usage-summary` 与 `/api/reports/usage-logs/export` 严格返回 `403`；
   - 验证 `admin` 查询 `scope=tenant` 仅聚合本部门、`scope=all` 展示全部门排行，且跨模型含未定价调用时 `unpriced_calls` 与 `estimated_cost` 口径精确；
   - 验证导出 CSV 含 UTF-8 BOM、注入 `=CMD()` 模型名被单引号转义、并写入 `AuditLog(action='export_llm_usage')`。
4. **老库兼容与全量回归**：
   - 验证老 14 表 SQLite 库运行 `init_db()` 自动补建 `llm_usage_logs` 且原表数据零丢失；
   - 实跑全量 `pytest` 全绿零回归（含更新后的 3 处表数断言与 E54 新用例）与 `npm --prefix frontend run build` 零错误。

---

## 5. 验收实测记录（2026-12-14）

- **回归兼容修补**：全量首跑发现 8 个历史测试文件（E21/E27/E28/E30/E31/E33/E34/E38，共 13 项用例）以旧版 2 参 `lambda db, uid: ...` monkeypatch 了 `resolve_effective_llm_client`；已在白名单内 `backend/worker.py` 新增 `call_resolve_effective_llm_client()` 签名自检辅助并在全部 8 组路由与流水线统一调用（不触碰历史测试桩），复跑上述 8 文件 **54 passed, 1 warning in 35.42s**；
- **E54 专项与核心回归**：`tests/test_e54_llm_usage_and_cost.py`（4 项，覆盖网关 `Decimal(str)` 计价/未定价降级/深拷贝/估算时机/异常隔离、`tmp_path` WAL SQLite 8 线程 `chat+embed` 并发/外层 session 关闭/三终态回填/旧 Mock 兼容、RBAC/多租户/CSV 防公式注入与老 14 表库升级）连同 `test_backend_models.py` + `test_e22_*` + `test_e40_*` 实跑 **33 passed, 1 warning in 10.21s**；
- **全量回归套件**：`.venv\Scripts\python.exe -m pytest tests/ -q` 实跑 **387 passed, 1 skipped, 1 warning in 619.26s**（59 个 `test_*.py` 共 **388 项**；1 项 `skipped` 为依赖外部路径的 E41 环境门禁探针，1 项 `UserWarning` 为测试环境未设 `AUTH_SECRET` 的开发默认密钥提示）；
- **前端类型校验与生产打包**：`npm --prefix frontend run build`（`vue-tsc --noEmit && vite build`）实跑 **1906 模块 `10.93s` 零错误**（`frontend/src/components.d.ts` 仅同步登记 `UsageCostPanel`）。