# INTERFACE.md · BidGuard-Agent core↔backend 契约锁

> **本文档是 `core/` 引擎层与 `backend/` 服务层之间的唯一接口契约**。
> backend 层只允许通过本文登记的入口调用 core，禁止 import core 模块的 `_` 私有函数。
> 任何一侧要改本文登记的签名/返回结构/表结构，必须先改本文并登记变更记录，再动代码。

---

## 1. core 层对外入口契约（backend 唯一合法调用面）

> 以下签名与返回结构以 2026-11-05 基线（commit `1fb9ec6`）为准。
> **client=None 语义按模块分列，不得笼统推广**：F4/F6/F7（response_checker / rigging_radar /
> bid_react_agent）在 `client=None` 时执行 0 Token 确定性降级，绝不抛"缺模型"异常；
> **F1 的 `core/tender_llm.py` 例外**——其 `client=None` 表示"自动经 get_llm_client 加载全局网关"，
> 未配置 API Key 时会抛 RuntimeError，backend 降级模式下必须显式直调确定性层
> `build_review_checklist()`（见 §1.1）。

### 1.1 F1 招标红线提取（ExtractView / `/api/extract`）

```python
# core/tender_extractor.py —— 0 Token 确定性层
build_review_checklist(file_path: str) -> dict
# 返回：{'file','source_type','pages','chars','open_date','open_date_source',
#        'open_date_quote','chapters','marked_clauses','invalid_bid_clauses',
#        'qualification_hits','compliance_hits','eval_chapter','scoring_hits',
#        'scoring_tables','required_certificates','blind_bid_info','score_conservation'}

# E47 评分分值守恒与段落价格分确定性辅助（core/tender_extractor.py）：
detect_declared_scoring_total(tender_text: str) -> Decimal
extract_prose_price_score(tender_text: str, *, eval_start: Optional[int] = None) -> Optional[dict]
suppress_parent_rollup_criteria(items, declared_total=Decimal('100.00')) -> tuple[list[dict], list[str]]
compute_score_conservation(
    items,
    declared_total=Decimal('100.00'),
    *,
    retry_attempted: bool = False,
    merged_price_from_prose: bool = False,
    dropped_rollup_factors=None,
) -> dict
extract_blind_bid_requirements(text: str, *, page_ctx: Any = None) -> dict[str, Any]
# E43：0-Token 正则提取暗标/盲评要求，过滤「非暗标/不采用暗标/是否暗标：否」及逗号混合否定片段，
#      所有命中均过 verify_quote 与 page_ctx；返回 {'is_blind_bid', 'requirements',
#      'recommended_rules', 'toc_forbidden', 'style_forbidden', 'no_images_strict', 'image_ban_scope'}
extract_required_certificates(text: str, *, qualification_hits=None, compliance_hits=None,
                                marked_clauses=None, invalid_bid_clauses=None,
                                scoring_tables=None, scoring_prose=None, page_ctx=None) -> list[dict]
extract_open_date_from_tender_text(text: str) -> Optional[str]
extract_open_date_with_evidence(text: str) -> Optional[dict[str, Any]]
# 返回：{'open_date': 'YYYY-MM-DD', 'quote': 原文逐字片段, 'offset': int} 或 None
classify_invalid_clause_role(clause_text: str, clause_no: str = '') -> str
# E27：返回 'requirement' | 'eval_rule' | 'submission_rule'
extract_chapter4_procurement_requirements(text: str) -> list[dict]
# E27：无 ★/▲ 标书从第四章采购需求确定性提取技术/商务要求（clause_role='technical_or_commercial'）
# E49 A1：Pattern C 对超长块按子节头与换行/句号收口至 <=1800 字（保精确偏移），仍 >3000 字附 need_manual=True
detect_tender_bid_role(text: str) -> dict[str, Any]
# E49 C1：0-Token 仅扫描前 25,000 字（剥离招标空白格式章）判定文档真实角色：{'role': 'tender'|'bid'|'unknown', 'tender_score', 'bid_score', 'tender_evidence', 'bid_evidence'}
check_tender_bid_role_swap(tender_text: str, bid_text: str, *, margin: int = 4) -> dict[str, Any]
# E49 C1：双向双侧强倒挂判定，返回 {'is_reversed', 'tender_slot', 'bid_slot', 'tender_detected_role', 'bid_detected_role', 'tender_evidence', 'bid_evidence'}

# core/tender_llm.py —— LLM 结构化层（在确定性层结果上追加键）
extract_open_date_fallback_with_llm(text: str, client) -> Optional[dict]
# E23 规则未命中时局部窗（≤3 窗 ≤5000 字）LLM 兜底；强制过 verify_quote + 日期一致性校验，
# 返回 {'open_date': 'YYYY-MM-DD', 'quote': str, 'quote_verified': True, 'source': 'tender_llm', ...} 或 None
extract_tender_with_llm(file_path: str, client=None, env: Optional[str] = None,
                            *, open_date_fallback: bool = False,
                            progress_cb: Optional[Callable[[int, int], None]] = None) -> dict
# = build_review_checklist 结果 + {'llm_structured': [...], 'llm_usage': {'calls', 'usage'}}（open_date_fallback=True 时正则未命中则触发局部窗 LLM 开标日兜底；E30 新增可选 progress_cb 供 F1 逐条款心跳与 BaseException 取消透传；E49 A2/A3/A4：判定窗压缩至 <=2000 字且囊括全部后果句、>=800 字候选免默写直留原文、单条 except Exception 精确降级不株连整批，使用 BIDGUARD_BATCH_LLM_TIMEOUT 默认 45.0s + retry_on_timeout=False，>3000 字附 need_manual/manual_note）

extract_scoring_with_llm(file_path: str, client=None, env: Optional[str] = None) -> dict
# 返回：{'scoring_tables': [...], 'scoring_prose': [...], 'scoring_llm_usage': {...}, 'score_conservation': {...}}
# E47：锁定 temperature=0.0（兼容不支持 temperature 的旧 Mock/网关）、表格与段落双路径自动拼合缺失价格分、
#      父子汇总行防重计，且仅在 scoring_prose 非空且分值不守恒时执行至多 1 次有界定额重抽；始终诚实告警不凑分
```

`marked_clauses` 元素结构（backend 存 `bid_findings` / 喂 F4/F5 时按此取字段）：
`{'no','title','marker','kind','start','end','text','quote','consequence','...'}`
—— `kind ∈ requirement / usage_note / table_marker`，**F4/F5/F6 消费端必须排除后两类**；
`consequence ∈ veto / deduction / bonus / none`。

### 1.2 F2 报价核验（CheckDetail / `/api/checks` 内嵌步骤）

```python
# core/price_extractor.py
extract_price_cap(text: str, package_no: int | None = None) -> str | None
extract_price_data(file_path: str | Path, tender_path: str | Path | None = None,
                   parsed_doc=None, tender_parsed_doc=None, client: Any = None) -> dict
run_price_check(bid_path: str | Path, tender_path: str | Path | None = None,
                parsed_doc=None, tender_parsed_doc=None, client: Any = None) -> dict
# E27：package_no 支持按目标包号提取分包预算限价；parsed_doc/tender_parsed_doc 复用 Stage 1.5 预解析结果
# E29：client!=None 时仅在确定性提取为 NEED_MANUAL（且无歧义预警）触发 _llm_perceive_price_tables，
#      LLM 仅返回单元格/行坐标，由 Python 回读原格并经 verify_quote + Decimal 重解析后再进 PriceSandbox；
#      同时增补 '合计' 列头识别及《开标一览表》横向合并表头跨列多行（人民币小写/大写）提取；
#      PriceSandbox._normalize_upper 对以 '元' 结尾省写 '整' 的写法自动补 '整'，连 '元' 都缺则保留 UPPER_MISMATCH
# 返回：extract_price_data 全部键 + 'findings'
#   {'status': 'OK'|'NEED_MANUAL'|..., 'items': [...], 'table_total', 'bid_total',
#    'bid_total_upper', 'reference_bid_total', 'price_cap', 'has_price_table_skeleton',
#    'llm_status': 'done'|'skipped', 'findings': [...]}

# core/price_sandbox.py —— status=='OK' 时的四项算术核验（run_price_check 已封装）
PriceSandbox(items, table_total, bid_total, bid_total_upper, price_cap).run() -> list
# E31：零依赖安全解析（严禁反向导入 price_extractor），支持逗号/货币前缀/万元换算/量词及科学计数法（'3E+5'）；
#      占位符视作未提供，无法解析时产出结构化 INVALID_PRICE_FORMAT error finding 且绝不抛 InvalidOperation；
#      amount_to_upper() 同步安全解析，不可解析时抛出清晰 ValueError
# findings 元素：{'code', 'severity', 'message', **detail}；空列表 = 全部通过
```

**铁律**：`status=='NEED_MANUAL'` 时必须显式降级给前端人工回填弹窗，禁造数据；
`price_cap` 缺失时跳过限价核验，不视为失败。

### 1.3 F3 证照效期与串名（0 Token）

```python
# core/qualification_scanner.py
resolve_effective_social_requirement(tender_text: str, open_date_str: str,
                                     manual_months: Optional[list[str]] = None,
                                     rule_months: Optional[list[str]] = None,
                                     rule_open_date: Optional[str] = None, *,
                                     configured_months: Optional[list[str]] = None,
                                     is_user_explicit: bool = False) -> tuple[list[str], Optional[int]]
scan_qualifications(text: str, open_date: str,
                    required_social_months: list = None,
                    forbidden_names: list = None,
                    target_buyer: str = '', *,
                    client: Any = None,
                    social_min_count: Optional[int] = None,
                    tender_text: str = '') -> list
extract_tender_buyer_and_sme_policy(tender_text: str) -> dict[str, Any]
extract_bidder_company_name(bid_text: str) -> str
# E27：开标日/年限动态推导失效默认社保月；局部社保窗保底 + 可选 client 语义鉴别（强制过 verify_quote）
# E48：新增声明函“参加___的___采购活动”采购单位实体核对（DECLARATION_ENTITY_MISMATCH），
#      自填投标人自身恒判 error，错填第三方且命中专门面向中小企业升级 error（否则 warning），透传 quote_verified
# text = 投标文件全文（parse_document(...).text）；open_date 形如 "2026-11-04"
# 返回 findings 列表（格式同 F2）；开标日不可解析时返回
# [{'code': 'INVALID_OPEN_DATE', 'severity': 'error', 'message': ...}]
match_required_certificates_with_ledger(required_certs: list[dict], ledger_certs: list,
                                        reference_date: Optional[str] = None) -> tuple[list[dict], dict]
# E26/E35：0-Token 将招标所需证照清单与租户 CompanyCertificate 台账保守对账，返回 (enriched_items, cert_ledger_summary)；
#          E35 适配 is_long_term=True（matched_cert 恒判 'valid'，返回 is_long_term=True / valid_until=None / days_remaining=None，排在有限日期前）
scan_blind_bid_compliance(bid_path_or_text: Any, blind_bid_info: Optional[dict[str, Any]], *,
                          bidder_hints: Optional[list[str]] = None,
                          custom_words: Optional[list[str]] = None) -> list[dict[str, Any]]
# E43：0-Token 暗标合规审计（is_blind_bid=True 时执行），返回 source_module='BLIND_BID' 发现列表：
#      BLIND_BID_IDENTITY_LEAK / BLIND_BID_STYLE_VIOLATION / BLIND_BID_TOC_VIOLATION (severity='error', consequence='veto')；
#      对图像区分全图禁令（no_images_strict -> error/veto）与仅禁 Logo（0 Token 无法识图 -> 诚实降级 BLIND_BID_NEED_MANUAL warning/none）
```

### 1.4 F4 双书勾稽核验（CheckDetail 主流程）

```python
# core/response_checker.py
run_response_check(tender_path: str | Path, bid_path: str | Path,
                   requirements: Optional[list[dict]] = None,
                   client=None, *,
                   tender_parsed_doc: Any = None,
                   bid_parsed_doc: Any = None,
                   progress_cb: Optional[Callable[[int, int], None]] = None) -> dict[str, Any]
# check_star_responses(..., progress_cb=None) 同步接收可选 progress_cb；
# E30：Stage A/B 均支持 progress_cb 心跳与 BaseException 取消透传，阶段 B 并发池捕获 BaseException 后立即 pool.shutdown(wait=False, cancel_futures=True) 快速退出
# E27：submission_rule 在 F4 降级 severity='info', consequence='none'；在 F5 偏离表导出中默认过滤（include_submission_rules=False）
# E27：check_bid_self_contradictions 支持同句复合质保合并与未填模板下划线提示，L651 client.chat 异常单条降级不中断流水线
# E29：透传 ParsedDoc.media_ocr_spans；F4 定位与自相矛盾跳过目录页（\t页码）、内嵌历史合同/审计图片 OCR 区间，
#      并遍历全部出现位置对《技术偏离表》/正面响应窗口评分择优（短标题顺延截取连续响应句）
# E48：新增附条件生效条款（如“如采购的产品属于强制采购的…” + 投标“（无）/不适用”）诚实降级为 NEED_MANUAL (warning)；
#      check_bid_self_contradictions(..., tender_text='', tender_path=None) 扩展进度/里程碑 T+n 横向及与招标交付期（如 3个月->T+90）交叉比对（排除 GMT+/分钟小时/钟点/清算），
#      并用 scope='tender_vs_bid'|'bid_internal' 拆分双书负偏离与内部前后矛盾（worker 落库映射 NEGATIVE_DEVIATION / CONTRADICTION）
# 返回：{'findings': [...],            # MISSING_RESPONSE + NEGATIVE_DEVIATION + CONTRADICTION + NEED_MANUAL + MISSING_EVIDENCE
#        'star_results': [...],        # 每条 ★/▲ 要求核验详情（含 RESPONSE_OK）
#        'self_contradictions': [...], # 投标书内部矛盾（含排期 T+n 交叉矛盾）
#        'alignment_summary': {'total_requirements','aligned_hits','hit_rate',...}}
# requirements 传 None 时内部自动跑 build_review_checklist（重复解析，后端应复用 F1 结果传入）
# E19/E49 起：阶段 A 严格单线程按序定位与写入向量缓存；阶段 B 仅 client.chat 进线程池并发
# （线程数由环境变量 BIDGUARD_F4_CONCURRENCY 控制，E49 默认提至 8，支持 1~16；单条异常降级 error_fallback）；
# E49 B2/B3：去重压缩大段要求（<=1500 字）并强制保留 E48 附前提条件句，长条款直接保留已溯源 raw_req_quote，
# 并经 BIDGUARD_BATCH_LLM_TIMEOUT（默认 45.0s，retry_on_timeout=False）调用 client.chat（兼容无 kwargs 旧桩）。
```

`star_results` 与传入的 `requirements`（剔除 usage_note/table_marker 后）**严格同序**——
backend 组装偏离表/风险卡片时按下标对位，禁止按 quote 文本二次匹配。

### 1.5 F5 偏离表导出（DeviationView / `/api/deviation`）

```python
# core/deviation_exporter.py
export_deviation_table(tender_path: str | Path, bid_path: str | Path,
                       output_path: str | Path,
                       requirements: Optional[list[dict]] = None,
                       client=None,
                       *,
                       f4_result: Optional[dict[str, Any]] = None) -> dict[str, Any]
# 返回：{'output_path', 'total_rows', 'no_deviation_count',
#        'negative_deviation_count', 'missing_count', 'contradiction_count',
#        'rows': [...], 'f4_result': dict}
# E27 §2.6：传入已算好的 f4_result 时，内部按 valid_reqs 对齐并自动剔除 submission_rule，
#           实现 backend 流水线预生成与二次导出 0 额外 LLM 复用。
```

### 1.6 F6 投前控标雷达（RadarView / `/api/radar`）

```python
# core/rigging_radar.py
scan_rigging_radar(tender_path: str | Path, client=None, *,
                   progress_cb: Optional[Callable[[int, int], None]] = None) -> dict[str, Any]
# 返回：{'suspicious_params': [{'quote','offset','page','footer_page','is_docx_page',
#          'exclusive_type','confidence','reason','quote_verified','llm_status'}, ...],
#        'conclusion': {'recommendation': '值得投'|'谨慎投'|'疑似控标高', 'summary'},
#        'llm_status': 'done'|'skipped'}
# E30：candidates 循环起止透传 progress_cb(done, total)，供 radar.py 接入服务端 _cancel_flags 检查点
```

### 1.7 F7 标书专家追问（QaChatView / `/api/qa`）

