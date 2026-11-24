# -*- coding: utf-8 -*-
"""F4 ★条款逐条响应核验 + 标书前后矛盾检测（大模型①② + 双书勾稽 + E2/E3 门控混合检索 + E6 docx 双轨页码接线）。

模块职责（对应 PRD-02 §7 F4 与 E2/E3/E6 任务卡）：
1. ★/▲ 强制条款逐条响应核验（双书勾稽，大模型①）：
   - 输入：招标文件 + 投标文件 + F1 提取的 ★/▲ 要求清单（仅消费 kind=='requirement' 及模式 A/B）；
   - 门控链路（E2/E3 同文对齐加固）：
     ① 初筛（原文子串/括号长句分句/条款号+标题/高 2-gram 重合度）直接命中 -> 0ms 直通放行；
     ② 初筛未命中的"疑似漏应答候选" -> 启动 core.hybrid_retriever 三级混合检索；
   - 缺证明材料支撑探针（E2 升级点 3a · MISSING_EVIDENCE）；
   - E6 页码双轨接线：tender/bid 为 PDF 时走 build_pdf_page_spans + offset_to_page；
     为 docx 时走 build_docx_page_spans + offset_to_docx_page，page 填 physical，
     footer_page 与 is_docx_page 同步写入结果与 detail_json，无分页锚点时保持 None。
2. 标书前后矛盾检测（书内自洽扫描，0 Token 确定性 + 大模型②）。
"""
from __future__ import annotations

import inspect
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Optional

from core.bid_aligner import compare_contracts, _build_clause_units
from core.hybrid_retriever import hybrid_retrieve_windows
from core.parser import (
    build_docx_page_spans,
    build_pdf_page_spans,
    offset_to_docx_page,
    offset_to_page,
    parse_document,
)
from core.quote_verifier import normalize_zh, verify_quote
from core.tender_extractor import (
    _classify_invalid_clause_role,
    build_review_checklist,
    extract_invalid_bid_clauses,
    extract_marked_clauses,
)

# ── 常量与扩窗配置 ────────────────────────────────────────────────────────
_REQ_EXPAND_BEFORE = 60
_REQ_EXPAND_AFTER = 360
_BID_WIN_BEFORE = 360
_BID_WIN_AFTER = 600
_ANCHOR_MIN_SCORE = 0.22

_TOC_LINE_RE = re.compile(r'(?:\t|\.{3,}|…{2,}|\s{4,})\s*(?:第\s*)?\d{1,4}\s*页?\s*$')
_HIST_CONTRACT_ANCHOR_RE = re.compile(
    r'合同登记编号|技术服务合同|委托开发合同|技术开发合同|北京技术市场'
    r'|合同类\s*20\d{2}|本页无正文|增值税专[用川]|现金流量表|资产负债表|利润表'
    r'|会计师事务所|审计报告|乙方向甲方开具|上游合同款项'
)
_BID_POSITIVE_TABLE_ANCHOR_RE = re.compile(
    r'技术偏离表|商务偏离表|技术参数响应|投标响应内容|我公司提供的产品完全满足|我方完全满足|无偏离|正偏离|见技术方案'
)

_EVIDENCE_WARNING_NOTE = '（注：请核实已附对应证明材料）'

_EVIDENCE_REQ_RE = re.compile(
    r'(?:须提供|应提供|必须提供|需提供|提供|须具有|应具有|须附|应附)'
    r'[^。；\n]{0,35}?'
    r'(?:证书|检测报告|测试报告|检验报告|截图|证明材料|证明文件|承诺函|复印件|扫描件|认证)'
)

_EVIDENCE_ANCHOR_RE = re.compile(
    r'见附件|详见|附后|见后附|见本标书|见投标文件|附件\s*[0-9一二三四五六七八九十]+'
    r'|证书编号|报告编号|认证编号|登记号|编号\s*[：:]'
    r'|有效期至|发证机关|发证单位|检验结论|检测结论|实测报告'
    r'|扫描件如下|复印件如下|截图如下|详见第\s*\d+\s*页'
)

_EVIDENCE_STRICT_ANCHOR_RE = re.compile(
    r'(?:证书编号|报告编号|认证编号|登记号|许可证编号|资质编号|备案编号)'
    r'\s*[:：]?\s*[A-Za-z0-9]{4,}'
)

_CN_NUM_MAP = {
    '零': 0, '一': 1, '壹': 1, '二': 2, '贰': 2, '两': 2, '俩': 2,
    '三': 3, '叁': 3, '四': 4, '肆': 4, '五': 5, '伍': 5,
    '六': 6, '陆': 6, '七': 7, '柒': 7, '八': 8, '捌': 8,
    '九': 9, '玖': 9, '十': 10, '拾': 10,
}

_JSON_BLOCK_RE = re.compile(r'\{.*\}', re.DOTALL)

_RESPONSE_CHECK_PROMPT = """你是招投标合规审查专家。下面给出招标文件中的一条【实质性要求原文窗口】与投标文件中检索到的【投标响应原文窗口】。
请核验投标文件对该条招标要求的响应状态，并只输出一个 JSON 对象。

【招标要求原文窗口】
{tender_window}

【招标要求核心句】
{req_text}

【投标响应原文窗口】
{bid_window}

判定规则：
1. status 只能取以下四个值之一：
   - "RESPONSE_OK"：投标窗口对该条要求作出了正面响应且无参数冲突/负偏离；
   - "MISSING_RESPONSE"：投标窗口完全未提及该条要求的内容（漏应答）；
   - "NEGATIVE_DEVIATION"：投标响应参数与招标要求实质冲突/负偏离（如招标要求质保3年，投标写质保2年；或要求并发≥5000，投标写3000）；
   - "NEED_MANUAL"：招标条款为“如采购的产品属于强制采购的/如为进口产品/如为联合体”等附前提条件条款，且投标文件明确声明“（无）/不适用/不涉及”，需人工核实本项目标的是否触发该前提；
2. tender_quote：从【招标要求原文窗口】中逐字抄录的核心要求原句（严禁改写；若上方要求核心句超 500 字，可仅摘录不超过 80 字的关键句或留空，系统自动保留完整原文）；
3. bid_quote：从【投标响应原文窗口】中逐字抄录的对应响应原句（若为 MISSING_RESPONSE 则填 ""，严禁改写或编造）；
4. reason：30 字以内的判定理由。

只输出 JSON，不要任何其他文字。"""

_F4_REQ_PROMPT_MAX_CHARS = 1500
_F4_TENDER_WIN_MAX_CHARS = 500
_F4_BID_WIN_MAX_CHARS = 1600
_F4_CALL_TIMEOUT_SEC = 45.0


def _resolve_f4_call_timeout() -> float:
    """读取 BIDGUARD_BATCH_LLM_TIMEOUT（默认 45.0s，钳位 10.0~120.0s），兼顾慢内网网关与防卡死。"""
    raw = (os.getenv('BIDGUARD_BATCH_LLM_TIMEOUT') or '').strip()
    if raw:
        try:
            return max(10.0, min(120.0, float(raw)))
        except ValueError:
            pass
    return _F4_CALL_TIMEOUT_SEC


_F4_KEY_CONSTRAINT_SENT_RE = re.compile(
    r'[^。\n；;]*?(?:否则|视为无效|无效投标|拒绝|否决|废标|不得低于|不少于|不小于|须提供|必须提供|承诺函|质保|交付|验收|证书|检测报告)[^。\n；;]*[。；;]?'
)


def _call_f4_chat(client: Any, messages: list) -> Any:
    """E49 B2/B3：F4 批处理显式传可配短超时（默认 45s）+ 超时快速失败，并兼容未声明 kwargs 的旧测试桩。"""
    extra_kw: dict[str, object] = {}
    try:
        params = inspect.signature(client.chat).parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if has_var_kw or 'timeout' in params:
            extra_kw['timeout'] = _resolve_f4_call_timeout()
        if has_var_kw or 'retry_on_timeout' in params:
            extra_kw['retry_on_timeout'] = False
    except (TypeError, ValueError):
        pass
    return client.chat(messages, model_tier='flash', **extra_kw)


def _extract_conditional_sentences(text: str) -> list[str]:
    """抽取文本中全部匹配 E48 `_CONDITIONAL_REQ_RE` 的附前提条件句（保序去重）。"""
    seen: set[str] = set()
    hits: list[str] = []
    for m in re.finditer(r'[^。\n；;]+[。；;]?', text or ''):
        sent = m.group(0).strip()
        if not sent or sent in seen:
            continue
        if _CONDITIONAL_REQ_RE.search(sent):
            seen.add(sent)
            hits.append(sent)
    return hits


def _compress_f4_prompt_inputs(
    tender_window: str,
    expanded_req_text: str,
    bid_window: str,
    default_bid_quote: str,
) -> tuple[str, str, str]:
    """E49 B2：消除 F4 Prompt 双拼 1.8 万字巨窗，强制保留 E48 附前提条件句与关键约束句。"""
    req_str = expanded_req_text or ''
    if len(req_str) <= 1000:
        req_out = req_str
    else:
        head = req_str[:500]
        tail = req_str[-400:] if len(req_str) > 900 else ''
        cond_sents = _extract_conditional_sentences(req_str)
        key_sents = [m.group(0).strip() for m in _F4_KEY_CONSTRAINT_SENT_RE.finditer(req_str) if m.group(0).strip()]

        seen_mid: set[str] = set()
        picked: list[str] = []
        sep_mid = '\n…[核心约束与前提句]…\n'
        sep_tail = '\n…[段尾]…\n'
        avail = _F4_REQ_PROMPT_MAX_CHARS - len(head) - (len(sep_tail) + len(tail) if tail else 0) - len(sep_mid)
        used = 0
        for sent in cond_sents + key_sents:
            if sent in seen_mid or sent in head or (tail and sent in tail):
                continue
            seen_mid.add(sent)
            add_len = len(sent) + (1 if picked else 0)
            if used + add_len <= avail:
                picked.append(sent)
                used += add_len
            elif not picked and avail > 20:
                picked.append(sent[:avail])
                break
        mid_block = f"{sep_mid}{chr(10).join(picked)}" if picked else ''
        req_out = (head + mid_block + (f"{sep_tail}{tail}" if tail else ''))[:_F4_REQ_PROMPT_MAX_CHARS]

    win_str = tender_window or ''
    if len(win_str) <= 1200 and len(req_str) <= 1000:
        win_out = win_str
    else:
        if req_str and req_str in win_str:
            idx_r = win_str.find(req_str)
            prefix = win_str[:idx_r].strip()[-180:]
            suffix = win_str[idx_r + len(req_str):].strip()[:180]
            ctx_parts = [p for p in (prefix, '（完整要求内容已去重呈现在下方要求核心句区）', suffix) if p]
            win_out = '\n'.join(ctx_parts)[:_F4_TENDER_WIN_MAX_CHARS]
        else:
            win_out = (
                f"{win_str[:240]}\n…\n{win_str[-200:]}"
                if len(win_str) > _F4_TENDER_WIN_MAX_CHARS
                else win_str
            )[:_F4_TENDER_WIN_MAX_CHARS]

    bid_str = bid_window or ''
    if len(bid_str) <= _F4_BID_WIN_MAX_CHARS:
        bid_out = bid_str
    elif default_bid_quote and default_bid_quote in bid_str:
        pos = bid_str.find(default_bid_quote)
        lo = max(0, pos - 400)
        hi = min(len(bid_str), lo + _F4_BID_WIN_MAX_CHARS)
        bid_out = bid_str[lo:hi]
    else:
        bid_out = (bid_str[:1000] + '\n…\n' + bid_str[-550:])[:_F4_BID_WIN_MAX_CHARS]

    return win_out, req_out, bid_out

