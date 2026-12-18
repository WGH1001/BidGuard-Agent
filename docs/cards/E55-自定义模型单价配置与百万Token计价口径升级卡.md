# E55 · 自定义模型单价配置与百万 Token 计价口径升级卡

> 状态：**已验收（工作区待确认 commit）** ｜ 代码基线：`debb79f`（15 张数据库表，全量 pytest 387 passed, 1 skipped，前端 1906 模块构建通过） ｜ 串行约束：**涉及 `config/models.yaml`、`core/llm_gateway.py`（仅升级计价解析与优先级，严禁触碰 E40 脱敏出口与内网锁逻辑）、`backend/models.py`（保持 15 张表不变，平滑新增 1 列）、`frontend/src/api/types.ts`、`frontend/src/api/index.ts` 与 `INTERFACE.md`，必须单卡串行实施**

---

## 1. 核心目标

补齐「自定义模型无法配置单价」的体验缺口，并将全系统大模型计价口径统一升级为行业通用的 **元 / 百万 Tokens**：

1. **统一计价口径为「元 / 百万 Tokens」**：
   - 将 `config/models.yaml` 中 `demo` 与 `prod` 的单价表直接改写为 `prompt_per_1m` / `completion_per_1m`（元 / 百万 Tokens），并显式写入 `unit: per_1m_tokens` 且对齐注释；
   - `core/llm_gateway.py` 原生按 `Decimal('1000000')` 精算，同时自动兼容旧千 Token 键（`prompt` / `completion` 内部乘 `Decimal('1000')` 归一），确保历史调用与老单测零破坏。
2. **自定义模型配置支持选填单价（含「留空回退」与「填 0 免费」双语义）**：
   - 在 `UserModelConfig` 表平滑增加 `custom_pricing_json` 列（不新增表，维持 15 表），按模型名保存用户自定义的输入/输出单价（元 / 百万 Tokens，字符串化 `Decimal`）；
   - 在「私有模型服务配置」（`ModelSettingsView.vue`）为当前填写的模型（快速模型 / 专家追问模型 / 向量精排模型，同名模型自动合并为一行）提供选填单价输入框：
     - **留空**：自动回退匹配 `config/models.yaml` 预设参考单价（输入框 placeholder 直接提示命中的默认单价），预设表也无则诚实记为「未配置单价」；
     - **显式填 `0`**：代表内网免费或买断算力模型，记为 `pricing_matched=True`、`estimated_cost=0.000000`，不再误报未定价。
3. **三层单价优先级与统计看板口径统一**：
   - 确立严格三层计价优先级：**用户自定义单价 > `config/models.yaml` 预设单价 > 未定价**；
   - 修复原 `_resolve_model_pricing()` 在实例含部分自定义单价时对未自定义模型不回查 `models.yaml` 的缺口；
   - 同步更新 `UsageCostPanel.vue` 的单价列展示口径为「元 / 百万 Tokens」，对通过用户自定义单价计费但不在 `models.yaml` 中的模型标注「自定义单价」，并同步三处免责声明口径。

---

## 2. 技术设计明细

### §2.1 配置文件口径升级（`config/models.yaml`）

将 `demo` 与 `prod` 环境的 `pricing` 块切换为每百万 Tokens（与原千 Token 单价严格数值等价），并补齐 `unit: per_1m_tokens` 与注释对齐：

    demo:
      pricing:
        currency: CNY
        unit: per_1m_tokens
        glm-5.3-flash: {prompt_per_1m: 0.8, completion_per_1m: 2.8}

    prod:
      pricing:
        currency: CNY
        unit: per_1m_tokens
        GLM-5.3-Flash: {prompt_per_1m: 0.8, completion_per_1m: 2.8}
        DeepSeek-V4.1-Flash-1017: {prompt_per_1m: 2.0, completion_per_1m: 8.0}
        GLM-5.2-Inner: {prompt_per_1m: 0.028, completion_per_1m: 0.1}

### §2.2 网关百万 Token 精算与三层回退（`core/llm_gateway.py`）