```python
# core/bid_react_agent.py
ask_bid_expert(tender_path: str | Path, bid_path: str | Path, question: str,
               client=None, max_rounds: Optional[int] = None,
               reasoning_effort: Optional[str] = None,
               history: Optional[list[dict[str, Any]]] = None,
               attachments: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]

ask_bid_expert_stream(tender_path: str | Path, bid_path: str | Path, question: str,
                      client=None, max_rounds: Optional[int] = None,
                      reasoning_effort: Optional[str] = None,
                      history: Optional[list[dict[str, Any]]] = None,
                      attachments: Optional[list[dict[str, Any]]] = None) -> Iterator[dict[str, Any]]
# 流式事件帧：{'type': 'step'|'answer_delta'|'done'|'error', 'data': ...}；ask_bid_expert 消费其 done 帧保持兼容
# 返回（done 帧 data / ask_bid_expert）：
#        {'mode': 'react'|'keyword_fallback', 'question', 'answer',
#         'quotes': [{'source','quote','offset','page','footer_page','is_docx_page','quote_verified','attachment_id','attachment_name'}, ...],
#         'steps': [{'round','thought','action','action_input','observation','batch_index'?: int,'batch_size'?: int}, ...],
#         'rounds_used': int, 'terminated_by_max_rounds': bool, 'forced_final'?: bool,
#         'grounded'?: bool, 'fast_path'?: bool, 'route'?: str | None}
# E18 起：quotes/检索工具通过统一双轨页码上下文适配 PDF 与 docx；无法计算页码时诚实为 None 并展示字符偏移
# E19/E21 起：UI reasoning_effort 支持 'low' | 'medium' | 'high'，网关侧映射智谱合法值
#           （low->'low', medium->'high', high->'max'；三挡均开放至 7 轮=6 工具+1 final，仅调推理深度；非法值忽略走默认）
# E22 起：优先调用 client.translate_reasoning_effort() 读取 models.yaml chat_options.reasoning_effort_map 覆盖映射，
#         返回 None 时安全回退上述内置映射
# E21 起：history 注入多轮对话（最近 6 轮 / 单条 ≤800 字截断），0-Token 降级同步回溯历史提问关键词；
#         backend 新增 SSE 端点 POST /api/qa/sessions/{session_id}/ask/stream（done 帧原子落库）
# E24 起：已挂载 7 工具（search_tender / search_bid / locate_chapter / recalc_price / check_cert_expiry / cite_regulation / search_attachment）；
#         search_tender / search_bid / search_attachment / locate_chapter 新增可选 after_offset: int = 0；
#         新增 POST/DELETE /api/qa/sessions/{session_id}/attachments* 与单文件 20MB/单会话 10 个且 100MB/单轮 4 图管控；
#         纯视觉观察引用保留正文并显式标 quote_verified=False；_parse_llm_json(strict=False) 容错未转义换行且禁吐残缺工具 JSON
# search_tender(..., page_spans: list[...] | dict | None = None, after_offset: int = 0) / search_bid(...) 兼容旧版 list 与 E18 双轨 ctx dict
# E27 起：新增 DELETE /api/qa/sessions/{session_id}/last-turn（及隐藏别名 /{session_id}/last-turn）返回 QaLastTurnWithdrawOut；
#         POST /api/qa/sessions/{session_id}/ask 在配置网关失败（client is not None）时返回 HTTP 502 QA_GATEWAY_ERROR（不落库污染历史）
# E28 起：新增 PATCH /api/qa/sessions/{session_id}（及隐藏别名 /{session_id}，QaSessionRenameRequest）支持会话重命名与审计（qa_rename_session）；
#         _persist_qa_turn_locked 首问自动命名扩展覆盖空标题及 "{task.title} · 专家追问" 默认占位标题
# E31 起：recalc_price 兼容中文/英文字段别名、qty=1 单双价自动互补（显式返回 derived=True / derived_fields / derived_warning 防冒充原文引用），并返回 sum_of_items / item_count；
#         _safe_int_offset 安全替换裸 int(after_offset)；ask_bid_expert_stream 单工具分发统一 try/except Exception 转 observation.error 自愈（透传 BaseException）；
#         POST /api/qa/sessions/{id}/ask 与 /ask/stream 区分 error_type='gateway'（502 QA_GATEWAY_ERROR）与 'tool_or_internal'（500 QA_EXECUTION_ERROR）
# E32 起：1..max_rounds 全未返回 action='final' 时追加 1 次强制收口 LLM 调用（_FORCED_WRAPUP_PROMPT 禁再调工具并警示历史合同张冠李戴），
#         对 quotes 过 _verify_and_locate_quotes() 并返回 forced_final=True；兼容非工具纯文本收口兜底；
#         遇 Exception 或工具-only 返回优雅降级至 fallback_ans + collected_tool_quotes（forced_final=False），严禁吞掉 BaseException
# E33 起：支持同轮并行工具格式 actions（单轮上限 MAX_PARALLEL_ACTIONS_PER_ROUND=4），通过 _dispatch_single_tool + ThreadPoolExecutor 并发保序调度
#         （单工具 Exception 转 observation.error，BaseException 立即撤池上抛）；rounds_used 表示大模型思考回合数（steps 保持平铺并可选附带 batch_index/batch_size）；
#         _EFFORT_UPSTREAM_MAP 与 max_rounds=None 解耦拉开思考回合天花板为 low=7 / medium=8 / high=12（显式传整数 max_rounds 时仍取 min 兼容 E21）；
#         每轮回灌注入剩余回合预算与偏移桶同源空转去重遥测（含 locate_chapter start 偏移）；hybrid_retriever 按 doc_sha 加锁并原子 os.replace() 写入 .emb.npy 缓存
# E34 起：_REACT_SYSTEM_PROMPT 开放第 1 轮快速通道（仅限系统能力/通用概念/历史重排，可选 route='direct_meta'），
#         并置入 Python 确定性防偷懒护栏（MAX_UNGROUNDED_BOUNCE_PER_TURN = 1、_should_bounce_first_round_ungrounded，覆盖 JSON final 与非 JSON 首轮纯文本，要求 bool(formatted_history) 方放行历史整理且 r_idx < limit、无图附件）；
#         done 帧新增 grounded / fast_path / route（未执行工具且无有效溯源/图附件时 grounded=False, fast_path=True）
```

### 1.8 批注回写与解析底座

```python
# core/parser.py
parse_document(file_path: str, *, ocr_images: bool = True,
               progress_cb: Optional[Callable[[int, int, int], None]] = None) -> ParsedDoc          # .text / .source_type / .pages / .media_ocr_spans
# E27：支持 Stage 1.5 统一预解析 progress_cb 实时回调（docx 每 10 张 .media.ocr.json 与扫描 PDF 每 5 页 .ocr.json 增量落盘及断点续扫）；ocr_images 保持向后兼容
# E29：.docx 内嵌图片 OCR 文本同步记录精确区间 media_ocr_spans=[{'start','end','paragraph_index'}]，PDF/TXT/图片默认 []
parse_qa_attachment(file_path: str | Path) -> dict    # E24: 低门槛 F7 附件解析（0~99 字图片不报错，返回 is_image/ocr_chars/has_text）
build_pdf_page_spans(file_path: str | Path | None) -> list[tuple[int, int, int]]
offset_to_page(offset: int | None, page_spans: list[tuple[int, int, int]]) -> int | None
build_docx_page_spans(file_path: str | Path | None, *, ocr_images: bool = True,
                      progress_cb: Optional[Callable[[int, int, int], None]] = None) -> list[tuple[int, int, int, int | None]]
offset_to_docx_page(offset: int | None, spans: list[tuple[int, int, int, int | None]]) -> dict | None

# core/redline.py —— 原位标红批注（交付中心 ZIP 用）
inject_word_comments(src_docx_path: str, findings: list,
                     out_docx_path: str = None, author: str = 'AI法务初审员') -> bytes
inject_pdf_highlights(src_pdf_path: str, findings: list,
                      out_pdf_path: str = None, author: str = 'AI法务初审员') -> bytes
```

### 1.9 模型网关（含用户级自定义 Key & E40 三出口脱敏 / 内网锁）

```python
# core/llm_gateway.py
get_llm_client(env: Optional[str] = None) -> LLMClient      # 读 config/models.yaml（strict 开启时强制钉 prod 禁 demo）
build_client_from_user_config(base_url: str, api_key: str, model_flash: str,
                              model_flagship: Optional[str] = None,
                              supports_reasoning_effort: bool = False,
                              model_embedding: Optional[str] = None,
                              supports_vision: bool = False) -> LLMClient
encode_image_for_vlm(file_path: str | Path, max_edge: int = 2048,
                     target_bytes: int = 2 * 1024 * 1024) -> dict[str, Any]
is_privacy_sanitize_enabled() -> bool                       # 读取 PRIVACY_SANITIZE_ENABLED（默认 '1'）
is_strict_inner_model_only() -> bool                        # 读取 STRICT_INNER_MODEL_ONLY（默认 '0'）
is_inner_model_url_allowed(raw_url: str) -> bool            # RFC1918 私网 IP / models.yaml envs.prod 主机 / INNER_MODEL_EXTRA_HOSTS
# LLMClient E22/E24/E40 新增方法与防御机制：
#   client.translate_reasoning_effort(value: str) -> Optional[str]  # 读 chat_options.reasoning_effort_map，未配置返 None
#   单实例内存熔断：chat() / chat_stream() 遇思考参数 400 拒绝时自动剥参重试并置 supports_reasoning_effort=False；
#                   遇上游拒绝视觉 image_url 输入时自动剥图重试并置 supports_vision=False（_mark_vision_unsupported）；
#   _build_extra_body() 无条件剔除 max_tokens 与 reasoning_effort_map 绝不透传上游
#   _estimate_messages_prompt_chars() 对 image_url 按固定 512 字符估算，严禁 Base64 长度 // 2 虚高 token
#   E27：LLMClient 读取 env_config['timeout']（默认 60.0s）并设 OpenAI max_retries=0 快速失败；
#        私有 IP 网关异常自动附带 TUN/代理路由排查提示（_format_gateway_error_hint）
#   E40：chat() / chat_stream() / embed() 三个总出口统一挂载 privacy_sanitizer（仅脱敏 text/system/tool_calls 文本，
#        image_url 结构原样保全；total_usage() 累计 privacy_id_masked / privacy_bank_masked；
#        STRICT_INNER_MODEL_ONLY 开启时拒绝公网 base_url 并禁止回退 demo 云端环境）
#   E47：LLMClient.chat(..., temperature: Optional[float] = None) 默认 None→0.2，显式传入时透传 float(temperature)；
#        遇模型/网关拒绝 temperature 参数（_is_temperature_reject，严禁误抢 E22 thinking/vision 判定）自动回退 0.2 重试一次
#   E49：LLMClient.chat(..., timeout: Optional[float] = None, max_retries: Optional[int] = None, retry_on_timeout: bool = True)
#        与 LLMClient.embed(texts, *, timeout: float = 15.0) 新增可选超时/重试控制（默认值与现行完全一致，F7/F8 零变化；
#        retry_on_timeout=False 仅在超时错误时立即上抛，E22/E24/E47 HTTP 400 参数自愈重试与 E40 三出口脱敏零变更）
```

### 1.10 E4 招投标法规库与法条三态真伪核验（RulesAndCertsView / `/api/regulations`）

```python
# core/regulation_library.py
normalize_article_text(text: str) -> str
verify_article(text: str, session=None, client=None, fuzzy_threshold: float = 0.35) -> dict
# 返回：{'status': 'exact_match'|'fuzzy_hint'|'unverifiable', 'verified': bool,
#        'law': str|None, 'article_no': str|None, 'official_content': str|None,
#        'similarity': float, 'badge': str, 'message': str}
cite_regulation(keyword: str = '', article_no: str = '', law_name: str = '', session=None) -> dict
import_regulation_file(session, file_path: str | Path, law_name_hint: Optional[str] = None) -> dict

# core/regulation_crawler.py
crawl_all_configured_sources(session, yaml_path: Optional[str | Path] = None) -> dict
```

### 1.11 E36/E38/E51 多标书交叉比对与相似度分析（`SimilarityCheckView` / `/api/similarity`）

```python
# core/bid_similarity.py —— 0 Token 确定性多维比对 + 可选 AI 语义深层复核引擎（禁洗稿改写/禁伪造元数据）
MAX_EXTRACTED_MEDIA_PER_REPORT = 60
extract_file_fingerprint(file_path: str | Path) -> dict[str, Any]
# 纯只读零落盘，返回 metadata（含 app.xml company/application/template 与 docx w:ins/w:del/comments 修订残留）/ media_hashes / media_count / media_meta（ext 统一小写且 jpeg->jpg、previewable、size_bytes、width、height、pages、offsets）

analyze_bid_similarity(
    bid_files: list[dict[str, Any]],
    *,
    tender_path: Optional[str | Path] = None,
    enable_ai_review: bool = False,
    client: Any = None,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    cancel_check: Optional[Callable[[], None]] = None,
    custom_keywords: Optional[list[str]] = None,
    media_output_dir: Optional[str | Path] = None,
) -> dict[str, Any]
# 接收 >=2 份投标书（含 label/path/rel_path/可选 group_name）+ 可选 tender_path 剥离公共条款；
# 按 group_name 分组执行同组内两两配对（单文件组跳过并记入 skipped_groups + SINGLE_FILE_GROUP_SKIPPED，全部分组均 <2 份抛 ValueError('NO_COMPARABLE_GROUP: ...')）；
# 仅当 media_output_dir 非空且同组命中 SAME_EMBEDDED_IMAGE 时按需落盘碰撞图（上限 60 组，超限标 truncated=True，image_key 规范化为 <sha256[:16]>.<ext>）；
# 返回 bidders（保留 group_name/rel_path）/ pair_matrix（含 group_name/shared_image_count）/ findings（含 CUSTOM_KEYWORD_COLLISION / SAME_DOC_TOOL_PRODUCER / SAME_REVISION_AUTHOR / ABNORMAL_ZERO_PRICE_SYNC 等）/ max_similarity_pct / risk_level / ai_review / custom_keywords / groups_summary / skipped_groups / keyword_hits_summary
# 隐私红线：手机号/18 位身份证号仅保留 hash 键与前 3 后 4 位脱敏文本，quotes 及前后文上下文同步强制脱敏

run_similarity_ai_review(
    parsed_bids: list[dict[str, Any]],
    pair_matrix: list[dict[str, Any]],
    findings: list[dict[str, Any]],
    client: Any,
    *,
    cancel_check: Optional[Callable[[], None]] = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]
# 仅在 enable_ai_review=True 且 client != None 时触发；双侧原文必须通过 verify_quote 核验，
# 严禁输出规避清标/洗稿/伪造指纹文案；产出 'ai_review'（status='done'|'skipped'|'failed'）与 'SEMANTIC_ISOMORPHISM' findings

export_similarity_report_docx(report: dict[str, Any], output_path: str | Path) -> Path
# E51 同步展示所属分组、相同图片数、敏感词单标命中/跳过分组摘要与新增围标规则证据；ai_review.status == 'done' 时追加「AI 语义深层复核与误报排查综述」章节
```

### 1.12 E37/E38/E41/E43 标书编制输出与无损修订交付（`BidComposerView` / `/api/composer` & `/api/reports/{task_id}/clean-bid`）

