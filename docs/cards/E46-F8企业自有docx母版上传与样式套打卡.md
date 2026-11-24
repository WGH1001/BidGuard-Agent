# E46 · F8 企业自有 `.docx` 母版上传与样式套打卡

> 状态：**已验收完成（二期交付卡）** ｜ 代码基线：`ecb0175`（基于 E49 `0454233` 与卡片基线 `ecb0175` 实施并全绿验收） ｜ 串行约束：**涉及 `types.ts`/`index.ts`/`schemas.py`/`BidComposerView.vue`/`components.d.ts`，已先于 E50 独立串行完成**
> 架构来源：依据 `HANDOVER.md` §5.14（2026-11-18 架构边界裁决）由 E38「Skill 版式约束 + AI 动态控制」演进为二期**企业自有 `.docx` 母版套打**能力。

---

## 1. 核心目标

1. **企业自有 `.docx` 投标母版按租户上传与管理（零新增数据库表）**：
   - 允许各部门/租户上传自带企业 VI 封面、奇偶页页眉页脚、多级编号列表与预设表头风格的 `.docx` 投标母版文件；
   - 文件落盘严格按租户目录物理隔离，复用全站 1MB 分块流式上传限额、`.docx` OOXML ZIP 魔数校验与 `ocr_images=False` 纪律（`AGENTS.md` §1.8）。
2. **标准占位符跨 `<w:r>` 拆分保样替换 + 锚点防重插引擎**：
   - 支持 **`{{project_name}}`、`{{project_code}}`、`{{buyer_name}}`、`{{open_date}}`** 元数据占位符与 **`{{BIDGUARD_BODY}}`**（及可选分块锚点 `{{BIDGUARD_PRICE}}`、`{{BIDGUARD_DEVIATION}}`、`{{BIDGUARD_CERTS}}`；缺省任意锚点时于母版正文末尾分页追加）；
   - 元数据替换覆盖**正文段落、按 `cell._tc` 去重表格单元格（`AGENTS.md` §1.6 严禁 `id()`）、全部 Section 的页眉/页脚**（含首页不同/奇偶页页眉页脚），精准处理 Word 拆分的跨 `<w:r>` Run 序列并保留首 Run 字体/字号/颜色样式；
   - **缺失字段兜底禁裸花括号**：任何为空或缺失的元数据字段统一填充 `[待人工填报：...]`（如 `[待人工填报：项目编号]`），严禁导出件中残留未替换的裸 `{{...}}` 花括号；
   - **锚点防重插守卫**：同一内容锚点多次出现或 `{{BIDGUARD_BODY}}` 与分块锚点重叠时，仅首处/对应分块执行一次插入，其余冗余占位符原地清零，防止整章或表格重复生成。
3. **暗标模式与企业母版硬互斥红线（不做半剥离降级）**：
   - 当开启 **E43 暗标防废标素颜模式（`blind_bid_mode=True`）** 时，企业母版中的封面 Logo、公司抬头页眉及底纹均属于高危身份暴露面；
   - 确立**前后端双端硬互斥**：前端勾选暗标模式时自动禁用企业母版选择并明示提示，后端接口收到 `blind_bid_mode=True` 与 `template_id` 并存时**直接返回 `422 BLIND_BID_TEMPLATE_CONFLICT`**，严禁静默做半剥离降级；同理，`compose_scope='section'` 单章专项补写与整书企业母版并存时后端拒绝（`422`）。

---

## 2. 技术设计明细

### §2.1 租户母版存储与流式安全校验（`core/bid_composer.py` + `backend/routers/composer.py`）