1. **双口径兼容解析（`_parse_pricing_entry`）**：
   - 返回统一归一化后的 `(p_in_per_1m, p_out_per_1m)`（单位均为元 / 百万 Tokens，`Decimal`）：
     - 仅当 `prompt_per_1m` / `completion_per_1m` 至少有一侧解析为合法非空非负 `Decimal` 时走新口径（单边缺失/无效时该侧补 `Decimal('0')`）；
     - 否则回落旧键 `prompt` / `completion`（元 / 千 Tokens）：解析后乘以 `Decimal('1000')` 转为每百万单价（单边缺失补 0）；两侧均无合法值时返回 `None`；
     - 解析定价表时大小写不敏感地跳过保留元信息键 `currency`、`unit`。
2. **`get_effective_pricing_catalog()` 返回扩展**：
   - 三条返回路径（异常兜底 / `envs` 非法 / 正常合并）统一包含 `'unit': 'per_1m_tokens'`；
   - 返回结构升级为：

    {
        'currency': 'CNY',
        'unit': 'per_1m_tokens',
        'models': {
            'GLM-5.3-Flash': {
                'prompt_per_1m': '0.8',
                'completion_per_1m': '2.8',
                'prompt': '0.0008',
                'completion': '0.0028',
            },
        },
    }

   - 金额字符串统一使用 `format(dec, 'f')` 后 `rstrip('0').rstrip('.')`（零值返回 `'0'`），**禁止科学计数法**，并保留旧 `prompt`/`completion`（元 / 千 Tokens，`per_1m / 1000`）键做向后兼容。
3. **三层优先级与 `build_client_from_user_config` 透传**：
   - `build_client_from_user_config(..., custom_pricing: Optional[dict[str, Any]] = None)` 新增可选参数且**置于参数列表末尾**（默认 `None`，老调用零破坏），深拷贝后写入 `env_config['pricing']`，并写入 `env_config['pricing_fallback_to_catalog'] = True`；
   - `LLMClient.__init__` 保存 `self._pricing_fallback_to_catalog = bool(env_config.get('pricing_fallback_to_catalog', False))`，`_calc_and_record_usage()` 调用 `_resolve_model_pricing(self.pricing, m_name, fallback_to_catalog=self._pricing_fallback_to_catalog)`；
   - `_resolve_model_pricing(pricing_map, model_name, *, fallback_to_catalog: bool = False)`：
     - `has_instance_models` 与 `_lookup_in_map` 均大小写不敏感地忽略 `currency`、`unit`（避免元信息键被误判为实例模型而阻断 catalog 回退）；
     - 第一层：先查实例 `pricing_map`（大小写不敏感），命中直接返回；
     - 第二层：无实例模型，或 `fallback_to_catalog=True` 且实例未命中时，回查 `get_effective_pricing_catalog()`；
     - 第三层：均未命中返回 `(None, None, False, currency)`。
   - `_calc_and_record_usage()` 统一用 `((Decimal(pt) * p_in_1m + Decimal(ct) * p_out_1m) / Decimal('1000000')).quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP)` 计算；严禁触碰 E40 脱敏出口与内网锁逻辑。

### §2.3 数据库平滑加列与校验落库（`backend/`）

1. **`backend/models.py`（保持 15 张表不变）**：
   - `UserModelConfig` 新增列：`custom_pricing_json = Column(JSON, nullable=False, default=dict)`；
   - 新增独立 `_E55_MODEL_CONFIG_NEW_COLS = (('custom_pricing_json', 'JSON', 'JSON'),)` 与 `ensure_user_model_configs_e55_columns(bind_or_conn, *, auto_commit=True)`（**不合并进 E24/E44 的 ensure 函数**，保护既有精确列断言）；
   - 同步挂入 `_auto_migrate_bid_check_tasks_after_create` 与 `apply_sqlite_pragmas()`（对 `user_model_configs` 探测补齐 `custom_pricing_json`），老库零侵入升级；
   - 老库旧行读出可能为 `None`，所有读取点统一 `getattr(row, 'custom_pricing_json', None) or {}` 防御。
