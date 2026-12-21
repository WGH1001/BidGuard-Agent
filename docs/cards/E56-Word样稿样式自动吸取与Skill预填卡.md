# E56 · Word 样稿样式自动吸取与 Skill / 排版预填卡

> 状态：**已验收（工作区待确认 commit）** ｜ 代码基线：`6b564af`（V1.0.1，15 张数据库表，E56 后全量 pytest 400 passed, 1 skipped） ｜ 串行约束：**涉及 `frontend/src/api/types.ts`、`frontend/src/api/index.ts`、`INTERFACE.md` 与 `frontend/src/components.d.ts`（零新增组件，未变更），须单卡串行实施**

---

## 1. 核心目标

解决客户「想要按公司已有好看的 Word 标书样稿出模板，但还得自己手动填 Skill / 排版表单」的痛点：

- 上传一份 **`.docx` 样稿或企业母版**，系统通过 **0-Token 纯 Python 确定性 XML 统计**，自动读取文档实际使用的：
  - 页面边距（A4 上/下/左/右 mm）
  - 正文中文字体、英文字体、字号（pt）、行距倍数、首行缩进（字）、段前/段后距（pt）
  - `H1` / `H2` / `H3`（及 `H4`）标题字体、字号、加粗状态
  - 表格中文字体与字号上限（pt，严格按 `cell._tc` 去重）
  - 文档是否含页眉/页脚、是否检测到 `TOC` 目录域（供预填 `include_toc`）
- 提取结果同时接通**两处高频入口**，做到“上传一份样稿 → 一键预填 → 人工核对保存”，免除手动查字体字号：
  1. **Tab 1 →「管理 / 导入 Skills → 新建 / 编辑 Skill」**：新增 **「从样稿 .docx 吸取样式」** 按钮，自动回填 `font_zh` / `heading_font_zh` / `font_size_pt` / `line_spacing` / `include_toc` / `accent_color_hex`（可选），客户确认后保存即可反复复用；
  2. **Tab 3 →「百页合标智能排版」左栏 ①**：新增 **「从样稿 .docx 吸取样式」** 入口（与现有「从招标文件自动提取格式要求」并列区分，一个读“招标文字规定”，一个读“样稿真实 XML 样式”），直接预填整套排版参数表单。

---

## 2. 边界与工程铁律（对齐 AGENTS.md）

1. **0-Token 纯确定性 Python**：禁止调 LLM 猜测字号/行距；所有数值均来自 OOXML 真实属性解析与众数统计，并复用 `core/doc_formatter.py` 的 `_clamp_float()` / `_clean_font_name()` 安全钳位。
2. **原件逐字节只读、不落库污染**：临时文件放租户隔离临时目录，解析完 `finally` 立即清理；**不改数据库表结构**（维持 15 张表不变）。
3. **诚实置信度与宁缺毋滥**：对每种样式维度输出 `sample_count`（有效样本数）与 `confidence`（`high` / `medium` / `low` / `fallback`）；若样稿中某维度样本不足（例如无标准 `H3` 或全篇都是图片），**回退预设默认值并诚实标注提示**，严禁瞎编。
4. **严格过滤噪音段落**：统计正文众数前必须跳过：
   - 封面区（复用 E53 `_COVER_KEYWORD_RE` 与首分节特征）
   - 表格内部段落（表格单独统计，严禁按 `id()`，严格按 `cell._tc` 去重）
   - 目录行（`TOC` 域 / 点线页码行 `_TOC_LEADER_RE`）
   - 纯图片/图注/公式/空段/过短段（`< 12` 字符的正文候选默认剔除，防止小标题和落款拉偏正文众数）
5. **穿透 Word 样式继承与 `Theme` 解析**：
   - 解析顺序：**Run 直接 `<w:rPr>` → 段落样式 `<w:pPr>/<w:rPr>` → `basedOn` 父样式链 → `docDefaults` →（必要时）`word/theme/theme1.xml` 主题字体映射（如 `minorEastAsia` / `majorEastAsia`）**；
   - 避免常见坑：Word 默认 `Normal` 样式往往只写 `w:eastAsiaTheme="minorHAnsi"` 而不直接写中文字体名，直接读 `run.font.name` 会拿到 `None`。

---

## 3. 技术设计明细

### §3.1 核心解析引擎（`core/doc_formatter.py` 新增）