1. **目录与索引（保持 14 张数据库表不变）**：
   - 母版物理路径：`data/composer_templates/{tenant_id}/{template_id}_{safe_stem}.docx`；
   - 元数据清单：`data/composer_templates/{tenant_id}/manifest.json`（使用 `encoding='utf-8'`, `newline='\n'` + 临时文件 `os.replace` 原子写盘），每条记录含：
     - `template_id`（`tpl_<12位hex>`）、`name`、`original_filename`、`file_rel_path`、`placeholders_detected`（扫描提取到的标准占位符与未知 `{{...}}` 列表）、`has_header_footer`、`uploaded_by`、`created_at`、`size_bytes`；
   - 跨租户隔离：读取/删除/生成选用 `template_id` 时严格按 `current_user.tenant_id` 在本租户 `manifest.json` 查找并校验路径 `relative_to(tenant_dir.resolve())`，越权或不存在一律返回 `404`。
2. **上传安全门禁**：
   - 接入 `backend/utils/uploads.py::read_upload_bytes_limited`（1MB 分块流式读取，默认上限可配 ≤50MB/100MB，超限即时中止返回 `422 FILE_TOO_LARGE`）；
   - 检验 `.docx` 文件头 ZIP `PK\x03\x04` 魔数与 `python-docx` 可解析性，验证失败返回 `422 INVALID_TEMPLATE_DOCX`；扫描占位符严格禁止 OCR（不调用图形识别）。

### §2.2 占位符扫描与母版套打引擎（`core/bid_composer.py`）

1. **占位符规范与遍历范围**：
   - 标准元数据占位符字典（缺失时映射固定人工槽位，绝不留裸 `{{...}}`）：
     - `{{project_name}}` → `project_name or '[待人工填报：项目名称]'`
     - `{{project_code}}` → `project_code or '[待人工填报：项目编号]'`
     - `{{buyer_name}}` → `buyer_name or '[待人工填报：采购人名称]'`
     - `{{open_date}}` → `open_date or '[待人工填报：开标日期]'`
   - 标准内容锚点集合：`{{BIDGUARD_BODY}}`（完整主正文，未单列分块锚点时含报价占位表/偏离表/证照独立附页）、可选分块锚点 `{{BIDGUARD_PRICE}}`、`{{BIDGUARD_DEVIATION}}`、`{{BIDGUARD_CERTS}}`；
   - 提供 `inspect_docx_template(template_path: str | Path) -> dict`：按文档正文段落 → 表格单元格（严格 `seen_tc: set` 按 `cell._tc` 去重，**严禁 `id(cell)`**）→ 全部 `doc.sections` 的 `header` / `first_page_header` / `even_page_header` / `footer` / `first_page_footer` / `even_page_footer`（含其内部段落与 `cell._tc` 去重表格）完整扫描已识别占位符与页眉页脚存在标记。
2. **跨 `<w:r>` 拆分的保样替换算法**：
   - 在目标段落 `p` 中按所有 `<w:r>` 子节点拼接全文与字符区间映射；命中占位符 `[start, end)` 时定位跨越的首个 `<w:r>` 至末个 `<w:r>`，保留首 `<w:r>` 的 `w:rPr` 格式（字体、字号、粗斜体、下划线、颜色）写入替换文本，同步裁切或清空被跨越的后续 Run 片段，确保复杂 Word 文档因修订/输入法导致的 `{{` / `project_name` / `}}` 跨 Run 拆裂 100% 完整替换且外观不失真；
   - 若文本中存在其他未识别的 `{{...}}` 形如占位符，可按白名单规则在元数据提示并按需要清洗或告警，保证 4 个标准字段 100% 无裸花括号残留。