2. **`backend/schemas.py`**：
   - 新增 `ModelCustomPricingItem(BaseModel)`：`prompt_per_1m: Optional[str] = None`、`completion_per_1m: Optional[str] = None`；空串/纯空白视为 `None`（允许清空），非法输出拒绝 `NaN`/`Inf`/负数/超 6 位小数/超 `100000`，合法值规范化为无科学计数法、去尾零字符串；
   - `ModelConfigUpsertRequest.custom_pricing: Optional[dict[str, ModelCustomPricingItem]] = None`（`None` 时保留库内旧值，显式传入字典含 `{}` 时覆盖）；校验模型名去空白、键长 `<=128`、最多 `16` 键；
   - `ModelConfigOut` 新增 `custom_pricing: dict[str, ModelCustomPricingItem] = Field(default_factory=dict)` 与只读 `default_pricing_catalog: dict[str, Any] = Field(default_factory=dict)`；
   - `LlmUsageSummaryOut` 新增 `pricing_unit: str = 'per_1m_tokens'`；`LlmUsageModelItemOut` 新增 `pricing_source: Literal['catalog', 'custom', 'unpriced'] = 'unpriced'` 与 `pricing_unit: str = 'per_1m_tokens'`，`unit_prompt_price` / `unit_completion_price` 统一输出「元 / 百万 Tokens」字符串；
   - 同步更新 `LlmUsageSummaryOut.pricing_disclaimer` 默认文案。
3. **`backend/routers/model_config.py` & `backend/worker.py`**：
   - `model_config.py` 的 `GET` / `PUT` / `POST /test` / `DELETE` 均调用 `ensure_user_model_configs_e55_columns(db.get_bind())`（`DELETE` 顺带补齐既有 ensure）；保存时清洗 `custom_pricing`（模型名去空白、上限 16 个模型键；输入输出均留空的条目自动剔除；单边填数字另一边留空则另一边补 `'0'`；显式填 `'0'` 完整保留），并更新 `AuditLog` 记录已配置自定义单价的模型数（`custom_pricing_models`）；
   - `_row_to_out()` 在 `configured=False` 与 `configured=True` 分支均返回 `default_pricing_catalog`，并安全回显 `custom_pricing`（旧行 `None` → `{}`）；
   - `backend/worker.py` 的 `resolve_effective_llm_client()` 在查询 `UserModelConfig` 前调用 `ensure_user_model_configs_e55_columns`，并将 `getattr(cfg, 'custom_pricing_json', None) or {}` 透传给 `build_client_from_user_config(..., custom_pricing=...)`。
4. **`backend/routers/reports.py`**：
   - `GET /api/reports/usage-summary` 读取 `cat_models` 时取 `prompt_per_1m` / `completion_per_1m` 输出至 `unit_prompt_price` / `unit_completion_price`；
   - `pricing_source` 按三态规则定义：在 catalog → `'catalog'`；不在 catalog 且 `priced_calls > 0` → `'custom'`；否则 `'unpriced'`；
   - 更新 `_USAGE_PRICING_DISCLAIMER`（与 `schemas.py`、`UsageCostPanel.vue` 三处保持同一口径：注明元 / 百万 Tokens、优先自定义价，并诚实说明预设模型的自定义覆盖在历史汇总看板中不单独拆分）。

### §2.4 前端配置页与成本看板同步（`frontend/`）

1. **`frontend/src/api/types.ts` & `frontend/src/api/index.ts`**：
   - 新增 `ModelCustomPricingItem` 与 `ModelPricingCatalog` 类型；同步 `ModelConfigUpsertRequest.custom_pricing`、`ModelConfigOut.custom_pricing` / `default_pricing_catalog`、`LlmUsageModelItemOut.pricing_source` / `pricing_unit`、`LlmUsageSummaryOut.pricing_unit` 与 `pricing_catalog.unit` / `prompt_per_1m` / `completion_per_1m`。