```python
# core/bid_composer.py —— F8 标书正向动态编排引擎（Skill 约束 + AI 动态构章撰稿 + V1/V2 蓝图与排版输出 + E43 暗标双模式）
class KnowledgeSnippetProvider(Protocol):
    @property
    def has_documents(self) -> bool: ...
    def retrieve(self, query: str, *, top_k: int = 2, min_score: float = 0.35) -> list[dict[str, Any]]: ...

class LocalKnowledgeSnippetProvider:
    # 复用 core/hybrid_retriever.hybrid_retrieve_windows + quote_verifier.verify_quote，零无关章节渗漏
    ...

compose_bid_blueprint(
    tender_path: str | Path,
    *,
    ledger_certs: Optional[list[Any]] = None,
    rule_config: Optional[Any] = None,
    f4_findings: Optional[list[Any]] = None,
    task_title: Optional[str] = None,
    package_no: Optional[int] = None,
    compose_mode: str = 'skeleton_v1',  # 'skeleton_v1' | 'knowledge_draft_v2'
    bid_role: str = 'backup',           # 'main' | 'backup'（E52 主标/副标编制提示定位）
    knowledge_provider: Optional[KnowledgeSnippetProvider] = None,
    knowledge_paths: Optional[list[str | Path]] = None,
    client: Any = None,
    checklist: Optional[dict[str, Any]] = None,
    skill: Any = None,
    use_ai: bool = True,
    blind_bid_mode: bool = False,
    blind_rules: Optional[list[str]] = None,        # _BLIND_RULE_KEYS 子集，默认 6 项全启
    blind_custom_words: Optional[list[str]] = None,
    bidder_hints: Optional[list[str]] = None,
    compose_scope: str = 'full',        # 'full' | 'section'（E45 单章专项补写模式）
    target_section_topic: Optional[str] = None,
    target_section_guidance: Optional[str] = None,
    density_preset: str = 'standard',   # 'concise' | 'standard' | 'detailed'
    table_density: str = 'rich',        # 'rich' | 'moderate' | 'none'
    template_docx_path: Optional[str | Path] = None,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    cancel_check: Optional[Callable[[], None]] = None,
) -> BidBlueprint
# E38/E39/E41/E43/E45/E46/E52 接线契约：① 报价栏强制 `[待人工填报金额...]`；② _UNGROUNDED_MONEY_RE / _UNGROUNDED_CONTRACT_RE 防金额/合同幻觉；
# ③ _plan_chapters_with_llm 覆盖率兜底守卫 + 剥离 eval_rule/评分细则串行与目录/投标须知程序噪音，
#    _draft_chapter_with_llm 并发单章最多 3 次尝试自动重试 + 剥离重复章标题首行 + 表行放宽至 36；_draft_deviation_with_llm 分批 12 条覆盖全量待核对偏离行；
#    第二部分同名证书按角色合并去重；
# ④ E41：传入显式 knowledge_provider（如 IndicatorLibraryProvider）时，在 skeleton_v1 与 knowledge_draft_v2 模式下均可激活参考片段注入，
#    透传 is_indicator_ref/scoring_ref 与自定义 notice 且跳过招标原文强制回引重对齐，并在 stats 记录 biz_line / use_indicator_library / indicator_matched_topics；
# ⑤ E43：blind_bid_mode=True 时注入暗标 Prompt 铁律并执行保守 _apply_blind_bid_sanitization（含 reference_snippets 的 snippet/raw_quote/notice，仅确定性替换机构提示/自定义屏蔽词/手机邮箱，非明确历史业绩与外部编号不强改而入人工清单），并在 hide_logo_media 时隐去第二部分证照扫描图；
# ⑥ E45：compose_scope='section' 时跳过整书封面/资格附页/报价表/整书偏离表，仅构建 [sec_section_anchor, sec_scoring, sec_appendix] 点对点专项方案并透出 tender_scoring_focus，支持 knowledge_paths 多参考附件与 IndicatorLibraryProvider 协同注入、density_preset 篇幅缩放及 table_density='none' 纯文字模式；
# ⑦ E46：template_docx_path 非空且 blind_bid_mode=True 或 compose_scope='section' 时在核心与路由双端硬互斥拦截（422 BLIND_BID_TEMPLATE_CONFLICT / SECTION_COMPOSE_TEMPLATE_UNSUPPORTED）；
# ⑧ E52：bid_role 写入 stats['bid_role']；s5_blocks 确定性挂载指标绑定候选图 media_candidates（默认 selected=False 防盲插）；在 s5_blocks 构建且完成 blind_bid_mode _san() 脱敏后，确定性完成 s4_blocks 偏离行到 s5_blocks 目标章节与 bookmark_name（bg_resp_NNN）及脱敏 target_heading 映射

inspect_docx_template(template_path: str | Path) -> dict[str, Any]
# E46：0-OCR 扫描企业 `.docx` 母版正文、cell._tc 去重表格与全部 Section 6 类页眉/页脚，返回 placeholders_detected / standard_meta_placeholders / content_anchors / unknown_placeholders / has_header_footer

export_composed_bid_docx(
    blueprint: BidBlueprint | dict[str, Any],
    output_path: str | Path,
    *,
    template_docx_path: Optional[str | Path] = None,
    tenant_id: Optional[int] = None,
    media_dir: Optional[str | Path] = None,
) -> Path
# 按 skill_layout 动态渲染独立居中封面（gov_clean/navy_business/tech_modern）、原生 Heading 1/2/3 与可选 TOC 域、
# XML 表格列宽与单元格边距；E39 起第二部分输出「2.0 资格总览索引表 + 2.1~2.N 逐项独立附页（自动嵌台账 PNG/JPG 原件扫描图，PDF 示装订框，缺失示 A4 全幅粘贴框）」；
# E43：blind_bid_mode=True 时强制素颜输出（去装饰封面、清空页眉页脚、blind_toc_forbidden 时跳过 TOC \o、隐去 word/media/、并调用 _strip_docx_ooxml_special_styles 剥离 word/document.xml 与 word/styles.xml 全部 w:shd/b/i/u/highlight 并强制纯黑 000000）；
# E45：compose_scope='section' 时跳过整书封面与目录页，输出轻量专项章节抬头并同样兼容暗标素颜剥离；
# E46：template_docx_path 非空时基于企业母版跨 <w:r> Run 拆分保样替换 {{project_name}}/{{project_code}}/{{buyer_name}}/{{open_date}}（缺失回退 `[待人工填报：...]` 无裸花括号），支持 {{BIDGUARD_BODY}}/{{BIDGUARD_PRICE}}/{{BIDGUARD_DEVIATION}}/{{BIDGUARD_CERTS}} 原位防重插（缺省文末分页追加）；
# E52：写入偏离表第 6 列（`PAGEREF bg_resp_NNN \h` 原生域），第五部分章节注入成对书签（扫描已有 w:bookmarkStart/End 最大整型 id 后从 max_id+1 起增，兼顾 E46 母版不冲突）并注入 settings.xml `<w:updateFields w:val="true"/>`；已勾选 media_candidates（非 hide_media）居中嵌图带图题，未选留 `[待人工插图：...]`；
# 依据 append_checklist_at_end 控制是否将内部待核对清单附于文末

# core/redline.py —— 原位无损修订 Clean 定稿导出
export_clean_revised_docx(
    bid_docx_path: str | Path,
    accepted_findings: list[Any],
    output_path: str | Path,
    *,
    replacements: Optional[dict[Any, str]] = None,
) -> dict[str, Any]
# 返回：{'output_path', 'applied_count', 'manual_pending_count', 'applied_items', 'manual_pending_items'}
# 保留封面/页眉页脚/表格与 Run 样式，全量清除 w:commentRangeStart/End/Reference 与 comments*.xml；大段漏应答诚实归入 manual_pending_items
```

### 1.13 E38/E41 写作 Skill 规范解析与 GitHub/Gitee 安全导入（`core/composer_skills.py`）

```python
BUILTIN_WRITING_SKILLS: tuple[dict[str, Any], ...]  # E41 扩至 5 套预设（通用 3 套 + 网络安全与数据安全专精版 + 并行MaaS算力服务专精版，含 biz_line）
DEFAULT_LAYOUT_SPEC: dict[str, Any]

class SkillImportError(RuntimeError):
    code: str     # 'UNSAFE_SKILL_URL' | 'EXTERNAL_SKILL_UNREACHABLE' | 'SKILL_FILE_NOT_FOUND' | 'INVALID_SKILL_FORMAT'
    message: str
    detail: dict[str, Any]

normalize_layout_spec(raw: Any) -> dict[str, Any]
parse_skill_markdown_or_json(raw_text: str, *, source_name: str = '',
                               default_source_type: str = 'custom',
                               source_url: Optional[str] = None) -> dict[str, Any]
# 纯文本规则解析（yaml.safe_load + 正文 / JSON，保留并规范化 biz_line）；安全钳位字号 9..16pt、行距 1.0..2.2、6 位 HEX 色号、target_section_words 150..2000

import_skill_from_git_url(url_or_repo: str, *, allow_gitee_fallback: bool = True,
                          timeout: float = 12.0) -> dict[str, Any]
# 严格 SSRF 白名单（仅 https 且域名 ∈ {'github.com','raw.githubusercontent.com','api.github.com','gitee.com'}）；
# 自动复用系统代理/TUN；GitHub 超时/不可达时降级检查 Gitee 并拒收 HTML 登录页，外网彻底不可用时抛 EXTERNAL_SKILL_UNREACHABLE 引导本地导入
```

### 1.14 E40 / E45 全局隐私合规脱敏引擎（`core/privacy_sanitizer.py`）

```python
# core/privacy_sanitizer.py —— 0 Token 确定性等长掩码引擎（原物理文件永不落地改写）
is_valid_cn_id_card(raw: str) -> bool
# 按 GB 11643-1999 验证 18 位身份证省份编码、有效公历出生日期与末位校验码

is_contact_privacy_mask_enabled() -> bool
# E45：读取环境变量 PRIVACY_MASK_CONTACT_ENABLED（默认 '0' 关闭，保持 E40 双键回归基线不变）

sanitize_text(text: str, *, mask_contacts: Optional[bool] = None) -> tuple[str, dict[str, int]]
# 默认脱敏 18 位合规身份证号（保留前 3 后 4，中间 11 位 `*`）与语境命中且排除项目编号/标准号/金额/无关联标签的
# 12~25 位银行卡/对公账号（支持 3~6 位空格或短横线分组，保留前 4 后 4 与原分隔符）；
# 当 PRIVACY_MASK_CONTACT_ENABLED=1 或 mask_contacts=True 时，叠加脱敏 11 位大陆手机号（支持 +86- 前缀，保留前 3 后 4）与电子邮箱（保留首字符与 @domain）；
# 严格等长、严格幂等；默认关时返回 2 键 {'id_masked', 'bank_masked'}，开启时返回 4 键含 'phone_masked'/'email_masked'

scan_document_text(text: str, *, mask_contacts: Optional[bool] = None) -> dict[str, int]
scan_document_file(file_path: str | Path, *, mask_contacts: Optional[bool] = None) -> dict[str, int]
# 轻量化只读计数；scan_document_file 强制传 ocr_images=False（严禁上传阶段同步触发 OCR 阻塞接口）

merge_privacy_stats(*stats_list: dict[str, int] | None) -> dict[str, int]
sanitize_chat_messages(messages: list[Any], *, mask_contacts: Optional[bool] = None) -> tuple[list[Any], dict[str, int]]
# 深拷贝 OpenAI messages 列表（仅脱敏 text/tool_calls 文本，完整保留 E24 image_url 多模态结构）
```

### 1.15 E41 / E45 / E52 双业务线专精指标、图文强绑定与常见指标标准应答库（`core/indicator_library.py`）

```python
# core/indicator_library.py —— 0-Token 三层+自定义业务线指标检索 + 防报价硬锁 + 在线 CRUD、终审签批与租户隔离图文绑定
validate_indicator_line_key(line: Any) -> str                # '^[a-z][a-z0-9_]{1,23}$' 防路径穿越
normalize_skill_biz_line(raw: Any) -> str                    # 'general' | 'security' | 'maas' | 自定义业务线标识
resolve_target_entry_lines(biz_line: Any) -> tuple[str, ...] # security->('security','common'); maas->('maas','common'); custom->(custom,'common'); general->('common',)
load_indicator_library(biz_line: str = 'general', *, library_dir: Optional[str | Path] = None) -> list[dict[str, Any]]
get_biz_line_indicator_overview(biz_line: str = 'general', *, library_dir: Optional[str | Path] = None,
                                tenant_id: Optional[int] = None, media_dir: Optional[str | Path] = None) -> dict[str, Any]
# 返回业务线概览、review_status、line_scoring_summary 与全部指标条目（含 scoring_ref / param_slots；传入 tenant_id 时叠加该租户 media_assets）

list_indicator_lines(*, library_dir: Optional[str | Path] = None,
                         tenant_id: Optional[int] = None, media_dir: Optional[str | Path] = None) -> list[dict[str, Any]]
create_indicator_line(line_key: Optional[str] = None, display_name: str = '', description: str = '',
                      line_scoring_summary: Optional[list[dict[str, Any]]] = None, *,
                      line: Optional[str] = None, library_dir: Optional[str | Path] = None) -> dict[str, Any]
upsert_indicator_entry(line_key: Optional[str] = None, entry_payload: Optional[dict[str, Any]] = None, *,
                       line: Optional[str] = None, indicator_id: Optional[str] = None,
                       library_dir: Optional[str | Path] = None) -> dict[str, Any]
delete_indicator_entry(line_key: Optional[str] = None, indicator_id: str = '', *,
                       line: Optional[str] = None, library_dir: Optional[str | Path] = None) -> dict[str, Any]
approve_indicator_line(line_key: Optional[str] = None, reviewed_by: str = 'admin', *,
                       line: Optional[str] = None, review_note: Optional[str] = None,
                       library_dir: Optional[str | Path] = None) -> dict[str, Any]

# E52 租户隔离指标配图管理（受控落盘 data/indicator_media/{tenant_id}/，caption/feature_tags 强制过 _BID_MONEY_RE 锁）：
attach_indicator_media(tenant_id: int, line: str, indicator_id: str, filename: str, raw_bytes: bytes, *,
                       caption: str = '', feature_tags: Optional[Sequence[str] | str] = None,
                       library_dir: Optional[str | Path] = None, media_dir: Optional[str | Path] = None) -> dict[str, Any]
list_indicator_media_for_tenant(tenant_id: int, *, line: Optional[str] = None, indicator_id: Optional[str] = None,
                                    media_dir: Optional[str | Path] = None) -> dict[tuple[str, str], list[dict[str, Any]]]
delete_indicator_media(tenant_id: int, line: str, indicator_id: str, asset_id: str, *,
                           media_dir: Optional[str | Path] = None) -> bool
purge_indicator_entry_media(line: str, indicator_id: str, *, tenant_id: Optional[int] = None,
                                media_dir: Optional[str | Path] = None) -> int
resolve_indicator_media_file(tenant_id: int, line: str, indicator_id: str, asset_id: str, *,
                                 media_dir: Optional[str | Path] = None) -> Path

class IndicatorLibraryProvider:  # 实现 KnowledgeSnippetProvider 协议（has_documents / retrieve）
    # 接受可选 tenant_id / media_dir，命中片段透出 media_assets（不含宿主绝对路径）供 compose_bid_blueprint 挂载候选配图槽
    ...

class CompositeKnowledgeSnippetProvider:
    # 组合多 Provider（指标库优先、V2 历史标书库互补去重）
    ...
```

### 1.16 E42 / E44 标书评分预估与提分诊断（`core/bid_scorer.py`）

```python
# core/bid_scorer.py —— 评分细则统一抽取 + 三分层质量预估（Decimal 钳位 + verify_quote 强制溯源）+ .docx 诊断报告导出
collect_scoring_criteria_items(
    tender_path: str | Path,
    *,
    f1_res: Optional[dict[str, Any]] = None,
    client: Optional[Any] = None,
    tender_parsed_doc: Optional[Any] = None,
) -> dict[str, Any]
# 统一整合 F1 scoring_tables（.docx 100 分表）、scoring_prose 与 PDF 评分片段（复用 bid_composer._extract_pdf_scoring_items(..., include_price=True)
# 及括号型/三列尾分型 PDF 细则解析）；E44 新增跨行/公式价格分补全、大类汇总行防重计、
# 脏前缀剥离（_clean_factor_title 将前导大类拆入 section 字段）与标题优先分类，输出 criteria 列表及 declared_total_max / items_sum / score_scale_warning；
# E47 复用 tender_extractor 共享的 detect_declared_scoring_total / extract_prose_price_score / suppress_parent_rollup_criteria，
# 补强多包段边界隔离（第1包 vs 第2包）、连续评估正文优先于跨包碎片段、稀疏 PDF 片段自动切换段落行解析及成对括号保留

estimate_bid_score(
    tender_path: str | Path,
    bid_path: str | Path,
    *,
    f1_res: Optional[dict[str, Any]] = None,
    f2_res: Optional[dict[str, Any]] = None,
    f3_findings: Optional[list[Any]] = None,
    f4_findings: Optional[list[Any]] = None,
    blind_bid_findings: Optional[list[Any]] = None,
    client: Optional[Any] = None,
    tender_parsed_doc: Optional[Any] = None,
    bid_parsed_doc: Optional[Any] = None,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    cancel_check: Optional[Callable[[], None]] = None,
) -> dict[str, Any]
# E44 解析 bid_path 默认启用 ocr_images=True（100% 复用 Stage 1.5 .media.ocr.json 缓存识别内嵌证照与合同扫描件）并提取 .docx 整表块（cell._tc 去重）：
# ① price_formula：诚实标 status='pending_open_bid'、estimated_score=None（绝不捏造竞争对手开标报价基准）；
# ② objective_deduction：结合 F3/F4 检出、正文表格与图片 OCR 段落按 Decimal 扣减（下限 0，E44 新增三体系/ISO9001/14001/45001/27001 同义词组），模糊扣分规则诚实降级 status='need_llm'；
# ③ subjective_quality：_retrieve_verified_local_quotes 透传 client=client 至 hybrid_retrieve_windows 激活 L2 向量精排（无 embedding 配置静默回退 BM25），
#    叠加目录页/投标函清单隔离 + 章表结构化证据聚合（句边界收口，单批证据上限 4200 字），输出强制经 Decimal [0, max_score] 钳位与 verify_quote 核验；
# 汇总 veto_alerts（F2/F3/F4 + E43 source_module='BLIND_BID' 的 consequence='veto' 项）、top_priorities（Top-5 提分抓手）与固定免责声明 disclaimer

export_score_estimate_docx(
    estimate_result: dict[str, Any],
    output_path: str | Path,
    *,
    task_title: str = '标书体检任务',
) -> Path
# 导出《标书预估得分与提分诊断报告.docx》；封面与页眉双重强标注「AI 质量自评预估（非最终评委实际打分）」免责声明
```

### 1.17 E53 · 百页合标动态排版引擎（`core/doc_formatter.py`）