_SELF_CONTRADICTION_PROMPT = """你是投标文件合规审查专家。下面是同一份投标文件中不同位置关于【{topic}】的两段原文摘录。
请判断这两段承诺是否存在实质性前后矛盾（如同一标的质保期、工期、响应时限或服务范围前后冲突）。

【位置 A 原文】
{text_a}

【位置 B 原文】
{text_b}

要求只输出一个 JSON 对象：
1. is_contradiction：布尔值（true 表示存在前后矛盾，false 表示一致或属不同分项正常区分）；
2. quote_a：从【位置 A 原文】逐字抄录的冲突句（严禁改写）；
3. quote_b：从【位置 B 原文】逐字抄录的冲突句（严禁改写）；
4. reason：30 字以内矛盾说明。

只输出 JSON，不要任何其他文字。"""


def _parse_llm_json(content: str) -> Optional[dict]:
    if not content:
        return None
    m = _JSON_BLOCK_RE.search(content)
    if not m:
        return None
    try:
        obj = json.loads(m.group())
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def _build_pdf_page_spans(file_path: Optional[str | Path]) -> list[tuple[int, int, int]]:
    """兼容旧内部调用：PDF 返回 3 元组列表，非 PDF 返回 []。"""
    return build_pdf_page_spans(file_path)


def _offset_to_page(offset: Optional[int], page_spans: list[tuple[int, int, int]]) -> Optional[int]:
    """兼容旧内部调用：将字符偏移换算为 PDF 页码。"""
    return offset_to_page(offset, page_spans)


def _build_unified_page_context(
    file_path: Optional[str | Path],
    *,
    ocr_images: bool = True,
) -> dict[str, Any]:
    """E6 统一构建文档页码映射上下文（自动区分 PDF 与 docx 双轨页码）。"""
    if not file_path:
        return {'kind': 'none', 'pdf_spans': [], 'docx_spans': []}
    path = Path(file_path)
    if not path.is_file():
        return {'kind': 'none', 'pdf_spans': [], 'docx_spans': []}
    ext = path.suffix.lower()
    if ext == '.pdf':
        return {'kind': 'pdf', 'pdf_spans': build_pdf_page_spans(path), 'docx_spans': []}
    if ext == '.docx':
        return {
            'kind': 'docx',
            'pdf_spans': [],
            'docx_spans': build_docx_page_spans(path, ocr_images=ocr_images),
        }
    return {'kind': 'none', 'pdf_spans': [], 'docx_spans': []}


def _resolve_unified_page(offset: Optional[int], ctx: dict[str, Any]) -> tuple[Optional[int], Optional[int], bool]:
    """根据偏移量与文档页码上下文返回 (physical_or_pdf_page, footer_page, is_docx_page)。"""
    if offset is None or offset < 0:
        return None, None, False
    kind = ctx.get('kind', 'none')
    if kind == 'pdf':
        p = offset_to_page(offset, ctx.get('pdf_spans') or [])
        return p, None, False
    if kind == 'docx':
        hit = offset_to_docx_page(offset, ctx.get('docx_spans') or [])
        if hit is not None:
            return hit['physical'], hit['footer'], True
    return None, None, False


# E15 §2.1：提升为公共名称供 backend/worker.py 统一调用（单一事实源，零分支重复）
build_unified_page_context = _build_unified_page_context
resolve_unified_page = _resolve_unified_page


def _cn_to_int(s: str) -> Optional[int]:
    """将中文数字或阿拉伯数字字符串转为整数。"""
    s = (s or '').strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if len(s) == 1 and s in _CN_NUM_MAP:
        return _CN_NUM_MAP[s]
    total = 0
    cur = 0
    for ch in s:
        if ch in ('十', '拾'):
            total += (cur if cur > 0 else 1) * 10
            cur = 0
        elif ch in _CN_NUM_MAP:
            cur = _CN_NUM_MAP[ch]
        else:
            return None
    return total + cur


def _expand_req_text(full_doc_text: str, req: dict) -> tuple[str, int, int]:
    """按 _README.md 规范：若候选记录为 PDF 表格断行截短片段，按 start 向后扩窗吸附完整句子。"""
    raw_txt = (req.get('full_text') or req.get('text') or '').strip()
    start = int(req.get('start', 0))
    end = int(req.get('end', start + len(raw_txt)))
    if not full_doc_text:
        return raw_txt, start, end

    if len(raw_txt) < 18 and not raw_txt.endswith(('。', '；', '！')):
        hi = min(len(full_doc_text), start + _REQ_EXPAND_AFTER)
        slice_after = full_doc_text[start:hi]
        period_pos = slice_after.find('。')
        if period_pos != -1:
            end_pos = period_pos + 1
            rest = slice_after[end_pos:]
            m_paren = re.match(r'^\s*[（(][^）)]{1,60}[）)]', rest)
            if m_paren:
                end_pos += m_paren.end()
            expanded = slice_after[:end_pos].strip()
        else:
            lines = [ln.strip() for ln in slice_after.splitlines() if ln.strip()]
            expanded = '\n'.join(lines[:3]).strip()
        if len(expanded) > len(raw_txt):
            return expanded, start, start + len(expanded)

    return raw_txt, start, end


def _extract_core_grams(text: str) -> set[str]:
    """剥离 ★/▲ 标记与通用虚词，提取用于锚点检索的 2-gram 集合。"""
    cleaned = re.sub(r'[★▲\s0-9.、()（）【】\[\]：:，,。；;“”"\']+', '', text or '')
    for stop in ('投标人', '供应商', '采购人', '招标文件', '投标文件', '要求', '提供', '必须', '应当', '满足'):
        cleaned = cleaned.replace(stop, '')
    if len(cleaned) < 2:
        return {cleaned} if cleaned else set()
    return {cleaned[i:i + 2] for i in range(len(cleaned) - 1)}


def _is_toc_region(text: str, pos: int) -> bool:
    """判断命中偏移所在行及邻近窗口是否属于目录区（跳过伪首现）。"""
    if not text or pos < 0 or pos >= len(text):
        return False
    line_start = text.rfind('\n', 0, pos) + 1
    line_end = text.find('\n', pos)
    if line_end == -1:
        line_end = len(text)
    line = text[line_start:line_end].strip()
    if _TOC_LINE_RE.search(line) and len(line) <= 110:
        return True
    win = text[max(0, pos - 220):min(len(text), pos + 220)]
    toc_lines = sum(
        1 for ln in win.splitlines()
        if len(ln.strip()) <= 110 and _TOC_LINE_RE.search(ln.strip())
    )
    return (
        toc_lines >= 2
        and len(line) <= 45
        and not any(p in line for p in '。；！？：:')
        and not _BID_POSITIVE_TABLE_ANCHOR_RE.search(line)
    )


def _is_in_media_ocr_or_historical_contract(
    text: str,
    pos: int,
    media_ocr_spans: Optional[list[dict[str, int]]] = None,
) -> bool:
    """判断命中偏移是否落在内嵌图片 OCR 区间或历史业绩合同/审计报告附注区。"""
    if pos < 0 or not text:
        return False
    w_lo = max(0, pos - 450)
    w_hi = min(len(text), pos + 450)
    if media_ocr_spans:
        for sp in media_ocr_spans:
            try:
                sp_s = int(sp['start'])
                sp_e = int(sp['end'])
            except (KeyError, TypeError, ValueError):
                continue
            if sp_s <= pos < sp_e:
                return True
            if sp_e <= pos and sp_e > w_lo:
                w_lo = sp_e
            if sp_s > pos and sp_s < w_hi:
                w_hi = sp_s
    win = text[w_lo:w_hi]
    if _HIST_CONTRACT_ANCHOR_RE.search(win) and not _BID_POSITIVE_TABLE_ANCHOR_RE.search(win):
        return True
    return False


def _score_bid_candidate_window(
    text: str,
    pos: int,
    match_len: int,
    media_ocr_spans: Optional[list[dict[str, int]]] = None,
) -> tuple[bool, int]:
    """过滤目录与历史合同图片 OCR 区，并对处于偏离表/正面响应锚点窗口的候选加分择优。"""
    if _is_toc_region(text, pos) or _is_in_media_ocr_or_historical_contract(text, pos, media_ocr_spans):
        return False, -9999
    win = text[max(0, pos - 450):min(len(text), pos + match_len + 450)]
    broad = text[max(0, pos - 1600):min(len(text), pos + match_len + 200)]
    pre_close = text[max(0, pos - 450):min(len(text), pos + match_len)]
    score = 0
    if '我公司提供的产品完全满足' in broad or '我方完全满足' in broad:
        score += 90
    if '我公司提供的产品完全满足' in pre_close or '投标响应内容' in pre_close:
        score += 80
    if any(k in win for k in ('投标响应内容', '响应参数', '见技术方案', '我方响应')):
        score += 70
    if any(k in win for k in ('无偏离', '正偏离', '完全满足', '完全响应', '完全符合')):
        score += 60
    if any(k in broad for k in ('技术偏离表', '商务偏离表', '偏离情况')):
        score += 50
    return True, score


def _find_best_valid_occurrence(
    bid_text: str,
    needle: str,
    media_ocr_spans: Optional[list[dict[str, int]]] = None,
) -> int:
    """遍历所有命中偏移，剔除目录区与历史合同图片 OCR 区，返回得分最高的响应定位。"""
    if not bid_text or not needle:
        return -1
    best_pos = -1
    best_score = -10000
    search_from = 0
    for _ in range(500):
        pos = bid_text.find(needle, search_from)
        if pos == -1:
            break
        ok, sc = _score_bid_candidate_window(bid_text, pos, len(needle), media_ocr_spans)
        if ok and sc > best_score:
            best_score = sc
            best_pos = pos
        search_from = pos + max(1, len(needle))
    return best_pos


def _build_direct_hit_result(bid_text: str, pos: int, anchor_len: int, score: float = 1.0) -> dict[str, Any]:
    """根据在 bid_text 中命中的偏移量构造直通窗口字典（gate='direct'）。"""
    w_lo = max(0, pos - _BID_WIN_BEFORE)
    w_hi = min(len(bid_text), pos + anchor_len + _BID_WIN_AFTER)
    line_end = bid_text.find('\n', pos + anchor_len)
    q_end = (
        line_end
        if (line_end != -1 and line_end - pos <= 260)
        else min(len(bid_text), pos + max(anchor_len, 40) + 80)
    )
    if len(bid_text[pos:q_end].strip()) < 35 and line_end != -1 and line_end + 1 < len(bid_text):
        next_nl = bid_text.find('\n', line_end + 1)
        if next_nl == -1:
            next_nl = len(bid_text)
        cand_end = min(len(bid_text), next_nl, pos + 200)
        if cand_end > q_end and bid_text[line_end + 1:cand_end].strip():
            q_end = cand_end
    return {
        'hit': True,
        'score': score,
        'window': bid_text[w_lo:w_hi],
        'start': pos,
        'end': q_end,
        'matched_quote': bid_text[pos:q_end].strip(),
        'gate': 'direct',
    }