2. **`frontend/src/views/ModelSettingsView.vue`**：
   - 在模型配置表单下方新增紧凑区块「模型参考单价配置（选填，单位：元 / 百万 Tokens）」：
     - 根据 `model_flash`、`model_flagship`、`model_embedding` 动态去重（大小写不敏感）列出需要计价的模型行（三者同名仅显示 1 行；仅作为 embedding 的模型输出单价置灰）；
     - 每行提供「输入单价」与「输出单价」输入项（字符串 `el-input`，避免浮点精度问题）；placeholder 大小写不敏感匹配 `default_pricing_catalog` 动态展示默认参考价或 `留空按未定价处理，填 0 视为免费`；
     - `fetchConfig` 回填 `custom_pricing` 与 `default_pricing_catalog`；`applyPreset` / 解绑时清空旧自定义单价键；保存与测试提交时按当前三模型裁剪（仅提交当前行，空值省略，显式 `0` 保留）；
     - 底部说明：留空回退系统默认价，填 `0` 计为免费模型，仅对保存后的新调用生效，不影响历史用量账本；
     - **仅使用已在 `components.d.ts` 登记的 Element Plus 组件**（`el-input` / `el-form` / `el-form-item` / `el-switch` / `el-button` 等），不引入 `el-icon` 等未登记组件；白名单仍列入 `frontend/src/components.d.ts` 兜底；
     - 补齐 `<=768px` 移动端断点：单价行收单列且输入框 100%、`.two-col` 收单列、`.ms-header` / `.ms-actions` 换行、`.ms-card` 缩内边距、`.provider-tag` 取消 `margin-left: auto`。
3. **`frontend/src/components/UsageCostPanel.vue`**：
   - 标题列头由「元 / 千 Tokens」统一更新为「元 / 百万 Tokens」；兜底免责声明同步三处统一口径；
   - 按模型明细表单价列：`pricing_source === 'custom'` 显示「自定义单价」标签；否则有 `unit_prompt_price` 显示 `输入 X / 输出 Y`；未定价显示 `未配单价` / `—`。

---

## 3. 文件改动白名单（严格受控）

- `config/models.yaml`
- `core/llm_gateway.py`
- `backend/models.py`
- `backend/schemas.py`
- `backend/routers/model_config.py`
- `backend/routers/reports.py`
- `backend/worker.py`
- `frontend/src/api/types.ts`
- `frontend/src/api/index.ts`
- `frontend/src/views/ModelSettingsView.vue`
- `frontend/src/components/UsageCostPanel.vue`
- `frontend/src/components.d.ts`（白名单兜底；当前已登记所需组件，预期零变更）
- `tests/test_e55_custom_pricing_and_per_1m.py`（新建）
- `INTERFACE.md`
- `HANDOVER.md`
- `docs/cards/E55-自定义模型单价配置与百万Token计价口径升级卡.md`

> 无需修改 `tests/test_backend_models.py`、`tests/test_e54_llm_usage_and_cost.py`、`tests/test_e42_bid_score_estimation.py`、`tests/test_e44_scorer_precision_and_notifications.py`（既有表数断言仍为 15 表，E24/E44 精确列断言不变）。

---

## 4. 验收测试清单

新增 `tests/test_e55_custom_pricing_and_per_1m.py` 并叠加全量回归：

1. **百万 Token 口径与旧千 Token 兼容**：
   - 验证 `config/models.yaml` 切换为 `prompt_per_1m` / `completion_per_1m` 后，`get_effective_pricing_catalog()` 三条路径均含 `unit == 'per_1m_tokens'`，且 `GLM-5.3-Flash`（0.8 / 2.8）、`DeepSeek-V4.1-Flash-1017`（2 / 8）、`GLM-5.2-Inner`（0.028 / 0.1）计价结果与 E54 完全一致；
   - 验证旧千 Token 格式 `{'prompt': 0.002, 'completion': 0.008}` 仍被正确归一并精确算费；新键一侧为 `None` 时正确回落旧键；
   - 验证金额格式化去尾零且无科学计数法（`2.0 -> '2'`、`0.00 -> '0'`）。