```python
# core/doc_formatter.py —— 阶段 A（受控局部窗规范抽取 + quote_verifier 溯源 + 国标回退）+ 阶段 B（纯确定性 OOXML 全书无损重排）
CN_FONT_SIZE_PT_MAP: dict[str, float]  # '初号': 42.0 .. '六号': 7.5（含小初/小一/小二/小三/小四/小五）
FORMAT_PRESETS: dict[str, dict[str, Any]]  # 'gov_standard' | 'bid_compact' | 'tech_modern' | 'blind_plain'

parse_cn_or_pt_font_size(raw: Any, *, default: float = 12.0) -> float
normalize_doc_layout_spec(
    raw: Any = None,
    *,
    base_preset: str = 'gov_standard',
) -> dict[str, Any]
locate_format_spec_windows(full_text: str, *, max_chars: int = 12000) -> list[dict[str, Any]]

extract_tender_layout_spec(
    tender_path: str | Path,
    *,
    client: Any = None,
    base_preset: str = 'gov_standard',
) -> dict[str, Any]
# 支持 .docx / .pdf / .txt，parse_document 强制 ocr_images=False；局部窗口 <= 12,000 字；
# 先确定性正则抽字号/行距/边距，可选 client.chat(model_tier='flash', temperature=0.0) 补充；
# 全量摘录强制过 verify_quote 校验，未过校验或缺失项回退 FORMAT_PRESETS[base_preset]

reformat_docx_document(
    input_docx_path: str | Path,
    output_docx_path: str | Path,
    spec: Optional[dict[str, Any]] = None,
    *,
    base_preset: str = 'gov_standard',
) -> dict[str, Any]
# 零 LLM 改写正文、input_docx_path 逐字节只读、通过同目录临时文件 + os.replace() 原子导出；
# 清除样式与 Run <w:rFonts> 主题属性（*Theme），显式跳过含 w:drawing/pict/object/fldChar/instrText/m:oMath 及复杂域边界 Run；
# 七重保护：封面区、横向节、图片段落、w:numPr/悬挂缩进、书签与 PAGEREF/TOC 域（注入 <w:updateFields w:val="true"/>）、
# cell._tc 表格字号隔离 + w:tblHeader + w:cantSplit、两级保守标题识别（严禁单级 1./（1） 误判为标题）；
# 暗标无损剥离（blind_mode_strip）仅去色/去底纹/清页眉页脚/禁新插 TOC，严禁删正文/图/既有 TOC 并输出 warnings；
# 返回 {'elapsed_ms', 'integrity_check', 'modified_counts', 'protected_counts', 'protected_samples', 'warnings'}（toc_inserted > 0 时剔除新插 TOC 段落比对正文守恒）
```

### 1.18 E54 · 全链路 Token 用量计量与参考单价（`core/llm_gateway.py`）

```python
# core/llm_gateway.py —— 仅新增只读定价表、Decimal 精算与可选 usage_hook 回调（严禁改动 E40 脱敏与内网锁）
get_effective_pricing_catalog() -> dict[str, Any]
# E54/E55：合并 config/models.yaml 各环境 pricing（prod 优先，忽略 currency/unit 元信息键，异常读盘兜底空表）；
# 统一归一化为元 / 百万 Tokens，返回
# {'currency': 'CNY', 'unit': 'per_1m_tokens', 'models': {model_name: {
#     'prompt_per_1m': str, 'completion_per_1m': str, 'prompt': str, 'completion': str}}}
# 其中 prompt/completion 为旧千 Token 兼容键（per_1m / 1000）；数字经 Decimal 去尾零格式化（零值 '0'，禁科学计数法）

LLMClient.__init__(
    self,
    env_config: dict,
    api_key: str,
    usage_hook: Optional[Callable[[dict[str, Any]], None]] = None,
)
LLMClient.set_usage_hook(cb: Optional[Callable[[dict[str, Any]], None]]) -> None
# total_usage() 在 with self._lock: 内深拷贝 by_model 返回，保持既有 prompt_tokens/completion_tokens/cost/calls/privacy_* 字段并新增
# total_tokens / cost_decimal / currency / priced_calls / unpriced_calls / by_model；
# chat_stream() 在字符估算覆盖 None 前记录 usage_estimated；usage_hook 在释放锁后于 try...except 内调用
```

### 1.19 E55 · 自定义模型单价与元 / 百万 Token 口径（`core/llm_gateway.py` & `backend/`）

```python
build_client_from_user_config(
    base_url: str,
    api_key: str,
    model_flash: str,
    model_flagship: Optional[str] = None,
    supports_reasoning_effort: bool = False,
    model_embedding: Optional[str] = None,
    supports_vision: bool = False,
    custom_pricing: Optional[dict[str, Any]] = None,   # E55：置于参数列表末尾，兼容既有位置参数调用
) -> LLMClient
# custom_pricing 形如 {'模型名': {'prompt_per_1m': '1.5', 'completion_per_1m': '6'}}（元/百万 Tokens，字符串化 Decimal）；
# 写入 env_config['pricing'] 并置 env_config['pricing_fallback_to_catalog'] = True；
# LLMClient 保存 self._pricing_fallback_to_catalog 并在 _calc_and_record_usage() 中透传给
# _resolve_model_pricing(pricing_map, model_name, *, fallback_to_catalog=False)：
#   1) 实例 pricing_map 大小写不敏感命中（忽略 currency/unit 元信息键）；
#   2) 无实例模型，或 fallback_to_catalog=True 且实例未命中时回查 config/models.yaml 默认参考价；
#   3) 均未命中返回未定价；计费公式 ((pt*p_in_1m + ct*p_out_1m) / 1_000_000).quantize('0.000001', ROUND_HALF_UP)
# _parse_pricing_entry 新口径 prompt_per_1m/completion_per_1m 至少一侧为合法非空 Decimal 时优先，否则旧键 prompt/completion × 1000
# 严禁触碰 E40 脱敏出口与 STRICT_INNER_MODEL_ONLY 内网锁逻辑

ensure_user_model_configs_e55_columns(bind_or_conn, *, auto_commit=True) -> list[str]
# backend/models.py：老库 user_model_configs 平滑补齐 custom_pricing_json JSON 列（不合并进 E24/E44 ensure；总表数仍 15）；
# 同时挂入 Base.metadata after_create 与 apply_sqlite_pragmas()；旧行读出 None 须由调用方以 `or {}` 防御
# ModelCustomPricingItem(prompt_per_1m: Optional[str], completion_per_1m: Optional[str])：空串视为 None，拒绝 NaN/Inf/负值/超 6 位小数/超 100000；
# ModelConfigUpsertRequest.custom_pricing: Optional[dict[str, ModelCustomPricingItem]] = None（None 保留旧值，显式字典含 {} 覆盖），
# 模型名去空白、键长 <=128、最多 16 键；ModelConfigOut 新增 custom_pricing 与 default_pricing_catalog（configured=False 也返回）；
# GET/PUT/POST /test/DELETE /api/model-config 与 worker.resolve_effective_llm_client 查询前均调用 ensure_user_model_configs_e55_columns；
# GET /api/reports/usage-summary 与 LlmUsageModelItemOut 新增 pricing_unit='per_1m_tokens' 与
# pricing_source: 'catalog'（在 models.yaml）/ 'custom'（不在 catalog 且 priced_calls>0）/ 'unpriced'，unit 单价改读 prompt_per_1m/completion_per_1m
```

---

## 2. 数据库 15 张表规格（backend/models.py）

> SQLAlchemy 2.0 风格；PostgreSQL 16 主库，`DATABASE_URL` 为 sqlite 时无缝回退（开发/单测）。
> 所有表含 `id`（自增主键）、`created_at`；更新型表另含 `updated_at`。时间一律 UTC。

| # | 表名 | 职责 | 关键字段（除公共外） |
|---|------|------|----------------------|
| 1 | `tenants` | 多租户投标部门 | `name`（唯一）、`is_active` |
| 2 | `users` | 用户与角色鉴权 | `tenant_id` FK、`username`（**全局唯一** unique=True）、`password_hash`(bcrypt)、`display_name`、`role`(admin/member)、`is_active`、`token_version`(Integer, 默认 1)、`last_login_at` |
| 3 | `bid_check_tasks` | 体检/控标任务主表 | `tenant_id`、`user_id`、`task_type`(pre_check/radar)、`title`、`status`、`progress`、`stage_detail`、`tender_filename`、`bid_filename`、`tender_path`、`bid_path`、`error_msg`、`stats_json`、`price_manual_json`、`config_json`、`llm_usage_json`、`score_estimate_json`、`started_at`、`finished_at`、`duration_json`、`delivered_at` |
| 4 | `bid_findings` | 检出风险明细 | `task_id` FK(级联删除)、`source_module`、`code`、`severity`、`category`、`clause_no`、`quote`、`bid_quote`、`quote_offset`、`quote_verified`、`page`、`message`、`suggestion`、`consequence`、`detail_json`、`feedback`、`feedback_note` |
| 5 | `bid_rule_configs` | 核查参数与自定义红线 | `tenant_id`、`name`、`price_cap`(Numeric 14,2)、`open_date`(Date)、`buyer_name`、`required_social_months_json`、`custom_redlines_json`、`is_default` |
| 6 | `company_certificates` | 企业证照效期台账 | `tenant_id`、`cert_name`、`cert_no`、`valid_until`(Date)、`is_long_term`(Boolean, 默认 False)、`warn_days`(默认 30)、`remark`、`attachment_name`、`attachment_path`、`attachment_size` |
| 7 | `qa_sessions` | F7 追问会话持久化 | `tenant_id`、`user_id`、`task_id`(可空 FK)、`title`、`tender_path`、`bid_path`、`messages_json`、`attachments_json` |
| 8 | `audit_logs` | 安全审计留痕 | `tenant_id`、`user_id`、`action`、`target`、`detail_json`、`ip` |
| 9 | `user_model_configs` | 用户级自定义模型配置 | `user_id`(唯一 FK)、`base_url`、`api_key_encrypted`、`model_flash`、`model_flagship`、`model_embedding`(可空，E44 复用主 URL/Key)、`custom_pricing_json`(JSON，E55 用户自定义模型单价，元/百万 Tokens)、`supports_reasoning_effort`(bool)、`supports_vision`(bool) |
| 10 | `regulation_laws` | E4 招投标法规主表 | `name`（唯一《...》全称）、`issuing_body`、`effective_date`、`source_url`、`article_count`、`content_hash`、`fetched_at`、`is_seed`(bool) |
| 11 | `regulation_articles` | E4 法规条文表 | `law_id` FK(级联删除)、`article_no`("第X条")、`article_title`(可空)、`content`(Text)、`content_hash`、`UNIQUE(law_id, article_no)` |
| 12 | `similarity_reports` | E36/E38/E51 多标书交叉比对报告 | `tenant_id`、`user_id`、`title`、`status`、`progress`、`stage_detail`、`error_msg`、`tender_filename`、`tender_path`、`bidders_json`、`pair_matrix_json`、`findings_json`、`ai_review_json`、`custom_keywords_json`、`analysis_meta_json`、`max_similarity_pct`(Numeric 5,2)、`risk_level`(low/medium/high)、`started_at`、`finished_at` |
| 13 | `bid_compose_drafts` | E37/E38 标书编制草稿与蓝图 | `tenant_id`、`user_id`、`skill_id`(可空)、`title`、`status`、`progress`、`stage_detail`、`error_msg`、`tender_filename`、`tender_path`、`compose_mode`(skeleton_v1/knowledge_draft_v2)、`blueprint_json`、`output_path`、`stats_json`、`started_at`、`finished_at` |
| 14 | `composer_skills` | E38/E41 F8 标书写作 Skill 规范库 | `tenant_id`、`user_id`、`name`、`description`、`biz_line`(general/security/maas)、`source_type`(builtin/custom/github/gitee/file)、`source_url`、`writing_instructions`(Text)、`layout_spec_json`、`is_builtin`、`is_default` |
| 15 | `llm_usage_logs` | E54 全链路 LLM Token 用量与参考成本明细 | `tenant_id` FK(`CASCADE`, `passive_deletes=True`)、`user_id` FK(`SET NULL`, 可空)、`module`、`target_id`、`call_type`(chat/chat_stream/embed)、`model_name`、`prompt_tokens`、`completion_tokens`、`total_tokens`、`estimated_cost`(Numeric 12,6, 可空未定价存 NULL)、`currency`、`pricing_matched`(bool)、`usage_estimated`(bool)、`created_at` |

---

## 3. backend 层横切约定