def _locate_bid_window_for_req(
    req_text: str,
    req_start: int,
    req_end: int,
    tender_units: list,
    bid_units: list,
    align_map: dict[str, list[str]],
    bid_text: str,
    client: Any = None,
    media_ocr_spans: Optional[list[dict[str, int]]] = None,
) -> dict[str, Any]:
    """为单条招标 ★/▲ 要求在投标书中定位最佳响应窗口（带 E29 目录/历史合同 OCR 过滤与择优评分）。"""
    if not bid_text or not bid_text.strip():
        return {
            'hit': False, 'score': 0.0, 'window': '',
            'start': None, 'end': None, 'matched_quote': '', 'gate': 'miss',
        }

    req_stripped = (req_text or '').strip()
    if not req_stripped:
        return {
            'hit': False, 'score': 0.0, 'window': '',
            'start': None, 'end': None, 'matched_quote': '', 'gate': 'miss',
        }

    first_line = req_stripped.split('\n', 1)[0].strip()
    for exact_cand in (req_stripped, first_line):
        if len(exact_cand) >= 2:
            pos = _find_best_valid_occurrence(bid_text, exact_cand, media_ocr_spans)
            if pos != -1:
                return _build_direct_hit_result(bid_text, pos, len(exact_cand), score=1.0)

    raw_core = re.sub(r'^[★▲\s]+', '', first_line).strip()
    if len(raw_core) >= 2:
        pos = _find_best_valid_occurrence(bid_text, raw_core[:20], media_ocr_spans)
        if pos != -1:
            return _build_direct_hit_result(bid_text, pos, min(len(raw_core), 20), score=1.0)

    m_t = re.match(r'^[★▲]?\s*[\d一二三四五六七八九十]+\s*[、\.．]\s*[^，。；\n\s]{2,40}', first_line)
    title = re.sub(r'^[★▲\s]+', '', (m_t.group(0) if m_t else first_line)).strip().rstrip('。；：:，, ')
    if len(title) >= 4:
        pos = _find_best_valid_occurrence(bid_text, title[:24], media_ocr_spans)
        if pos != -1:
            return _build_direct_hit_result(bid_text, pos, min(len(title), 24), score=0.95)

    sub_clauses = [
        re.sub(r'^[★▲\s0-9.、()（）一二三四五六七八九十]+', '', seg).strip()
        for seg in re.split(r'[\n；;。！？（）()]+', req_stripped)
    ]
    expanded_seeds: list[str] = []
    for seg in sub_clauses:
        if len(seg) >= 6:
            expanded_seeds.append(seg)
            if ' ' in seg:
                head_tok, rest_tok = seg.split(' ', 1)
                if len(rest_tok.strip()) >= 8:
                    expanded_seeds.append(rest_tok.strip())
                if len(head_tok.strip()) >= 4:
                    expanded_seeds.append(head_tok.strip())

    for seg in expanded_seeds:
        pos = _find_best_valid_occurrence(bid_text, seg[:24], media_ocr_spans)
        if pos != -1:
            return _build_direct_hit_result(bid_text, pos, min(len(seg), 24), score=0.92)

    req_grams = _extract_core_grams(req_text)

    best_unit = None
    best_score = 0.0
    for u in tender_units:
        if u.end >= req_start and u.start <= req_end:
            mapped_v2_keys = align_map.get(f"v1:{u.idx}", [])
            for v2_key in mapped_v2_keys:
                v2_idx = int(v2_key.split(':')[1])
                if 0 <= v2_idx < len(bid_units):
                    v_unit = bid_units[v2_idx]
                    if (
                        _is_toc_region(bid_text, v_unit.start)
                        or _is_in_media_ocr_or_historical_contract(bid_text, v_unit.start, media_ocr_spans)
                    ):
                        continue
                    v_grams = _extract_core_grams(v_unit.raw_text)
                    overlap = (len(req_grams & v_grams) / max(len(req_grams), 1)) if req_grams else 0.0
                    if overlap > best_score:
                        best_score = overlap
                        best_unit = v_unit

    if best_unit is not None and best_score >= _ANCHOR_MIN_SCORE:
        w_lo = max(0, best_unit.start - _BID_WIN_BEFORE)
        w_hi = min(len(bid_text), best_unit.end + _BID_WIN_AFTER)
        return {
            'hit': True,
            'score': round(best_score, 4),
            'window': bid_text[w_lo:w_hi],
            'start': best_unit.start,
            'end': best_unit.end,
            'matched_quote': best_unit.raw_text.strip(),
            'gate': 'direct',
        }

    best_line_score = 0.0
    best_line_span: Optional[tuple[int, int, str]] = None
    if req_grams:
        cursor = 0
        for raw_line in bid_text.split('\n'):
            line_len = len(raw_line)
            stripped = raw_line.strip()
            if (
                len(stripped) >= 4
                and not _is_toc_region(bid_text, cursor)
                and not _is_in_media_ocr_or_historical_contract(bid_text, cursor, media_ocr_spans)
            ):
                l_grams = _extract_core_grams(stripped)
                if l_grams:
                    score = len(req_grams & l_grams) / len(req_grams)
                    if score > best_line_score:
                        best_line_score = score
                        best_line_span = (cursor, cursor + line_len, stripped)
            cursor += line_len + 1

        if best_line_span is not None and best_line_score >= 0.35:
            l_start, l_end, l_txt = best_line_span
            w_lo = max(0, l_start - _BID_WIN_BEFORE)
            w_hi = min(len(bid_text), l_end + _BID_WIN_AFTER)
            return {
                'hit': True,
                'score': round(best_line_score, 4),
                'window': bid_text[w_lo:w_hi],
                'start': l_start,
                'end': l_end,
                'matched_quote': l_txt,
                'gate': 'direct',
            }

    hybrid_hits = hybrid_retrieve_windows(
        query=req_text,
        doc_text=bid_text,
        client=client,
        top_k=5,
        min_score=0.38,
    )
    for top_h in hybrid_hits or []:
        h_start = int(top_h.get('start', 0))
        if (
            _is_toc_region(bid_text, h_start)
            or _is_in_media_ocr_or_historical_contract(bid_text, h_start, media_ocr_spans)
        ):
            continue
        return {
            'hit': True,
            'score': top_h['score'],
            'window': top_h['window'],
            'start': top_h['start'],
            'end': top_h['end'],
            'matched_quote': top_h['quote'],
            'gate': 'hybrid',
        }

    return {
        'hit': False,
        'score': round(best_line_score, 4),
        'window': '',
        'start': None,
        'end': None,
        'matched_quote': '',
        'gate': 'miss',
    }


def _check_missing_evidence(
    req_text: str,
    bid_quote: str,
    bid_window: str,
    bid_text: str,
) -> Optional[str]:
    """E2 升级点 3a：缺证明材料支撑探针（MISSING_EVIDENCE）。"""
    m_req = _EVIDENCE_REQ_RE.search(req_text or '')
    if not m_req:
        return None

    evidence_phrase = m_req.group(0).strip()
    core_req_stripped = re.sub(r'^[★▲\s0-9.、()（）一二三四五六七八九十]+', '', req_text or '').strip()

    residual_window = (bid_window or '').replace(req_text, ' ').replace(core_req_stripped, ' ')
    residual_quote = (bid_quote or '').replace(req_text, ' ').replace(core_req_stripped, ' ')
    residual_full = (bid_text or '').replace(req_text, ' ').replace(core_req_stripped, ' ')

    residual_window = '\n'.join(
        ln for ln in residual_window.split('\n')
        if not re.match(r'^\s*[★▲]\s*[0-9一二三四五六七八九十]+\s*[.、．]?', ln)
    )

    if (
        _EVIDENCE_ANCHOR_RE.search(residual_quote)
        or _EVIDENCE_ANCHOR_RE.search(residual_window)
        or _EVIDENCE_STRICT_ANCHOR_RE.search(residual_full)
    ):
        return None

    return (
        f"【疑似缺佐证材料】招标文件要求「{evidence_phrase}」，投标书已作口头响应，"
        f"但全书未检索到对应证书/报告/截图或「见附件」索引，建议重点核实"
    )


# ── 参数抽取器 ────────────────────────────────────────────────────────────

_WARRANTY_RE = re.compile(
    r'(?:免费)?(?:质保期|质量保证期|维保期|保修期|维护期|免费维护|免费质保)'
    r'[^0-9零一二三四五六七八九十壹贰叁肆伍陆柒捌玖两\n。；]{0,18}?'
    r'([0-9]{1,3}|[零一二三四五六七八九十壹贰叁肆伍陆柒捌玖两]{1,3})\s*(个?\s*月|年)'
)

_WARRANTY_REV_RE = re.compile(
    r'([0-9]{1,3}|[零一二三四五六七八九十壹贰叁肆伍陆柒捌玖两]{1,3})\s*(个?\s*月|年)'
    r'\s*(?:的)?\s*(?:免费)?(?:质保期|质量保证期|保修期|维保期|维护期|质保)'
)

_RESPONSE_TIME_RE = re.compile(
    r'(?:故障响应|响应时间|响应时限|接到.*?(?:通知|报修).*?后)'
    r'[^0-9零一二三四五六七八九十两\n。；]{0,15}?'
    r'([0-9]{1,3}|[一二三四五六七八九十两]{1,3})\s*(分钟|小时)'
)

_RETENTION_RATIO_RE = re.compile(
    r'(?:质保金|质量保证金|履约保证金)[^0-9\n。；]{0,20}?([0-9]{1,2}(?:\.[0-9]+)?)\s*[%％]'
)

_BID_TOTAL_MENTION_RE = re.compile(
    r'(?:投标总报价|投标总价|报价总计|总报价)'
    r'\s*(?:[（(][^）)\n]{0,10}[）)])?\s*[：:]\s*'
    r'(?:小写[：:\s]*|人民币\s*|[￥¥]\s*)?'
    r'([0-9][0-9,]*(?:\.[0-9]+)?)\s*(万元|元)'
)


def _extract_sentence_around(text: str, start: int, end: int) -> tuple[str, int, int]:
    """提取命中位置所在的完整单句或单行。"""
    lo = start
    while lo > 0 and text[lo - 1] not in '\n。；！？':
        if start - lo >= 90:
            break
        lo -= 1
    hi = end
    while hi < len(text) and text[hi] not in '\n。；！？':
        if hi - end >= 90:
            break
        hi += 1
    if hi < len(text) and text[hi] in '。；！？':
        hi += 1
    quote = text[lo:hi].strip()
    real_start = text.find(quote, lo)
    if real_start == -1:
        real_start = start
        quote = text[start:end]
    return quote, real_start, real_start + len(quote)