新增只读函数：

```python
def extract_docx_style_profile(
    docx_path: str | Path,
    *,
    base_preset: str = 'gov_standard',
) -> dict[str, Any]:
```

返回结构（与现有 `DocLayoutSpec` 对齐，方便前端直接回填 Tab 3 与 Skill 弹窗）：

```json
{
  "preset_id": "gov_standard",
  "source_filename": "公司历史标书样稿.docx",
  "spec": { "...同 DocLayoutSpec 结构..." },
  "skill_patch": {
    "font_zh": "仿宋",
    "heading_font_zh": "黑体",
    "font_size_pt": 12.0,
    "line_spacing": 1.5,
    "include_toc": true
  },
  "has_header_footer": true,
  "has_toc": true,
  "stats": {
    "body_samples": 148,
    "table_samples": 312,
    "h1_samples": 6,
    "h2_samples": 24,
    "h3_samples": 41,
    "margins_source": "section_mode",
    "warnings": []
  },
  "evidence": [
    {"field": "body", "summary": "正文：仿宋 12pt，1.5 倍行距，首行缩进 2 字", "sample_count": 148, "confidence": "high"},
    {"field": "margins", "summary": "页边距：上37 / 下35 / 左28 / 右26 mm", "sample_count": 1, "confidence": "high"}
  ]
}
```

关键统计规则：
- **页边距**：遍历全部纵向 A4 分节（跳过横向节），`twips → mm`（`/ 56.6929`）取众数并四舍五入至 0.5 mm。
- **字号**：`w:sz` 半磅值 `/ 2.0`，取正文有效 Run（按字符数加权众数，而非按段数，防短段干扰）。
- **行距**：读取 `w:spacing`：`w:lineRule="auto"`（或缺省）按 `w:line / 240.0` 转倍数；`w:lineRule="exact"/"atLeast"` 时按 `磅值 / 正文字号 pt` 换算近似倍数并在 `evidence` 中注明「固定值换算」。
- **首行缩进**：优先 `w:ind w:firstLineChars / 100.0`；无则 `w:firstLine / 20.0 / 正文字号 pt`，钳位 `[0, 4]`。
- **H1~H3 识别**：复用 E53 现有两级保守标题识别规则（强样式 `Heading/标题 1~3/outlineLvl` + 章标题/多级数字标题），取各层级加权众数；样本为 0 时回退 `base_preset` 并标 `confidence='fallback'`。
- **表格字体/字号**：仅遍历去重后的 `cell._tc` 单元格内非空文本 Run，取加权众数，钳位 `[7.5, 12.0]` pt。
- **安全护栏**：仅接受 `.docx`（魔数 `PK\x03\x04` 校验，复用现有上传限制 ≤ 100MB）。

### §3.2 后端接口（`backend/routers/composer.py` + `backend/schemas.py`）

新增 1 个接口（复用现有权限与租户隔离校验、流式上传 `stream_upload_to_path`）：

- **`POST /api/composer/format/sample-style`**（`multipart/form-data`）
  - 参数：`sample_file: UploadFile`（必填，`.docx`）、`base_preset: str = 'gov_standard'`
  - 校验：仅 `.docx` + 文件非空 + `PK\x03\x04` 魔数校验 + ≤ 100MB；失败返回统一 `422` 错误信封（`UNSUPPORTED_FILE_TYPE` / `INVALID_DOCX`）。
  - 返回：`FormatSampleStyleOut`（Pydantic v2 强类型，零裸 dict 出路由）。
  - 副作用：零数据库写入、零 LLM 调用、临时目录 `finally` 彻底删除。

### §3.3 前端接线

1. `frontend/src/api/types.ts` + `frontend/src/api/index.ts`：补 `FormatSampleStyleOut` 类型与 `composerApi.sampleFormatStyle(file, basePreset)`。
2. `frontend/src/components/BidReformatPanel.vue`（Tab 3 左栏 ①）：
   - 在「从招标文件自动提取格式要求」下方增加轻量的 **「或从写好的标书样稿吸取样式（.docx）」** 入口（按钮文案：`上传样稿并吸取`）；
   - 吸取成功后回填 `editableSpec` 并展示每项 `confidence` 标签与样本数说明（如“正文：仿宋 12pt · 命中 148 段”）。