- 路由列表（13 组）：`auth`、`dashboard`、`checks`、`extract`、`deviation`、`radar`、`qa`、`rules`、`reports`、`model_config`、`regulations`、`similarity`、`composer`。
- E27 `duration_record` 新增 Stage 1.5 预解析耗时字段 `f_parse_ms`（保留 E11 既有 6 键 `f1_ms`/`f2_ms`/`f3_ms`/`f4_ms`/`grading_ms`/`total_ms`）；
- E30 协作式取消与活性心跳：`POST /api/checks/{task_id}/cancel`（`200` / `404` / `409 TASK_NOT_RUNNING`）、`BidTaskWorker._cancel_flags`（`_PipelineCancelled(BaseException)` / `PipelineCancelled` 统一穿透 core 降级块，连同 `POST /api/radar` 与 `/rescan` 消灭僵尸 `checking`）、SSE `progress`/`done`/`error` 帧携带 `updated_at`、`DELETE /api/checks/{task_id}` 对取消收尾中任务直接清理且运行中报错文案为 `"运行中任务请先中断后再删除"`，以及服务启动钩子 `recover_stale_tasks(session_factory=None) -> int`；
- E31 体检任务重命名与 QA 错误归类：`PATCH /api/checks/{task_id}`（`BidTaskRenameRequest`，多租户 `404` / 空标题 `422 EMPTY_TASK_TITLE` / 联动同步 `"{old_title} · 专家追问"` 默认会话标题 / `rename_check_task` 审计）；`/api/qa` 透出 `error_type: 'gateway' | 'tool_or_internal'` 区分网关异常（`502 QA_GATEWAY_ERROR`）与工具内部异常（`500 QA_EXECUTION_ERROR`）；
- E32 登录安全开关与轻量管理员账户接口：`GET /api/health` 与 `GET /api/auth/health`（`HealthOut`）新增 `show_demo_login: bool = False`（`resolve_show_demo_login()` 需 `SHOW_DEMO_LOGIN` 与 `SEED_DEMO_DATA` 均未关闭）；`UserProfileOut` 新增 `tenant_name: Optional[str] = None`（`AuthUser`/`/login`/`/me` 动态带出部门名）；新增 6 个 `require_admin` 端点 `GET/POST /api/auth/tenants`、`GET/POST /api/auth/users`、`PATCH /api/auth/users/{user_id}`、`POST /api/auth/users/{user_id}/reset-password`（严格 `role ∈ {'admin','member'}` 精确白名单校验 `422 INVALID_ROLE`、防自锁双护栏 `409 LAST_ADMIN_PROTECTED` 先于 `409 CANNOT_MODIFY_SELF`，及全量 `AuditLog` 无密码留痕）；
- E33 QA 检索深度上限放宽：`QaAskRequest.max_rounds` 由 `default=7, ge=1, le=8` 放宽为 `Optional[int] = Field(default=None, ge=1, le=12)`（默认 `None` 时按 `reasoning_effort` 自动匹配 `7 / 8 / 12` 思考回合上限，无挡位默认 `7`）；
- E34 快速通道响应透传：`QaAskResponseOut` 新增 `grounded: bool = True`、`fast_path: bool = False`、`route: Optional[str] = None`；`/api/qa/sessions/{id}/ask`、`/ask/stream` `done` 帧及 `_persist_qa_turn_locked` 写入 `messages_json` 同步透传（不改数据库表结构）；
- E35 管理增强与部署诚实化：`init_db` 拆为 `ensure_bootstrap_admin()`（无条件幂等保底，生产 `SEED_DEMO_DATA=0` 仅创建 `DEFAULT_TENANT_NAME` 默认 `'默认机构'` + `admin` + 中性空规则）与 `seed_demo_data()`；`get_current_user` 在 `db` 为 `Session` 且查无用户时强制抛 `401 USER_NOT_FOUND`；新增 `PATCH /api/auth/tenants/{tenant_id}`（`TenantUpdateRequest`、`rename_tenant` 审计）并扩展 `AdminUserUpdateRequest.username`（改名 `old_username`/`new_username` 审计）；`/api/rules/certificates/parse-file`（`CertificateParseOut`）新增 `cert_name_source`（`'ocr' | 'filename_fallback' | None`）与 `is_long_term_hint`；`CertificateUpsertRequest`/`CertificateOut`/`MatchedLedgerCertOut` 支持 `is_long_term`（落库哨兵 `9999-12-31`，接口与审计返回 `valid_until=None`、`days_remaining=None`）及老库 `ensure_company_certificates_e35_columns` 平滑加列；
- E36 多标书交叉比对：`backend/models.py` 新增第 12 表 `similarity_reports`（`SimilarityReport` 独立建表，零污染 `BidCheckTask`/`dashboard`）；新增第 12 组路由 `backend/routers/similarity.py`（`POST /api/similarity/compare`、`GET /api/similarity`、`GET /api/similarity/{id}`、`GET /api/similarity/{id}/export`、`DELETE /api/similarity/{id}` 级联删盘）；
- E37 标书编制输出与无损修订交付：`backend/models.py` 新增第 13 表 `bid_compose_drafts`（`BidComposeDraft`）；新增第 13 组路由 `backend/routers/composer.py`（`POST /api/composer/generate`、`GET /api/composer/drafts`、`GET /api/composer/drafts/{id}`、`GET /api/composer/drafts/{id}/download`、`DELETE /api/composer/drafts/{id}`）；`backend/routers/reports.py` 新增 `POST /api/reports/{task_id}/clean-bid`（`.pdf` 诚实拒收 `422 PDF_CLEAN_EXPORT_UNSUPPORTED`）与 `GET /api/reports/{task_id}/clean-bid/download`；
- E38 F8 写作 Skills、AI 动态编排与 E36 异步深层研判：`backend/models.py` 新增第 14 表 `composer_skills`（`ComposerSkill`）及 `ensure_similarity_reports_columns`/`ensure_bid_compose_drafts_columns` 老库幂等加列；`backend/worker.py` 新增 `BidTaskWorker.submit_background_job(job_key: str, fn, *, sync=False)` 支持字符串键（`'composer:{id}'`/`'similarity:{id}'`）异步队列与取消；`backend/main.py::recover_stale_tasks` 扩展重启复位 `BidComposeDraft` 与 `SimilarityReport`；`composer.py` 新增 `/skills` CRUD（`409 LAST_SKILL_PROTECTED`）、`/skills/preview-url`、`/skills/import-url`、`/skills/import-file` 与 `/drafts/{id}/cancel`（`/generate` 增 `skill_id`/`use_ai`/`async_run=False`）；`similarity.py` 移除 6 份上限仅校验 `>=2` 份并新增 `enable_ai_review`/`async_run=False`/`POST /{id}/cancel`；
- E39 F8 初稿质量精修与资格逐项附页：`backend/routers/composer.py` 在 `export_composed_bid_docx` 完成台账原件扫描图嵌入后、持久化 `blueprint_json` 前清洗剔除 `cert_row.attachment_path` 物理路径（保留 `matched_cert_id`/`has_embedded_image`/`role_label`），确保宿主机路径永不外泄；
- E40 合规底座双锁（网关三出口脱敏 + 内网模型锁 + 上传零 OCR 统计）：`backend/schemas.py` 新增 `PrivacyStatsOut` 并扩展 `BidTaskOut`/`ExtractChecklistOut`/`QaAttachmentOut` 可选 `privacy_stats`；`POST /api/checks`、`POST /api/extract` 与 `POST /api/qa/sessions/{id}/attachments` 返回 `privacy_stats` 且原盘文件保持逐字节不变；`backend/routers/model_config.py` 在 `STRICT_INNER_MODEL_ONLY=1` 时放行私网网段、`models.yaml` `envs.prod` 主机及 `INNER_MODEL_EXTRA_HOSTS` 白名单，拦截公网地址并返回 `HTTP 422 MODEL_HOST_FORBIDDEN`；`backend/worker.py::resolve_effective_llm_client` 在 strict 下忽略并告警存量公网 `UserModelConfig`、强制钉死 `prod` 内网网关；
- E41 双业务线专精 Skills 与常见指标标准应答库：`backend/models.py` 为 `composer_skills` 新增 `biz_line`（`general|security|maas`）及老库 `ensure_composer_skills_columns` 加列迁移；`backend/routers/composer.py` `ensure_builtin_composer_skills` 幂等为存量租户补种「网络安全与数据安全专精版」与「并行MaaS算力服务专精版」、新增 `GET /api/composer/indicators`（`BizLineIndicatorOverviewOut`）透出指标库与典型评分标准参考，并于 `POST /api/composer/generate` 新增 `use_indicator_library: bool = Form(default=False)`（开关开启或 `Skill.biz_line != 'general'` 时构造 `IndicatorLibraryProvider` 并与 V2 方案库叠加，在 `skeleton_v1` 与 `knowledge_draft_v2` 双模式均可注入）；
- E43 暗标信号识别与暗标防废标双模式：`backend/schemas.py` 新增 `BlindBidRequirementItemOut`/`BlindBidInfoOut` 并扩展 `ExtractChecklistOut.blind_bid_info`、`ComposeDraftSummaryOut.blind_bid_mode`；`backend/routers/extract.py` 无/有模型两路均透出 `blind_bid_info`；`backend/worker.py::_run_pipeline` Stage 3 接入 `scan_blind_bid_compliance` 并以 `source_module='BLIND_BID'` 入库 `BidFinding`（并在 `stats_payload` 记录 `is_blind_bid`/`blind_toc_forbidden`/`blind_bid_finding_count`）；`backend/routers/composer.py::generate_composed_draft` 新增 `blind_bid_mode: bool = Form(default=False)`、`blind_rules_json: Optional[str] = Form(default=None)`、`blind_custom_words_json: Optional[str] = Form(default=None)`（审计日志仅记开关/规则键与屏蔽词数量，严禁写明文屏蔽词）；
- E42 标书评分预估与提分建议：`backend/models.py` 为 `BidCheckTask` 新增 `score_estimate_json` 列与老库平滑加列守卫 `ensure_bid_check_tasks_e42_columns`（保持 14 张表不变），更新 `BidFinding.source_module` 行注释补入 `'BLIND_BID'`；`backend/schemas.py` 新增 `ScoreEvidenceQuoteOut`/`ScoreVetoAlertOut`/`ScoreCriterionItemOut`/`ScorePriorityItemOut`/`ScoreEstimateOut` 并扩展 `BidTaskOut.score_estimate_json`；`backend/routers/checks.py` 新增 `POST /api/checks/{task_id}/score-estimate`（支持 `async_run` 复用 `worker.submit_background_job(f"score:{task_id}", ...)`、拦截主任务运行中 `409 CHECK_TASK_RUNNING` 与重复评估 `409 SCORE_ESTIMATE_RUNNING`）、`GET /api/checks/{task_id}/score-estimate`（对进程重启遗留 `queued/running` 且不在 `worker._in_flight` 的快照自动懒收敛置 `'failed'`）与 `GET /api/checks/{task_id}/score-estimate/export`（未完成返回 `404 SCORE_ESTIMATE_NOT_FOUND`，记 `export_score_estimate` 审计；删除任务时级联清理 `output/score/{task_id}_*`）；
- E44 E42 评分精度精修、Rerank 向量通道与跨页任务通知：`backend/models.py` 为 `UserModelConfig` 新增 `model_embedding = Column(String(128), nullable=True)` 及老库平滑迁移 `ensure_user_model_configs_e44_columns`（保持 14 表不变，方案 A 同源复用主 `Base URL`/`API Key` 与 E40 内网/脱敏边界）；`backend/schemas.py` 扩展 `ModelConfigUpsertRequest`/`ModelConfigOut` 的 `model_embedding` 与 `ModelConfigTestOut` 的 `embedding_ok`/`embedding_message`；`backend/routers/model_config.py` 持久化 `model_embedding` 并在 `POST /api/model-config/test` 增加非阻断 `client.embed(['ping'])` 探活（失败不阻塞 Chat 主连通 `ok`）；`backend/worker.py::resolve_effective_llm_client` 注入 `model_embedding` 激活 F4/F7/E42 L2 混合检索精排；`core/price_extractor.py` 新增 `_extract_bid_letter_total` 并在《投标函》总价与《开标一览表》`bid_total` 不一致时输出 `BID_LETTER_TOTAL_MISMATCH`（`warning`）；
- E45 企业指标库终审台、F8 单章专项补写与合规脱敏扩展：`backend/routers/composer.py` 新增 6 个指标库管理端点 `GET/POST /api/composer/indicators/lines`、`POST /api/composer/indicators/entries`、`PUT/DELETE /api/composer/indicators/entries/{indicator_id}`、`POST /api/composer/indicators/approve`（写操作与签批均要求 `require_admin`、记 `AuditLog`、强制经 `_BID_MONEY_RE` 防造假锁，保持 14 表不变）；`POST /api/composer/generate` 与 `ComposeDraftSummaryOut` 新增 `compose_scope`（`'full' | 'section'`）、`target_section_topic`、`target_section_guidance`、`density_preset`（`'concise' | 'standard' | 'detailed'`）、`table_density`（`'rich' | 'moderate' | 'none'`）；`PrivacyStatsOut` 新增 `@model_serializer` 按需序列化 `phone_masked`/`email_masked`（`PRIVACY_MASK_CONTACT_ENABLED` 默认关闭时保持 2 键零回归，开启时输出 4 键，`LLMClient.total_usage()` 同步记录 `privacy_phone_masked`/`privacy_email_masked`）；
- E49 F1/F4 极速防卡死与双书传反拦截：`POST /api/checks` 新增可选 `ignore_role_check: bool = Form(default=False)`，上传期以 `ocr_images=False` 一次性解析并复用于传反检测与脱敏计数；命中双侧强倒挂立即回滚事务、清理上传临时目录并返回 `HTTP 422 (detail.code='ROLE_REVERSED', tender_filename, bid_filename, tender_detected_role, bid_detected_role, tender_evidence, bid_evidence, ...)`；前端 `checksApi.create` 增加可选 `ignoreRoleCheck?: boolean`，`CheckTaskList.vue` 经现有 `ElMessageBox.confirm` 提供「一键互换并创建」与「仍按原顺序强制创建」；`backend/worker.py` 为 `_on_f4_progress` 补齐 5 秒节流 `_emit_stage` 心跳并落库 F1 `>3000` 字 `NEED_MANUAL` 告警（`source_module='F1'`）；`core/hybrid_retriever.py` 对 L2 Embedding 启用 `batch_size=32` 分片调用；
- E46 企业自有 `.docx` 母版上传与样式套打：`backend/schemas.py` 新增 `ComposerTemplateOut`/`ComposerTemplateListOut` 并扩展 `ComposeDraftSummaryOut`（`template_id`/`template_name`）；`backend/routers/composer.py` 新增 `GET /api/composer/templates`、`POST /api/composer/templates`（1MB 分块流式限流 50MB、ZIP `PK\x03\x04` 魔数校验、0-OCR `inspect_docx_template` 扫描、租户目录 `data/composer_templates/{tenant_id}/` + `manifest.json` 原子落盘并禁止外泄宿主路径）与 `DELETE /api/composer/templates/{template_id}`（跨租户 404）；`POST /api/composer/generate` 新增 `template_id` 并置入双端硬互斥守卫（与 `blind_bid_mode=True` 返回 `422 BLIND_BID_TEMPLATE_CONFLICT`、与 `compose_scope='section'` 返回 `422 SECTION_COMPOSE_TEMPLATE_UNSUPPORTED`）；
- E57 企业母版零门槛升级与样式落地：`core/bid_composer.py` 扩展 `inspect_docx_template`/`_replace_placeholders_in_paragraph`/`_export_with_company_template` 支持 8 个精确白名单中文占位符（`【项目名称】`/`【项目编号】`/`【采购人】`/`【开标日期】`/`【正文插入处】`/`【报价表插入处】`/`【偏离表插入处】`/`【资格证明插入处】`，跨 `<w:r>` 保样替换，其他普通 `【...】` 原样放行且不入 `unknown_placeholders`，100% 兼容 `{{...}}`）、新增 `build_sample_company_template_docx() -> bytes`，`export_composed_bid_docx(..., style_profile_spec=None)` 真落地页边距/`H1~H4`/正文行距与首行缩进/表格字体字号（`style_only` 基于全新空白 `Document()` 零旧内容残留且暗标素颜绝对优先）；`backend/schemas.py` 新增 `ComposerTemplateUpdateRequest` 并扩展 `ComposerTemplateOut`/`ComposeDraftSummaryOut`；`backend/routers/composer.py` 在 `POST /templates` 同步吸取 E56 样式（`body_samples>=10` 且无锚点自动推荐 `style_only`，老 `manifest.json` 缺字段默认 `cover_and_style`）、新增 `GET /api/composer/templates/sample-docx` 与 `PATCH /api/composer/templates/{template_id}`（记 `update_composer_template` 审计）、`POST /generate` 仅对 `cover_and_style` 执行暗标/单章 `422` 互斥并冻结 `template_mode`/`template_style_spec` 至 `stats_json` 与蓝图供 E52 按需重导严格还原；
- E51 查重分组、可视化直跳对照与公开围标规则扩充：`backend/models.py` 为 `SimilarityReport` 新增 `custom_keywords_json` 与 `analysis_meta_json`（经 `_E51_SIMILARITY_NEW_COLS` 接入 `ensure_similarity_reports_columns` 与 `apply_sqlite_pragmas` 平滑迁移）；`backend/routers/similarity.py` `POST /api/similarity/compare` 新增 `groups_json` / `custom_keywords` 并在落盘与 `db.flush()` 前完成 `422 NO_COMPARABLE_GROUP` 校验（单文件组跳过不报错）、`POST /api/similarity/{id}/rerun` 保留 `group_name`/`custom_keywords` 且清理旧 `media/`、`GET /api/similarity/{id}/export` 透传 `analysis_meta_json`、新增 `GET /api/similarity/{id}/media/{image_key}`（租户隔离、`^[0-9a-f]{12,64}\.[a-z0-9]{2,5}$` 与 `is_relative_to` 穿越拦截、`nosniff` 及非网页预览格式转 `octet-stream` 下载）；`DELETE /api/similarity/{id}` 连同 `upload_dir/media` 级联删盘；
- E52 技术指标图文强绑定与偏离表正文 `PAGEREF` 动态页码：`backend/routers/composer.py` `/indicators` 与 `/indicators/lines` 透传当前 `tenant_id`、`POST /generate` 新增 `bid_role`（`'main'|'backup'`）与 `IndicatorLibraryProvider(..., tenant_id=tenant_id)`、`DELETE /indicators/entries/{indicator_id}` 连带调用 `purge_indicator_entry_media(..., tenant_id=None)` 清理全部租户孤儿截图；新增 `POST/DELETE /api/composer/indicators/entries/{indicator_id}/media`（`Depends(get_current_user)` + 严格 `tenant_id` 隔离 + `AuditLog`）、`GET /api/composer/indicators/media/{line}/{indicator_id}/{asset_id}`（租户鉴权、`nosniff`、防穿越）、`PUT /api/composer/drafts/{draft_id}/media-selections`（深拷贝 `blueprint_json` + `flag_modified` 并清缓存 `.docx`）；`GET /api/composer/drafts/{draft_id}/download` 触发按需重导前先内存深拷贝并从 `CompanyCertificate` 按 `matched_cert_id` 回填 `attachment_path`（`hide_media` 跳过，绝不写回 DB）且透传 `tenant_id=tenant_id` 保留 E39 证照图与 E52 选图；
- E53 百页合标动态排版引擎（零数据库表改动）：`backend/schemas.py` 新增 `FormatMarginsSchema` / `FormatHeadingLevelSchema` / `FormatHeadingsSchema` / `FormatBodySchema` / `FormatTableSchema` / `FormatHeaderFooterSchema` / `FormatProtectionSchema` / `DocLayoutSpecSchema` / `FormatPresetOut` / `FormatPresetListOut` / `FormatEvidenceItemOut` / `FormatExtractSpecOut` / `FormatIntegrityCheckOut` / `FormatAuditReportOut` / `FormatJobOut`（含 `elapsed_ms`）/ `FormatJobListOut`；`backend/routers/composer.py` 新增 6 组 `/api/composer/format/*` 端点：`GET /presets`、`POST /extract-spec`（支持 `.docx`/`.pdf`/`.txt` 或 `task_id`，`ocr_images=False`，1MB 分块 100MB 限流，`composer_format_extract` 审计）、`POST /apply`（严格仅限 `.docx` + `PK\x03\x04` 校验拦截 `422 INVALID_DOCX_FILE`，租户隔离目录 `data/composer_formats/{tenant_id}/{job_id}/` + 同目录临时文件 `os.replace()` 原子落盘，`composer_format_apply` 审计）、`GET /jobs`（按时间倒序）、`GET /jobs/{job_id}/download`（`is_relative_to` + `composer_format_download` 审计）与 `DELETE /jobs/{job_id}`（跨租户 `404` + `composer_format_delete` 审计），并由 `_cleanup_expired_format_jobs()` 在 `POST`/`GET /jobs` 与 `backend/main.py::lifespan` 自动清理过期作业目录；
- E54 全链路 Token 用量与参考成本统计：`backend/models.py` 扩容第 15 表 `llm_usage_logs`（`LlmUsageLog`，`Tenant.llm_usage_logs` 带 `passive_deletes=True`），`backend/database.py` 导出 `LlmUsageLog`；`backend/worker.py::resolve_effective_llm_client(session, user_id=None, *, tenant_id=None, module='other', target_id=None)` 提前提取 `db_bind = session.get_bind()` 绑定独立短 `Session` 落库钩子（SQLite 写临界区受 `_USAGE_DB_WRITE_LOCK` 保护并支持 `20ms/50ms` 重试，PG 无全局锁，不捕获已关闭外层 `session`），并提供 `call_resolve_effective_llm_client` 签名自检兼容既有 2 参 monkeypatch 测试桩，`_reset_task_for_rerun` 置空 `task.llm_usage_json` 并在 `delivered`/`cancelled`/`failed` 三终态回填归一化账本；8 组业务路由（`checks`/`composer`/`deviation`/`extract`/`qa`/`radar`/`reports`/`similarity`）均补传 `tenant_id`/`module`/`target_id`；`backend/routers/reports.py` + `schemas.py` 新增管理员专用 `GET /api/reports/usage-summary`（`LlmUsageSummaryOut`，纯 `Decimal` 聚合，`days`/`scope`/`module`）与 `GET /api/reports/usage-logs/export`（UTF-8 BOM CSV，`_sanitize_csv_cell` 防注入，记 `AuditLog(action='export_llm_usage')`）；
- 其余鉴权、多租户隔离、SSE 进度流、文件存储布局与统一错误格式约定保持不变。

---

## 4. 变更登记（追加，不删除）