def _extract_warranty_mentions(text: str) -> list[dict]:
    raw_mentions = []
    consumed = []
    for regex in (_WARRANTY_RE, _WARRANTY_REV_RE):
        for m in regex.finditer(text or ''):
            if any(s <= m.start() < e for s, e in consumed):
                continue
            num = _cn_to_int(m.group(1))
            unit = m.group(2).replace(' ', '')
            if num is None or num <= 0:
                continue
            months = num * 12 if '年' in unit else num
            quote, s_pos, e_pos = _extract_sentence_around(text, m.start(), m.end())
            consumed.append((m.start(), m.end()))
            raw_mentions.append({
                'param': 'warranty_months',
                'label': '质保期',
                'value': months,
                'display': f"{months}个月",
                'quote': quote,
                'start': s_pos,
                'end': e_pos,
            })
    raw_mentions.sort(key=lambda x: x['start'])

    # 合并同句分项质保表述（如「硬件1年质保，软件2年质保」），防止同句多品类质保被拆成单值误判
    mentions: list[dict] = []
    for item in raw_mentions:
        if mentions and item['start'] == mentions[-1]['start']:
            prev = mentions[-1]
            prev_vals = prev.get('_vals', [prev['value']])
            if item['value'] not in prev_vals:
                prev_vals.append(item['value'])
            prev['_vals'] = prev_vals
            if len(prev_vals) > 1:
                prev['value'] = tuple(prev_vals)
                prev['display'] = ' / '.join(f"{v}个月" for v in prev_vals) + '（分项复合质保）'
        else:
            item['_vals'] = [item['value']]
            mentions.append(item)
    for m_item in mentions:
        m_item.pop('_vals', None)
    return mentions


def _extract_response_time_mentions(text: str) -> list[dict]:
    mentions = []
    for m in _RESPONSE_TIME_RE.finditer(text or ''):
        num = _cn_to_int(m.group(1))
        unit = m.group(2)
        if num is None or num <= 0:
            continue
        minutes = num * 60 if '小时' in unit else num
        quote, s_pos, e_pos = _extract_sentence_around(text, m.start(), m.end())
        mentions.append({
            'param': 'response_minutes',
            'label': '故障响应时间',
            'value': minutes,
            'display': f"{minutes}分钟",
            'quote': quote,
            'start': s_pos,
            'end': e_pos,
        })
    return mentions


def _extract_retention_mentions(text: str) -> list[dict]:
    mentions = []
    for m in _RETENTION_RATIO_RE.finditer(text or ''):
        try:
            val = Decimal(m.group(1))
        except InvalidOperation:
            continue
        quote, s_pos, e_pos = _extract_sentence_around(text, m.start(), m.end())
        mentions.append({
            'param': 'retention_ratio',
            'label': '保证金比例',
            'value': val,
            'display': f"{val}%",
            'quote': quote,
            'start': s_pos,
            'end': e_pos,
        })
    return mentions


def _extract_total_price_mentions(text: str) -> list[dict]:
    mentions = []
    for m in _BID_TOTAL_MENTION_RE.finditer(text or ''):
        try:
            val = Decimal(m.group(1).replace(',', ''))
        except InvalidOperation:
            continue
        if m.group(2) == '万元':
            val = val * Decimal('10000')
        val = val.quantize(Decimal('0.01'))
        quote, s_pos, e_pos = _extract_sentence_around(text, m.start(), m.end())
        mentions.append({
            'param': 'bid_total_amount',
            'label': '投标总报价',
            'value': val,
            'display': f"{val}元",
            'quote': quote,
            'start': s_pos,
            'end': e_pos,
        })
    return mentions


_CONDITIONAL_REQ_RE = re.compile(
    r'(?:^|[、，。；\s])(?:[一二三四五六七八九十\d]+[、.．]\s*)?'
    r'(?:如|若|当|倘若)(?:采购的?(?:产品|货物|服务|标的)|本项目|投标人|所投产品|供应商)?'
    r'[^，。；\n]{0,25}?(?:属于|涉及|采用|为|包含|存在)'
    r'[^，。；\n]{0,30}?(?:强制采购|优先采购|进口产品|联合体|分包|分支机构|监狱|戒毒|残疾人|节能产品|环境标志)'
)

_NOT_APPLICABLE_BID_LINE_RE = re.compile(
    r'(?:[（(]\s*(?:无|不适用|不涉及|未涉及|无此项)\s*[）)]|[：:]\s*(?:无|不适用|不涉及)\s*$)'
)

_TENDER_DELIVERY_RE = re.compile(
    r'(?:交付|交货|完工|完成|合同履行)(?:时间|期限|期)?\s*[：:]\s*'
    r'([^\n。]{2,60}?(?:[。\n]|$))'
)

_DELIVERY_SPAN_RE = re.compile(
    r'(?:自?合同签订(?:生效)?(?:之日起|后)?\s*)?'
    r'(\d{1,4}|[零一二三四五六七八九十两]{1,3})\s*'
    r'(个?\s*月|日|天|个?\s*日历日|个?\s*自然日|个?\s*工作日)内?'
)

_SCHEDULE_T_PLUS_RE = re.compile(
    r'(?<![A-Za-z0-9])T\s*\+\s*(\d{1,4})'
    r'(?:\s*(?:日|天|个?\s*日历日|个?\s*自然日|个?\s*工作日))?(?:\s*内)?'
    r'(?![A-Za-z0-9:]|\s*(?:分钟|分|小时|h|H|min|秒)|\s*日?\s*\d{1,2}\s*[:：]\s*\d{2})'
)

_SCHEDULE_EXCLUDE_FIN_RE = re.compile(r'(?:清算|结算|分账|商户资金|资金到账|银行监管户|到账)')


def _conditional_topic_keywords(req_text: str) -> tuple[str, ...]:
    t = req_text or ''
    if any(k in t for k in ('强制采购', '优先采购', '节能', '环境标志', '认证证书')):
        return ('节能', '环境标志', '强制采购', '认证', '证明材料')
    if '进口' in t:
        return ('进口',)
    if '联合体' in t:
        return ('联合体',)
    if '分包' in t:
        return ('分包',)
    if any(k in t for k in ('监狱', '戒毒')):
        return ('监狱', '戒毒')
    if '残疾人' in t:
        return ('残疾人',)
    return ('证明材料', '声明函', '不适用')


def _find_conditional_not_applicable_line(req_text: str, bid_quote: str, bid_window: str) -> str:
    """E48 判断是否属于“附条件生效招标条款 + 投标书明确声明（无）/不适用”，命中则返回对应投标声明行。"""
    if not _CONDITIONAL_REQ_RE.search(req_text or ''):
        return ''
    bq = (bid_quote or '').strip()
    if bq and _NOT_APPLICABLE_BID_LINE_RE.search(bq):
        return bq
    topics = _conditional_topic_keywords(req_text)
    for ln in (bid_window or '').splitlines():
        s = ln.strip()
        if not s:
            continue
        if any(tp in s for tp in topics) and _NOT_APPLICABLE_BID_LINE_RE.search(s):
            return s
    return ''


def _is_conditional_not_applicable(req_text: str, bid_quote: str, bid_window: str) -> bool:
    return bool(_find_conditional_not_applicable_line(req_text, bid_quote, bid_window))


def _extract_tender_delivery_days(tender_text: str) -> Optional[dict[str, Any]]:
    """0-Token 提取招标文件明确规定的交付/完工/履行上限天数（如“3个月内”->90天）。"""
    if not tender_text:
        return None
    for m in _TENDER_DELIVERY_RE.finditer(tender_text):
        body = m.group(1)
        dm = _DELIVERY_SPAN_RE.search(body)
        if not dm:
            continue
        val = _cn_to_int(dm.group(1))
        if val is None or val <= 0:
            continue
        unit = dm.group(2).replace(' ', '')
        days = val * 30 if '月' in unit else val
        if not (5 <= days <= 1095):
            continue
        raw_q = tender_text[m.start():m.end()].strip()
        if not verify_quote(raw_q, tender_text):
            raw_q = body.strip()
        return {
            'max_days': days,
            'display': f"{val}{unit}（按 T+{days} 天折算）" if '月' in unit else f"T+{days} 天",
            'quote': raw_q if verify_quote(raw_q, tender_text) else '',
            'start': m.start(),
            'end': m.end(),
        }
    return None


def _is_valid_t_plus_match(text: str, m: re.Match[str], spans_excluded: Optional[list[dict[str, int]]] = None) -> bool:
    pos = m.start()
    if _is_toc_region(text, pos) or _is_in_media_ocr_or_historical_contract(text, pos, spans_excluded):
        return False
    pre = text[max(0, pos - 12):pos].upper()
    if re.search(r'(?:GMT|UTC)\s*$', pre):
        return False
    ctx = text[max(0, pos - 35):min(len(text), m.end() + 35)]
    if _SCHEDULE_EXCLUDE_FIN_RE.search(ctx):
        return False
    if re.search(r'\d{1,2}\s*[:：]\s*\d{2}', ctx):
        return False
    return True