3. `frontend/src/views/BidComposerView.vue`（Tab 1 → 管理/导入 Skills → 新建/编辑 Skill 弹窗）：
   - 在版式参数区顶部新增 **「从样稿 .docx 吸取样式」** 按钮；
   - 自动回填 `skillForm.layout_spec` 的 `font_zh` / `heading_font_zh` / `font_size_pt` / `line_spacing` / `include_toc`（并弹出轻提示说明哪些字段是样本回填、哪些因样本不足保留默认），客户核对后点 **「保存 Skill」** 即可复用。

---

## 4. 白名单文件（实施时仅改以下文件）

- `core/doc_formatter.py`（新增 `extract_docx_style_profile` 及样式继承/主题字体解析辅助函数）
- `backend/schemas.py`（新增 `FormatSampleEvidenceItemOut` / `FormatSampleStyleOut`）
- `backend/routers/composer.py`（新增 `POST /format/sample-style`）
- `frontend/src/api/types.ts` & `frontend/src/api/index.ts`
- `frontend/src/components/BidReformatPanel.vue`
- `frontend/src/views/BidComposerView.vue`
- `frontend/src/components.d.ts`（如引入新 Element Plus 组件则自动更新）
- `tests/test_e56_docx_style_sampling.py`（新建单测文件）
- `INTERFACE.md` & `HANDOVER.md`（验收后同步）

---

## 5. 验收标准

1. **合成 `.docx` 精准还原**：构造含明确页边距（如 30/25/28/26 mm）、正文（仿宋 12pt、1.5 倍行距、首行缩进 2 字）、H1/H2/H3（黑体 16/14/12pt 加粗）、表格（宋体 9pt）、封面大字（28pt）与页眉页脚的 `.docx`，`extract_docx_style_profile()` 准确命中正文/标题/表格/边距，不被封面 28pt 或表格 9pt 污染。
2. **Theme / 样式继承穿透**：仅通过 `styles.xml`（`Normal` + `basedOn`）或 `theme1.xml` 设置字体而不写 Run 直接属性的 `.docx`，仍能正确解析出字体与字号。
3. **缺样诚实回退**：纯短句/无 H3/无表格的 `.docx`，对应字段回退 `base_preset` 且 `confidence == 'fallback'`、`warnings` 有明确提示。
4. **固定行距换算**：`lineRule="exact"` 固定磅值段能换算为合理倍数并在 `evidence` 中诚实标注。
5. **原件只读与接口防护**：非 `.docx` 或伪造后缀（非 `PK\x03\x04`）返回 `422`；调用前后原样稿 SHA256 不变；临时目录无残留。
## 6. 定稿补充细节（用户确认增补 5 项）

1. **Skill 兼容与表单补齐**：`skill_patch` 字体归一映射到 `composer_skills._VALID_FONTS`（如 `仿宋_GB2312→仿宋`、`楷体_GB2312→楷体`），`skill_patch.line_spacing` 钳位 `[1.0, 2.2]`；`BidComposerView.vue` Skill 编辑弹窗补齐 `楷体` 选项并新增「标题字体 (`heading_font_zh`)」下拉框。
2. **Word 英文/别名字体映射**：解析 `styles.xml` / `theme1.xml` 内置 `SimSun/NSimSun/SimHei/FangSong/FangSong_GB2312/KaiTi/KaiTi_GB2312/Microsoft YaHei/DengXian` 等到中文标准字体名的确定性映射；`BidReformatPanel.vue` 的 `headings[lvl].font_zh` 与 `table.font_zh` 同样启用 `filterable allow-create`。
3. **页眉安全保护与 `h4` 统计**：吸取结果 `spec.header_footer.apply_header_footer` 固定保持 `False`（仅返 `has_header_footer` 供参考）；`h4` 一并统计进 `spec.headings.h4` 与 `stats.h4_samples`。
4. **接口规范对齐**：`POST /api/composer/format/sample-style` 损坏 `.docx` 统一返回错误码 `INVALID_DOCX_FILE`，并补记 `AuditLog(action='composer_format_sample_style')`（不泄露宿主路径）。
5. **验收补充与纪律**：`tests/test_e56_docx_style_sampling.py` 增加真实 `.docx` 语料只读抽样探针；同步更新 `INTERFACE.md` 与 `HANDOVER.md`，跑通全量 pytest 与 `npm --prefix frontend run build` 后停在工作区等确认再 commit。