3. **`export_composed_bid_docx` 套打扩展与防重插锁**：
   - `compose_bid_blueprint` 与 `export_composed_bid_docx` 新增 keyword-only 参数 `template_docx_path: Optional[str | Path] = None`；
   - **安全校验先行**：`if is_blind and template_docx_path:` 抛出显式异常（由路由层映射 `422 BLIND_BID_TEMPLATE_CONFLICT`）；`if is_section_scope and template_docx_path:` 同样拒绝（单章专项稿不套全书母版）；
   - 打开 `doc = Document(str(template_docx_path))` 后先执行全局元数据替换，再构建内容插入计划：
     - 记录 `inserted_blocks: set[str]`，保证 `body`/`price`/`deviation`/`certs` 每类块全局**最多插入一次**；
     - 若存在 `{{BIDGUARD_BODY}}`，以其**首次出现段落**为插入锚点就地写入生成章节（若分块锚点未单独出现，随同追加报价/偏离/证照附页），后续重复的 `{{BIDGUARD_BODY}}` 直接清空该标记；
     - 若存在分块锚点（如 `{{BIDGUARD_PRICE}}`），各块仅在各自首次出现段落就地插入；
     - 若全母版均未放置任意 `{{BIDGUARD_*}}` 内容锚点，则于正文末尾插入分页符后顺延追加全部生成模块，保留母版封面、页眉页脚及既有段落/表格样式（章节标题优先匹配母版内 `Heading 1/2/3`）。

### §2.3 后端 API 路由与 Schema（`backend/routers/composer.py` & `backend/schemas.py`）

1. **新增租户母版端点**：
   - `GET /api/composer/templates`：返回当前租户母版列表 `ComposerTemplateListOut`；
   - `POST /api/composer/templates`：Multipart 上传 `.docx` 母版 + 可选 `name`，流式限流读入、校验魔数与扫描占位符后落盘，写 `AuditLog(action='upload_composer_template')`；
   - `DELETE /api/composer/templates/{template_id}`：校验租户归属后删除文件与清单项，写 `AuditLog(action='delete_composer_template')`。
2. **扩展生成端点 `POST /api/composer/generate`**：
   - 新增可选 Form 字段 `template_id: Optional[str] = Form(default=None)`；
   - **前置硬校验（入队前即拦）**：
     - 若 `template_id` 非空且 `blind_bid_mode=True` → `HTTP 422 (code='BLIND_BID_TEMPLATE_CONFLICT', message='开启暗标素颜模式时严禁套用含身份标识的企业 Word 母版，请关闭暗标或取消母版选择')`；
     - 若 `template_id` 非空且 `compose_scope='section'` → `HTTP 422 (code='SECTION_COMPOSE_TEMPLATE_UNSUPPORTED')`；
     - 校验 `template_id` 属于当前租户且文件在盘（否则 `404`）；
   - 将解析校验后的 `template_id`（及受限相对信息）传入后台任务与 `stats_json`（持久化清清洗宿主绝对路径，复用 E39 路径防泄漏纪律），`ComposeDraftSummaryOut` / `ComposeDraftDetailOut` 透传 `template_id` 与 `template_name`。

### §2.4 前端界面联动（`frontend/src/views/BidComposerView.vue` 等）

1. **API 类型与方法（`types.ts`、`index.ts`）**：
   - 定义 `ComposerTemplateOut`、`ComposerTemplateListOut` 并扩展 `ComposeDraftSummaryOut`、`composerApi.listTemplates` / `uploadTemplate` / `deleteTemplate`。
2. **界面交互与硬互斥提示（`BidComposerView.vue`）**：
   - 在生成配置面板增加「企业 Word 母版套打（可选）」卡片区：
     - 支持下拉选择「系统默认排版」或本部门已上传的企业 `.docx` 母版、行内上传新 `.docx` 母版、删除母版及查看已扫描到的标准占位符预览标签；
     - **与暗标模式硬互斥**：选择企业母版时自动禁用「暗标生成模式」开关并提示原因；反之开启「暗标生成模式」时禁用母版下拉选择并自动清空已选母版（不做半剥离降级）；选择「单章节专项补写」时同理禁用企业全书母版。
   - 前置预列 `frontend/src/components.d.ts` 防新增组件构建变动（原则上仅复用已有 `ElSelect` / `ElOption` / `ElUpload` / `ElButton` / `ElTag` / `ElAlert`）。

---

## 3. 验收标准