def _check_schedule_t_plus_contradictions(
    bid_text: str,
    tender_text: str = '',
    bid_ctx: Optional[dict[str, Any]] = None,
    tender_ctx: Optional[dict[str, Any]] = None,
    bid_media_ocr_spans: Optional[list[dict[str, int]]] = None,
) -> list[dict]:
    """E48 进度/里程碑表 T+n 数字横向一致性核查 + 与招标交付期（如 3 个月 -> T+90）跨书交叉比对。"""
    if not bid_text:
        return []

    raw_nodes: list[dict[str, Any]] = []
    for m in _SCHEDULE_T_PLUS_RE.finditer(bid_text):
        if not _is_valid_t_plus_match(bid_text, m, bid_media_ocr_spans):
            continue
        days = int(m.group(1))
        if not (1 <= days <= 1095):
            continue
        # 检查是否处于区间表达 T+a—T+b 中（同一小片段内是合理区间起止，不当作横向冲突）
        line_lo = bid_text.rfind('\n', 0, m.start()) + 1
        line_hi = bid_text.find('\n', m.end())
        if line_hi < 0:
            line_hi = len(bid_text)
        line_str = bid_text[line_lo:line_hi].strip()
        raw_nodes.append({
            'days': days,
            'token': m.group(0).strip(),
            'start': m.start(),
            'end': m.end(),
            'line_lo': line_lo,
            'line_hi': line_hi,
            'line_str': line_str,
        })

    if not raw_nodes:
        return []

    tender_delivery = _extract_tender_delivery_days(tender_text) if tender_text else None
    b_ctx = bid_ctx or {'kind': 'none', 'pdf_spans': [], 'docx_spans': []}
    t_ctx = tender_ctx or {'kind': 'none', 'pdf_spans': [], 'docx_spans': []}

    findings: list[dict] = []
    covered_offsets: list[int] = []

    # 1. 同里程碑行横向相邻 T+n 冲突检查（仅限同一行无区间符或“里程碑描述句 + 独立时间列单元格”配对）
    _BARE_TIME_CELL_RE = re.compile(
        r'^(?:计划起止时间[：:]?\s*)?T\s*\+\s*\d+(?:\s*(?:[—\-–~至到]\s*T\s*\+\s*\d+))?'
        r'\s*(?:日|天|个?\s*日历日|个?\s*自然日|个?\s*工作日)?(?:\s*内)?[。；]?$'
    )
    for idx_n in range(len(raw_nodes) - 1):
        cur = raw_nodes[idx_n]
        nxt = raw_nodes[idx_n + 1]
        if nxt['start'] - cur['end'] > 60:
            continue
        between = bid_text[cur['end']:nxt['start']]
        if re.search(r'[—\-–~至到]', between) and '\n' not in between:
            continue
        if cur['days'] == nxt['days']:
            continue
        same_line = (cur['line_lo'] == nxt['line_lo'])
        if not same_line:
            # 跨行时必须是“带句义描述 cell + 紧随的纯时间列 cell”，绝不把两个独立里程碑段落（如 T+5—T+5 与 设备到货...T+10—T+15）误配对
            if not _BARE_TIME_CELL_RE.match(nxt['line_str']):
                continue
            if _BARE_TIME_CELL_RE.match(cur['line_str']):
                continue
        pair_slice = bid_text[cur['line_lo']:nxt['line_hi']].strip()
        if not any(k in pair_slice for k in ('验收', '终验', '初验', '交付', '上线', '完成', '调试', '部署', '实施')):
            continue
        mid_lines = [ln.strip() for ln in between.splitlines() if ln.strip()]
        if any(re.fullmatch(r'\d{1,2}', ln) for ln in mid_lines):
            continue

        max_node = cur if cur['days'] > nxt['days'] else nxt
        min_node = nxt if cur['days'] > nxt['days'] else cur
        if any(abs(max_node['start'] - co) < 120 for co in covered_offsets):
            continue
        covered_offsets.append(max_node['start'])

        b_q = pair_slice if verify_quote(pair_slice, bid_text) else max_node['line_str']
        if not verify_quote(b_q, bid_text):
            b_q = max_node['token']
        b_verified = bool(b_q and verify_quote(b_q, bid_text))

        exceeds_tender = bool(tender_delivery and max_node['days'] > tender_delivery['max_days'])
        if exceeds_tender and tender_delivery and tender_delivery.get('quote'):
            t_q = tender_delivery['quote']
            t_verified = verify_quote(t_q, tender_text)
            t_p, t_fp, t_dx = _resolve_unified_page(tender_delivery['start'], t_ctx)
            has_tender_q = True
            msg = (
                f"排期里程碑矛盾且超招标交付期：投标进度表同一里程碑行出现 "
                f"{max_node['token']}（{max_node['days']}天）与 {min_node['token']}（{min_node['days']}天）横向不一致，"
                f"且 {max_node['token']} 超出招标文件要求的{tender_delivery['display']}"
            )
        else:
            t_q = min_node['line_str'] if verify_quote(min_node['line_str'], bid_text) else min_node['token']
            t_verified = verify_quote(t_q, bid_text)
            t_p, t_fp, t_dx = _resolve_unified_page(min_node['start'], b_ctx)
            has_tender_q = False
            msg = (
                f"进度计划表横向时间矛盾：同一里程碑条目描述为 {max_node['token']}（{max_node['days']}天），"
                f"同行时间列却标注为 {min_node['token']}（{min_node['days']}天）"
            )

        p2, fp2, dx2 = _resolve_unified_page(max_node['start'], b_ctx)
        findings.append({
            'code': 'CONTRADICTION',
            'severity': 'error',
            'scope': 'bid_internal',
            'param': 'schedule_t_plus',
            'has_tender_delivery_quote': has_tender_q,
            'message': msg,
            'tender_quote': t_q if t_verified else '',
            'bid_quote': b_q if b_verified else '',
            'quote_verified': bool(t_verified and b_verified),
            'tender_start': tender_delivery['start'] if has_tender_q and tender_delivery else min_node['start'],
            'tender_end': tender_delivery['end'] if has_tender_q and tender_delivery else min_node['end'],
            'tender_page': t_p,
            'tender_footer_page': t_fp,
            'tender_is_docx': t_dx,
            'bid_start': max_node['start'],
            'bid_end': max_node['end'],
            'bid_page': p2,
            'bid_footer_page': fp2,
            'bid_is_docx': dx2,
            'footer_page': fp2 if p2 is not None else t_fp,
            'is_docx_page': dx2 if p2 is not None else t_dx,
        })

    # 2. 纯跨书交付期上限超期检查（仅当招标明示交付期且未被上述同行矛盾覆盖时触发）
    if tender_delivery and tender_delivery.get('quote'):
        limit_days = int(tender_delivery['max_days'])
        for node in raw_nodes:
            if node['days'] <= limit_days:
                continue
            if any(abs(node['start'] - co) < 120 for co in covered_offsets):
                continue
            covered_offsets.append(node['start'])
            b_q = node['line_str'] if verify_quote(node['line_str'], bid_text) else node['token']
            t_q = tender_delivery['quote']
            b_ok = bool(b_q and verify_quote(b_q, bid_text))
            t_ok = bool(t_q and verify_quote(t_q, tender_text))
            p2, fp2, dx2 = _resolve_unified_page(node['start'], b_ctx)
            tp, tfp, tdx = _resolve_unified_page(tender_delivery['start'], t_ctx)
            findings.append({
                'code': 'CONTRADICTION',
                'severity': 'error',
                'scope': 'bid_internal',
                'param': 'schedule_t_plus',
                'has_tender_delivery_quote': True,
                'message': (
                    f"投标实施排期超出招标交付期限：招标要求{tender_delivery['display']}，"
                    f"投标书排期出现 {node['token']}（{node['days']}天 > {limit_days}天）"
                ),
                'tender_quote': t_q if t_ok else '',
                'bid_quote': b_q if b_ok else '',
                'quote_verified': bool(t_ok and b_ok),
                'tender_start': tender_delivery['start'],
                'tender_end': tender_delivery['end'],
                'tender_page': tp,
                'tender_footer_page': tfp,
                'tender_is_docx': tdx,
                'bid_start': node['start'],
                'bid_end': node['end'],
                'bid_page': p2,
                'bid_footer_page': fp2,
                'bid_is_docx': dx2,
                'footer_page': fp2 if p2 is not None else tfp,
                'is_docx_page': dx2 if p2 is not None else tdx,
            })

    return findings


def check_bid_self_contradictions(
    bid_text: str,
    bid_path: Optional[str | Path] = None,
    client=None,
    bid_media_ocr_spans: Optional[list[dict[str, int]]] = None,
    *,
    tender_text: str = '',
    tender_path: Optional[str | Path] = None,
) -> list[dict]:
    """扫描投标书内部前后承诺矛盾（质保期、总报价、响应时间、质保金比例、E48 进度 T+n 交叉比对 + LLM 语义冲突）。"""
    findings: list[dict] = []
    if not bid_text or not bid_text.strip():
        return findings

    bid_ctx = _build_unified_page_context(bid_path)

    extractors = (
        _extract_warranty_mentions,
        _extract_total_price_mentions,
        _extract_response_time_mentions,
        _extract_retention_mentions,
    )
    for ext_fn in extractors:
        mentions = [
            m for m in ext_fn(bid_text)
            if not _is_in_media_ocr_or_historical_contract(bid_text, int(m['start']), bid_media_ocr_spans)
        ]
        if len(mentions) < 2:
            continue
        first = mentions[0]
        for other in mentions[1:]:
            if other['value'] != first['value']:
                q1 = first['quote'] if verify_quote(first['quote'], bid_text) else ''
                q2 = other['quote'] if verify_quote(other['quote'], bid_text) else ''
                q_ok = bool(q1 and q2)
                p1, fp1, is_dx1 = _resolve_unified_page(first['start'], bid_ctx)
                p2, fp2, is_dx2 = _resolve_unified_page(other['start'], bid_ctx)
                blank_hint = (
                    '（注：前文含未填写的空白下划线，疑似残留招标合同模板条款）'
                    if '_' in q1
                    else ''
                )
                findings.append({
                    'code': 'CONTRADICTION',
                    'severity': 'error',
                    'scope': 'bid_internal',
                    'param': first['param'],
                    'message': (
                        f"标书前后{first['label']}承诺矛盾：前文为 {first['display']}"
                        f"（「{q1}」），后文为 {other['display']}（「{q2}」）{blank_hint}"
                    ),
                    'tender_quote': q1,
                    'bid_quote': q2,
                    'quote_verified': q_ok,
                    'tender_start': first['start'],
                    'tender_end': first['end'],
                    'tender_page': p1,
                    'tender_footer_page': fp1,
                    'tender_is_docx': is_dx1,
                    'bid_start': other['start'],
                    'bid_end': other['end'],
                    'bid_page': p2,
                    'bid_footer_page': fp2,
                    'bid_is_docx': is_dx2,
                    'footer_page': fp2 if p2 is not None else fp1,
                    'is_docx_page': is_dx2 if p2 is not None else is_dx1,
                })
                break

    if client is not None and not findings:
        warranty_paras = [
            (m.start(), _extract_sentence_around(bid_text, m.start(), m.end())[0])
            for m in re.finditer(r'(?:质保|保修|维保|售后服务)[^。\n]{6,80}[。\n]', bid_text)
        ]
        if len(warranty_paras) >= 2:
            pos_a, txt_a = warranty_paras[0]
            pos_b, txt_b = warranty_paras[-1]
            if txt_a != txt_b:
                prompt = _SELF_CONTRADICTION_PROMPT.format(
                    topic='质保与售后服务承诺', text_a=txt_a, text_b=txt_b
                )
                try:
                    resp = _call_f4_chat(client, [{'role': 'user', 'content': prompt}])
                    parsed = _parse_llm_json(getattr(resp, 'content', '') or '')
                except Exception:
                    # 照搬 L732-772 单条降级范式（llm_status='error_fallback'），严禁炸断 F4 整条流水线
                    parsed = None
                if parsed and parsed.get('is_contradiction') is True:
                    raw_qa = str(parsed.get('quote_a', '')).strip()
                    raw_qb = str(parsed.get('quote_b', '')).strip()
                    qa_ok = bool(raw_qa) and verify_quote(raw_qa, bid_text)
                    qb_ok = bool(raw_qb) and verify_quote(raw_qb, bid_text)
                    p1, fp1, is_dx1 = _resolve_unified_page(pos_a, bid_ctx)
                    p2, fp2, is_dx2 = _resolve_unified_page(pos_b, bid_ctx)
                    findings.append({
                        'code': 'CONTRADICTION',
                        'severity': 'error',
                        'scope': 'bid_internal',
                        'param': 'semantic_warranty',
                        'message': f"标书内部承诺语义矛盾：{parsed.get('reason', '前后表述冲突')}",
                        'tender_quote': raw_qa if qa_ok else '',
                        'bid_quote': raw_qb if qb_ok else '',
                        'quote_verified': (qa_ok and qb_ok),
                        'tender_start': pos_a,
                        'tender_end': pos_a + len(txt_a),
                        'tender_page': p1,
                        'tender_footer_page': fp1,
                        'tender_is_docx': is_dx1,
                        'bid_start': pos_b,
                        'bid_end': pos_b + len(txt_b),
                        'bid_page': p2,
                        'bid_footer_page': fp2,
                        'bid_is_docx': is_dx2,
                        'footer_page': fp2 if p2 is not None else fp1,
                        'is_docx_page': is_dx2 if p2 is not None else is_dx1,
                    })

    findings.extend(
        _check_schedule_t_plus_contradictions(
            bid_text=bid_text,
            tender_text=tender_text,
            bid_ctx=bid_ctx,
            tender_ctx=_build_unified_page_context(tender_path) if tender_path else None,
            bid_media_ocr_spans=bid_media_ocr_spans,
        )
    )

    return findings