| 日期 | 变更 | 登记人 |
|------|------|--------|
| 2026-11-05 | 初版：锁死 core 九类入口签名 + 9 表规格 + 横切约定 | 架构侧 |
| 2026-11-05 | B1 卡审前修订：① §1 降级声明按模块分列 ② users.username 改全局唯一 ③ bid_findings 增 detail_json 兜底列 ④ 令牌 payload 键名锁死 sub/tenant_id/role/exp | 架构侧 |
| 2026-11-05 | B1 验收修正：① users.username 落实全局唯一 ② create_token payload 仅留 sub/tenant_id/role/exp；保留 bid_quote 列与 BidFinding 只读属性 | 架构侧 |
| 2026-11-06 | E4 法规库与法条核验卡：① §1.10 新增 `core/regulation_library.py` 与 `core/regulation_crawler.py` 契约签名，F7 新增第 6 工具 `cite_regulation` ② §2 新增第 10、11 表 `regulation_laws` 与 `regulation_articles` ③ 挂载 `/api/regulations` 路由组 | 实现侧 |
| 2026-11-09 | E10 前端功能走查与并发稳定性卡：① `/api/radar` 补齐 `GET /api/radar`（历史列表）、`GET /api/radar/{task_id}`（回放 `RadarScanOut`）、`DELETE /api/radar/{task_id}` ② `DELETE /api/checks/{task_id}` 补齐运行中任务 `409 TASK_RUNNING` 拒删守卫与上传文件/导出产物级联清理 ③ `/api/regulations` 新增 `DELETE /api/regulations/laws/{law_id}`（`require_admin` 级联清理条文） ④ `/api/dashboard` 将 F1 提取条款数纳入 `defense_matrix` 统计 | 实现侧 |
| 2026-11-09 | E12 L2 混合检索激活：`build_client_from_user_config` 增加 `model_embedding: Optional[str] = None`、`LLMClient.embed()` 接入 L2 重排 | 架构侧 + 复查 |
| 2026-11-10 | E11 五阶段耗时统计卡：`bid_check_tasks` 新增 `started_at`/`finished_at`/`duration_json` 三列及方言感知平滑迁移 `ensure_bid_check_tasks_columns`；SSE progress 帧透传 `started_at` | 实现侧 + 验收 |
| 2026-11-10 | E15/E18 双轨页码大一统：`core/parser.py` `build_docx_page_spans`/`offset_to_docx_page` 联动统一页码上下文覆盖 F1/F2/F3/F4/F5/F6/F7；`search_tender`/`search_bid` 第 4 形参兼容 `list \| dict`；开标日期缺省自动正则回填 | 实现侧 + 验收 |
| 2026-11-10 | E16 交付中心升级：`/api/reports` 新增 `GET /api/reports/{task_id}/signoff`（终核签字单下载）与 `POST /api/reports/batch-zip`（多任务内容自选批量打包） | 实现侧 + 验收 |
| 2026-11-10 | E19 UX 体验修复与 F4 并发提速：`core/response_checker.py` 升级两阶段并发（受 `BIDGUARD_F4_CONCURRENCY` 环境变量控制，默认 4）；`ask_bid_expert` 与 `QaAskRequest`（`POST /api/qa/sessions/{id}/ask`）新增可选参数 `reasoning_effort`（`'low'\|'medium'\|'high'`） | 实现侧 + 交叉复查 |
| 2026-11-11 | E20 F1/F5/F6 体验与 Docker 端口共存：仅前端视图与 `docker-compose.yml`（`POSTGRES_PORT:-15432`）调整，core↔backend 签名零改动 | 实现侧 + 验收 |
| 2026-11-11 | E21 F7 多轮上下文与流式直播：`core/bid_react_agent.py` 新增 `history` 参数与流式入口 `ask_bid_expert_stream`，三挡推理映射智谱合法值 `low/high/max`（`max_rounds` 默认放开至 `7` 轮以支持 6 工具+1 `final`，仅调深度）；`backend/routers/qa.py` 同步与流式端点注入 `messages_json` 历史并新增 `POST /api/qa/sessions/{id}/ask/stream`（`QaAskRequest.max_rounds` 放宽至 `1..8` 默认 `7`） | 实现侧 + 验收修复 |
| 2026-11-11 | E22 LLM 网关思考参数防御加固：`LLMClient` 新增 `translate_reasoning_effort(value)`，`_is_thinking_reject` 升级为组合条件识别，`_build_extra_body()` 强制隔离 `reasoning_effort_map`，`chat()` 与 `chat_stream()` 共用剥参重试与单实例内存熔断（`_mark_effort_unsupported`）；`bid_react_agent._resolve_effort_and_rounds(..., client=None)` 向后兼容新增可选 `client` 形参 | 实现侧 + 验收 |
| 2026-11-12 | E23 开标日期全链路与工作区/工具修复：`core/tender_extractor.py` 新增通用 `extract_open_date_from_tender_text` / `extract_open_date_with_evidence` 并纳入 `build_review_checklist` 返回 `'open_date'` / `'open_date_source'` / `'open_date_quote'`；`core/tender_llm.py` 新增局部窗兜底 `extract_open_date_fallback_with_llm`（严格过 `verify_quote` + 日期一致性校验）与 `extract_tender_with_llm(..., *, open_date_fallback=False)`；`/api/extract`（`ExtractChecklistOut`）与 `/api/radar`（`RadarScanOut`）透出 `open_date` / `open_date_source` / `open_date_quote`；`POST /api/checks` 新增手填开标日严格 `YYYY-MM-DD` 日历校验（`HTTP 422 INVALID_OPEN_DATE`）；`backend/worker.py` 持久化 `open_date_source` 并在手填≠标书识别日时发出 `OPEN_DATE_MISMATCH` 预警；`core/bid_react_agent.py` 新增 `_coerce_action_input` 自动解包字符串化 JSON 并完善 `recalc_price` 缺失 `total_price` 校验提示 | 架构侧 + 验收 |
| 2026-11-12 | E24 F7 多文件与图片附件问答：`core/parser.py` 新增 `parse_qa_attachment` 低门槛解析入口（取消 `OCR_MIN_CHARS` 报错，`.ocr.txt` 缓存，保留 `parse_document` 不变）；`core/llm_gateway.py` 新增 `encode_image_for_vlm`（PyMuPDF `Pixmap` 真实像素探测 + 缩放降字节）、`supports_vision` 传参/单实例拒图熔断（`_is_vision_reject` / `_strip_image_blocks` / `_mark_vision_unsupported`）及图像占位 token 估算；`backend/models.py` 扩展 `qa_sessions.attachments_json` 与 `user_model_configs.supports_vision` 及方言感知迁移守卫（含 SQLite PRAGMA 启动自动检测）；`backend/routers/qa.py` + `schemas.py` 新增 `/attachments` 上传删除与配额校验（20MB/10个/100MB/单轮≤4图/INVALID_ATTACHMENT_ID）、级联删盘、`QaAttachmentOut`/`QaAskRequest`/`QaQuoteOut` 扩展；`backend/routers/model_config.py` + `worker.py` 全链路透传 `supports_vision`；`core/bid_react_agent.py` 扩至 7 工具（新增 `search_attachment`）、仅当轮附 `image_url`、`_verify_and_locate_quotes` 附件强制溯源/纯图降级、`_parse_llm_json(strict=False)` 容错、禁吐工具 JSON 与 `after_offset` 续检 | 实现侧 + 验收 |
| 2026-11-12 | E25 全链路工作流与台账运维补强：`backend/models.py` 为 `company_certificates` 新增 `attachment_name`/`attachment_path`/`attachment_size` 三列及 `ensure_company_certificates_columns` 方言迁移守卫；`backend/routers/deviation.py` 增加运行中任务 `409 CHECK_TASK_RUNNING` 拦截，`checks.py`/`worker.py` 重跑清理旧偏离表 sidecar；`radar.py` 新增 `POST /api/radar/{task_id}/rescan`；`qa.py` + `QaSessionOut` 新增 0-Token 上下文动态 `suggested_questions`；`regulations.py` 新增 `DELETE /api/regulations/articles/{article_id}`；`reports.py` 新增 `GET /api/reports/audit-logs/export`（UTF-8 BOM CSV + 公式注入转义）；`rules.py` 新增 `parse-file` OCR 预填与 `{cert_id}/attachment` 上传下载删除闭环 | 架构侧 + 验收 |
| 2026-11-12 | E26 招标所需证照清单与台账联动：`core/tender_extractor.py` 新增 0-Token `extract_required_certificates` 并纳入 `build_review_checklist` 返回 `'required_certificates'`；`core/qualification_scanner.py` 新增 `match_required_certificates_with_ledger`；`backend/schemas.py` 新增 `MatchedLedgerCertOut`/`RequiredCertItemOut`/`CertLedgerSummaryOut` 并扩展 `ExtractChecklistOut`；`backend/routers/extract.py` 按当前租户查询 `CompanyCertificate` 执行四态对账并返回台账匹配汇总 | 架构侧 + 验收 |
| 2026-11-13 | E27 真标书实战排障与交互体验深化：`core/parser.py` `parse_document` 新增可选 `ocr_images`/`progress_cb` 与 `.docx` 每 10 张 `.media.ocr.json` / 扫描 `.pdf` 每 5 页 `.ocr.json`（`partial=True` 断点续扫与原子落盘）；`core/price_extractor.py` `extract_price_cap` 新增 `package_no` 分包预算精准匹配并支持复用 `parsed_doc`/`tender_parsed_doc`；`core/qualification_scanner.py` 新增 `resolve_effective_social_requirement` 并扩展 `scan_qualifications(..., client=None, social_min_count=None)`（局部社保窗隔离 + 受控 LLM 语义鉴别）；`core/tender_extractor.py` 新增 `classify_invalid_clause_role`（§2.6 扩展 `_EVAL_COMMITTEE_RULE_RE` 兼容 `6、报价过低` 及残片）与 `extract_chapter4_procurement_requirements`（§2.6 新增 `_pick_procurement_chapter` 跳过前文短目录存根、`（1）/(1)/1.` 编号条支持及 Pattern B 收缩先于 600 字截断）；`core/response_checker.py` 区分 `eval_rule`/`submission_rule`（F4 降级 `info`+`none`，F5 默认过滤）、复合质保合并与 L651 `try/except` 单条降级；`core/deviation_exporter.py` `export_deviation_table` 新增 keyword-only `f4_result=None` 支持 0 额外 LLM 复用导出；`core/llm_gateway.py` 新增 `timeout`/`max_retries=0` 与私有 IP TUN 诊断提示；`backend/worker.py` 拆分 Stage 1.5 `f_parse_ms` 耗时与冷启动 `cached_hits=0` SSE 进度修正，并在 Stage 4 前调用 `build_and_cache_deviation_artifacts`（复用 `f4_result` 预生成 F5 docx 与 `_stats.json` 快照，同步给 `deviation.py`/`reports.py` 复用）；`backend/routers/qa.py` 新增 `DELETE /api/qa/sessions/{id}/last-turn` 及 `/ask` 502 `QA_GATEWAY_ERROR` 隔离 | 架构侧 + 实现 |
| 2026-11-16 | E28 F7 多会话并发流与重命名/首问自动命名补强：`backend/models.py` SQLite 新增 `PRAGMA busy_timeout=5000`；`backend/schemas.py` 新增 `QaSessionRenameRequest`；`backend/routers/qa.py` 新增 `_QA_DB_WRITE_LOCK` / `_persist_qa_turn_locked` 写锁串行化与 `PATCH /api/qa/sessions/{session_id}`（含隐藏别名与 `qa_rename_session` 审计），并将 `_is_default_session_title` 扩展到 `"{task.title} · 专家追问"` 占位标题的首问自动重命名；前端 `QaChatView.vue` 多会话 `cachedRuntimes` Map + Pinned/Projects 树形侧栏 + 行内/顶栏双击重命名及 `ExtractView.vue` F1 概览条通栏+Grid 布局对齐 | 架构侧 + 实现 |
| 2026-11-16 | E29 感知层升级与真标书 F2/F4/OCR 实战排障：`core/parser.py` 为 `ParsedDoc` 挂载内嵌图片 OCR 精确区间 `media_ocr_spans`；`core/response_checker.py` 新增目录区/OCR 历史合同隔离、全命中评分择优与短标题顺延截取；`core/price_sandbox.py` `_normalize_upper` 补全以 `元` 结尾省写 `整` 的写法；`core/price_extractor.py` 增补 `'合计'` 列、近 3 段表前标题、《开标一览表》横向合并表头跨列多行子标签取值，及 `NEED_MANUAL` 时 LLM 单元格坐标感知 + Python `verify_quote`/`Decimal` 重解析兜底；`backend/worker.py` 修复 Stage 1.5 全缓存/零帧 OCR 播报、透传 `client=client` 与 `stats_payload` 报价预填字段；前端 `PriceManualDialog.vue`/`CheckDetailView.vue`/`types.ts` 清除硬编码假数据改用真实预填 | 实现 |
| 2026-11-16 | E30 可中断流水线与活性心跳卡：`core/tender_llm.py` `extract_tender_with_llm`、`core/response_checker.py` `check_star_responses`/`run_response_check` 与 `core/rigging_radar.py` `scan_rigging_radar` 新增可选 `progress_cb: Optional[Callable[[int, int], None]] = None` 并透传取消 Signal（`response_checker` 并发池捕获 `BaseException` 立即 `pool.shutdown(wait=False, cancel_futures=True)`）；`backend/worker.py` 新增 `_PipelineCancelled(BaseException)`（别名 `PipelineCancelled`）、`BidTaskWorker._cancel_flags` 检查点（含 F1 fallback 前置上抛与 ≥5s 节流心跳帧 `"已判定 X / Y 条"`）、`updated_at` SSE 帧透传、清理 `BidFinding`/偏离表及重跑清旧 `stats_json`/`cancelled_by_user`；`backend/routers/checks.py` 新增 `POST /api/checks/{task_id}/cancel`（404/409/审计）与取消期立即 `DELETE`；`backend/routers/radar.py` 将 `POST /api/radar` 与 `/rescan` 接入 `_cancel_flags`（取消 409 `TASK_CANCELLED`、异常落 `failed` 无僵尸 `checking`）；`backend/main.py` 新增 `recover_stale_tasks` 启动恢复钩子；前端 `CheckDetailView.vue`/`CheckTaskList.vue`/`RadarView.vue`/`ExtractView.vue`/`SseProgress.vue`/`http.ts` 补齐中断入口与 120s 判活预警 | 实现 + 验收 |
| 2026-11-16 | E31 F7 算术沙盒容错、ReAct 工具异常自愈与体检任务重命名卡：`core/price_sandbox.py` 内置零依赖安全解析 `_parse_sandbox_amount`/`_parse_sandbox_qty`（支持逗号/货币前缀/万元换算/量词及科学计数法 `'3E+5'`）与结构化 `INVALID_PRICE_FORMAT` 降级（严禁反向导入 `price_extractor`），`amount_to_upper()` 同步安全解析；`core/bid_react_agent.py` `recalc_price` 兼容字段别名、`qty=1` 单双价互补标注 `derived`/`derived_fields`/`derived_warning`、`_safe_int_offset` 与 `ask_bid_expert_stream` 单工具 `try/except Exception` 转 `observation.error` 自愈（放行 `BaseException`）；`backend/routers/qa.py` 新增 `_classify_qa_exception` 区分 `gateway`(502 `QA_GATEWAY_ERROR`) 与 `tool_or_internal`(500 `QA_EXECUTION_ERROR`) 并在 SSE `error` 帧透传 `error_type`；`backend/schemas.py` + `backend/routers/checks.py` 新增 `PATCH /api/checks/{task_id}` 体检任务重命名（同步联动默认标题 `QaSession` 与 `rename_check_task` 审计）；前端 `types.ts`/`index.ts`/`QaChatView.vue`/`CheckTaskList.vue`/`CheckDetailView.vue` 完成结构化错误分流与双入口行内改名 | 实现 + 验收 |
| 2026-11-16 | E32 F7 轮数耗尽强制收口、登录页安全脱敏与轻量管理员用户管理卡：`core/bid_react_agent.py` 新增 `_FORCED_WRAPUP_PROMPT`、max-rounds 后追加 1 次强制收口 LLM 调用（防历史合同张冠李戴 + 强制过 `verify_quote` + `forced_final` 标记与异常/非工具文本优雅降级并透传 `BaseException`）；`backend/auth.py`/`main.py`/`schemas.py`/`routers/auth.py` 新增 `resolve_show_demo_login()`、`HealthOut.show_demo_login`、`UserProfileOut.tenant_name` 与 6 个 `require_admin` 部门/用户管理端点（`422 INVALID_ROLE` 白名单、`409 LAST_ADMIN_PROTECTED` 先于 `CANNOT_MODIFY_SELF` 双护栏及脱敏审计）；前端 `LoginView.vue` fail-closed 隐藏演示账号、新建 `UsersManageView.vue`（`/users` `requiresAdmin`）、`stores/auth.ts` 动态部门名与 `App.vue` 管理员入口 | 实现 + 验收 |
| 2026-11-16 | E33 F7 自主检索与并行工具调度卡：`core/bid_react_agent.py` 新增 `_extract_round_actions` 支持同轮批量 `actions`（上限 `MAX_PARALLEL_ACTIONS_PER_ROUND=4`）、`_dispatch_single_tool` + `ThreadPoolExecutor` 并发保序执行（透传 `BaseException`）、`_EFFORT_UPSTREAM_MAP` 与 `max_rounds: Optional[int] = None` 解耦为 `low=7/medium=8/high=12`（兼容显式传入 E21 契约）、及 `_update_stagnation_state`/`_build_round_feedback_message` 注入剩余回合预算与偏移桶同源空转提示；`core/hybrid_retriever.py` 按 `doc_sha` 加分段锁并原子 `os.replace()` 写入 `.emb.npy`；`backend/schemas.py` `QaAskRequest.max_rounds` 放宽至 `Optional[int] = Field(default=None, ge=1, le=12)`；前端 `types.ts`/`QaChatView.vue`/`ReActSteps.vue`/`QaMessageList.vue` 移除 `max_rounds:7` 硬编码、区分思考回合与步数展示并补全 `search_attachment` 标签 | 实现 + 验收 |
| 2026-11-16 | E34 F7 快速通道判定卡：`core/bid_react_agent.py` 扩展 `_REACT_SYSTEM_PROMPT` 放行三类直答并新增 `MAX_UNGROUNDED_BOUNCE_PER_TURN = 1`、`_PROJECT_VERIFY_SIGNAL_RE`、`_REORG_META_RE`、`_should_bounce_first_round_ungrounded`（覆盖首轮 `final` 与纯文本裸答、要求 `bool(formatted_history)` 防空会话整理绕过、`r_idx < limit`、带图不回弹），done 帧透出 `grounded`/`fast_path`/`route`；`backend/schemas.py` `QaAskResponseOut` 与 `backend/routers/qa.py`（`/ask`、`/ask/stream` 与 `_persist_qa_turn_locked` `messages_json`）全链路透传；前端 `types.ts`/`QaChatView.vue`/`QaMessageList.vue` 在 `grounded === false` 时渲染「未检索标书原文 · 仅供参考」提示徽标 | 实现 + 验收 |
| 2026-11-17 | E35 管理增强与部署诚实化卡：`backend/database.py` 将 `init_db` 拆为无条件幂等 `ensure_bootstrap_admin()`（`SEED_DEMO_DATA=0` 仅创建 `DEFAULT_TENANT_NAME` 默认 `'默认机构'` + `admin` + 中性空规则，清理 L337 错位门禁）与 `seed_demo_data()`；`backend/auth.py` 修复 `get_current_user` 在 `db` 为 `Session` 且 `user_obj is None` 时不再跌落 `id=None` 兜底而直接抛 `401 USER_NOT_FOUND`；`backend/routers/auth.py` + `schemas.py` 新增 `PATCH /api/auth/tenants/{tenant_id}`（`TenantUpdateRequest`、`rename_tenant` 审计）并扩展 `AdminUserUpdateRequest.username`（`409 USERNAME_EXISTS`/`422 INVALID_USERNAME`/`old_username`/`new_username` 审计）；`backend/models.py` `CompanyCertificate` 新增 `is_long_term`、`ensure_company_certificates_e35_columns` 与 `_ensure_table_columns_generic(..., auto_commit=False)` 修正在 `after_create` 连续加列触发事务提前关闭缺陷；`backend/routers/rules.py`（`CertificateParseOut` 增 `cert_name_source` / `is_long_term_hint`、`CertificateUpsertRequest`/`CertificateOut`/`MatchedLedgerCertOut` 支持 `is_long_term` 落 `9999-12-31` 哨兵且对外/审计恒返 `valid_until=None`/`days_remaining=None`）与 `dashboard.py` 适配长期证照；`core/qualification_scanner.py` `match_required_certificates_with_ledger` 适配 `is_long_term=True` 恒判 `valid` 且排在有限日期前；前端 `UsersManageView.vue`（部门重命名/账号 `username` 重命名提醒及改自身登出/默认隐藏已禁用账号）、`RulesAndCertsView.vue`（清空硬编码假日期+文件名兜底警示+长期有效开关）与 `ExtractView.vue`（长期有效展示）全链路同步 | 实现 + 验收 |
| 2026-11-17 | E36 多标书交叉比对与相似度分析卡：新增 `core/bid_similarity.py` 五维 0-Token 引擎（底层元数据/内嵌图片 SHA256、剥离可选招标底稿与套话的净正文 8-gram Jaccard 与 ≥25 字连续句溯源、非标外部实体/乱码碰撞、关键主体碰撞与手机号/18 位身份证号强制前 3 后 4 脱敏、`Decimal` 规律报价检测及 `.docx` 报告导出）；`backend/models.py` 新增第 12 表 `similarity_reports`；新增 `backend/routers/similarity.py`（`/api/similarity` 对比/列表/详情/导出/级联删盘）；前端新增 `/similarity`（`SimilarityCheckView.vue`「多标书交叉比对」） | 实现 + 验收 |
| 2026-11-17 | E37 标书编制输出与无损修订交付卡：新增 `core/bid_composer.py` 统一蓝图 IR（V1 零幻觉骨架/长期证照台账/Decimal限价占位锁/★▲偏离预置 + V2 可插拔 `KnowledgeSnippetProvider`/`LocalKnowledgeSnippetProvider` 与优雅回退）；`core/redline.py` 提取共享 `_locate_and_split_quote_runs` 并新增 `export_clean_revised_docx`（Run 级保留样式原位替换、彻底剥离 `w:comment*`/`comments*.xml`、漏应答诚实计入 `manual_pending_items`）；`backend/models.py` 新增第 13 表 `bid_compose_drafts`；新增 `backend/routers/composer.py`（`/api/composer`）及 `/api/reports/{task_id}/clean-bid`（`.pdf` 返回 `422 PDF_CLEAN_EXPORT_UNSUPPORTED`）；前端新增 `/composer`（`BidComposerView.vue`）及详情/交付快捷按钮 | 实现 + 验收 |
| 2026-11-18 | E38 F8 写作 Skills 与 AI 动态编排及 E36 异步深层研判卡：新增 `core/composer_skills.py`（3 套内置 Skill、YAML/MD 与 JSON 解析钳位、SSRF 白名单、GitHub→Gitee 优雅降级导入与离线 `EXTERNAL_SKILL_UNREACHABLE`）；`core/bid_composer.py` 修复 `eval_rule`/评分细则 Part 4 串行污染、打通 LLM 动态构章（`_plan_chapters_with_llm` + 覆盖率兜底守卫）与并发分节撰稿（`_draft_chapter_with_llm` / `_draft_deviation_with_llm` + `_UNGROUNDED_MONEY_RE` 防金额/合同幻觉）及独立居中封面/原生 Heading/TOC 域动态排版（`append_checklist_at_end` 内外分离）；`core/bid_similarity.py` 解除 6 份上限并新增 `run_similarity_ai_review`（双侧 `verify_quote` 严审与禁洗稿合规锁）；`backend/models.py` 新增第 14 表 `composer_skills` 及 `ensure_*` 老库平滑加列；`backend/worker.py` 新增 `submit_background_job` 与 `recover_stale_tasks` 扩展；`composer.py`/`similarity.py` 全链路打通异步队列/中断取消；前端 `App.vue` `<keep-alive>` 纳入双视图、`BidComposerView.vue`（Skill 弹窗与分组抽屉）与 `SimilarityCheckView.vue`（不限份数与 AI 复核）同步收尾 | 实现 + 验收 |
| 2026-11-18 | E39 F8 初稿质量精修与资格证明逐项附页增强卡：`core/bid_composer.py` 新增 `_draft_chapter_with_llm` 单章瞬时失败最多 2 次自动重试（`PipelineCancelled` 直通穿透）、`_strip_duplicate_leading_title` 剥离重复章标题首行、`_is_procedural_topic` / `_extract_pdf_scoring_items` 清除目录与投标须知/澄清/计分方法噪音并精准提取 PDF 评分细则、解除 L483/L486/L603/L645 四处截断（偏离表分批 ≤12 条全量覆写），以及第二部分同名证照按角色合并去重（`必交资格 / 加分参考`）与「2.0 总览索引表 + 2.1~2.N 逐项独立附页（自动居中嵌入 PNG/JPG 原件扫描图，PDF 示装订框，缺省示 A4 全幅粘贴框）」；`backend/routers/composer.py` 在持久化 `blueprint_json` 前剥离宿主机 `attachment_path`；`BidComposerView.vue` 第二部分增加角色级别与附页形态预览列 | 实现 + 验收 |
| 2026-11-18 | E40 合规底座双锁卡：新增 `core/privacy_sanitizer.py`（18 位 GB 11643 身份证校验 + 语境银行卡/对公账号等长幂等掩码、`scan_document_file` 强制 `ocr_images=False`）；`core/llm_gateway.py` 于 `chat()`/`chat_stream()`/`embed()` 三个总出口统一挂载脱敏（保全 `image_url` 多模态结构、`PRIVACY_SANITIZE_ENABLED` 开关、`total_usage()` 记录 `privacy_id_masked`/`privacy_bank_masked`）并新增 `STRICT_INNER_MODEL_ONLY` + `INNER_MODEL_EXTRA_HOSTS` 内网防外泄锁定（放行私网/prod/白名单、禁 `demo` 回退、拒接公网 `UserModelConfig`）；`backend/routers/model_config.py` 新增公网拦截 `422 MODEL_HOST_FORBIDDEN`；`backend/worker.py::resolve_effective_llm_client` 忽略存量公网配置告警回退 `prod`；`backend/schemas.py`、`checks.py`、`extract.py`、`qa.py` 新增只读 `privacy_stats` 回显且原盘文件字节零改动；前端 `types.ts`、`CheckTaskList.vue`、`ExtractView.vue`、`QaChatView.vue` 同步提示已保护数量 | 实现 + 验收 |
| 2026-11-18 | E41 双业务线专精 Skills 与常见指标标准应答库卡：新增 `core/indicator_library.py`（`common/security/maas` 三层指标架构 + `IndicatorLibraryProvider` 0-Token BM25/同义词三级门控与跨线隔离 + `CompositeKnowledgeSnippetProvider` + `get_biz_line_indicator_overview` 评分参考输出 + `_BID_MONEY_RE` 禁具体报价硬锁）；新增 `data/rules/indicator_library/{common,security,maas}_indicators.json` 与只产出草稿的 `scripts/build_indicator_library.py`；`core/composer_skills.py` 扩至 5 套内置预设并支持 `biz_line`；`core/bid_composer.py` 放行显式 `knowledge_provider` 于非 V2 模式生效、透传 `scoring_ref`/`notice`；`backend/models.py` 扩展 `composer_skills.biz_line` 与 `ensure_composer_skills_columns`；`backend/routers/composer.py` + `schemas.py` 幂等补种存量租户新 Skill、新增 `GET /api/composer/indicators`、扩展 `POST /api/composer/generate` `use_indicator_library` 接线；前端 `types.ts`、`index.ts`、`BidComposerView.vue` 完成业务线徽标、指标开关与典型评分标准预览卡片（零新增 Element Plus 组件） | 实现 + 验收 |
| 2026-11-18 | E43 暗标信号识别与暗标防废标双模式卡：`core/tender_extractor.py` 新增 `extract_blind_bid_requirements` 并挂入 `build_review_checklist['blind_bid_info']`；`core/qualification_scanner.py` 新增 `scan_blind_bid_compliance`（`source_module='BLIND_BID'`，全图禁令判 `veto`、仅禁 Logo 诚实降级 `BLIND_BID_NEED_MANUAL`，含 OOXML `w:shd`/粗斜体/`TOC` 检查）；`core/bid_composer.py` 为 `compose_bid_blueprint`/`export_composed_bid_docx` 新增 `blind_bid_mode`/`blind_rules`/`blind_custom_words`/`bidder_hints`、保守 `_apply_blind_bid_sanitization` 及 `_strip_docx_ooxml_special_styles` 素颜渲染（清零页眉页脚/底纹/粗斜体/`TOC`/扫描图片）；`backend/schemas.py`/`extract.py`/`worker.py`/`composer.py` 贯通暗标检测入库与脱敏审计；前端 `types.ts`/`index.ts`/`ExtractView.vue`/`BidComposerView.vue` 完成暗标红线警告一键跳转与 6 项屏蔽规则+自定义词工作台（零新增 Element Plus 组件） | 实现 + 验收 |
| 2026-11-18 | E42 标书评分预估与提分建议卡：`core/bid_composer.py` 为 `_extract_pdf_scoring_items` 新增 `include_price: bool = False` 开关；新增 `core/bid_scorer.py`（`collect_scoring_criteria_items` 统一 `.docx`/`.pdf` 表格与段落评分细则并输出 `score_scale_warning`、`estimate_bid_score` 三分层质量预估 + `Decimal` 钳位 + `verify_quote` 强制溯源 + `veto_alerts` 聚合 F2/F3/F4/E43 `BLIND_BID_*` + `top_priorities` Top-5 提分抓手、`export_score_estimate_docx` 封面与页眉双重免责声明）；`backend/models.py` 为 `BidCheckTask` 新增 `score_estimate_json` 与 `ensure_bid_check_tasks_e42_columns`（14 表不变）；`backend/schemas.py` + `backend/routers/checks.py` 新增 `POST/GET /api/checks/{task_id}/score-estimate`（含 `409 CHECK_TASK_RUNNING`/`SCORE_ESTIMATE_RUNNING` 与重启遗留态懒收敛）与 `GET /api/checks/{task_id}/score-estimate/export`；前端 `types.ts`/`index.ts`/`CheckDetailView.vue` 新增评分预估与提分诊断面板（常驻免责声明横幅，零新增 Element Plus 组件） | 实现 + 验收 |
| 2026-11-19 | E44 E42 评分精度精修、Rerank 向量通道与跨页任务通知卡：`core/bid_scorer.py` 补全 PDF 跨行/公式价格分抽取、剥离脏前缀并拆分 `section`、修复标题优先分类、启用 `ocr_images=True` 复用 `.media.ocr.json` 识别 ISO9001 等证照扫描件、新增目录页/投标函清单隔离与 `.docx` 整表（`cell._tc` 去重）章表结构化聚合，并向 `hybrid_retrieve_windows` 透传 `client=client` 激活 L2 精排；`core/price_extractor.py` 新增 `_extract_bid_letter_total` 输出 `BID_LETTER_TOTAL_MISMATCH`（`warning`）；`backend/models.py`/`schemas.py`/`routers/model_config.py`/`worker.py` 新增 `user_model_configs.model_embedding`（14 表不变，方案 A 复用主 URL/Key 与非阻断 `/test` `embedding_ok` 探活）并在 `config/models.yaml` `prod.models` 追加注释占位；前端新增 `stores/notifications.ts`、`App.vue` 顶栏 `<el-popover>`/`<el-badge>` 通知中心与 `ElNotification` 跨页提醒（接线五大耗时任务）及 `ModelSettingsView.vue` 向量精排模型配置（`components.d.ts` 仅增 `ElBadge`/`ElPopover`） | 实现 + 验收 |
| 2026-11-19 | E45 企业指标库终审工作台、F8 单章专项补写与合规脱敏扩展卡：`core/indicator_library.py` 新增 `list_indicator_lines`/`create_indicator_line`/`upsert_indicator_entry`/`delete_indicator_entry`/`approve_indicator_line`（全字段强制经 `_BID_MONEY_RE` 防造假锁、原子写盘、内容改动自动打回 `pending_human_review`）；`core/bid_composer.py` 新增 `compose_scope='full'\|'section'`、`target_section_topic`、`target_section_guidance`、`density_preset`、`table_density` 与 `tender_scoring_focus`（单章模式跳过整书封面/资质/报价/偏离表，叠加暗标 `blind_bid_mode`、多参考附件与企业指标库注入）；`core/privacy_sanitizer.py` + `core/llm_gateway.py` 新增 `PRIVACY_MASK_CONTACT_ENABLED` 可选 11 位大陆手机号与邮箱等长幂等脱敏（默认 `'0'` 零回归）；`backend/routers/composer.py` + `schemas.py` 新增 6 个 `require_admin` 指标库管理端点并扩展 `/api/composer/generate`；前端 `RulesAndCertsView.vue` 新增第 ④ 页签指标库终审台、`CheckDetailView.vue` Top-5 提分抓手一键带参跳转、`BidComposerView.vue` 新增 WPS 风格单章专项与密度/评分对照栏 | 实现 + 验收 |
| 2026-11-20 | 第一/二批安全加固与生产运维优化：`backend/main.py` 修复 `/api/files` 跨租户越权（分 `deviation`/`redline`/`score`/`composer`/`similarity`/`deliver` 校验租户与表记录归属）并补全 500 兜底异常 `logger.exception` 堆栈日志；`backend/routers/reports.py` 将 `batch-zip` 隔离落盘至 `output/deliver/batch/{tenant_id}/` 使 `download_url` 恢复可用并新增 `_cleanup_expired_batch_zips` 过期清理；`backend/models.py`/`database.py`/`auth.py`/`routers/auth.py` 新增 `User.token_version`（含 `ensure_users_columns` 老库平滑加列），随改密/重置密码/禁用/角色部门用户名变更自增并即时 `401 TOKEN_REVOKED` 吊销旧令牌；`GET /api/health` 与 `GET /api/auth/health`（`HealthOut.database`）接入 `SELECT 1` 探活（异常返回 `503`）；`backend/utils/uploads.py` 落地 1MB 分块流式上传限流并在超限时立即中止清理；同步 Nginx 安全头/Gzip/静态缓存、前端路由全量懒加载与 `docker-compose.prod.yml` | 实现待验 |
| 2026-11-23 | E47 段落型非表格评分细则提取精修卡：`core/llm_gateway.py` 为 `LLMClient.chat` 新增 `temperature: Optional[float] = None`（默认 `0.2`）与 `_is_temperature_reject` 自动回退 `0.2`（与 E22 thinking/vision 判定正交隔离）；`core/tender_extractor.py` 新增 `detect_declared_scoring_total`、`extract_prose_price_score`、`suppress_parent_rollup_criteria` 与 `compute_score_conservation`，并接入 `build_review_checklist['score_conservation']`；`core/tender_llm.py` `extract_scoring_with_llm` 锁定 `temperature=0.0`（`_call_scoring_chat` 签名自检兼容旧桩）、表格与段落双路径自动拼合缺失价格分、父子汇总防重计与至多 1 次有界定额重抽（诚实告警不凑分，返还 `score_conservation`）；`core/bid_scorer.py` 共享 `tender_extractor` 三辅助函数，修补多包段边界隔离、连续评估正文优先于跨包碎片段、稀疏片段降级与 `_clean_factor_title` 成对括号保留 | 实现 + 验收 |
| 2026-11-23 | E48 F3/F4 废标真雷扩展与附条件条款降级及偏离拆码卡：`core/qualification_scanner.py` 新增 `extract_tender_buyer_and_sme_policy`、`extract_bidder_company_name` 与 `_scan_declaration_entity_mismatch` 产出 `DECLARATION_ENTITY_MISMATCH`（自填投标人恒判 `error`，错填第三方命中专门面向中小企业升级 `error`）；`core/response_checker.py` 新增附条件条款 `NEED_MANUAL`（`warning`）诚实降级、进度/里程碑表 `T+n` 横向及跨招标交付期交叉比对（`CONTRADICTION`，排除时区/分钟/钟点/清算）与 `scope` 拆分；`core/deviation_exporter.py` 兼容 `NEGATIVE_DEVIATION`/`NEED_MANUAL`；`backend/worker.py` 规范落库拆码并分流 `resolve_f3_suggestion`/`resolve_f4_category_and_suggestion`；`frontend/src/components/RiskCard.vue` + `CheckDetailView.vue` + `core/bid_scorer.py` 更新标签与双栏摘录框标题 | 实现 + 验收 |
| 2026-11-24 | E49 F1/F4 极速防卡死与双书传反拦截卡：`core/tender_extractor.py` 对 `Pattern C` 超长块按子节头/换行句号收口 `<=1800` 字并新增 0-Token `detect_tender_bid_role` / `check_tender_bid_role_swap`（前 25,000 字剥离招标空白格式章）；`core/tender_llm.py` 判定窗 `<=2000` 字囊括全部后果句、`>=800` 字免默写直留原文、单条 `except Exception` 降级透传 `BaseException`、`>3000` 字标 `need_manual`；`core/llm_gateway.py` 扩展 `chat(..., timeout, max_retries, retry_on_timeout)` 与 `embed(..., timeout=15.0)`（隔离 E40 三出口并保 E22/E24/E47 400 自愈）；`core/response_checker.py` 压缩去重 Prompt 且必保 E48 前提条件句、长条款直留 `raw_req_quote`、默认 `BIDGUARD_F4_CONCURRENCY=8`、F1/F4 统一读取 `BIDGUARD_BATCH_LLM_TIMEOUT`（默认 `45.0s` + `retry_on_timeout=False`）；`core/hybrid_retriever.py` 增加 `batch_size=32` 向量分片；`backend/worker.py` 补 `_on_f4_progress` 5 秒心跳与 F1 `NEED_MANUAL` 落库；`backend/routers/checks.py` 新增 `ignore_role_check` 与 `422 ROLE_REVERSED`；前端 `types.ts`/`index.ts`/`CheckTaskList.vue` 接入一键互换（零模板新组件） | 实现 + 验收 |
| 2026-11-24 | E46 F8 企业自有 `.docx` 母版上传与样式套打卡：`core/bid_composer.py` 新增 `inspect_docx_template`（正文/`cell._tc` 表格/6 类页眉页脚 0-OCR 占位符扫描）、`_replace_placeholders_in_paragraph` 跨 `<w:r>` 保样替换与 `[待人工填报：...]` 缺省兜底、`_render_blueprint_section` 与 `_export_with_company_template`（`{{BIDGUARD_*}}` 原位防重插 + 无锚点文末分页追加 + 缺失样式兜底）及 `blind_bid_mode` / `compose_scope='section'` 互斥守卫；`backend/schemas.py` + `backend/routers/composer.py` 新增 `/api/composer/templates` CRUD（流式 50MB 限流/`PK\x03\x04` 校验/租户目录隔离/`manifest.json` 原子写盘）与 `/generate` `template_id` 双端 `422` 硬互斥；前端 `types.ts`/`index.ts`/`BidComposerView.vue` 完成母版管理与互斥联动（零新增 Element Plus 组件） | 实现 + 验收 |
| 2026-12-09 | E51 查重分组、可视化直跳对照与公开围标规则扩充卡：`core/bid_similarity.py` 扩展 `extract_file_fingerprint`（纯只读采入扩展名统一小写+`jpeg->jpg`、`previewable`、尺寸/页码/`r:embed` 偏移、`app.xml` `template` 与 `w:ins`/`w:del`/`comments` 修订作者）、`analyze_bid_similarity`（`group_name` 同组配对+单文件组跳过、`custom_keywords` 上限 50 词脱敏上下文、`media_output_dir` 按需落盘上限 60 组+`truncated`、`CUSTOM_KEYWORD_COLLISION` / `SAME_DOC_TOOL_PRODUCER` / `SAME_REVISION_AUTHOR` / `ABNORMAL_ZERO_PRICE_SYNC` 护栏规则、`_find_shared_passages` 增补 60 字脱敏前后文）与 `export_similarity_report_docx`；`backend/models.py` 扩展 `SimilarityReport` `custom_keywords_json`/`analysis_meta_json` 及 `ensure_similarity_reports_columns` / `apply_sqlite_pragmas` 迁移；`backend/routers/similarity.py` + `schemas.py` 完成前置 `422 NO_COMPARABLE_GROUP`、重跑清理与恢复、`export` 透传、`/media/{image_key}` 鉴权拉取；前端 `types.ts`/`index.ts`/`SimilarityCheckView.vue` 完成目录批量导入（`.docx`/`.pdf`/`.txt`）、分组敏感词上传、总览直跳与左右原图/文本高亮对照 | 实现 + 验收 |
| 2026-12-09 | E52 技术指标图文强绑定与偏离表动态页码卡：`core/indicator_library.py` 新增按 `tenant_id` 隔离的指标截图仓（`data/indicator_media/{tenant_id}/`，`jpeg->jpg` 归一、`caption`/`feature_tags` 强制过 `_BID_MONEY_RE` 防造假锁、`attach_indicator_media` / `list_indicator_media_for_tenant` / `delete_indicator_media` / `purge_indicator_entry_media` / `resolve_indicator_media_file`）并扩展 `IndicatorLibraryProvider`/`get_biz_line_indicator_overview`/`list_indicator_lines` 接收 `tenant_id`/`media_dir`；`core/bid_composer.py` 新增 `bid_role`（`'main'|'backup'`）、第五部分挂载 `media_candidates`（默认 `selected=False` 防盲插，确定性嵌图带图题或留占位槽，暗标严禁嵌图）、在 `s5_blocks` 构建且完成 `_san()` 脱敏后映射 `s4_blocks` 偏离表目标章节与 `bg_resp_NNN` 书签，以及 `export_composed_bid_docx`/`_export_with_company_template` 新增 `tenant_id`/`media_dir` 参数、扫描现有 `w:bookmarkStart/End` 最大整型 `w:id` 从 `max_id+1` 注入成对书签、偏离表第 6 列写入原生 `PAGEREF` 域及 `settings.xml` `<w:updateFields w:val="true"/>`；`backend/routers/composer.py` + `schemas.py` 开放登录态租户媒体上传删除拉取端点、管理员全局删条跨租户清孤儿媒体、草稿 `PUT /media-selections`（深拷贝+`flag_modified`+清缓存）及 `/download` 按需重导内存回填 `CompanyCertificate.attachment_path`（`hide_media` 跳过）；前端 `types.ts`/`index.ts`/`RulesAndCertsView.vue`/`BidComposerView.vue` 完成自助截图管理、主副标切换、选图确认与偏离表正文引用展示 | 实现 + 验收 |
| 2026-12-10 | E53 百页合标动态排版引擎卡：新增 `core/doc_formatter.py`（阶段 A：`parse_cn_or_pt_font_size`/`normalize_doc_layout_spec`/`locate_format_spec_windows`/`extract_tender_layout_spec`，`.docx`/`.pdf`/`.txt` `ocr_images=False` 抽取+`verify_quote` 溯源+国标/通用预设回退；阶段 B：`reformat_docx_document` 纯确定性 OOXML 全书无损重排，清除 `*Theme` 主题字体属性并跳过图片/公式/域控制 Run、七重保护白名单与两级保守标题识别、非破坏性 `blind_mode_strip`+合规告警、原件逐字节只读、同目录临时文件 `os.replace` 原子写盘及剔除新插 `TOC` 的自洽 `integrity_check`）；`backend/schemas.py` + `backend/routers/composer.py` + `backend/main.py` 挂载零建表 `/api/composer/format/*` 6 端点（`extract-spec` 支持 `.docx`/`.pdf`/`.txt`，`apply` 严格 `.docx` `PK\x03\x04` 防护与 `elapsed_ms`，`jobs` 倒序返回、24h TTL 与 `lifespan` 清理、租户隔离+`AuditLog`）；前端 `types.ts`/`index.ts` 扩展及独立子组件 `BidReformatPanel.vue`（挂入 `BidComposerView.vue` Tab 3，`components.d.ts` 同步声明） | 实现 + 验收 |
| 2026-12-14 | E54 全链路 Token 用量与参考成本统计卡：`core/llm_gateway.py` 新增 `get_effective_pricing_catalog`（`Decimal(str)` 读 `config/models.yaml`、`prod` 优先、异常兜底空表）、`_resolve_model_pricing`（大小写不敏感匹配）、`LLMClient(..., usage_hook=None)` / `set_usage_hook`（锁内赋读、锁外执行）、`total_usage()` 锁内深拷贝 `by_model` 及 `chat_stream()` 估算前标记 `usage_estimated`（严禁触碰 E40 脱敏与内网锁）；`backend/models.py` + `database.py` 新增第 15 表 `llm_usage_logs`（`passive_deletes=True`、`Numeric(12,6)` 未定价存 `NULL`）；`backend/worker.py` 新增 `_USAGE_DB_WRITE_LOCK`（仅 SQLite 加锁 + `20ms/50ms` 重试）、预绑 `db_bind` 独立短 `Session`、`_reset_task_for_rerun` 置空 `llm_usage_json` 与三终态安全回填；8 组业务路由透传 `tenant_id`/`module`/`target_id`；`backend/routers/reports.py` + `schemas.py` 新增 `require_admin` 的 `GET /api/reports/usage-summary` 与 `GET /api/reports/usage-logs/export`（UTF-8 BOM CSV 防注入、`export_llm_usage` 审计）；前端 `types.ts`/`index.ts`（`reportsApi`）、`UsageCostPanel.vue`、`ReportsAndAuditView.vue`（3 页签 + `<=768px` E50 断点）与 `CheckDetailView.vue`（`useAuthStore` 分级 Token 角标 + 窄屏溢出防护） | 实现 + 验收 |
| 2026-12-18 | E55 自定义模型单价配置与百万 Token 计价口径升级卡：`config/models.yaml` 单价表切换为 `unit: per_1m_tokens` + `prompt_per_1m`/`completion_per_1m` 并对齐注释；`core/llm_gateway.py` `_parse_pricing_entry()` 新口径优先/旧千 Token 键 ×1000 兼容、`get_effective_pricing_catalog()` 三路径统一含 `unit` 与去尾零格式化及旧键兼容、`_resolve_model_pricing(..., fallback_to_catalog=False)` 三层优先级且忽略 `currency`/`unit` 元信息键、`build_client_from_user_config(..., custom_pricing=None)` 末尾可选参数与 `LLMClient._pricing_fallback_to_catalog` 接线（严禁触碰 E40 脱敏与内网锁）；`backend/models.py` 为 `UserModelConfig` 新增 `custom_pricing_json`（保持 15 表）与独立 `ensure_user_model_configs_e55_columns`（挂 after_create 与 `apply_sqlite_pragmas`）；`backend/schemas.py` 新增 `ModelCustomPricingItem` 严格校验、`ModelConfigUpsertRequest.custom_pricing` Optional 保留/覆盖语义、`ModelConfigOut.custom_pricing`/`default_pricing_catalog`、`LlmUsageModelItemOut.pricing_source`/`pricing_unit` 与三处统一免责声明；`backend/routers/model_config.py` GET/PUT/POST test/DELETE 均迁移补列并回显、`backend/worker.py` 透传自定义单价、`backend/routers/reports.py` 单价列改读每百万键并输出三态 `pricing_source`；前端 `types.ts` 补 `ModelPricingCatalog`/`ModelCustomPricingItem` 等类型、`ModelSettingsView.vue` 新增动态模型单价区块（大小写不敏感去重与默认价 placeholder、fetch 回填/preset 清旧键/保存裁剪、`<=768px` 移动端断点，零新增 Element Plus 组件）、`UsageCostPanel.vue` 更新「元 / 百万 Tokens」表头与自定义单价标签；新增 `tests/test_e55_custom_pricing_and_per_1m.py` | 实现 + 验收 |
| 2026-12-21 | E56 Word 样稿样式自动吸取与 Skill / 排版预填卡：`core/doc_formatter.py` 新增 0-Token 纯 Python `extract_docx_style_profile(docx_path, *, base_preset='gov_standard')`（穿透 Run → 段落样式 → `basedOn` → `docDefaults` → `word/theme/theme1.xml`，内置 `SimSun/NSimSun/SimHei/FangSong/FangSong_GB2312/KaiTi/KaiTi_GB2312/Microsoft YaHei/DengXian` 等到中文标准名映射，过滤封面/目录/图片/短段，按字符加权众数统计边距/正文/H1~H4/去重表格，`apply_header_footer` 固定 `False`，`skill_patch` 字体归一 `composer_skills._VALID_FONTS` 且 `line_spacing` 钳位 `[1.0, 2.2]`）；`backend/schemas.py` 新增 `FormatSampleEvidenceItemOut`/`FormatSampleSkillPatchOut`/`FormatSampleStatsOut`/`FormatSampleStyleOut`；`backend/routers/composer.py` 新增 `POST /api/composer/format/sample-style`（零建表/仅 `.docx` + `PK\x03\x04` 校验统一返 `422 INVALID_DOCX_FILE` / 临时目录即刻清理 / `AuditLog(action='composer_format_sample_style')` 不泄露路径）；前端 `types.ts`/`index.ts` 新增 `sampleFormatStyle`、`BidReformatPanel.vue` 新增样稿吸取入口并为 `headings[lvl].font_zh` / `table.font_zh` 补 `filterable allow-create`、`BidComposerView.vue` Skill 编辑弹窗补齐 `楷体` 选项、新增 `heading_font_zh` 下拉框与「从样稿 .docx 吸取样式」按钮（零新增 Element Plus 组件）；新增 `tests/test_e56_docx_style_sampling.py`（含真实 `.docx` 语料只读抽样探针） | 实现 + 验收 |
| 2026-12-21 | E57 企业母版零门槛升级与样式落地卡：`core/bid_composer.py` 新增 8 项中文占位符精确白名单跨 Run 保样替换（普通 `【...】` 原样放行零误报，100% 兼容 `{{...}}`）、`build_sample_company_template_docx()`、`export_composed_bid_docx(..., style_profile_spec=None)` 真落地页边距/`H1~H4`/正文行距与首行缩进/表格字体字号（`style_only` 全新空白 `Document()` 零旧内容残留且暗标素颜绝对优先）；`core/doc_formatter.py` 修正无封面文档首章 `第一章` 不误入封面集合；`backend/schemas.py` 新增 `ComposerTemplateUpdateRequest` 并扩展 `ComposerTemplateOut`/`ComposeDraftSummaryOut`；`backend/routers/composer.py` 在 `POST /templates` 同步吸取样式并自动推荐 `style_only`/`cover_and_style`（老 `manifest.json` 平滑默认 `cover_and_style`）、新增 `GET /api/composer/templates/sample-docx` 与 `PATCH /api/composer/templates/{template_id}`（`update_composer_template` 审计）、`POST /generate` 按模式分流暗标/单章互斥并冻结 `template_mode`/`template_style_spec` 供 E52 按需重导还原；前端 `types.ts`/`index.ts`/`BidComposerView.vue` 完成中文版式摘要、模式切换（含 ≥10 段历史正文切回封面防串稿二次确认）、标准空白母版下载与占位符折叠说明（零新增 Element Plus 组件）；新增 `tests/test_e57_zero_barrier_template_styles.py` | 实现 + 验收 |