1. **专项测试（`tests/test_e46_composer_template_docx.py`）**：
   - **跨 Run 保样替换与全区域覆盖**：构造含跨 `<w:r>` 拆分占位符（如 `{{` + `project_` + `name}}` 设红字微软雅黑）的正文段落、纵向合并表格单元格（`cell._tc`）及页眉/页脚 `.docx` 母版，断言导出件保留首 Run 样式且全文/表/页眉页脚零残留 `{{...}}`；
   - **缺失字段回退与锚点防重插**：传入空 `project_code=''` 与 `open_date=None`，断言输出 `[待人工填报：...]` 无裸花括号；母版中故意放两处 `{{BIDGUARD_BODY}}`，断言正文只插入一次且无重复章标题；测试无锚点母版走文末分页追加；
   - **硬互斥、流式上传与多租户隔离**：测试 `POST /api/composer/generate` 同时传 `blind_bid_mode=true` + `template_id` 立即返回 `422 BLIND_BID_TEMPLATE_CONFLICT`；传 `compose_scope='section'` + `template_id` 返回 `422`；超限上传流式拦截返回 `422 FILE_TOO_LARGE`；非本租户引用/删除 `template_id` 返回 `404`。
2. **全量回归与构建**：
   - `.venv\Scripts\python.exe -m pytest tests/ -q` 全量零回归全绿；
   - `npm --prefix frontend run build`（`vue-tsc --noEmit && vite build`）零错误通过。

---

## 4. 文件白名单

- `core/bid_composer.py`
- `backend/schemas.py`、`backend/routers/composer.py`
- `frontend/src/api/types.ts`、`frontend/src/api/index.ts`、`frontend/src/views/BidComposerView.vue`、`frontend/src/components.d.ts`
- `tests/test_e46_composer_template_docx.py`（新增）
- 文档：`HANDOVER.md`、`INTERFACE.md`、`FRONTEND.md`、`docs/cards/E46-F8企业自有docx母版上传与样式套打卡.md`

---

## 5. 验收记录（2026-11-24 实测）

1. **专项离线测试（`tests/test_e46_composer_template_docx.py`）**：`3 passed`（`4.53s`）：
   - 跨 `<w:r>` 保样替换（`{{` + `project_` + `name}}` 首 Run 红色微软雅黑保留）、纵向合并表格 `cell._tc` 去重与 Section 页眉/页脚全覆盖，`{{`/`}}` 零残留，双 `{{BIDGUARD_BODY}}` 防重插仅生成一次正文；
   - `project_code=''` / `open_date=None` / `buyer_name=''` 回退 `[待人工填报：...]`，分块锚点（`CERTS` / `PRICE` / `DEVIATION` / `BODY`）按位单次插入，无锚点母版文末分页追加，core 层互斥抛 `BLIND_BID_TEMPLATE_CONFLICT` / `SECTION_COMPOSE_TEMPLATE_UNSUPPORTED`；
   - API 端点全链路验证：ZIP 魔数拒收 `422 INVALID_TEMPLATE_DOCX`、1MB 分块流式超限 `422 FILE_TOO_LARGE`、上传/列表/删除与母版套打生成下载成功且无宿主绝对路径外泄、跨租户引用/删除返回 `404 TEMPLATE_NOT_FOUND`、暗标/单章与母版并发提交立即拦截 `422`。
2. **全量回归与前端构建**：
   - 全量 `.venv\Scripts\python.exe -m pytest tests/ -q --tb=short`：**`371 passed, 1 skipped`（共 372 项 / 55 个 `test_*.py`，耗时 `576.79s`）**，唯一 skipped 为依赖外部路径的 E41 环境门禁探针，E37/E38/E39/E41/E43/E45 零回归；
   - 前端 `npm --prefix frontend run build`：`vue-tsc --noEmit && vite build` **`1886` 模块、`9.74s` 零错误完成**，`git diff frontend/src/components.d.ts` 为空。