def _filter_valid_requirements(
    raw_reqs: list[dict],
    *,
    include_submission_rules: bool = True,
) -> list[dict]:
    """过滤掉 usage_note、table_marker 与评标委员会规程（eval_rule），按需过滤线下递交形式规范（submission_rule）。"""
    valid = []
    for r in raw_reqs or []:
        kind = r.get('kind')
        if kind in ('usage_note', 'table_marker'):
            continue
        structured = r.get('structured')
        if isinstance(structured, dict) and structured.get('is_requirement') is False:
            continue
        role = r.get('clause_role') or _classify_invalid_clause_role(
            r.get('full_text') or r.get('text') or '',
            r.get('clause_no') or '',
        )
        if role == 'eval_rule':
            continue
        if not include_submission_rules and role == 'submission_rule':
            continue
        valid.append(r)
    return valid


def _evaluate_single_llm_req(
    task_ctx: dict[str, Any],
    tender_text: str,
    bid_text: str,
    bid_ctx: dict[str, Any],
    client: Any,
) -> tuple[int, dict[str, Any], Optional[dict[str, Any]]]:
    """E19 §2 Commit3.1（阶段 B 工作函数）：仅在线程池中调用 client.chat() 并组装单条结果。
    单条异常自动捕获并降级为 RESPONSE_OK（llm_status='error_fallback'），绝不中断整批任务。
    """
    idx = int(task_ctx['idx'])
    req = task_ctx['req']
    expanded_req_text = task_ctx['expanded_req_text']
    r_start = task_ctx['r_start']
    r_end = task_ctx['r_end']
    tender_window = task_ctx['tender_window']
    loc = task_ctx['loc']
    t_page = task_ctx['t_page']
    t_footer = task_ctx['t_footer']
    t_is_docx = task_ctx['t_is_docx']
    b_page = task_ctx['b_page']
    b_footer = task_ctx['b_footer']
    b_is_docx = task_ctx['b_is_docx']
    raw_req_quote = task_ctx['raw_req_quote']
    bid_window = task_ctx['bid_window']
    default_bid_quote = task_ctx['default_bid_quote']

    eff_t_win, eff_req_txt, eff_b_win = _compress_f4_prompt_inputs(
        tender_window,
        expanded_req_text,
        bid_window,
        default_bid_quote,
    )
    prompt = _RESPONSE_CHECK_PROMPT.format(
        tender_window=eff_t_win,
        req_text=eff_req_txt,
        bid_window=eff_b_win,
    )
    try:
        resp = _call_f4_chat(client, [{'role': 'user', 'content': prompt}])
        parsed = _parse_llm_json(getattr(resp, 'content', '') or '')
    except Exception as exc:
        # 单条 LLM 异常优雅降级，不炸整批
        ev_warn_fb = _check_missing_evidence(
            req_text=expanded_req_text,
            bid_quote=default_bid_quote,
            bid_window=bid_window,
            bid_text=bid_text,
        )
        display_fb_quote = (
            f"{default_bid_quote}{_EVIDENCE_WARNING_NOTE}"
            if (ev_warn_fb and default_bid_quote)
            else default_bid_quote
        )
        rec_fb = {
            'status': 'RESPONSE_OK',
            'req_index': idx,
            'mark': req.get('mark', ''),
            'clause_no': req.get('clause_no', ''),
            'tender_quote': raw_req_quote,
            'bid_quote': display_fb_quote,
            'bid_quote_raw': default_bid_quote,
            'quote_verified': bool(raw_req_quote and default_bid_quote),
            'tender_start': r_start,
            'tender_end': r_end,
            'tender_page': t_page,
            'tender_footer_page': t_footer,
            'tender_is_docx': t_is_docx,
            'bid_start': loc['start'],
            'bid_end': loc['end'],
            'bid_page': b_page,
            'bid_footer_page': b_footer,
            'bid_is_docx': b_is_docx,
            'footer_page': b_footer if b_page is not None else t_footer,
            'is_docx_page': b_is_docx if b_page is not None else t_is_docx,
            'reason': f"模型单条调用降级（{type(exc).__name__}）",
            'gate': loc.get('gate', 'direct'),
            'evidence_warning': _EVIDENCE_WARNING_NOTE if ev_warn_fb else None,
            'llm_status': 'error_fallback',
        }
        f_fb = None
        if ev_warn_fb:
            f_fb = {
                'code': 'MISSING_EVIDENCE',
                'severity': 'warning',
                'req_index': idx,
                'mark': req.get('mark', ''),
                'clause_no': req.get('clause_no', ''),
                'message': ev_warn_fb,
                'tender_quote': raw_req_quote,
                'bid_quote': default_bid_quote,
                'quote_verified': bool(raw_req_quote and default_bid_quote),
                'tender_start': r_start,
                'tender_end': r_end,
                'tender_page': t_page,
                'tender_footer_page': t_footer,
                'tender_is_docx': t_is_docx,
                'bid_start': loc['start'],
                'bid_end': loc['end'],
                'bid_page': b_page,
                'bid_footer_page': b_footer,
                'bid_is_docx': b_is_docx,
                'footer_page': b_footer if b_page is not None else t_footer,
                'is_docx_page': b_is_docx if b_page is not None else t_is_docx,
                'evidence_warning': _EVIDENCE_WARNING_NOTE,
            }
        return idx, rec_fb, f_fb

    status = (parsed or {}).get('status', 'RESPONSE_OK')
    if status not in ('RESPONSE_OK', 'MISSING_RESPONSE', 'CONTRADICTION', 'NEGATIVE_DEVIATION', 'NEED_MANUAL'):
        status = 'RESPONSE_OK'

    llm_t_quote = str((parsed or {}).get('tender_quote', '')).strip()
    llm_b_quote = str((parsed or {}).get('bid_quote', '')).strip()
    reason = str((parsed or {}).get('reason', '')).strip()

    if len(raw_req_quote) >= 500 and tender_text and verify_quote(raw_req_quote, tender_text):
        t_verified = len(llm_t_quote) >= 15 and verify_quote(llm_t_quote, tender_text)
    else:
        t_verified = bool(llm_t_quote) and verify_quote(llm_t_quote, tender_text)
    final_t_quote = llm_t_quote if t_verified else raw_req_quote
    t_ok = bool(final_t_quote) and verify_quote(final_t_quote, tender_text)
    if not t_ok:
        final_t_quote = ''

    if status == 'MISSING_RESPONSE':
        final_b_quote = ''
        b_ok = True
    else:
        b_ok = bool(llm_b_quote) and verify_quote(llm_b_quote, bid_text)
        final_b_quote = llm_b_quote if b_ok else ''
        if status == 'NEED_MANUAL' and not final_b_quote and default_bid_quote and verify_quote(default_bid_quote, bid_text):
            final_b_quote = default_bid_quote
            b_ok = True

    na_line_llm = _find_conditional_not_applicable_line(
        expanded_req_text,
        final_b_quote or default_bid_quote,
        bid_window,
    )
    if na_line_llm and (status != 'RESPONSE_OK' or (bid_text and tender_text and bid_text != tender_text)):
        status = 'NEED_MANUAL'
        if verify_quote(na_line_llm, bid_text):
            final_b_quote = na_line_llm
            b_ok = True
        elif not final_b_quote and default_bid_quote and verify_quote(default_bid_quote, bid_text):
            final_b_quote = default_bid_quote
            b_ok = True

    quote_verified = (t_ok and b_ok)
    if status == 'MISSING_RESPONSE':
        b_real_start = None
        b_real_end = None
    else:
        found_b_pos = bid_text.find(final_b_quote) if (final_b_quote and bid_text) else -1
        b_real_start = found_b_pos if found_b_pos >= 0 else loc['start']
        b_real_end = (
            (b_real_start + len(final_b_quote))
            if (final_b_quote and found_b_pos >= 0 and b_real_start is not None)
            else loc['end']
        )

    b_real_page, b_real_footer, b_real_is_docx = _resolve_unified_page(b_real_start, bid_ctx)

    ev_warn_llm = None
    if status == 'RESPONSE_OK':
        ev_warn_llm = _check_missing_evidence(
            req_text=expanded_req_text,
            bid_quote=final_b_quote or default_bid_quote,
            bid_window=bid_window,
            bid_text=bid_text,
        )

    display_llm_b_quote = (
        f"{final_b_quote}{_EVIDENCE_WARNING_NOTE}"
        if (ev_warn_llm and final_b_quote)
        else final_b_quote
    )

    rec = {
        'status': status,
        'req_index': idx,
        'mark': req.get('mark', ''),
        'clause_no': req.get('clause_no', ''),
        'tender_quote': final_t_quote,
        'bid_quote': display_llm_b_quote,
        'bid_quote_raw': final_b_quote,
        'quote_verified': quote_verified,
        'tender_start': r_start,
        'tender_end': r_end,
        'tender_page': t_page,
        'tender_footer_page': t_footer,
        'tender_is_docx': t_is_docx,
        'bid_start': b_real_start,
        'bid_end': b_real_end,
        'bid_page': b_real_page,
        'bid_footer_page': b_real_footer,
        'bid_is_docx': b_real_is_docx,
        'footer_page': b_real_footer if b_real_page is not None else t_footer,
        'is_docx_page': b_real_is_docx if b_real_page is not None else t_is_docx,
        'reason': reason,
        'gate': loc.get('gate', 'direct'),
        'evidence_warning': _EVIDENCE_WARNING_NOTE if ev_warn_llm else None,
        'llm_status': 'done',
    }

    finding_item: Optional[dict[str, Any]] = None
    if status == 'NEED_MANUAL':
        finding_item = {
            'code': 'NEED_MANUAL',
            'severity': 'warning',
            'consequence': 'none',
            'scope': 'tender_vs_bid',
            'req_index': idx,
            'mark': req.get('mark', ''),
            'clause_no': req.get('clause_no', ''),
            'message': (
                '附条件条款待人工确认：招标条款以“属于强制采购/特定情形”等为前提，'
                '投标文件声明为“（无）/不适用”；若本项目不涉及该强制标的则不构成废标'
            ),
            'tender_quote': final_t_quote,
            'bid_quote': final_b_quote,
            'quote_verified': quote_verified,
            'tender_start': r_start,
            'tender_end': r_end,
            'tender_page': t_page,
            'tender_footer_page': t_footer,
            'tender_is_docx': t_is_docx,
            'bid_start': b_real_start,
            'bid_end': b_real_end,
            'bid_page': b_real_page,
            'bid_footer_page': b_real_footer,
            'bid_is_docx': b_real_is_docx,
            'footer_page': b_real_footer if b_real_page is not None else t_footer,
            'is_docx_page': b_real_is_docx if b_real_page is not None else t_is_docx,
        }
    elif status in ('MISSING_RESPONSE', 'CONTRADICTION', 'NEGATIVE_DEVIATION'):
        finding_item = {
            'code': status,
            'severity': 'error',
            'scope': 'tender_vs_bid',
            'req_index': idx,
            'mark': req.get('mark', ''),
            'clause_no': req.get('clause_no', ''),
            'message': reason or (
                f"实质性条款漏应答：{final_t_quote[:50]}"
                if status == 'MISSING_RESPONSE'
                else f"响应内容与招标要求存在冲突：{reason}"
            ),
            'tender_quote': final_t_quote,
            'bid_quote': final_b_quote,
            'quote_verified': quote_verified,
            'tender_start': r_start,
            'tender_end': r_end,
            'tender_page': t_page,
            'tender_footer_page': t_footer,
            'tender_is_docx': t_is_docx,
            'bid_start': b_real_start,
            'bid_end': b_real_end,
            'bid_page': b_real_page,
            'bid_footer_page': b_real_footer,
            'bid_is_docx': b_real_is_docx,
            'footer_page': b_real_footer if b_real_page is not None else t_footer,
            'is_docx_page': b_real_is_docx if b_real_page is not None else t_is_docx,
        }
    elif ev_warn_llm:
        finding_item = {
            'code': 'MISSING_EVIDENCE',
            'severity': 'warning',
            'req_index': idx,
            'mark': req.get('mark', ''),
            'clause_no': req.get('clause_no', ''),
            'message': ev_warn_llm,
            'tender_quote': final_t_quote,
            'bid_quote': final_b_quote,
            'quote_verified': quote_verified,
            'tender_start': r_start,
            'tender_end': r_end,
            'tender_page': t_page,
            'tender_footer_page': t_footer,
            'tender_is_docx': t_is_docx,
            'bid_start': b_real_start,
            'bid_end': b_real_end,
            'bid_page': b_real_page,
            'bid_footer_page': b_real_footer,
            'bid_is_docx': b_real_is_docx,
            'footer_page': b_real_footer if b_real_page is not None else t_footer,
            'is_docx_page': b_real_is_docx if b_real_page is not None else t_is_docx,
            'evidence_warning': _EVIDENCE_WARNING_NOTE,
        }

    return idx, rec, finding_item