2. **三层单价优先级与填 `0` 免费语义**：
   - 验证用户为自定义模型（如 `Qwen3-32B-Local`）设置 `prompt_per_1m='1.5', completion_per_1m='6.0'` 时按自定义价精准计费；
   - 验证用户显式设置 `'0'` 时，`pricing_matched=True`、`estimated_cost='0.000000'`、`unpriced_calls == 0`；
   - 验证同一用户配置中 `flagship` 填自定义单价而 `flash`（`DeepSeek-V4.1-Flash-1017`）留空时，`flash` 能正常回退命中 `models.yaml` 默认价；`_resolve_model_pricing` 忽略 `currency` / `unit` 元信息键。
3. **老库平滑迁移、API 校验与看板联动**：
   - 模拟缺 `custom_pricing_json` 列的老 SQLite 库验证 `ensure_user_model_configs_e55_columns` 自动补列（总表数仍严格为 `15`），旧行 `NULL` 读取不报错；
   - 验证 `GET /api/model-config` 未配置时也返回 `default_pricing_catalog`；
   - 验证 `PUT /api/model-config` 拦截负数 / `NaN` / `Inf` / 超 6 位小数 / 超 `100000` / 超长键名 / 超 16 键返回 `422`；空字符串视为留空；合法保存后回显 `custom_pricing`；再次 PUT 不传 `custom_pricing` 保留旧值，显式传 `{}` 清空；
   - 验证 `resolve_effective_llm_client` 透传自定义单价触发调用后，`GET /api/reports/usage-summary` 返回 `pricing_unit == 'per_1m_tokens'`，三种 `pricing_source`（`catalog` / `custom` / `unpriced`）判定正确且免责声明统一。
4. **全量零回归与前端构建**：
   - 实跑全量 `pytest` 全绿零回归（特别确认 `test_e54_llm_usage_and_cost.py`、`test_backend_models.py`、`test_e42_*`、`test_e44_*` 全过）与 `npm --prefix frontend run build` 零错误。

---

## 5. 验收实测记录（2026-12-18）

- **E55 专项测试**：`tests/test_e55_custom_pricing_and_per_1m.py` 实跑 **6 passed**（覆盖 catalog 元/百万口径与三条返回路径 `unit`、去尾零格式化、旧千 Token 兼容与新口径优先、三层优先级/部分自定义回退/显式 0 免费/忽略 `currency`/`unit`、老库 `ensure_user_model_configs_e55_columns` + `apply_sqlite_pragmas` 补列与旧行 `NULL` 防御、`/api/model-config` 7 类非法单价 422 + Optional 保留/显式 `{}` 清空 + `default_pricing_catalog` 回显、`resolve_effective_llm_client` 真实记账与 `usage-summary` 三态 `pricing_source` 及统一免责声明）。
- **核心回归子集**：E55 专项 + `test_e54_llm_usage_and_cost.py` + `test_backend_models.py` + `test_e24_*` + `test_e40_*` + `test_e44_*` + `test_e42_*` + `test_e22_*` + `test_e47_*` + `test_backend_routers.py` + `test_e12_*` + `test_e19_*` 实跑 **80 passed**（60.27s）。
- **全量回归套件**：`.venv\Scripts\python.exe -m pytest tests/ -q` 实跑 **394 passed, 1 skipped, 1 warning in 829.89s**（当时收集 395 项 = 既有 390 项 + E55 5 项）；随后 E55 文件补增 1 项 catalog 异常/非法 envs 兜底路径用例并单跑 **6 passed**，最终全库收集 **396 项（60 个 `test_*.py`）→ 395 passed, 1 skipped**，零回归。1 项 `skipped` 为依赖外部路径的 E41 环境门禁探针。
- **前端类型校验与生产打包**：`npm --prefix frontend run build`（`vue-tsc --noEmit && vite build`）实跑 **1906 模块 `13.46s` 零错误**；`frontend/src/components.d.ts` 零变更（仅使用既有已登记 Element Plus 组件）。
- **未改动确认**：`tests/test_backend_models.py`、`tests/test_e54_llm_usage_and_cost.py`、`tests/test_e42_bid_score_estimation.py`、`tests/test_e44_scorer_precision_and_notifications.py` 均未改动且全量通过。