def check_star_responses(
    tender_text: str,
    bid_text: str,
    requirements: Optional[list[dict]] = None,
    client=None,
    tender_path: Optional[str | Path] = None,
    bid_path: Optional[str | Path] = None,
    bid_media_ocr_spans: Optional[list[dict[str, int]]] = None,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> dict[str, Any]:
    """执行招标 ★/▲ 要求 ↔ 投标响应逐条勾稽核验（公共签名与返回结构保持一字不变，E19 升级双阶段并发）。"""
    if requirements is None:
        marked = extract_marked_clauses(tender_text or '')
        wording = extract_invalid_bid_clauses(tender_text or '')
        requirements = marked + wording

    valid_reqs = _filter_valid_requirements(requirements)
    tender_ctx = _build_unified_page_context(tender_path)
    bid_ctx = _build_unified_page_context(bid_path)

    align_res = compare_contracts(tender_text or '', bid_text or '')
    _, tender_units = _build_clause_units(tender_text or '')
    _, bid_units = _build_clause_units(bid_text or '')
    align_map = align_res.get('alignment_map', {})

    # 按 req_index 映射槽位，确保并发归位后 results 与 findings 顺序与串行版逐字节一致
    results_by_idx: dict[int, dict[str, Any]] = {}
    findings_by_idx: dict[int, dict[str, Any]] = {}
    llm_tasks: list[dict[str, Any]] = []

    hit_count = 0
    direct_gate_hits = 0
    hybrid_gate_hits = 0

    # ── 阶段 A（按原序串行预定位，严禁进线程池，保护 hybrid 向量缓存 np.load/np.save）──
    for idx, req in enumerate(valid_reqs, start=1):
        if progress_cb is not None:
            progress_cb(0, len(valid_reqs))
        expanded_req_text, r_start, r_end = _expand_req_text(tender_text, req)
        t_lo = max(0, r_start - _REQ_EXPAND_BEFORE)
        t_hi = min(len(tender_text), r_end + _REQ_EXPAND_AFTER) if tender_text else r_end
        tender_window = tender_text[t_lo:t_hi] if tender_text else expanded_req_text

        loc = _locate_bid_window_for_req(
            req_text=expanded_req_text,
            req_start=r_start,
            req_end=r_end,
            tender_units=tender_units,
            bid_units=bid_units,
            align_map=align_map,
            bid_text=bid_text,
            client=client,
            media_ocr_spans=bid_media_ocr_spans,
        )

        t_page, t_footer, t_is_docx = _resolve_unified_page(r_start, tender_ctx)
        b_page, b_footer, b_is_docx = _resolve_unified_page(loc['start'], bid_ctx)

        raw_req_quote = (req.get('full_text') or req.get('text') or expanded_req_text).strip()
        if len(raw_req_quote) < 18 and len(expanded_req_text) > len(raw_req_quote):
            raw_req_quote = expanded_req_text
        if tender_text and not verify_quote(raw_req_quote, tender_text):
            raw_req_quote = expanded_req_text if verify_quote(expanded_req_text, tender_text) else ''

        role = req.get('clause_role') or _classify_invalid_clause_role(
            expanded_req_text, req.get('clause_no') or ''
        )
        if role == 'submission_rule':
            finding_sub = {
                'code': 'MISSING_RESPONSE',
                'severity': 'info',
                'consequence': 'none',
                'clause_role': 'submission_rule',
                'req_index': idx,
                'mark': req.get('mark', ''),
                'clause_no': req.get('clause_no', ''),
                'message': (
                    f"封标递交与形式自检提醒：「{raw_req_quote[:60]}」属线下印刷封装与递交规范，"
                    f"无需在标书正文专章文字应答，请于封标递交前人工核对份数、电子版介质与字迹清晰度"
                ),
                'tender_quote': raw_req_quote,
                'bid_quote': '',
                'quote_verified': bool(raw_req_quote),
                'tender_start': r_start,
                'tender_end': r_end,
                'tender_page': t_page,
                'tender_footer_page': t_footer,
                'tender_is_docx': t_is_docx,
                'bid_start': None,
                'bid_end': None,
                'bid_page': None,
                'bid_footer_page': None,
                'bid_is_docx': False,
                'footer_page': t_footer,
                'is_docx_page': t_is_docx if t_page is not None else False,
                'llm_status': 'skipped',
            }
            findings_by_idx[idx] = finding_sub
            results_by_idx[idx] = {**finding_sub, 'status': 'RESPONSE_OK'}
            hit_count += 1
            continue

        if not loc['hit']:
            miss_sev = 'warning' if role == 'technical_or_commercial' else 'error'
            finding = {
                'code': 'MISSING_RESPONSE',
                'severity': miss_sev,
                'clause_role': role,
                'req_index': idx,
                'mark': req.get('mark', ''),
                'clause_no': req.get('clause_no', ''),
                'message': f"实质性要求漏应答：投标书中未找到对「{raw_req_quote[:60]}」的响应内容",
                'tender_quote': raw_req_quote,
                'bid_quote': '',
                'quote_verified': bool(raw_req_quote),
                'tender_start': r_start,
                'tender_end': r_end,
                'tender_page': t_page,
                'tender_footer_page': t_footer,
                'tender_is_docx': t_is_docx,
                'bid_start': None,
                'bid_end': None,
                'bid_page': None,
                'bid_footer_page': None,
                'bid_is_docx': False,
                'footer_page': t_footer,
                'is_docx_page': t_is_docx if t_page is not None else False,
                'llm_status': 'skipped' if client is None else 'confirmed_missing',
            }
            findings_by_idx[idx] = finding
            results_by_idx[idx] = {**finding, 'status': 'MISSING_RESPONSE'}
            continue

        hit_count += 1
        if loc.get('gate') == 'hybrid':
            hybrid_gate_hits += 1
        else:
            direct_gate_hits += 1

        bid_window = loc['window']
        default_bid_quote = loc['matched_quote']
        if bid_text and not verify_quote(default_bid_quote, bid_text):
            default_bid_quote = ''

        t_warranties = _extract_warranty_mentions(expanded_req_text)
        b_warranties = _extract_warranty_mentions(bid_window)
        det_contradiction = None
        if t_warranties and b_warranties:
            if t_warranties[0]['value'] != b_warranties[0]['value']:
                det_contradiction = (
                    f"质保期与招标要求冲突：招标要求 {t_warranties[0]['display']}，"
                    f"投标响应为 {b_warranties[0]['display']}"
                )

        if client is None:
            na_line = (
                _find_conditional_not_applicable_line(expanded_req_text, default_bid_quote, bid_window)
                if (not det_contradiction and bid_text and tender_text and bid_text != tender_text)
                else ''
            )
            if na_line:
                na_quote = na_line if verify_quote(na_line, bid_text) else default_bid_quote
                f_nm = {
                    'code': 'NEED_MANUAL',
                    'severity': 'warning',
                    'consequence': 'none',
                    'scope': 'tender_vs_bid',
                    'req_index': idx,
                    'mark': req.get('mark', ''),
                    'clause_no': req.get('clause_no', ''),
                    'message': (
                        '附条件条款待人工确认：招标条款以“属于强制采购/特定情形”等为前提，'
                        '投标文件声明为“（无）/不适用”；若本项目不涉及该强制标的则不构成废标'
                    ),
                    'tender_quote': raw_req_quote,
                    'bid_quote': na_quote,
                    'quote_verified': bool(raw_req_quote and na_quote),
                    'tender_start': r_start,
                    'tender_end': r_end,
                    'tender_page': t_page,
                    'tender_footer_page': t_footer,
                    'tender_is_docx': t_is_docx,
                    'bid_start': loc['start'],
                    'bid_end': loc['end'],
                    'bid_page': b_page,
                    'bid_footer_page': b_footer,
                    'bid_is_docx': b_is_docx,
                    'footer_page': b_footer if b_page is not None else t_footer,
                    'is_docx_page': b_is_docx if b_page is not None else t_is_docx,
                    'llm_status': 'skipped',
                }
                findings_by_idx[idx] = f_nm
                results_by_idx[idx] = {**f_nm, 'status': 'NEED_MANUAL'}
            elif det_contradiction:
                f_item = {
                    'code': 'CONTRADICTION',
                    'severity': 'error',
                    'scope': 'tender_vs_bid',
                    'req_index': idx,
                    'mark': req.get('mark', ''),
                    'clause_no': req.get('clause_no', ''),
                    'message': det_contradiction,
                    'tender_quote': raw_req_quote,
                    'bid_quote': default_bid_quote,
                    'quote_verified': bool(raw_req_quote and default_bid_quote),
                    'tender_start': r_start,
                    'tender_end': r_end,
                    'tender_page': t_page,
                    'tender_footer_page': t_footer,
                    'tender_is_docx': t_is_docx,
                    'bid_start': loc['start'],
                    'bid_end': loc['end'],
                    'bid_page': b_page,
                    'bid_footer_page': b_footer,
                    'bid_is_docx': b_is_docx,
                    'footer_page': b_footer if b_page is not None else t_footer,
                    'is_docx_page': b_is_docx if b_page is not None else t_is_docx,
                    'llm_status': 'skipped',
                }
                findings_by_idx[idx] = f_item
                results_by_idx[idx] = {**f_item, 'status': 'CONTRADICTION'}
            else:
                ev_warn_msg = _check_missing_evidence(
                    req_text=expanded_req_text,
                    bid_quote=default_bid_quote,
                    bid_window=bid_window,
                    bid_text=bid_text,
                )
                display_bid_quote = (
                    f"{default_bid_quote}{_EVIDENCE_WARNING_NOTE}"
                    if (ev_warn_msg and default_bid_quote)
                    else default_bid_quote
                )
                rec_ok = {
                    'status': 'RESPONSE_OK',
                    'req_index': idx,
                    'mark': req.get('mark', ''),
                    'clause_no': req.get('clause_no', ''),
                    'tender_quote': raw_req_quote,
                    'bid_quote': display_bid_quote,
                    'bid_quote_raw': default_bid_quote,
                    'quote_verified': bool(raw_req_quote and default_bid_quote),
                    'tender_start': r_start,
                    'tender_end': r_end,
                    'tender_page': t_page,
                    'tender_footer_page': t_footer,
                    'tender_is_docx': t_is_docx,
                    'bid_start': loc['start'],
                    'bid_end': loc['end'],
                    'bid_page': b_page,
                    'bid_footer_page': b_footer,
                    'bid_is_docx': b_is_docx,
                    'footer_page': b_footer if b_page is not None else t_footer,
                    'is_docx_page': b_is_docx if b_page is not None else t_is_docx,
                    'similarity': loc['score'],
                    'gate': loc.get('gate', 'direct'),
                    'evidence_warning': _EVIDENCE_WARNING_NOTE if ev_warn_msg else None,
                    'llm_status': 'skipped',
                }
                results_by_idx[idx] = rec_ok

                if ev_warn_msg:
                    findings_by_idx[idx] = {
                        'code': 'MISSING_EVIDENCE',
                        'severity': 'warning',
                        'req_index': idx,
                        'mark': req.get('mark', ''),
                        'clause_no': req.get('clause_no', ''),
                        'message': ev_warn_msg,
                        'tender_quote': raw_req_quote,
                        'bid_quote': default_bid_quote,
                        'quote_verified': bool(raw_req_quote and default_bid_quote),
                        'tender_start': r_start,
                        'tender_end': r_end,
                        'tender_page': t_page,
                        'tender_footer_page': t_footer,
                        'tender_is_docx': t_is_docx,
                        'bid_start': loc['start'],
                        'bid_end': loc['end'],
                        'bid_page': b_page,
                        'bid_footer_page': b_footer,
                        'bid_is_docx': b_is_docx,
                        'footer_page': b_footer if b_page is not None else t_footer,
                        'is_docx_page': b_is_docx if b_page is not None else t_is_docx,
                        'evidence_warning': _EVIDENCE_WARNING_NOTE,
                        'llm_status': 'skipped',
                    }
            continue

        # 收集待进入阶段 B 并发调用 client.chat 的任务上下文
        llm_tasks.append({
            'idx': idx,
            'req': req,
            'expanded_req_text': expanded_req_text,
            'r_start': r_start,
            'r_end': r_end,
            'tender_window': tender_window,
            'loc': loc,
            't_page': t_page,
            't_footer': t_footer,
            't_is_docx': t_is_docx,
            'b_page': b_page,
            'b_footer': b_footer,
            'b_is_docx': b_is_docx,
            'raw_req_quote': raw_req_quote,
            'bid_window': bid_window,
            'default_bid_quote': default_bid_quote,
        })

    # ── 阶段 B（仅 client.chat 进线程池并发，按 req_index 严格升序归位）──
    if llm_tasks and client is not None:
        try:
            raw_conc = int(os.environ.get('BIDGUARD_F4_CONCURRENCY', '8') or '8')
        except ValueError:
            raw_conc = 8
        raw_conc = max(1, min(16, raw_conc))
        max_workers = max(1, min(raw_conc, len(llm_tasks)))
        total_llm = len(llm_tasks)
        if progress_cb is not None:
            progress_cb(0, total_llm)

        if max_workers == 1:
            for done_i, t_ctx in enumerate(llm_tasks, start=1):
                if progress_cb is not None:
                    progress_cb(done_i - 1, total_llm)
                r_idx, rec_out, f_out = _evaluate_single_llm_req(
                    t_ctx, tender_text, bid_text, bid_ctx, client
                )
                results_by_idx[r_idx] = rec_out
                if f_out is not None:
                    findings_by_idx[r_idx] = f_out
                if progress_cb is not None:
                    progress_cb(done_i, total_llm)
        else:
            pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix='f4_llm')
            cancelled_exc = False
            try:
                futures = [
                    pool.submit(
                        _evaluate_single_llm_req,
                        t_ctx,
                        tender_text,
                        bid_text,
                        bid_ctx,
                        client,
                    )
                    for t_ctx in llm_tasks
                ]
                done_i = 0
                for fut in as_completed(futures):
                    r_idx, rec_out, f_out = fut.result()
                    results_by_idx[r_idx] = rec_out
                    if f_out is not None:
                        findings_by_idx[r_idx] = f_out
                    done_i += 1
                    if progress_cb is not None:
                        progress_cb(done_i, total_llm)
            except BaseException:
                cancelled_exc = True
                pool.shutdown(wait=False, cancel_futures=True)
                raise
            finally:
                if not cancelled_exc:
                    pool.shutdown(wait=True, cancel_futures=False)

    total_reqs = len(valid_reqs)
    results: list[dict] = [results_by_idx[i] for i in range(1, total_reqs + 1) if i in results_by_idx]
    findings: list[dict] = [findings_by_idx[i] for i in range(1, total_reqs + 1) if i in findings_by_idx]

    # ── E2 验收修正：混合命中跨需求污染降级（保持在并发组装之后按原序执行）─────────
    direct_spans = [
        (int(r['bid_start']), int(r['bid_end']))
        for r in results
        if r.get('gate') == 'direct' and r.get('bid_start') is not None
    ]
    downgraded: list[dict] = []
    for r in results:
        if r.get('gate') != 'hybrid' or r.get('bid_start') is None:
            continue
        h_lo, h_hi = int(r['bid_start']), int(r['bid_end'])
        span_len = max(1, h_hi - h_lo)
        contaminated = any(
            max(h_lo, d_lo) < min(h_hi, d_hi)
            and (min(h_hi, d_hi) - max(h_lo, d_lo)) / span_len > 0.3
            for d_lo, d_hi in direct_spans
        )
        if contaminated:
            downgraded.append(r)
    for r in downgraded:
        r['status'] = 'MISSING_RESPONSE'
        r['gate'] = 'hybrid_rejected'
        r['bid_quote'] = ''
        r['bid_quote_raw'] = ''
        r['evidence_warning'] = None
        r.pop('quote_verified', None)
        hit_count -= 1
        hybrid_gate_hits -= 1
        findings.append({
            'code': 'MISSING_RESPONSE',
            'severity': 'error',
            'req_index': r.get('req_index'),
            'mark': r.get('mark', ''),
            'clause_no': r.get('clause_no', ''),
            'message': (
                f"实质性要求漏应答：混合检索命中区间与其他条款的响应原文重叠"
                f"（疑似跨需求污染），判定未响应「{str(r.get('tender_quote', ''))[:60]}」"
            ),
            'tender_quote': r.get('tender_quote', ''),
            'bid_quote': '',
            'quote_verified': False,
            'tender_start': r.get('tender_start'),
            'tender_end': r.get('tender_end'),
            'tender_page': r.get('tender_page'),
            'tender_footer_page': r.get('tender_footer_page'),
            'tender_is_docx': r.get('tender_is_docx', False),
            'bid_start': r.get('bid_start'),
            'bid_end': r.get('bid_end'),
            'bid_page': r.get('bid_page'),
            'bid_footer_page': r.get('bid_footer_page'),
            'bid_is_docx': r.get('bid_is_docx', False),
            'footer_page': r.get('tender_footer_page'),
            'is_docx_page': r.get('tender_is_docx', False),
            'llm_status': r.get('llm_status', 'skipped'),
        })

    hit_rate = round(hit_count / total_reqs, 4) if total_reqs > 0 else 1.0

    return {
        'findings': findings,
        'results': results,
        'alignment_summary': {
            'total_requirements': total_reqs,
            'aligned_hits': hit_count,
            'hit_rate': hit_rate,
            'direct_gate_hits': direct_gate_hits,
            'hybrid_gate_hits': hybrid_gate_hits,
        },
    }


def run_response_check(
    tender_path: str | Path,
    bid_path: str | Path,
    requirements: Optional[list[dict]] = None,
    client=None,
    *,
    tender_parsed_doc: Any = None,
    bid_parsed_doc: Any = None,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> dict[str, Any]:
    """F4 端到端主入口：双书 ★/▲ 条款逐条响应核验 + 投标书内部前后矛盾检测。"""
    tender_doc = tender_parsed_doc if tender_parsed_doc is not None else parse_document(str(tender_path))
    bid_doc = bid_parsed_doc if bid_parsed_doc is not None else parse_document(str(bid_path))

    if requirements is None:
        checklist = build_review_checklist(str(tender_path))
        requirements = checklist['marked_clauses'] + checklist['invalid_bid_clauses']

    bid_media_spans = getattr(bid_doc, 'media_ocr_spans', None)
    star_out = check_star_responses(
        tender_text=tender_doc.text,
        bid_text=bid_doc.text,
        requirements=requirements,
        client=client,
        tender_path=tender_path,
        bid_path=bid_path,
        bid_media_ocr_spans=bid_media_spans,
        progress_cb=progress_cb,
    )

    internal_contradictions = check_bid_self_contradictions(
        bid_text=bid_doc.text,
        bid_path=bid_path,
        client=client,
        bid_media_ocr_spans=bid_media_spans,
        tender_text=tender_doc.text,
        tender_path=tender_path,
    )

    all_findings = list(star_out['findings']) + list(internal_contradictions)
    return {
        'findings': all_findings,
        'star_results': star_out['results'],
        'self_contradictions': internal_contradictions,
        'alignment_summary': star_out['alignment_summary'],
    }


def dry_run_corpus_alignment(corpus_dir: str | Path = 'data/corpus/m0_samples') -> list[dict]:
    """11 份招标文件确定性对齐链路试跑（0 Token）。"""
    c_dir = Path(corpus_dir)
    if not c_dir.exists():
        return []
    files = sorted([p for p in c_dir.iterdir() if p.suffix.lower() in ('.docx', '.pdf')])
    report = []
    for f in files:
        checklist = build_review_checklist(str(f))
        marked_reqs = [c for c in checklist['marked_clauses'] if c.get('kind') == 'requirement']
        wording_reqs = checklist['invalid_bid_clauses']
        all_reqs = marked_reqs + wording_reqs

        doc = parse_document(str(f))
        out = check_star_responses(
            tender_text=doc.text,
            bid_text=doc.text,
            requirements=all_reqs,
            client=None,
            tender_path=f,
            bid_path=f,
        )
        summary = out['alignment_summary']
        report.append({
            'file': f.name,
            'star_triangle_count': len(marked_reqs),
            'wording_ab_count': len(wording_reqs),
            'total_requirements': summary['total_requirements'],
            'aligned_hits': summary['aligned_hits'],
            'hit_rate': summary['hit_rate'],
        })
    return report


if __name__ == '__main__':
    rows = dry_run_corpus_alignment()
    print(f"=== F4 确定性对齐链路试跑报告（共 {len(rows)} 份语料，0 Token）===")
    for r in rows:
        print(
            f"- {r['file']}: ★/▲要求={r['star_triangle_count']} | "
            f"模式A/B={r['wording_ab_count']} | 总要求={r['total_requirements']} | "
            f"对齐命中={r['aligned_hits']}/{r['total_requirements']} ({r['hit_rate']*100:.1f}%)"
        )