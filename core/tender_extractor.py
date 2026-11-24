# -*- coding: utf-8 -*-
"""F1 招标文件废标红线与★/▲条款提取器 —— 确定性层（0 Token，纯规则）。

模块定位（PRD-02 §7 F1 第一层）：
    在 LLM 分段抽取之前，用确定性规则把整本招标文件中的强制条款"圈出来"，
    产出结构化候选清单。三层职责：
    ① ★/▲ 标记条款提取（标记型语料，含 E3 碎片过滤与 PDF 印刷页码映射）；
    ② 无标记措辞型强制条款提取（全文无任何 ★/▲ 标记，模式 A / 模式 B）；
    ③ 章节与审查区定位（资格审查 / 符合性审查 / 评标办法·评分细则表），供
       LLM 分段层按区域投喂、防止整本直塞导致注意力衰减（PRD R-01）。

实现规格（签名不得修改）：
    load_document(file_path) -> ParsedDoc
    locate_chapters(text) -> list[dict]              # 第X章标题与偏移
    extract_marked_clauses(text) -> list[dict]       # ★/▲ 标记条款
    extract_invalid_bid_clauses(text) -> list[dict]  # 无标记措辞型（模式A/B）
    locate_keyword_sections(text, keywords) -> list[dict]  # 审查区/评分区定位
    build_review_checklist(file_path) -> dict        # 四类候选汇总（一次成稿）
"""
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Optional
import re

from core.interfaces import ParsedDoc
from core.parser import build_pdf_page_spans, offset_to_page, parse_document

# ★/▲ 标记（语料实证：#4 南京病理 ★19/▲10、#9 芜湖 ★6/▲3、#7 连云港 ▲62、#11 滁州托育 ▲26）
_MARK_RE = re.compile(r'[★▲]')

# 条款编号头（向前吸附用）：（十四）/ (14) / 2.1 / 第X条 / 一、 等
_CLAUSE_HEADER_RE = re.compile(
    r'（[一二三四五六七八九十百零两]+）'
    r'|\([一二三四五六七八九十百零两]+\)'
    r'|（\d{1,3}）'
    r'|\(\d{1,3}\)'
    r'|第[一二三四五六七八九十百千零两]+条'
    r'|[一二三四五六七八九十百零两]+、'
    r'|\d{1,2}\.\d{1,2}'
)

# 章标题：第一章 投标邀请 / 第五章 评标方法与评标标准
_CHAPTER_RE = re.compile(r'第[一二三四五六七八九十百零两]+章\s*[^\n第]{0,40}')

# 模式 A：实质性要求模板句（徐州份核验：句式固定、自带承诺函名称）
_PATTERN_A_RE = re.compile(r'不允许偏离的实质性要求')
_PROMISE_DOC_RE = re.compile(r'《([^》]{2,30})》')

# 模式 B：无效投标触发词（语料实证变体，要求带"处理"落点防误伤泛论）
_PATTERN_B_RE = re.compile(
    r'无效投标处理|投标无效处理|作无效投标|视为无效投标|按无效投标|无效响应处理'
)

# 标记使用说明语（元说明，非采购要求本身，F1 输出要求清单时应排除）
_USAGE_NOTE_RE = re.compile(
    r'品目清单'
    r'|根据采购需求.{0,8}[“"]?[▲★][”"]?功能要求'
    r'|打[★▲]指标'                      # 评分说明：打★指标为必须满足项 / 打▲指标为重要指标
    r'|标有\s*[“"]?\s*[★▲]\s*[”"]?\s*的'  # 实质性说明：标有"★"的参数为实质性参数（亳州实证含空格+引号）
    r'|[★▲]为(政府)?强制采购'           # 节能说明：▲为政府强制采购节能产品
    r'|标注\s*[“"]?\s*[▲★]\s*[”"]?'     # 标的说明：标注"▲"的标的为主要标的（芜湖 2026-11-04 终审新增）
    r'|带\s*[★▲]\s*的项'                # 划型说明：带★的项为行业（芜湖中小企业划型附表）
    # —— 2026-11-04 LLM 分歧人工核定新增（第三轮收口，均为全国通用政采模板）——
    r'|打\s*[“"]?\s*[★▲]\s*[”"]?\s*内容'      # 偏离表填写说明：实质性要求（打"★"内容）作出明确响应
    r'|[“"]?★[”"]?内容为实质性要求'           # 符合性说明：本文件中的"★"内容为实质性要求
    r'|每有一项不满足扣'                       # 扣分规则：标"▲"项每有一项不满足扣0.5分
    r'|项加\d+分'                              # 加分规则：每1个"▲"项加2分
    r'|未标\s*[“"]?\s*[★▲]\s*[”"]?\s*的'      # 一般参数说明：未标"▲"的为一般参数
    r'|中星号\s*[“"]?\s*[★▲]\s*[”"]?\s*指标'   # 标记说明：采购需求中星号"★"指标和要求（北交大 2026-11-12 新增）
)

# 表格行标记碎片（kind=table_marker，2026-11-04 用户终审芜湖实测定案）：
# 中小企业划型附表的行业名"工业★/仓储业★"——标记在行尾。
_TABLE_TRAILING_RE = re.compile(r'[★▲]\s*$')

# E3 §2.3 碎片过滤：剥离 ★/▲ 符号与空白后，仅剩 1~2 个汉字且无编号/无谓语/无数值单位的孤立残词（如 "▲值回"）
# 注意：绝不误伤滁州物业 3 字真功能项（"▲残值回"、"▲资金使"）与南京病理带编号短要求（"★（1）常规制片"）
# '值回'（滁州'▲残值回充'断行截断）入黑名单；'中共无'（芜湖）不在列——
# M0 人工终审口径（tests/test_tender_extractor.py 锁定）：其与真功能项语法同构，
# 提取器不硬判，保持 requirement 留人工定稿，过滤它即违反零回归底线。
_FRAGMENT_WORD_BLACKLIST = frozenset({'值回'})


def _is_meaningless_short_fragment(merged_text: str) -> bool:
    """判断是否为无动宾语义的表格断行残词。若命中则降级为 usage_note
    （不进 requirement 清单，同时保持 ★/▲ 符号总数守恒）。

    2026-11-12 修订：移除"剥离标记后 ≤2 纯汉字即判碎片"的硬判分支。
    依据 GT 人工终审口径（README 滁州物业 14 条维持 requirement）：
    滁州物业功能表中 '▲制单'/'▲查询' 为真功能项（行内有"须提供功能页面
    截图"佐证），与真功能项语法同构的残词一律不硬判、留人工定稿。
    全 13 份语料实测该分支仅命中这 2 行且均与 GT 相悖，砍掉即零回归。
    """
    stripped = re.sub(r'[★▲\s]+', '', merged_text or '')
    if not stripped:
        return True
    if stripped in _FRAGMENT_WORD_BLACKLIST:
        return True
    # 若含编号、括号、数字、标点，说明是带结构短要求（如 "（1）常规制片"），绝不判定为碎片
    if re.search(r'[0-9（()）、.．：:，,。；;≥≤%]', stripped):
        return False
    return False


def _classify_kind(merged_text: str) -> str:
    """标记条款三分类：usage_note（标记使用元说明或孤立短残词）/ table_marker（附表行
    尾标记碎片）/ requirement（投标人须响应的实质要求）。"""
    if _USAGE_NOTE_RE.search(merged_text):
        return 'usage_note'
    first_line = merged_text.split('\n', 1)[0].strip()
    if _TABLE_TRAILING_RE.search(first_line):
        return 'table_marker'
    if _is_meaningless_short_fragment(merged_text):
        return 'usage_note'
    return 'requirement'

# 章节语义关键词（定位 评标办法 / 资格审查 / 符合性审查 / 评分细则）
_EVAL_CHAPTER_KEYS = ('评标办法', '评标方法', '评标标准', '评分细则')
_QUALIFY_KEYS = ('资格性审查', '资格审查', '申请人的资格要求', '供应商资格要求')
_COMPLIANCE_KEYS = ('符合性审查', '实质性要求审查')

# ── E23 §2.1：招标文件开标/投标截止日期 0-Token 确定性提取（通用结构规则 + 防误抓护栏）──
_OPEN_DATE_ANCHOR_RE = re.compile(
    r'(?:提交投标文件截止时间[、，,\s]*开标时间(?:和地点|及地点)?'
    r'|递交投标文件截止时间[、，,\s]*开标时间(?:和地点|及地点)?'
    r'|开\s*标\s*(?:及|与)\s*截\s*标\s*时\s*间(?:和地点|及地点)?'
    r'|开\s*标\s*时\s*间(?:和地点|及地点)?'
    r'|开\s*标\s*日\s*期'
    r'|截\s*标\s*时\s*间'
    r'|截\s*标\s*日\s*期'
    r'|提交投标文件截止时间'
    r'|递交投标文件截止时间'
    r'|投标文件递交截止时间'
    r'|投标截止时间'
    r'|递交响应文件截止时间'
    r'|提交响应文件截止时间'
    r'|响应文件提交截止时间'
    r'|响应文件开启时间'
    r'|磋商(?:响应)?文件(?:递交|提交)截止时间'
    r'|报价截止时间)'
)

_OPEN_DATE_VALUE_RE = re.compile(
    r'(20[2-3]\s*\d)\s*[年\-/.]\s*([01]?\s*\d)\s*[月\-/.]\s*([0-3]?\s*\d)\s*日?'
)

_OPEN_DATE_CN_VALUE_RE = re.compile(
    r'([二两][〇零oO0-9一二三四五六七八九]{3})\s*年\s*'
    r'([正一二三四五六七八九十冬腊]{1,3})\s*月\s*'
    r'([一二三四五六七八九十廿]{1,3})\s*日?'
)

# 锚点与日期之间若出现新的非开标章节标题（如前文无日期的资格句后接"获取招标文件"），立即截断搜索窗口防串行误抓
_NON_OPEN_SECTION_STOP_RE = re.compile(
    r'(?:获取(?:招标|采购|磋商|谈判)文件|招标文件(?:的)?获取|采购文件(?:的)?获取|公告期限|投标人资格要求|申请人的资格要求)'
)

_CN_DIGIT_MAP = {
    '〇': 0, '零': 0, 'o': 0, 'O': 0, '0': 0,
    '一': 1, '壹': 1, '1': 1,
    '二': 2, '贰': 2, '两': 2, '2': 2,
    '三': 3, '叁': 3, '3': 3,
    '四': 4, '肆': 4, '4': 4,
    '五': 5, '伍': 5, '5': 5,
    '六': 6, '陆': 6, '6': 6,
    '七': 7, '柒': 7, '7': 7,
    '八': 8, '捌': 8, '8': 8,
    '九': 9, '玖': 9, '9': 9,
}


def _parse_cn_numeral_int(raw: str, *, is_year: bool = False) -> Optional[int]:
    """将中文数字日期段（如 '二〇二六' / '十一' / '二十五'）转为整数。"""
    s = re.sub(r'\s+', '', raw or '')
    if not s:
        return None
    if is_year:
        if len(s) != 4:
            return None
        digits: list[str] = []
        for ch in s:
            d = _CN_DIGIT_MAP.get(ch)
            if d is None:
                return None
            digits.append(str(d))
        return int(''.join(digits))

    if s in ('正',):
        return 1
    if s in ('冬',):
        return 11
    if s in ('腊',):
        return 12
    if '廿' in s:
        tail = s.replace('廿', '')
        return 20 + (_CN_DIGIT_MAP.get(tail, 0) if tail else 0)
    if '十' in s:
        left, right = s.split('十', 1)
        tens = 1 if not left else _CN_DIGIT_MAP.get(left)
        ones = 0 if not right else _CN_DIGIT_MAP.get(right)
        if tens is None or ones is None:
            return None
        return tens * 10 + ones
    if len(s) == 1 and s in _CN_DIGIT_MAP:
        return _CN_DIGIT_MAP[s]
    return None


def _is_valid_gap_and_not_range(window: str, date_start: int, date_end: int) -> bool:
    """校验锚点与日期间的噪声可控，且该日期不紧跟'至/到/—'+另一日期（排除获取时间区间）。"""
    between = window[:date_start]
    cleaned_between = re.sub(
        r'[\s:：、，,。；;（）()\[\]【】\-—.．0-9一二三四五六七八九十]|时间|日期|地点|北京|上午|下午|截标|开标',
        '',
        between,
    )
    if len(cleaned_between) > 6:
        return False

    after_date = window[date_end:date_end + 28]
    if re.match(r'^\s*(?:至|到|—|-|~|～)\s*(?:20[2-3]\s*\d|[01]?\s*\d\s*月|[二两][〇零oO0-9一二三四五六七八九]{3}\s*年|[正一二三四五六七八九十冬腊]{1,3}\s*月)', after_date):
        return False
    return True


def extract_open_date_with_evidence(text: str) -> Optional[dict[str, Any]]:
    """E23 §2.1：从招标文件全文提取开标/投标截止日期，并返回带原文片段与偏移的证据对象。

    通用泛化设计与明确规则边界说明：
    1. 不针对特定样本硬编码，基于全国政采/国企标准招标锚点同义词族提取；
    2. 允许锚点与日期之间跨换行（\\n）、列表序号（1./（1））、时间标签与 PDF 短页码；
    3. 排除前接'截止/截至'后接'前/内/止'的资格回顾期句式，以及'YYYY年MM月DD日至...'发售区间；
    4. 同时兼容阿拉伯数字日期（2026-10-16 / 2026年10月16日）与中文大写日期（二〇二六年十一月五日）；
    5. 已知规则层边界：若招标正文之后另附延期/更正公告修改开标日、表格双栏隔断超过 120 字符，
       或扫描件 OCR 将年份数字损毁（如 2O26），需依赖人工手填/修正开标日（支持手填优先与冲突告警）。

    Returns:
        {'open_date': 'YYYY-MM-DD', 'quote': 原文逐字片段, 'offset': int} 或 None
    """
    if not text:
        return None

    for m_anchor in _OPEN_DATE_ANCHOR_RE.finditer(text):
        a_start, a_end = m_anchor.start(), m_anchor.end()

        # 护栏 1：排除资格要求中的相对时间描述（如 "截止提交投标文件截止时间前..." / "...截止时间前三年内"）
        prefix_4 = text[max(0, a_start - 4):a_start]
        suffix_10 = text[a_end:min(len(text), a_end + 10)]
        if re.search(r'^\s*(?:前|以前|之前|内|止|起)', suffix_10):
            continue
        if ('截止' in prefix_4 or '截至' in prefix_4) and not re.search(r'^\s*[：:\n1-9（(]', suffix_10):
            continue

        window = text[a_end:min(len(text), a_end + 120)]
        m_stop = _NON_OPEN_SECTION_STOP_RE.search(window)
        if m_stop:
            window = window[:m_stop.start()]

        for m_date in _OPEN_DATE_VALUE_RE.finditer(window):
            if not _is_valid_gap_and_not_range(window, m_date.start(), m_date.end()):
                continue
            y_str = re.sub(r'\s+', '', m_date.group(1))
            m_str = re.sub(r'\s+', '', m_date.group(2))
            d_str = re.sub(r'\s+', '', m_date.group(3))
            try:
                dt = datetime(int(y_str), int(m_str), int(d_str))
                quote = text[a_start:a_end + m_date.end()]
                return {
                    'open_date': dt.strftime('%Y-%m-%d'),
                    'quote': quote,
                    'offset': a_start,
                }
            except ValueError:
                continue

        # 次级回退：同窗口内匹配中文大写年月日（如 "二〇二六年十一月五日"）
        for m_cn in _OPEN_DATE_CN_VALUE_RE.finditer(window):
            if not _is_valid_gap_and_not_range(window, m_cn.start(), m_cn.end()):
                continue
            year = _parse_cn_numeral_int(m_cn.group(1), is_year=True)
            month = _parse_cn_numeral_int(m_cn.group(2), is_year=False)
            day = _parse_cn_numeral_int(m_cn.group(3), is_year=False)
            if year is None or month is None or day is None:
                continue
            try:
                dt = datetime(year, month, day)
                quote = text[a_start:a_end + m_cn.end()]
                return {
                    'open_date': dt.strftime('%Y-%m-%d'),
                    'quote': quote,
                    'offset': a_start,
                }
            except ValueError:
                continue

    return None


def extract_open_date_from_tender_text(text: str) -> Optional[str]:
    """E23 §2.1：从招标文件全文提取开标日期或投标截止日期（返回 YYYY-MM-DD，未识别返回 None）。"""
    ev = extract_open_date_with_evidence(text)
    return ev['open_date'] if ev else None


def load_document(file_path: str) -> ParsedDoc:
    """解析招标文件为 ParsedDoc（复用 core.parser，含扫描件 OCR 兜底）。"""
    return parse_document(file_path)


def _find_clause_header_before(text: str, pos: int, window: int = 800) -> str:
    """在 pos 之前 window 字符窗口内找最近的条款编号头，返回编号原文（无则空串）。"""
    seg_start = max(0, pos - window)
    segment = text[seg_start:pos]
    last = ''
    for m in _CLAUSE_HEADER_RE.finditer(segment):
        last = m.group(0)
    return last


def _expand_enclosing_clause(text: str, hit_start: int, hit_end: int,
                             max_len: int = 600) -> tuple[int, int, str]:
    """把命中点扩展为所在编号条款的 [start, end) 与条款编号。"""
    clause_no = _find_clause_header_before(text, hit_start)
    start = hit_start
    if clause_no:
        idx = text.rfind(clause_no, max(0, hit_start - 800), hit_start)
        if idx >= 0:
            start = idx
    nxt = _CLAUSE_HEADER_RE.search(text, hit_end, hit_end + max_len)
    end = nxt.start() if nxt else min(len(text), hit_end + max_len)
    period = text.rfind('。', start, end)
    if period > start + 20:
        end = period + 1
    if end - start > max_len:
        end = start + max_len
    return start, end, clause_no


_CHAPTER_SPLIT_RE = re.compile(r'^(第[一二三四五六七八九十百零两]+章)\s*(.*)$')


def locate_chapters(text: str) -> list[dict]:
    """扫描招标书"第X章 标题"锚点，返回 [{index, title, start}, ...]。"""
    chapters = []
    seen_spans: set[tuple[int, int]] = set()
    for m in _CHAPTER_RE.finditer(text):
        key = (m.start(), m.end())
        if key in seen_spans:
            continue
        seen_spans.add(key)
        raw = m.group(0).strip()
        sm = _CHAPTER_SPLIT_RE.match(raw)
        if sm:
            index = sm.group(1)
            title = sm.group(2).strip()
        else:
            parts = raw.split(None, 1)
            index = parts[0]
            title = parts[1].strip() if len(parts) > 1 else ''
        chapters.append({'index': index, 'title': title, 'start': m.start()})
    return chapters


def extract_marked_clauses(text: str) -> list[dict]:
    """提取 ★/▲ 标记条款（标记型语料的确定性主通道）。"""
    lines = []
    offset = 0
    for raw_line in text.split('\n'):
        lines.append((offset, raw_line))
        offset += len(raw_line) + 1

    hits = []
    # 预扫描：说明语行独立成档（每行仅一条），★/▲ 双通道均跳过这些行
    note_line_idx: set[int] = set()
    for idx, (line_start, line_text) in enumerate(lines):
        if _MARK_RE.search(line_text) and _USAGE_NOTE_RE.search(line_text):
            note_line_idx.add(idx)
            hits.append({
                'mark': _MARK_RE.search(line_text).group(),
                'text': line_text.strip(),
                'start': line_start,
                'end': line_start + len(line_text),
                'clause_no': _find_clause_header_before(text, line_start),
                'kind': 'usage_note',
            })

    # 按标记类型各自独立扫描合并：★ 与 ▲ 是两类不同强度的强制条款，严禁混并
    for mark in ('★', '▲'):
        i = 0
        while i < len(lines):
            line_start, line_text = lines[i]
            if mark not in line_text or i in note_line_idx:
                i += 1
                continue
            j = i
            merged_end = line_start + len(line_text)
            merged_lines = [line_text.strip()]
            while j + 1 < len(lines):
                nxt_start, nxt_text = lines[j + 1]
                # 双向防混并：①说明语行/孤立碎片行不并入要求记录；②说明语记录也不吞并后续要求行
                if (mark in nxt_text and len(nxt_text.strip()) < 300
                        and not _USAGE_NOTE_RE.search(nxt_text)
                        and not _is_meaningless_short_fragment(nxt_text)
                        and not _USAGE_NOTE_RE.search('\n'.join(merged_lines))
                        and not _is_meaningless_short_fragment('\n'.join(merged_lines))):
                    merged_lines.append(nxt_text.strip())
                    merged_end = nxt_start + len(nxt_text)
                    j += 1
                else:
                    break
            clause_no = _find_clause_header_before(text, line_start)
            merged_text = '\n'.join(merged_lines)
            hits.append({
                'mark': mark,
                'text': merged_text,
                'start': line_start,
                'end': merged_end,
                'clause_no': clause_no,
                'kind': _classify_kind(merged_text),
            })
            i = j + 1
    hits.sort(key=lambda h: h['start'])
    return hits


_EVAL_BLOCK_HEADER_RE = re.compile(
    r'^(?:[一二三四五六七八九十]+、|\([一二三四五六七八九十]+\)|（[一二三四五六七八九十]+）)?\s*'
    r'(?:评标办法|评标方法|评标标准|评标程序|评审办法)'
)
_SUB_ITEM_NUM_RE = re.compile(r'(?:^|\n)[ \t]*(\d{1,2}[、.．])[ \t]*')
_EVAL_COMMITTEE_RULE_RE = re.compile(
    r'^(?:[一二三四五六七八九十]+、\s*)?评标办法'
    r'|^\d{1,2}[、.．]\s*报价过低[：:]'
    r'|评标委员会(?:根据评分标准|认为投标人(?:的报价明显低于)?|应当将其作为无效投标)'
    r'|按照评审因素的量化指标评审得分最高'
)
_SUBMISSION_RULE_RE = re.compile(
    r'投标文件份数|正本.*副本|副本.*份|未按规定递交电子版投标文件'
    r'|字迹模糊|辨认不清'
    r'|密封(?:和|及|与)?标记|外层包装|封口处|装订要求|胶装'
)


def classify_invalid_clause_role(clause_text: str, clause_no: str = '') -> str:
    """区分实质性响应条款、评标委员会规程与线下递交/排版形式要求。"""
    stripped = (clause_text or '').strip()
    if _EVAL_COMMITTEE_RULE_RE.search(stripped):
        return 'eval_rule'
    if _SUBMISSION_RULE_RE.search(stripped):
        return 'submission_rule'
    return 'requirement'


_classify_invalid_clause_role = classify_invalid_clause_role


_PROCUREMENT_CH_KEYS = ('采购需求', '技术要求', '项目需求', '技术标准')
_TECH_NUMBERED_SUB_RE = re.compile(
    r'(?:^|\n)[ \t]*(（\d{1,2}）|\(\d{1,2}\)|\d{1,2}[、.．](?!\d))[ \t]*([^\n]+)'
)


def _pick_procurement_chapter(
    text: str,
    real_chapters: list[dict],
) -> tuple[Optional[dict], int]:
    """从真实章节候选中选出采购需求正文（避开前文概览短清单与正文内句中引用）。"""
    candidates: list[tuple[int, dict, bool, int]] = []
    for idx, ch in enumerate(real_chapters):
        if not any(k in ch['title'] for k in _PROCUREMENT_CH_KEYS):
            continue
        ch_start = ch['start']
        ch_end = real_chapters[idx + 1]['start'] if idx + 1 < len(real_chapters) else len(text)
        seg_len = len(text[ch_start:ch_end].strip())
        is_line_start = ch_start == 0 or text[ch_start - 1] in '\n\r\f'
        candidates.append((idx, ch, is_line_start, seg_len))

    if not candidates:
        return None, -1

    # 优先：行首真实章标题 + 正文非短存根（>=80字），避免“第三章内列举各章标题”仅十余字假命中
    for idx, ch, is_line_start, seg_len in candidates:
        if is_line_start and seg_len >= 80:
            return ch, idx
    # 次选：任意满足正文字数门槛的候选
    for idx, ch, _is_ls, seg_len in candidates:
        if seg_len >= 80:
            return ch, idx
    # 兜底：选最长片段
    best = max(candidates, key=lambda item: item[3])
    return best[1], best[0]


def _trim_trailing_table_number(seg: str, start_in_seg: int, end_in_seg: int) -> int:
    """剔除片段末尾孤立 PDF 页码或表格数量数字行，保持原文连续子串。"""
    sub = seg[start_in_seg:end_in_seg].rstrip()
    m_tail = re.search(r'(?:\r?\n)+[ \t]*\d{1,3}[ \t]*$', sub)
    if m_tail:
        return start_in_seg + m_tail.start()
    return start_in_seg + len(sub)


_PATTERN_C_SUBSEC_SPLIT_RE = re.compile(
    r'\n[ \t]*(?:（[一二三四五六七八九十]+）[^\n]{1,40}|（\d{1,2}）[^\n]{1,40})'
)


def _split_oversized_pattern_c_span(
    text: str,
    abs_start: int,
    abs_end: int,
    base_label: str,
    *,
    soft_limit: int = 1800,
    min_subsec_gap: int = 800,
) -> list[tuple[int, int, str]]:
    """E49 A1：对超长 Pattern C 候选按子节头（（一）/（1））及换行/句号收口切分，保持精确源文偏移。"""
    if abs_end - abs_start <= soft_limit:
        return [(abs_start, abs_end, base_label)]

    block = text[abs_start:abs_end]
    breaks = [0]
    for m in _PATTERN_C_SUBSEC_SPLIT_RE.finditer(block):
        pos = m.start() + 1
        if pos - breaks[-1] >= min_subsec_gap:
            breaks.append(pos)
    breaks.append(len(block))

    raw_spans: list[tuple[int, int]] = []
    for a, b in zip(breaks[:-1], breaks[1:]):
        sub = block[a:b]
        ls = len(sub) - len(sub.lstrip())
        rs = len(sub.rstrip())
        if rs > ls:
            raw_spans.append((abs_start + a + ls, abs_start + a + rs))

    final_spans: list[tuple[int, int]] = []
    for s0, e0 in raw_spans:
        if e0 - s0 <= soft_limit:
            final_spans.append((s0, e0))
            continue
        cur = s0
        while cur < e0:
            if e0 - cur <= soft_limit:
                sub = text[cur:e0]
                ls = len(sub) - len(sub.lstrip())
                rs = len(sub.rstrip())
                if rs > ls:
                    final_spans.append((cur + ls, cur + rs))
                break
            cut = text.rfind('\n', cur + 600, cur + soft_limit)
            if cut <= cur:
                p_cut = text.rfind('。', cur + 600, cur + soft_limit)
                cut = (p_cut + 1) if p_cut > cur else (cur + soft_limit)
            sub = text[cur:cut]
            ls = len(sub) - len(sub.lstrip())
            rs = len(sub.rstrip())
            if rs > ls:
                final_spans.append((cur + ls, cur + rs))
            cur = cut
            while cur < e0 and text[cur] in ' \t\r\n':
                cur += 1

    if not final_spans:
        return [(abs_start, abs_end, base_label)]

    out: list[tuple[int, int, str]] = []
    for idx, (s0, e0) in enumerate(final_spans):
        first_line = text[s0:e0].splitlines()[0].strip() if text[s0:e0].splitlines() else ''
        lbl = base_label if idx == 0 else f"采购需求-{first_line[:12] or (idx + 1)}"
        out.append((s0, e0, lbl))
    return out


def _append_pattern_c_items(
    items: list[dict],
    text: str,
    abs_start: int,
    abs_end: int,
    clause_label: str,
) -> None:
    """将单个 Pattern C 片段按 E49 A1 超长收口规则拆分并追加到结果列表。"""
    for s0, e0, lbl in _split_oversized_pattern_c_span(text, abs_start, abs_end, clause_label):
        chunk_text = text[s0:e0]
        if not chunk_text.strip():
            continue
        item: dict[str, Any] = {
            'pattern': 'C',
            'mark': '',
            'kind': 'requirement',
            'clause_role': 'technical_or_commercial',
            'clause_no': lbl,
            'text': chunk_text,
            'start': s0,
            'end': e0,
            'promise_doc': '',
        }
        if len(chunk_text) > 3000:
            item['need_manual'] = True
            item['manual_note'] = '疑似分段失败，请人工核对该大段'
        items.append(item)


def extract_chapter4_procurement_requirements(text: str) -> list[dict]:
    """当招标文件无 ★/▲ 标记时，从第四章/采购需求章节确定性提取核心技术与商务条款。"""
    if not text:
        return []
    chapters = locate_chapters(text)
    real_chapters = [
        ch for ch in chapters
        if '…' not in ch['title'] and '...' not in ch['title']
        and not re.search(r'[.·\t]{2,}\s*\d+\s*$', ch['title'])
    ]
    target_ch, target_idx = _pick_procurement_chapter(text, real_chapters)
    if target_ch is None:
        return []

    ch_start = target_ch['start']
    ch_end = real_chapters[target_idx + 1]['start'] if target_idx + 1 < len(real_chapters) else len(text)
    seg = text[ch_start:ch_end]
    if not seg.strip():
        return []

    items: list[dict] = []
    # 1. 提取符号列表项（如 Word 项目符号 \uf06c / ● / ■）
    bullet_re = re.compile(r'[\uf06c\uf0d8\uf0a7●■◆]\s*([^\n\uf06c\uf0d8\uf0a7●■◆]+)')
    bullet_matches = list(bullet_re.finditer(seg))
    for i, bm in enumerate(bullet_matches):
        b_start = bm.start()
        b_end = bullet_matches[i + 1].start() if i + 1 < len(bullet_matches) else len(seg)
        # 截停在大节标题（如 三、 四、 五、 六、）之前
        sec_stop = re.search(r'\n\s*[三四五六七八九十]+、', seg[bm.end():b_end])
        if sec_stop:
            b_end = bm.end() + sec_stop.start()
        b_end = _trim_trailing_table_number(seg, b_start, b_end)
        raw_block = seg[b_start:b_end].strip()
        clean_block = re.sub(r'^[\uf06c\uf0d8\uf0a7●■◆]\s*', '', raw_block).strip()
        if len(clean_block) < 6:
            continue
        title_line = bm.group(1).strip()
        clause_label = f"采购需求-{title_line[:12]}"
        abs_start = ch_start + b_start + raw_block.find(clean_block)
        abs_end = abs_start + len(clean_block)
        _append_pattern_c_items(items, text, abs_start, abs_end, clause_label)

    # 1b. 若无项目符号但技术需求节使用（1）/(1)/1. 编号条款，兜底拆出各技术子项
    if not items:
        m_tech = re.search(r'(?:^|\n)[ \t]*(?:二、\s*(?:采购需求|技术要求)[^\n]*|技术参数\b)', seg)
        tech_base = m_tech.end() if m_tech else 0
        m_comm_stop = re.search(r'\n[ \t]*[三四五六七八九十]+、', seg[tech_base:])
        tech_end = tech_base + m_comm_stop.start() if m_comm_stop else len(seg)
        tech_slice = seg[tech_base:tech_end]
        sub_matches = list(_TECH_NUMBERED_SUB_RE.finditer(tech_slice))
        for i, sm in enumerate(sub_matches):
            s_start = tech_base + sm.start(1)
            s_end = tech_base + (sub_matches[i + 1].start(1) if i + 1 < len(sub_matches) else len(tech_slice))
            s_end = _trim_trailing_table_number(seg, s_start, s_end)
            block = seg[s_start:s_end].strip()
            if len(block) < 8:
                continue
            sub_no = sm.group(1).strip()
            abs_start = ch_start + s_start
            abs_end = abs_start + len(block)
            _append_pattern_c_items(items, text, abs_start, abs_end, f"采购需求-{sub_no}")

    # 2. 提取关键商务小节（交付/实施、售后服务、验收标准、质保期要求）
    comm_re = re.compile(
        r'(?:^|\n)[ \t]*([二三四五六七八九十]+、\s*(?:交付或者实施的时间和地点|交付(?:时间|期|地点)|包装和运输[^\n]*|售后服务[^\n]*|验收标准[^\n]*|质保期要求[^\n]*))'
    )
    comm_matches = list(comm_re.finditer(seg))
    for i, cm in enumerate(comm_matches):
        c_start = cm.start(1)
        # 取该小节直至下一个汉字大序号标题
        next_sec = re.search(r'\n[ \t]*[二三四五六七八九十]+、', seg[cm.end(1):])
        c_end = cm.end(1) + next_sec.start() if next_sec else len(seg)
        c_end = _trim_trailing_table_number(seg, c_start, c_end)
        block = seg[c_start:c_end].strip()
        if len(block) < 8:
            continue
        no_match = re.match(r'^([二三四五六七八九十]+、)', block)
        c_no = no_match.group(1) if no_match else '第四章'
        abs_start = ch_start + c_start
        abs_end = abs_start + len(block)
        _append_pattern_c_items(items, text, abs_start, abs_end, c_no)

    return items


def extract_invalid_bid_clauses(text: str) -> list[dict]:
    """提取无标记措辞型强制条款（全文无任何 ★/▲ 标记）（徐州份核验沉淀的模式 A / 模式 B）。"""
    records = []

    for m in _PATTERN_A_RE.finditer(text):
        start, end, clause_no = _expand_enclosing_clause(text, m.start(), m.end())
        segment = text[m.start():min(len(text), m.end() + 200)]
        promise = ''
        pm = _PROMISE_DOC_RE.search(segment)
        if pm:
            promise = pm.group(1)
        clause_txt = text[start:end]
        records.append({
            'pattern': 'A', 'text': clause_txt, 'start': start, 'end': end,
            'clause_no': clause_no, 'promise_doc': promise,
            'clause_role': _classify_invalid_clause_role(clause_txt, clause_no),
        })

    for m in _PATTERN_B_RE.finditer(text):
        start, end, clause_no = _expand_enclosing_clause(text, m.start(), m.end())
        header_slice = text[start:max(start, m.start())].lstrip()
        # 防整段吸附：若前序编号为「三、评标办法」大节标题，先收缩到触发词所在数字子项再重算终点，避免 600 字截断半截丢失 eval_rule 特征词
        if _EVAL_BLOCK_HEADER_RE.search(header_slice) and m.start() > start:
            sub_matches = list(_SUB_ITEM_NUM_RE.finditer(text, start, m.start()))
            if sub_matches:
                last_sub = sub_matches[-1]
                start = last_sub.start(1)
                clause_no = last_sub.group(1).strip()
                nxt = _CLAUSE_HEADER_RE.search(text, m.end(), m.end() + 600)
                end = nxt.start() if nxt else min(len(text), m.end() + 600)
                period = text.rfind('。', start, end)
                if period >= m.end() - 1:
                    end = period + 1
                else:
                    period_after = text.find('。', m.end(), min(len(text), m.end() + 120))
                    if period_after >= 0:
                        end = period_after + 1
                if end - start > 600:
                    end = max(m.end() + 1 if m.end() < len(text) else m.end(), start + 600)
        clause_txt = text[start:end]
        records.append({
            'pattern': 'B', 'text': clause_txt, 'start': start, 'end': end,
            'clause_no': clause_no, 'promise_doc': '',
            'clause_role': _classify_invalid_clause_role(clause_txt, clause_no),
        })

    records.sort(key=lambda r: (r['start'], 0 if r['pattern'] == 'A' else 1))
    deduped = []
    for r in records:
        if deduped and r['start'] < deduped[-1]['end']:
            continue
        deduped.append(r)

    # 若全文无 ★/▲ 实质性标记条款，从第四章采购需求补充技术/商务条款供 F4/F5 逐条对位
    marked_reqs = [
        h for h in extract_marked_clauses(text)
        if h.get('kind') == 'requirement'
    ]
    if not marked_reqs:
        ch4_items = extract_chapter4_procurement_requirements(text)
        for item in ch4_items:
            if not any(
                not (item['end'] <= r['start'] or item['start'] >= r['end'])
                for r in deduped
            ):
                deduped.append(item)
        deduped.sort(key=lambda r: r['start'])

    return deduped


def locate_keyword_sections(text: str, keywords: tuple[str, ...],
                            context_after: int = 1200) -> list[dict]:
    """定位关键词出现的区段（资格审查 / 符合性审查 / 评分细则 等）。"""
    hits = []
    for kw in keywords:
        begin = 0
        while True:
            idx = text.find(kw, begin)
            if idx < 0:
                break
            hits.append({
                'keyword': kw,
                'start': idx,
                'excerpt': text[idx:idx + context_after],
            })
            begin = idx + len(kw)
    hits.sort(key=lambda h: h['start'])
    return hits


# ── E26：招标所需证照清单 0-Token 确定性提取（资格门槛 + 强制产品 + 评分资质/人员）──
_CERT_RULES: tuple[tuple[str, str, str, re.Pattern[str]], ...] = tuple(
    (
        name,
        category,
        default_level,
        re.compile(pattern, re.IGNORECASE),
    )
    for name, category, default_level, pattern in (
        ('营业执照 / 法人身份证明', 'enterprise_qualification', 'mandatory',
         r'(?:企业)?营业执照|三证合一|多证合一|事业单位法人证书|社会团体法人登记证书'),
        ('财务状况报告 / 审计报告', 'enterprise_qualification', 'mandatory',
         r'财务状况报告|财务审计报告|经审计的财务报告|会计师事务所出具的财务'),
        ('依法缴纳税收证明', 'enterprise_qualification', 'mandatory',
         r'依法缴纳税收(?:和|及)?|纳税证明|完税证明|税务缴纳凭证'),
        ('社会保障资金缴纳证明', 'enterprise_qualification', 'mandatory',
         r'社会保障资金(?:的)?(?:相关)?证明|依法缴纳.{0,6}社保|社保证明|社保缴纳证明'),
        ('信用承诺函', 'enterprise_qualification', 'mandatory',
         r'《?信用承诺函》?|基本信用信息承诺书|守信承诺书'),
        ('法定代表人身份证明书', 'enterprise_qualification', 'mandatory',
         r'法定代表人身份证明(?:书)?'),
        ('法定代表人授权委托书', 'enterprise_qualification', 'mandatory',
         r'法定代表人授权委托书|法人授权委托书|授权委托书'),
        ('基本账户开户证明 / 保证金凭证', 'enterprise_qualification', 'mandatory',
         r'基本存款?账户?开户许可证|基本账户信息|投标保证金缴纳证明|电子保函'),
        ('中小企业声明函', 'enterprise_qualification', 'mandatory',
         r'《?中小企业声明函》?'),
        ('ISO 9001 质量管理体系认证', 'enterprise_qualification', 'bonus',
         r'ISO\s*9001|GB/T\s*19001|质量管理体系认证(?:证书)?'),
        ('ISO 14001 环境管理体系认证', 'enterprise_qualification', 'bonus',
         r'ISO\s*14001|GB/T\s*24001|环境管理体系认证(?:证书)?'),
        ('ISO 45001 职业健康安全管理体系认证', 'enterprise_qualification', 'bonus',
         r'ISO\s*45001|OHSAS\s*18001|职业健康安全管理体系认证(?:证书)?'),
        ('ISO/IEC 27001 信息安全管理体系认证', 'enterprise_qualification', 'bonus',
         r'ISO(?:/IEC)?\s*27001|信息安全管理体系认证(?:证书)?'),
        ('ISO/IEC 20000 信息技术服务管理体系认证', 'enterprise_qualification', 'bonus',
         r'ISO(?:/IEC)?\s*20000|信息技术服务管理体系认证(?:证书)?'),
        ('CMMI 软件能力成熟度认证', 'enterprise_qualification', 'bonus',
         r'CMMI\s*[345]?级?(?:及以上)?(?:资质)?(?:认证)?证书?'),
        ('ITSS 信息技术服务标准认证', 'enterprise_qualification', 'bonus',
         r'ITSS\s*(?:运维|咨询|设计)?(?:[一二三四]级)?(?:符合性)?(?:认证|资质)?证书?'),
        ('CS 信息系统建设和服务能力等级', 'enterprise_qualification', 'bonus',
         r'信息系统建设和服务能力(?:评估|等级)?[（(]?CS\d?[)）]?|CS[1-5]级?(?:及以上)?证书'),
        ('信息安全服务资质（CCRC）', 'enterprise_qualification', 'bonus',
         r'信息安全服务资质(?:认证)?|CCRC'),
        ('高新技术企业证书', 'enterprise_qualification', 'bonus',
         r'高新技术企业(?:认定)?证书'),
        ('软件著作权登记证书（软著）', 'enterprise_qualification', 'bonus',
         r'(?:计算机)?软件著作权(?:登记)?证书|自研软件著作权证书|软著证书'),
        ('专利证书（发明 / 实用新型）', 'enterprise_qualification', 'bonus',
         r'(?:发明|实用新型)专利证书'),
        ('涉密信息系统集成资质', 'enterprise_qualification', 'mandatory',
         r'涉密信息系统集成资质'),
        ('电子与智能化工程专业承包资质', 'enterprise_qualification', 'mandatory',
         r'电子与智能化工程专业承包.{0,8}资质'),
        ('安防工程设计施工维护能力证书', 'enterprise_qualification', 'mandatory',
         r'安防工程(?:企业)?(?:设计施工维护能力)?(?:资质|证书)'),
        ('节能产品认证证书', 'product_cert', 'mandatory',
         r'节能产品认证证书|国家确定的认证机构出具的.{0,24}节能产品认证证书'),
        ('环境标志产品认证证书', 'product_cert', 'bonus',
         r'环境标志产品认证证书|中国环境标志(?:产品)?认证证书?'),
        ('国家强制性产品认证（3C / CCC）', 'product_cert', 'mandatory',
         r'(?:国家)?强制性产品认证(?:证书)?|3C\s*认证|CCC\s*认证'),
        ('信创互认 / 兼容性测试证书', 'product_cert', 'bonus',
         r'信息技术应用创新符合性测试|互认证书|兼容性(?:测试|认证)证书|适配(?:证明|认证)证书'),
        ('电信设备进网许可证', 'product_cert', 'mandatory',
         r'电信设备进网许可证'),
        ('医疗器械注册 / 经营许可证', 'product_cert', 'mandatory',
         r'医疗器械(?:注册证|生产许可证|经营许可证)'),
        ('信息系统项目管理师证书', 'staff_cert', 'bonus',
         r'信息系统项目管理师(?:证书)?'),
        ('系统集成项目管理工程师证书', 'staff_cert', 'bonus',
         r'系统集成项目管理工程师(?:证书)?'),
        ('系统架构设计师证书', 'staff_cert', 'bonus',
         r'系统架构设计师(?:证书)?'),
        ('系统规划与管理师证书', 'staff_cert', 'bonus',
         r'系统规划与管理师(?:（高级）|\(高级\))?(?:证书)?'),
        ('系统分析师证书', 'staff_cert', 'bonus',
         r'系统分析师(?:证书)?'),
        ('网络规划设计师证书', 'staff_cert', 'bonus',
         r'网络规划设计师(?:证书)?'),
        ('软件设计师证书', 'staff_cert', 'bonus',
         r'(?:高级|中级及以上|中级)?软件设计师(?:证书)?'),
        ('软件评测师证书', 'staff_cert', 'bonus',
         r'软件评测师(?:（中级）及以上|\(中级\)及以上)?(?:证书)?'),
        ('网络工程师证书', 'staff_cert', 'bonus',
         r'网络工程师(?:证书)?'),
        ('数据库系统工程师证书', 'staff_cert', 'bonus',
         r'数据库系统工程师(?:证书)?'),
        ('信息安全工程师 / CISP 证书', 'staff_cert', 'bonus',
         r'(?:高级)?网络与信息安全工程师(?:证书)?|信息安全工程师(?:证书)?|\bCISP\b'),
        ('工程 / 人工智能职称证书', 'staff_cert', 'bonus',
         r'(?:高级|中级及以上)工程师(?:职称)?证书|人工智能应用工程师(?:证书)?'),
        ('注册建造师证书', 'staff_cert', 'bonus',
         r'[一二]级注册?建造师(?:证书)?'),
        ('CA 数字证书与电子签章', 'bid_bond_or_ca', 'mandatory',
         r'CA\s*数字证书|数字证书及电子签章'),
        ('开标人员身份证原件', 'bid_bond_or_ca', 'mandatory',
         r'(?:法定代表人|委托代理人).{0,16}身份证[（(]原件[)）]'),
    )
)

_GLOBAL_CERT_ANCHOR_RE = re.compile(
    r'(?:企业)?营业执照|财务状况报告|财务审计报告|依法缴纳税收|社会保障资金|《?信用承诺函》?'
    r'|法定代表人身份证明|法定代表人授权委托书|《?中小企业声明函》?'
    r'|节能产品认证证书|环境标志产品认证证书|强制性产品认证|3C\s*认证|CCC\s*认证'
    r'|CA\s*数字证书|数字证书及电子签章|涉密信息系统集成资质|电信设备进网许可证|医疗器械(?:注册证|生产许可证|经营许可证)'
    r'|ISO(?:/IEC)?\s*(?:9001|14001|45001|27001|20000)|CMMI|ITSS|软件著作权|信息系统项目管理师|系统集成项目管理工程师',
    re.IGNORECASE,
)

_CERT_EXEMPT_RE = re.compile(
    r'无需提供(?:证明材料|相关证明|任何证明)?'
    r'|不(?:需要|必)提供(?:证明材料)?'
    r'|特定资格要求[：:]\s*无\b'
    r'|资格要求[：:]\s*无\b'
    r'|不作为资格审查依据'
    r'|目录\.{3,}'
)

_CERT_MANDATORY_CUE_RE = re.compile(
    r'必须|须提供|应当提供|应提供|不得偏离|无效投标|投标无效|废标|否决|一票否决'
    r'|政府强制采购|强制采购|只能选择|缺一不可|资格(?:性)?审查|符合性(?:审查|检查)'
)

_CERT_SCORE_CUE_RE = re.compile(
    r'每提供\s*\d+|得\s*\d+(?:\.\d+)?\s*分|加\s*\d+(?:\.\d+)?\s*分|满分\s*\d+|最高(?:得)?\s*\d+(?:\.\d+)?\s*分|扣\s*\d+'
)


def _sentence_window_in_text(text: str, pos: int, span_end: int) -> tuple[int, int, str]:
    """按换行或句末标点截出完整且紧凑的原文片段，保证 text[lo:hi] 原文连续可溯源。"""
    n = len(text)
    lo = pos
    while lo > 0 and text[lo - 1] not in '\n。；;!！':
        if pos - lo >= 120:
            break
        lo -= 1
    hi = span_end
    while hi < n and text[hi] not in '\n。；;!！':
        if hi - lo >= 220:
            break
        hi += 1
    if hi < n and text[hi] in '。；;':
        hi += 1
    while lo < hi and text[lo].isspace():
        lo += 1
    while hi > lo and text[hi - 1].isspace():
        hi -= 1
    return lo, hi, text[lo:hi]


def _is_toc_line(segment: str) -> bool:
    return bool(re.search(r'[…·\.]{4,}\s*\d+\s*$', segment or ''))


def extract_required_certificates(
    text: str,
    *,
    qualification_hits: Optional[list[dict]] = None,
    compliance_hits: Optional[list[dict]] = None,
    marked_clauses: Optional[list[dict]] = None,
    invalid_bid_clauses: Optional[list[dict]] = None,
    scoring_tables: Optional[list[dict]] = None,
    scoring_prose: Optional[list[dict]] = None,
    page_ctx: Any = None,
) -> list[dict[str, Any]]:
    """0-Token 确定性提取招标文件要求投标人提供的全部证照/资质/人员证书清单。

    严格遵守：
    - 每条必附原文 quote、verify_quote() 核验标志、offset 与双轨页码；
    - 显式拦截"投标文件中无需提供证明材料"与目录点线误报；
    - 区分 'mandatory'（资格/符合性/废标红线/强制产品）与 'bonus'（评分加分/非废标响应）。
    """
    from core.quote_verifier import verify_quote
    from core.response_checker import resolve_unified_page

    text = text or ''
    if not text.strip() and not scoring_tables and not scoring_prose:
        return []

    def _resolve_page(off: Optional[int]) -> Optional[int]:
        if off is None or page_ctx is None:
            return None
        return resolve_unified_page(off, page_ctx)[0]

    def _locate_in_text(snippet: str) -> Optional[int]:
        clean = (snippet or '').strip()
        if not clean or not text:
            return None
        for cand in (clean, clean[:60], clean[:30], clean[:18]):
            cand = cand.strip()
            if len(cand) < 4:
                continue
            idx = text.find(cand)
            if idx >= 0:
                return idx
        return None

    # 定位评标章起点，避免资格/符合性 2600 字切片跨章渗入评分细则表
    eval_start = None
    eval_ch_list = [ch for ch in locate_chapters(text) if any(k in ch['title'] for k in _EVAL_CHAPTER_KEYS)]
    if eval_ch_list:
        real_eval = [
            ch for ch in eval_ch_list
            if '…' not in ch['title'] and not re.search(r'[.·\t]*\d+\s*$', ch['title'])
        ]
        eval_start = (real_eval[-1] if real_eval else eval_ch_list[-1]).get('start')

    # 待扫片段列表：(section_label, level_hint, chunk_text, base_offset, score_hint, force_product_note)
    regions: list[tuple[str, str, str, int, Optional[str], bool]] = []

    for h in qualification_hits or []:
        s = int(h.get('start') or 0)
        hi_limit = s + 2600
        if eval_start is not None and eval_start > s:
            hi_limit = min(hi_limit, eval_start)
        end = min(len(text), hi_limit) if text else s + len(h.get('excerpt') or '')
        seg = text[s:end] if text else str(h.get('excerpt') or '')
        regions.append(('资格审查', 'mandatory', seg, s, None, False))

    for h in compliance_hits or []:
        s = int(h.get('start') or 0)
        hi_limit = s + 2000
        if eval_start is not None and eval_start > s:
            hi_limit = min(hi_limit, eval_start)
        end = min(len(text), hi_limit) if text else s + len(h.get('excerpt') or '')
        seg = text[s:end] if text else str(h.get('excerpt') or '')
        regions.append(('符合性审查', 'mandatory', seg, s, None, False))

    for mc in invalid_bid_clauses or []:
        s = int(mc.get('start') or 0)
        seg = str(mc.get('full_text') or mc.get('text') or '')
        regions.append(('无效投标条款', 'mandatory', seg, s, None, False))

    for mc in marked_clauses or []:
        kind = mc.get('kind', 'requirement')
        s = int(mc.get('start') or 0)
        seg = str(mc.get('full_text') or mc.get('text') or '')
        if kind == 'table_marker':
            continue
        if kind == 'usage_note':
            # 例外：如第七十七条节能清单说明虽然在★计数口径属于 usage_note，但其文本明确要求节能/环境/3C证书
            regions.append(('★/▲强制采购条款', 'mandatory', seg, s, None, True))
        else:
            lvl = 'mandatory' if mc.get('mark') == '★' else 'bonus'
            regions.append(('★/▲强制条款', lvl, seg, s, None, False))

    for st in scoring_tables or []:
        factor = str(st.get('factor') or '').strip()
        detail = str(st.get('detail') or '').strip()
        score_hint = str(st.get('score') or '').strip() or None
        combined = f'{factor}：{detail}' if (factor and detail) else (detail or factor)
        if combined:
            off = _locate_in_text(detail or factor)
            regions.append(('评分细则表', 'bonus', combined, off if off is not None else -1, score_hint, False))

    for sp in scoring_prose or []:
        factor = str(sp.get('factor') or '').strip()
        detail = str(sp.get('detail') or sp.get('detail_raw') or '').strip()
        score_hint = str(sp.get('score') or '').strip() or None
        combined = f'{factor}：{detail}' if (factor and detail) else (detail or factor)
        if combined:
            off = _locate_in_text(detail or factor)
            regions.append(('评分细则正文', 'bonus', combined, off if off is not None else -1, score_hint, False))

    # 全文轻量兜底窗（捕获未落入 2600 字截断区段的营业执照/CA数字证书/节能产品证书/ISO等）
    seen_windows: set[tuple[int, int]] = set()
    for m in _GLOBAL_CERT_ANCHOR_RE.finditer(text):
        lo, hi, seg = _sentence_window_in_text(text, m.start(), m.end())
        if (lo, hi) in seen_windows or _is_toc_line(seg):
            continue
        seen_windows.add((lo, hi))
        in_eval = eval_start is not None and m.start() >= eval_start
        default_lvl = 'bonus' if in_eval else 'fallback'
        sec_lbl = '评标/评分条款' if in_eval else '招标正文要求'
        regions.append((sec_lbl, default_lvl, seg, lo, None, False))

    dedup: dict[tuple[str, str], dict[str, Any]] = {}

    def _scan_region(
        sec_lbl: str,
        level_hint: str,
        seg: str,
        base_off: int,
        score_hint: Optional[str],
        only_product_rules: bool,
    ) -> None:
        if not seg or _is_toc_line(seg):
            return
        for cert_name, category, default_level, pat in _CERT_RULES:
            if only_product_rules and category != 'product_cert':
                continue
            for m in pat.finditer(seg):
                # 仅以命中所处单行/单句作为免交护栏和引用边界，避免整段误杀或跨句污染
                if base_off >= 0 and text:
                    abs_pos = min(len(text) - 1, base_off + m.start())
                    abs_end = min(len(text), base_off + m.end())
                    q_lo, q_hi, quote_raw = _sentence_window_in_text(text, abs_pos, abs_end)
                    actual_offset: Optional[int] = q_lo
                else:
                    s_lo, s_hi, quote_raw = _sentence_window_in_text(seg, m.start(), m.end())
                    found_off = _locate_in_text(quote_raw)
                    actual_offset = found_off
                    if found_off is not None and text:
                        q_lo, q_hi, quote_raw = _sentence_window_in_text(
                            text, found_off, min(len(text), found_off + max(1, s_hi - s_lo)),
                        )
                        actual_offset = q_lo

                if not quote_raw or _is_toc_line(quote_raw):
                    continue
                if _CERT_EXEMPT_RE.search(quote_raw) and not re.search(
                    r'(?:成立|注册|开业|运营)(?:不满|不足|未满)', quote_raw
                ):
                    continue

                # 计算最终门槛等级：先识别纯加分评分句（如"具有...得3分"），避免资格切片尾部表格串判；
                # 其余按所属区段与强制句式判定 mandatory / bonus
                effective_sec = sec_lbl
                if _CERT_SCORE_CUE_RE.search(quote_raw) and not _CERT_MANDATORY_CUE_RE.search(quote_raw):
                    req_level = 'bonus'
                    if effective_sec in ('资格审查', '符合性审查'):
                        effective_sec = '评分细则'
                elif sec_lbl in ('评分细则表', '评分细则正文'):
                    req_level = 'bonus'
                elif sec_lbl in ('资格审查', '符合性审查', '无效投标条款', '★/▲强制采购条款'):
                    req_level = 'mandatory'
                elif _CERT_MANDATORY_CUE_RE.search(quote_raw):
                    req_level = 'mandatory'
                else:
                    req_level = level_hint if level_hint in ('mandatory', 'bonus') else default_level

                verified = verify_quote(quote_raw, text) if text else False
                page = _resolve_page(actual_offset)

                key = (cert_name, req_level)
                existing = dedup.get(key)
                if existing is not None:
                    # 若原有未拿到页码/高优先级来源而新命中更好，则替换
                    better_src = (
                        (not existing.get('quote_verified') and verified)
                        or (existing.get('page') is None and page is not None)
                        or (existing.get('source_section') in ('招标正文要求', '评标/评分条款')
                            and effective_sec in ('资格审查', '符合性审查', '评分细则表'))
                    )
                    if not better_src:
                        continue

                dedup[key] = {
                    'cert_name': cert_name,
                    'category': category,
                    'requirement_level': req_level,
                    'source_section': effective_sec,
                    'quote': quote_raw,
                    'quote_verified': verified,
                    'offset': actual_offset,
                    'page': page,
                    'score_hint': score_hint,
                }

    for reg in regions:
        _scan_region(*reg)

    # 若同一证书已在 mandatory 中捕获，过滤尾部"投标文件格式/评标正文"全局锚点重出的冗余 bonus 副本
    mandatory_names = {c for c, lvl in dedup if lvl == 'mandatory'}
    items = [
        v for (c, lvl), v in dedup.items()
        if not (lvl == 'bonus' and c in mandatory_names and v.get('source_section') == '评标/评分条款')
    ]
    items.sort(
        key=lambda x: (
            0 if x['requirement_level'] == 'mandatory' else 1,
            x['offset'] if x['offset'] is not None else 10**9,
            x['cert_name'],
        )
    )
    return items


def build_review_checklist(file_path: str) -> dict:
    """对一份招标文件跑确定性层全流程，汇总四类候选及 E26 所需证照清单并附带双轨页码。"""
    from core.response_checker import build_unified_page_context, resolve_unified_page

    doc = load_document(file_path)
    text = doc.text
    page_ctx = build_unified_page_context(file_path)

    def _attach_pages(items: list[dict]) -> list[dict]:
        for it in items:
            it['page'] = resolve_unified_page(it.get('start'), page_ctx)[0]
        return items

    chapters = _attach_pages(locate_chapters(text))
    # 评标章：过滤目录行（目录条目带点线引导符或以页码结尾），取正文最后一处命中
    eval_candidates = [ch for ch in chapters if any(k in ch['title'] for k in _EVAL_CHAPTER_KEYS)]
    real = [ch for ch in eval_candidates
            if '…' not in ch['title'] and not re.search(r'[.·\t]*\d+\s*$', ch['title'])]
    eval_chapter = real[-1] if real else (eval_candidates[-1] if eval_candidates else None)
    open_date_ev = extract_open_date_with_evidence(text)
    marked_clauses = _attach_pages(extract_marked_clauses(text))
    invalid_bid_clauses = _attach_pages(extract_invalid_bid_clauses(text))
    qualification_hits = _attach_pages(locate_keyword_sections(text, _QUALIFY_KEYS))
    compliance_hits = _attach_pages(locate_keyword_sections(text, _COMPLIANCE_KEYS))
    scoring_tables = extract_scoring_tables(file_path)
    declared_tot = detect_declared_scoring_total(text)
    tbl_items, dropped_tbl_rollups = suppress_parent_rollup_criteria(scoring_tables, declared_tot)
    merged_price_in_tables = any(
        '价格分（正文提取）' in str(it.get('factor') or '') or it.get('source') == 'prose_price_merged'
        for it in tbl_items
    )
    score_conservation = compute_score_conservation(
        tbl_items,
        declared_tot,
        retry_attempted=False,
        merged_price_from_prose=merged_price_in_tables,
        dropped_rollup_factors=dropped_tbl_rollups,
    )
    required_certificates = extract_required_certificates(
        text,
        qualification_hits=qualification_hits,
        compliance_hits=compliance_hits,
        marked_clauses=marked_clauses,
        invalid_bid_clauses=invalid_bid_clauses,
        scoring_tables=scoring_tables,
        page_ctx=page_ctx,
    )
    blind_bid_info = extract_blind_bid_requirements(text, page_ctx=page_ctx)
    return {
        'file': file_path,
        'source_type': doc.source_type,
        'pages': doc.pages,
        'chars': len(text),
        'open_date': open_date_ev['open_date'] if open_date_ev else None,
        'open_date_source': 'tender_extracted' if open_date_ev else None,
        'open_date_quote': open_date_ev['quote'] if open_date_ev else None,
        'chapters': chapters,
        'marked_clauses': marked_clauses,
        'invalid_bid_clauses': invalid_bid_clauses,
        'qualification_hits': qualification_hits,
        'compliance_hits': compliance_hits,
        'eval_chapter': eval_chapter,
        'scoring_hits': _attach_pages(locate_keyword_sections(text, ('评分细则', '评分标准', '评分办法'))),
        'scoring_tables': scoring_tables,
        'score_conservation': score_conservation,
        'required_certificates': required_certificates,
        'blind_bid_info': blind_bid_info,
    }


# ── 评分细则表结构化（0 Token，docx 表格型 + E1 100分强守恒校准）──────────
_SCORE_TABLE_SCORE_KEYS = ('分值', '分数', '得分', '标准分', '满分')
_SCORE_TABLE_FACTOR_KEYS = ('评审因素', '评分内容', '评标内容', '评审内容', '评分因素')
_SCORE_TABLE_DETAIL_KEYS = ('评审细则', '评分标准', '评标标准', '评审标准')
_SCORE_NUM_RE = re.compile(r'\d+(?:\.\d+)?')

_PRICE_FACTOR_KEYWORDS = ('价格', '报价', '投标报价', '评标基准价')
_PROSE_PRICE_SCORE_PATTERNS = (
    re.compile(
        r'(?:价格分(?:值)?|投标报价(?:分|得分)?|报价分|价格部分|价格评审)'
        r'[^0-9\n。；]{0,35}?'
        r'(?:满分(?:为)?|分值(?:为)?|占|为|[（(]|[:：])\s*(\d{1,2}(?:\.\d+)?)\s*分'
    ),
    re.compile(
        r'(?:价格分(?:值)?|投标报价(?:分)?|报价分|价格部分)'
        r'\s*(\d{1,2}(?:\.\d+)?)\s*分'
    ),
    re.compile(
        r'评标基准价[^。\n]{0,35}?价格分(?:为)?(?:满分)?\s*[：:为]?\s*(\d{1,2}(?:\.\d+)?)\s*分'
    ),
    re.compile(
        r'(?:价格(?:分|得分)|投标报价(?:分|得分)?)\s*[=＝]\s*[（(]?\s*评标基准价\s*[/／÷]\s*投标报价\s*[)）]?\s*[*×xX]\s*(\d{1,2}(?:\.\d+)?)\s*分?'
    ),
)


def _dedup_row_cells(row) -> list:
    """按 tc 元素本体去重取一行单元格（vMerge 延续格重复返回，与 parser 同款修复）。"""
    seen = set()
    cells = []
    for cell in row.cells:
        if id(cell._tc) in seen:
            continue
        seen.add(id(cell._tc))
        cells.append(cell)
    return cells


def _map_score_columns(header_texts: list) -> dict:
    """按表头关键字映射列号：{'no':i,'factor':i,'detail':i,'score':i,'type':i}。"""
    col = {}
    for i, h in enumerate(header_texts):
        if col.get('score') is None and any(k in h for k in _SCORE_TABLE_SCORE_KEYS):
            col['score'] = i
        elif col.get('factor') is None and any(k in h for k in _SCORE_TABLE_FACTOR_KEYS):
            col['factor'] = i
        elif col.get('detail') is None and any(k in h for k in _SCORE_TABLE_DETAIL_KEYS):
            col['detail'] = i
        elif col.get('no') is None and h.strip() in ('序号', '编号'):
            col['no'] = i
        elif col.get('type') is None and '类型' in h:
            col['type'] = i
    return col


def _has_price_scoring_item(items: list[dict]) -> bool:
    """检查已提取的表格评分项中是否已包含价格/报价分项。"""
    for it in items:
        combined = f"{it.get('section', '')} {it.get('factor', '')} {it.get('no', '')}"
        if any(k in combined for k in _PRICE_FACTOR_KEYWORDS):
            return True
    return False


def _extract_prose_price_candidates(doc) -> list[tuple[Decimal, str]]:
    """从 docx 正文段落及表格文本中提取候选价格分值及所在原句。"""
    paras = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
    full_para_text = '\n'.join(paras)
    chapters = locate_chapters(full_para_text) if full_para_text else []
    eval_candidates = [ch for ch in chapters if any(k in ch['title'] for k in _EVAL_CHAPTER_KEYS)]
    real_eval = [
        ch for ch in eval_candidates
        if '…' not in ch['title'] and not re.search(r'[.·\t]*\d+\s*$', ch['title'])
    ]
    eval_ch = real_eval[-1] if real_eval else (eval_candidates[-1] if eval_candidates else None)

    search_regions = []
    if eval_ch is not None:
        search_regions.append(full_para_text[eval_ch['start']:])
    if full_para_text:
        search_regions.append(full_para_text)

    table_texts = []
    for _t in doc.tables:
        for _row in _t.rows:
            for _cell in _dedup_row_cells(_row):
                if _cell.text and _cell.text.strip():
                    table_texts.append(_cell.text.strip())
    if table_texts:
        search_regions.append('\n'.join(table_texts))

    found: list[tuple[Decimal, str]] = []
    seen_scores: set[Decimal] = set()

    for region in search_regions:
        for pat in _PROSE_PRICE_SCORE_PATTERNS:
            for m in pat.finditer(region):
                num_str = m.group(1)
                try:
                    val = Decimal(num_str)
                except InvalidOperation:
                    continue
                if val <= Decimal('0') or val >= Decimal('100'):
                    continue
                if val in seen_scores:
                    continue
                line_lo = region.rfind('\n', 0, m.start()) + 1
                line_hi = region.find('\n', m.end())
                if line_hi < 0:
                    line_hi = len(region)
                sentence = region[line_lo:line_hi].strip()
                seen_scores.add(val)
                found.append((val, sentence))
        if found:
            break

    return found


def extract_scoring_tables(file_path: str) -> list[dict]:
    """结构化 docx 评分细则表（表格型语料 0 Token 主通道 + E1 100分强守恒校准）。"""
    if not file_path.lower().endswith('.docx'):
        return []
    from docx import Document
    doc = Document(file_path)
    items = []
    for ti, table in enumerate(doc.tables):
        if not table.rows:
            continue
        header_cells = _dedup_row_cells(table.rows[0])
        header_texts = [c.text.strip() for c in header_cells]
        col = _map_score_columns(header_texts)
        if col.get('score') is None or (col.get('factor') is None and col.get('detail') is None):
            continue
        section = ''
        for ri, row in enumerate(table.rows[1:], start=1):
            cells = _dedup_row_cells(row)
            texts = [c.text.strip() for c in cells]
            nonempty = [t for t in texts if t]
            if len(nonempty) <= 1:
                section = nonempty[0] if nonempty else section
                continue
            def _cell(key):
                i = col.get(key)
                return texts[i] if i is not None and i < len(texts) else ''
            score_raw = _cell('score')
            nums = _SCORE_NUM_RE.findall(score_raw)
            items.append({
                'table_index': ti,
                'row_index': ri,
                'no': _cell('no'),
                'section': section,
                'factor': _cell('factor'),
                'detail': _cell('detail'),
                'score': score_raw,
                'score_max': max((float(n) for n in nums), default=None),
                'type': _cell('type'),
                'page': None,
            })

    table_sum = Decimal('0')
    for it in items:
        s_max = it.get('score_max')
        if s_max is not None:
            try:
                table_sum += Decimal(str(s_max))
            except InvalidOperation:
                pass

    if items and Decimal('0') < table_sum < Decimal('100'):
        has_price_item = _has_price_scoring_item(items)
        none_price_rows = [
            it for it in items
            if it.get('score_max') is None
            and any(
                k in f"{it.get('section', '')} {it.get('factor', '')} {it.get('detail', '')}"
                for k in _PRICE_FACTOR_KEYWORDS
            )
        ]
        prose_candidates = _extract_prose_price_candidates(doc)

        if has_price_item and len(none_price_rows) == 1:
            for prose_score, _prose_sentence in prose_candidates:
                if table_sum + prose_score == Decimal('100'):
                    row = none_price_rows[0]
                    row['score_max'] = float(prose_score)
                    if not row.get('score'):
                        row['score'] = str(int(prose_score)) if prose_score == int(prose_score) else str(prose_score)
                    row['type'] = ((row.get('type') or '') + '（分值由正文 100 分守恒校准补齐）').strip()
                    break
        elif not has_price_item:
            for prose_score, prose_sentence in prose_candidates:
                if table_sum + prose_score == Decimal('100'):
                    score_str = (
                        str(int(prose_score))
                        if prose_score == int(prose_score)
                        else str(prose_score)
                    )
                    items.append({
                        'table_index': items[0].get('table_index', 0),
                        'row_index': 0,
                        'no': '价格',
                        'section': '价格分（正文提取）',
                        'factor': '价格分（正文提取）',
                        'detail': prose_sentence,
                        'score': score_str,
                        'score_max': float(prose_score),
                        'type': '价格分（正文提取）',
                        'page': None,
                    })
                    break

    return items


# ── E47 · 评分总分基准、正文价格分抽取、父子汇总抑制与守恒核算 ────────────────
_QUANT_001 = Decimal('0.01')
_DEC_ZERO = Decimal('0.00')
_DEC_HUNDRED = Decimal('100.00')

_DECLARED_TOTAL_RE = re.compile(
    r'(?:总分(?:为|满分)?|满分(?:为)?|评分总分|合计)\s*(\d{2,3}(?:\.\d{1,2})?)\s*分'
)
_PRICE_PROSE_UNIFIED_RE = re.compile(
    r'(?:'
    r'(?:价格分(?:值)?|投标报价得分|报价分|价格部分|报价部分|价格评审)[^\n。；;]{0,35}?(?:满分(?:为)?|分值(?:为)?|占|为|[（(]|[:：])?\s*(\d{1,2}(?:\.\d{1,2})?)\s*分'
    r'|'
    r'(?:^|\n)\s*(?:\d+\s*\n\s*)?(?:价格|报价)\s*(?:\n\s*)?[（(]\s*(?:满分|分值)?\s*(\d{1,2}(?:\.\d{1,2})?)\s*分\s*[）)]'
    r'|'
    r'(?:有效价格得分|价格得分|报价得分|投标报价得分)\s*[=＝]\s*[^\n。；;]{0,65}[×xX\*]\s*(\d{1,2}(?:\.\d{1,2})?)(?:[%％]\s*[×xX\*]\s*100)?'
    r')'
)
_ROLLUP_HEADER_RE = re.compile(
    r'^(?:[（(]?[一二三四五六七八九十\d]{1,2}[）)、.．\s]*)?'
    r'(?:技术|商务|服务|资信|政策|综合|投标人综合|项目人员配置|项目方案|综合实力)'
    r'(?:部分|要求|评分|评审|分|方案|情况|项|能力)?(?:小计|合计|总计|汇总)?$'
)
_EXPLICIT_GRAND_TOTAL_NAMES = frozenset({'总分', '合计', '总计', '满分', '评分总分', '综合总分'})
_CLAUSE_PREFIX_NUM_RE = re.compile(r'^\s*(\d+(?:\.\d+)*)')


def _to_score_decimal(val: Any) -> Optional[Decimal]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val.quantize(_QUANT_001, rounding=ROUND_HALF_UP)
    s = str(val).strip().replace(',', '')
    if not s:
        return None
    try:
        return Decimal(s).quantize(_QUANT_001, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        nums = _SCORE_NUM_RE.findall(s)
        if not nums:
            return None
        try:
            vals = [Decimal(n) for n in nums]
            return max(vals).quantize(_QUANT_001, rounding=ROUND_HALF_UP)
        except (InvalidOperation, ValueError):
            return None


def _item_score_decimal(item: dict[str, Any]) -> Decimal:
    for key in ('max_score', 'score_max', 'score', 'weight', 'points'):
        val = _to_score_decimal(item.get(key))
        if val is not None and val > _DEC_ZERO:
            return val
    return _DEC_ZERO


def detect_declared_scoring_total(tender_text: str) -> Decimal:
    """E47：确定性识别招标文件声明的综合评分满分基准（未命中默认 100.00）。"""
    if not tender_text:
        return _DEC_HUNDRED
    m_tot = _DECLARED_TOTAL_RE.search(tender_text)
    if m_tot:
        cand = _to_score_decimal(m_tot.group(1))
        if cand is not None and Decimal('50.00') <= cand <= Decimal('1000.00'):
            return cand
    return _DEC_HUNDRED


def extract_prose_price_score(
    tender_text: str,
    *,
    eval_start: Optional[int] = None,
) -> Optional[dict[str, Any]]:
    """E47：从评标章或全文正文抽取价格分结构化条目（Decimal 分值 + 原文逐字核验）。"""
    from core.quote_verifier import verify_quote

    if not tender_text:
        return None
    segments: list[str] = []
    if eval_start is not None and 0 <= eval_start < len(tender_text):
        segments.append(tender_text[eval_start:eval_start + 15000])
    m_eval = re.search(r'(?:评分细则|评分标准|评分办法|详细评审|综合评审)', tender_text)
    if m_eval:
        segments.append(tender_text[m_eval.start():m_eval.start() + 12000])
    segments.append(tender_text)

    for seg in segments:
        for m in _PRICE_PROSE_UNIFIED_RE.finditer(seg):
            raw_num = m.group(1) or m.group(2) or m.group(3)
            if not raw_num:
                continue
            p_sc = _to_score_decimal(raw_num)
            if p_sc is None or not (_DEC_ZERO < p_sc <= Decimal('60.00')):
                continue
            ctx_lo = max(0, m.start() - 10)
            ctx_hi = min(len(seg), m.end() + 100)
            rule_snippet = re.sub(r'\s+', ' ', seg[ctx_lo:ctx_hi]).strip()[:240]
            if not rule_snippet:
                continue
            verified = bool(verify_quote(rule_snippet, tender_text))
            score_str = str(int(p_sc)) if p_sc == int(p_sc) else str(p_sc)
            return {
                'section': '价格评审',
                'factor': '价格分',
                'score': score_str,
                'score_max': p_sc,
                'detail': rule_snippet,
                'quote_verified': verified,
                'source': 'prose_price_merged',
            }
        for pat in _PROSE_PRICE_SCORE_PATTERNS:
            for m in pat.finditer(seg):
                p_sc = _to_score_decimal(m.group(1))
                if p_sc is None or not (_DEC_ZERO < p_sc <= Decimal('60.00')):
                    continue
                ctx_lo = max(0, m.start() - 10)
                ctx_hi = min(len(seg), m.end() + 100)
                rule_snippet = re.sub(r'\s+', ' ', seg[ctx_lo:ctx_hi]).strip()[:240]
                if not rule_snippet:
                    continue
                verified = bool(verify_quote(rule_snippet, tender_text))
                score_str = str(int(p_sc)) if p_sc == int(p_sc) else str(p_sc)
                return {
                    'section': '价格评审',
                    'factor': '价格分',
                    'score': score_str,
                    'score_max': p_sc,
                    'detail': rule_snippet,
                    'quote_verified': verified,
                    'source': 'prose_price_merged',
                }
    return None


def suppress_parent_rollup_criteria(
    items: list[dict[str, Any]],
    declared_total: Decimal = _DEC_HUNDRED,
) -> tuple[list[dict[str, Any]], list[str]]:
    """E47：当分值合计超过声明总分时，确定性识别并剔除大类汇总行与总分行，仅保留叶子评分项。"""
    if not items:
        return [], []

    kept = list(items)
    dropped: list[str] = []

    def _effective_sum(seq: list[dict[str, Any]]) -> Decimal:
        total = _DEC_ZERO
        for x in seq:
            if x.get('quote_verified') is False:
                continue
            total = (total + _item_score_decimal(x)).quantize(_QUANT_001, rounding=ROUND_HALF_UP)
        return total

    # 1. 剔除显式全卷总分行（仅当总和超出声明总分且该行本身等于声明总分时）
    filtered_grand: list[dict[str, Any]] = []
    cur_total = _effective_sum(kept)
    for it in kept:
        fac_norm = re.sub(r'[\s（()）：:]+', '', str(it.get('factor') or ''))
        sc = _item_score_decimal(it)
        if cur_total > declared_total and fac_norm in _EXPLICIT_GRAND_TOTAL_NAMES and sc == declared_total:
            dropped.append(str(it.get('factor') or fac_norm))
            cur_total = (cur_total - sc).quantize(_QUANT_001, rounding=ROUND_HALF_UP)
            continue
        filtered_grand.append(it)
    kept = filtered_grand

    # 2. 迭代剔除大类汇总项（其分值精确等于相邻子项或同大类明细之和，且剔除后总分不低于基准）
    changed = True
    while changed and _effective_sum(kept) > declared_total:
        changed = False
        cur_total = _effective_sum(kept)
        n = len(kept)
        drop_idx: Optional[int] = None

        for i, it in enumerate(kept):
            if it.get('quote_verified') is False:
                continue
            sc = _item_score_decimal(it)
            if sc <= _DEC_ZERO or cur_total - sc < declared_total:
                continue
            fac = re.sub(r'\s+', ' ', str(it.get('factor') or '')).strip()
            fac_clean = re.sub(r'[（(]\s*\d+(?:\.\d+)?\s*分\s*[）)]', '', fac).strip(' ：:、，,。；;')
            is_rollup_name = bool(_ROLLUP_HEADER_RE.match(fac_clean)) or (
                any(kw in fac_clean for kw in ('部分', '小计', '合计', '汇总'))
                and len(fac_clean) <= 16
            )

            m_pnum = _CLAUSE_PREFIX_NUM_RE.match(fac_clean)
            parent_prefix = (m_pnum.group(1) + '.') if m_pnum else None

            matched = False
            # 2a. 向后连续子项之和（至少 2 项）精确等于 sc
            acc = _DEC_ZERO
            child_cnt = 0
            all_prefixed_children = True
            for j in range(i + 1, n):
                if kept[j].get('quote_verified') is False:
                    continue
                cj = _item_score_decimal(kept[j])
                if cj <= _DEC_ZERO:
                    continue
                acc = (acc + cj).quantize(_QUANT_001, rounding=ROUND_HALF_UP)
                child_cnt += 1
                cfac = str(kept[j].get('factor') or '').strip()
                if not parent_prefix or not cfac.startswith(parent_prefix):
                    all_prefixed_children = False
                if acc == sc and (
                    (is_rollup_name and child_cnt >= 2)
                    or (parent_prefix is not None and all_prefixed_children and child_cnt >= 2)
                ):
                    matched = True
                    break
                if acc > sc:
                    break

            # 2b. 向前连续子项之和（尾部小计行）精确等于 sc
            if not matched and is_rollup_name:
                acc_b = _DEC_ZERO
                cnt_b = 0
                for k in range(i - 1, -1, -1):
                    if kept[k].get('quote_verified') is False:
                        continue
                    ck = _item_score_decimal(kept[k])
                    if ck <= _DEC_ZERO:
                        continue
                    acc_b = (acc_b + ck).quantize(_QUANT_001, rounding=ROUND_HALF_UP)
                    cnt_b += 1
                    if acc_b == sc and cnt_b >= 2:
                        matched = True
                        break
                    if acc_b > sc:
                        break

            # 2c. 同 section 非自身叶子项之和精确等于 sc（应对 LLM 重排顺序）
            if not matched and is_rollup_name:
                sec_i = str(it.get('section') or '').strip()
                if sec_i:
                    same_sec_sum = sum(
                        (
                            _item_score_decimal(kept[m_idx])
                            for m_idx in range(n)
                            if m_idx != i
                            and kept[m_idx].get('quote_verified') is not False
                            and str(kept[m_idx].get('section') or '').strip() == sec_i
                        ),
                        _DEC_ZERO,
                    ).quantize(_QUANT_001, rounding=ROUND_HALF_UP)
                    if same_sec_sum == sc:
                        matched = True

            if matched:
                drop_idx = i
                break

        if drop_idx is not None:
            removed = kept.pop(drop_idx)
            dropped.append(str(removed.get('factor') or '').strip())
            changed = True

    return kept, dropped


def compute_score_conservation(
    items: list[dict[str, Any]],
    declared_total: Decimal = _DEC_HUNDRED,
    *,
    retry_attempted: bool = False,
    merged_price_from_prose: bool = False,
    dropped_rollup_factors: Optional[list[str]] = None,
) -> dict[str, Any]:
    """E47：基于 Decimal(0.01) 核算评分项满分合计与声明总分是否守恒。"""
    q_total = declared_total.quantize(_QUANT_001, rounding=ROUND_HALF_UP)
    items_sum = _DEC_ZERO
    verified_count = 0
    for it in items or []:
        if it.get('quote_verified') is False:
            continue
        sc = _item_score_decimal(it)
        if sc > _DEC_ZERO:
            items_sum = (items_sum + sc).quantize(_QUANT_001, rounding=ROUND_HALF_UP)
            verified_count += 1

    balanced = bool(verified_count > 0 and items_sum == q_total)
    warning: Optional[str] = None
    if verified_count == 0:
        warning = '未提取到带有效原文分值的评分细则项，请结合招标原表核对。'
    elif not balanced:
        warning = (
            f"提取到的评分项满分合计为 {items_sum} 分，与招标总分基准 {q_total} 分不一致"
            "（可能存在段落跨窗遗漏、大项小计并存或总分基准非 100），请结合招标原表核对。"
        )
    return {
        'declared_total': str(q_total),
        'items_sum': str(items_sum),
        'balanced': balanced,
        'retry_attempted': bool(retry_attempted),
        'merged_price_from_prose': bool(merged_price_from_prose),
        'dropped_rollup_factors': list(dropped_rollup_factors or []),
        'warning': warning,
    }


# ── E43 · 暗标要求 0-Token 确定性提取器 ─────────────────────────────────────
_BLIND_KEYWORD_RE = re.compile(r'暗标|盲评|盲审')
_BLIND_NEG_RE = re.compile(
    r'(?:非|不采用|不实行|不设|无需|不需要|不启用|未采用|未实行|无须|不适用|不要求|取消)'
    r'\s*(?:技术\s*(?:部分)?)?(?:暗标|盲评|盲审)'
    r'|(?:是否(?:采用|实行|使用)?\s*(?:技术\s*)?(?:暗标|盲评|盲审)|(?:技术\s*)?(?:暗标|盲评|盲审)(?:评审|方式|要求)?)'
    r'\s*[：:\s|｜/]+(?:否|无|不适用)(?![定决则认论])'
    r'|(?:暗标|盲评|盲审)[^。\n]{0,8}[（(]\s*(?:否|无|不适用|未采用)\s*[）)]'
)
_BLIND_DECL_POS_RE = re.compile(
    r'(?:技术标?|评审|评标|编制|投标文件|采购|项目)?[^。\n]{0,12}'
    r'(?:采用|实行|实施|为|按)[^。\n]{0,8}(?:暗标|盲评|盲审)'
    r'|(?:暗标|盲评|盲审)\s*(?:部分|要求|评审|编制|规定|制作|注意事项)'
)
# Q3 误判兜底屏蔽：评标保密纪律 / 进口产品规定 / 人员撤换约束 / 电子签名等常规采购条款，非暗标禁令
_BLIND_FALSE_POSITIVE_CLAUSE_RE = re.compile(
    r'(?:采购人|采购单位|招标人|评委|评审专家|评标委员会|交易中心|采购中心|代理机构)[^。\n]{0,30}'
    r'(?:不得|严禁|不能)[^。\n]{0,18}(?:向(?:投标人|供应商|其他)|强制投标人|限制投标人|与投标人|泄露)'
    r'|不允许采购进口产品'
    r'|(?:不得|不能|严禁)(?:随意|私自|擅自)?(?:更换|撤换|变更|调换)[^。\n]{0,18}(?:项目经理|技术负责人|核心人员|技术人员)'
    r'|(?:不得|禁止|严禁)[^。\n]{0,12}(?:恶意串通|妨碍|侵犯|低于|少于|携带)'
    r'|(?:不能|不得|无法)加盖电子(?:章|签章|签名|印章)'
    r'|不能体现以上全部内容'
)

_BLIND_IDENTITY_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        'hide_bidder_name',
        re.compile(
            r'(?:不得|严禁|禁止|不能|不允许|不可(?!抗力)|隐去|匿去|避免|不准)[^。\n]{0,24}'
            r'(?:'
            r'(?:(?<!情况)出现|显示|透露|标明|标注|包含|含有|带有|体现|反映|暴露|署|留有|印有|附有|提及|暗示)[^，,。\n]{0,12}'
            r'(?:投标人(?:的)?(?:名称|全称|简称|身份|标识|信息)?|供应商(?:的)?(?:名称|全称|简称|身份|标识|信息)?|投标单位(?:的)?(?:名称)?|单位名称|公司名称|企业名称|机构名称)'
            r'|(?:投标人(?:名称|全称|简称)|供应商(?:名称|全称|简称)|投标单位名称|单位名称|公司名称|企业名称|机构名称)'
            r'|任何[^。\n]{0,8}身份(?:信息|标识)'
            r'|(?:反映|体现|表明|暗示|识别|辨识)(?:投标人|供应商|投标单位)(?:身份|名称)?'
            r'|作任何标识'
            r')'
        ),
        '禁止出现投标人/单位名称或身份标识',
    ),
    (
        'hide_logo_media',
        re.compile(
            r'(?:不得|严禁|禁止|不能|不允许|不可(?!抗力)|隐去|匿去|不准)[^。\n]{0,24}'
            r'(?:LOGO|Logo|logo|商标|企业标识|公司标识|徽标|水印|企业特征)'
            r'|(?:暗标|盲评|盲审|技术标|方案)[^。\n]{0,28}'
            r'(?:不得|严禁|禁止|不能|不允许|不可(?!抗力)|隐去|匿去|不准)[^。\n]{0,24}'
            r'(?:印章|公章|签章|任何图片|图片|图像|照片|截图)'
        ),
        '禁止出现 Logo/商标/印章或图片标识',
    ),
    (
        'hide_person_name',
        re.compile(
            r'(?:不得|严禁|禁止|不能|不允许|不可(?!抗力)|隐去|匿去|不准)(?![^。\n]{0,12}(?:更换|撤换|变更|调换|加盖))[^。\n]{0,28}'
            r'(?:人员.{0,6}姓名|真实姓名|相关人员姓名|法人姓名|项目经理姓名|授权代表姓名|(?<!电子)签名|签字)'
        ),
        '禁止出现人员真实姓名或签字信息',
    ),
    (
        'hide_contact_info',
        re.compile(
            r'(?:不得|严禁|禁止|不能|不允许|不可(?!抗力)|隐去|匿去|不准)(?![^。\n]{0,12}携带)[^。\n]{0,30}'
            r'(?:联系方式|联系电话|手机号?|电话|传真|电子邮箱|邮箱|网址|通信地址|办公地址|邮编)'
        ),
        '禁止出现电话/邮箱/地址等联系方式',
    ),
    (
        'hide_external_project',
        re.compile(
            r'(?:不得|严禁|禁止|不能|不允许|不可(?!抗力)|隐去|匿去|不准)[^。\n]{0,24}'
            r'(?:非本项目.{0,8}(?:名称|编号)|外部项目|其他项目(?:名称|编号)|无关项目编号)'
        ),
        '禁止出现非本项目名称或编号线索',
    ),
    (
        'hide_past_cases',
        re.compile(
            r'(?:不得|严禁|禁止|不能|不允许|不可(?!抗力)|隐去|匿去|不准)[^。\n]{0,24}'
            r'(?:历史项目|过往项目|业绩案例|类似业绩|过往业绩|合同业绩|已完成项目|以前所承担过的项目)'
        ),
        '禁止出现历史项目或业绩案例名称',
    ),
)

_BLIND_ALL_IMAGE_BAN_RE = re.compile(
    r'(?:不得|严禁|禁止|不能|不允许|不可|不准)[^。\n]{0,16}'
    r'(?:出现|插入|使用|包含|含有|带有|附带)[^。\n]{0,10}'
    r'(?:任何\s*)?(?:图片|图像|照片|图画|截图|图形)'
)
_BLIND_LOGO_ONLY_IMAGE_RE = re.compile(
    r'LOGO|Logo|logo|商标|企业标识|公司标识|徽标|印章|公章|水印|体现投标人|反映投标人'
)

_BLIND_STYLE_TOKEN_RE = re.compile(
    r'底纹|阴影|加粗|粗体|斜体|下划线|边框|底色|背景色|彩色|字体颜色|特殊\s*(?:样式|标记|符号|字体|排版)|页面.{0,6}修饰|水印|艺术字'
)
_BLIND_STYLE_BAN_RE = re.compile(
    r'(?:不得|严禁|禁止|不能|不允许|不可|不准|不得设置|不得使用)[^。\n]{0,28}'
    r'(?:底纹|阴影|加粗|粗体|斜体|下划线|边框|底色|背景色|彩色|字体颜色|'
    r'特殊\s*(?:样式|标记|符号|字体|排版)|页面.{0,6}修饰|水印|艺术字|页眉|页脚)'
)
_BLIND_TOC_FORBIDDEN_RE = re.compile(
    r'(?:不得|严禁|禁止|不能|不允许|不可|不准)[^。\n]{0,16}(?:设置|生成|出现|使用|包含|添加|保留)?[^。\n]{0,6}目录(?!(?:时|[下库数据文件]))'
    r'|(?:不设)[^。\n]{0,6}目录(?!(?:前应|时|[下库数据文件]))'
    r'|(?:暗标|技术标|评审|编制)[^。\n]{0,18}(?:删除|取消|清理|去掉|移除)[^。\n]{0,6}目录(?!(?:前应|时|[下库数据文件]))'
)
_BLIND_TOC_POLICY_RE = re.compile(r'目录')
_BLIND_FORMAT_CONSTRAINT_RE = re.compile(
    r'(?:统一.{0,8}(?:字体|字号|行距|格式|版式|页边距)|'
    r'(?:字体|字号|行距|页边距|页码).{0,14}(?:统一|固定为|不得改变|要求为)|'
    r'(?:仿宋|宋体|黑体|楷体).{0,10}(?:小四|四号|五号|磅))'
)
_BLIND_RULE_ORDER = (
    'hide_bidder_name',
    'hide_logo_media',
    'hide_person_name',
    'hide_contact_info',
    'hide_external_project',
    'hide_past_cases',
)


def _extract_blind_clause_no(text: str, seg_start: int, seg_text: str) -> str:
    """尝试从当前句首或前邻 100 字符窗口吸附条款编号。"""
    head_m = re.match(
        r'^\s*(条款\s*\d+(?:\.\d+)*|\d+(?:\.\d+)+|（[一二三四五六七八九十\d]+）|\(\d+\)|第[一二三四五六七八九十]+条)',
        seg_text,
    )
    if head_m:
        return head_m.group(1).strip()
    win_start = max(0, seg_start - 100)
    win = text[win_start:seg_start]
    tail_hits = re.findall(
        r'(条款\s*\d+(?:\.\d+)*|\d+(?:\.\d+)+|第[一二三四五六七八九十百]+条)',
        win,
    )
    if tail_hits:
        return tail_hits[-1].strip()
    return ''


def extract_blind_bid_requirements(
    text: str,
    *,
    page_ctx: Any = None,
) -> dict[str, Any]:
    """E43 · 0-Token 确定性提取招标文件中的暗标/盲评要求。

    过滤「不采用暗标」「非暗标项目」「是否采用暗标：否」等否定表达；
    对所有命中句执行 verify_quote 原文连续子串核验，并绑定页码与推荐屏蔽规则。
    """
    empty: dict[str, Any] = {
        'is_blind_bid': False,
        'requirements': [],
        'recommended_rules': [],
        'toc_forbidden': False,
        'style_forbidden': False,
        'no_images_strict': False,
        'image_ban_scope': 'none',
    }
    if not text or not text.strip():
        return empty

    from core.quote_verifier import verify_quote
    resolve_page_fn = None
    if page_ctx is not None:
        from core.response_checker import resolve_unified_page
        resolve_page_fn = resolve_unified_page

    has_positive_blind_kw = False
    has_identity_ban = False
    has_strong_style_ban = False
    toc_forbidden = False
    style_forbidden = False
    no_images_strict = False
    logo_only_image = False

    candidates: list[dict[str, Any]] = []
    matched_rules: set[str] = set()
    seen_quotes: set[str] = set()

    for seg_m in re.finditer(r'[^。；;\n\r]+', text):
        raw_seg = seg_m.group(0)
        seg = raw_seg.strip()
        if len(seg) < 4:
            continue
        seg_start = seg_m.start() + (len(raw_seg) - len(raw_seg.lstrip()))
        lookahead_ctx = text[seg_start:min(len(text), seg_m.end() + 20)]

        # 1. 否定暗标句过滤（支持逗号拆分：如“商务标为非暗标，技术标采用暗标”；及跨行表单“是否采用暗标\n否”）
        if _BLIND_NEG_RE.search(lookahead_ctx) and not _BLIND_NEG_RE.search(seg):
            continue
        if _BLIND_NEG_RE.search(seg):
            kept_subs = [
                sub.strip()
                for sub in re.split(r'[，,]+', seg)
                if sub.strip() and not _BLIND_NEG_RE.search(sub)
            ]
            if not kept_subs:
                continue
            seg = '，'.join(kept_subs)
            first_sub_off = text.find(kept_subs[0], seg_start, seg_m.end())
            if first_sub_off != -1:
                seg_start = first_sub_off

        # 2. 识别各类触发条件（先过滤常规评标保密/进口产品/人员更换/电子章等误判条文）
        kw_hit = bool(_BLIND_KEYWORD_RE.search(seg))
        decl_hit = bool(_BLIND_DECL_POS_RE.search(seg))
        if not kw_hit and _BLIND_FALSE_POSITIVE_CLAUSE_RE.search(seg):
            continue

        id_hits: list[tuple[str, str]] = []
        for rule_key, pat, summary in _BLIND_IDENTITY_PATTERNS:
            if pat.search(seg):
                id_hits.append((rule_key, summary))

        style_hit = bool(_BLIND_STYLE_BAN_RE.search(seg))
        style_token_count = len(set(_BLIND_STYLE_TOKEN_RE.findall(seg)))
        toc_ban_hit = bool(_BLIND_TOC_FORBIDDEN_RE.search(seg))
        toc_fmt_hit = bool(
            _BLIND_TOC_POLICY_RE.search(seg)
            and (kw_hit or re.search(r'(?:统一|格式|字体|生成|保留|删除|清理)', seg))
        )
        fmt_hit = bool(_BLIND_FORMAT_CONSTRAINT_RE.search(seg))

        if not (kw_hit or decl_hit or id_hits or style_hit or toc_ban_hit or (kw_hit and toc_fmt_hit) or (kw_hit and fmt_hit)):
            continue

        # 图片禁令细粒度判定（区分"禁所有图片" vs "仅禁Logo/公章图"）
        if _BLIND_ALL_IMAGE_BAN_RE.search(seg):
            if _BLIND_LOGO_ONLY_IMAGE_RE.search(seg):
                logo_only_image = True
            else:
                no_images_strict = True
        elif any(rk == 'hide_logo_media' for rk, _ in id_hits):
            logo_only_image = True

        # 记录强暗标判定信号
        if kw_hit or decl_hit:
            has_positive_blind_kw = True
        if any(rk in ('hide_bidder_name', 'hide_person_name', 'hide_contact_info') for rk, _ in id_hits):
            has_identity_ban = True
        if style_hit and (style_token_count >= 2 or kw_hit):
            has_strong_style_ban = True

        if style_hit:
            style_forbidden = True
        if toc_ban_hit:
            toc_forbidden = True

        for rk, _ in id_hits:
            matched_rules.add(rk)

        # 决定条款归类（按优先级拆成确定性类别）
        if id_hits:
            cat = 'no_identity'
            summary = '；'.join(s for _, s in id_hits)
            rec_rule = id_hits[0][0]
        elif style_hit:
            cat = 'no_special_style'
            summary = '暗标禁止使用底纹、阴影、加粗、斜体、下划线、边框等特殊样式'
            rec_rule = None
        elif toc_ban_hit or toc_fmt_hit:
            cat = 'toc_policy'
            summary = '暗标禁止设置/需清理目录' if toc_ban_hit else '暗标目录须按统一格式或招标要求处理'
            rec_rule = None
        else:
            cat = 'format_constraint'
            summary = '技术标暗标编制及版式限制条款' if (kw_hit or decl_hit) else '统一暗标字体/行距/版式约束'
            rec_rule = None

        quote = seg[:220]
        if quote in seen_quotes:
            continue
        seen_quotes.add(quote)

        verified = bool(verify_quote(quote, text))
        page = resolve_page_fn(seg_start, page_ctx)[0] if resolve_page_fn is not None else None
        candidates.append({
            'category': cat,
            'summary': summary,
            'clause_no': _extract_blind_clause_no(text, seg_start, seg),
            'quote': quote if verified else '',
            'quote_verified': verified,
            'offset': seg_start,
            'page': page,
            'recommended_rule': rec_rule,
        })

    is_blind_bid = bool(has_positive_blind_kw or has_identity_ban or has_strong_style_ban)
    if not is_blind_bid:
        return empty

    # 过滤掉纯正文普通格式条款，仅保留 verified 或明确暗标关联项
    requirements = [c for c in candidates if c.get('quote_verified') and c.get('quote')]
    if not requirements:
        # 仅保留真实有原文命中的条款；若全是孤立词未过核验则降级不误报
        return empty

    # 暗标模式下默认兜底至少推荐名称/标识/人员/联系方式四类基础保护，或保留全部已匹配规则
    if not matched_rules:
        matched_rules.update({'hide_bidder_name', 'hide_logo_media', 'hide_person_name', 'hide_contact_info'})
    else:
        matched_rules.update({'hide_bidder_name', 'hide_logo_media'})

    recommended_rules = [rk for rk in _BLIND_RULE_ORDER if rk in matched_rules]
    if no_images_strict:
        image_ban_scope = 'all_images'
    elif logo_only_image:
        image_ban_scope = 'logo_only'
    else:
        image_ban_scope = 'none'

    return {
        'is_blind_bid': True,
        'requirements': requirements,
        'recommended_rules': recommended_rules,
        'toc_forbidden': bool(toc_forbidden),
        'style_forbidden': bool(style_forbidden),
        'no_images_strict': bool(no_images_strict),
        'image_ban_scope': image_ban_scope,
    }


# ── E49 C1：招投标文书角色 0-Token 快速判定与双书传反检测 ──────────────────────

_COVER_TENDER_ROLE_RE = re.compile(
    r'(?m)^\s*(?:第[一二三]册[^\n]{0,12})?(?:政府采购|公开(?:招标)?|电子)?\s*'
    r'(?:招\s*标\s*文\s*件|采\s*购\s*文\s*件|竞争性(?:磋\s*商|谈\s*判)\s*文\s*件|磋\s*商\s*文\s*件|询\s*价\s*文\s*件)'
    r'\s*(?:[（(][^）)\n]{1,24}[）)])?\s*$'
)
_COVER_BID_ROLE_RE = re.compile(
    r'(?m)^\s*(?:正\s*本|副\s*本|政府采购|公开招标|电子)?\s*'
    r'(?:投\s*标\s*文\s*件|响\s*应\s*文\s*件)'
    r'(?:\s*[（(][^）)\n]{1,24}[）)])?\s*$'
)
# 仅匹配招标文件正文常见的「第X章 投标文件格式 / 响应文件格式」，不匹配「第八章 格式附件」以免误杀投标书目录
_TENDER_TEMPLATE_CHAPTER_RE = re.compile(
    r'第[四五六七八]章\s*(?:投\s*标\s*文\s*件\s*格\s*式|响\s*应\s*文\s*件\s*格\s*式)'
)

_TENDER_ROLE_RULES: tuple[tuple[re.Pattern[str], int, str], ...] = (
    (re.compile(r'(?:公开)?招标公告|竞争性磋商公告|竞争性谈判公告|投标邀请(?:书)?'), 3, '招标公告/投标邀请'),
    (re.compile(r'投标人须知前附表|供应商须知前附表'), 3, '投标人须知前附表'),
    (re.compile(r'评标办法|评标标准|评审标准|综合评分法|评分细则'), 2, '评标办法/评分标准'),
    (re.compile(r'潜在投标人|获取招标文件|获取采购文件|招标文件售价'), 2, '潜在投标人/获取招标文件'),
    (re.compile(r'采购项目需要落实的政府采购政策'), 2, '政府采购政策章节'),
    (re.compile(r'第[四五六七八]章\s*(?:投\s*标\s*文\s*件\s*格\s*式|响\s*应\s*文\s*件\s*格\s*式)'), 3, '招标书投标文件格式章'),
    (re.compile(r'评标委员会(?:成员|组成|按照|根据|有权|应当)'), 2, '评标委员会规程'),
    (re.compile(r'投标人应当按照招标文件|未实质性响应招标文件'), 2, '招标合规指令'),
)

_BID_ROLE_RULES: tuple[tuple[re.Pattern[str], int, str], ...] = (
    (
        re.compile(
            r'投\s*标\s*人(?:名称)?\s*[（(]?(?:盖章|公章|电子签章)?[）)]?\s*[：:]\s*'
            r'[\u4e00-\u9fa5A-Za-z（）()]{4,40}(?:公司|研究院|中心|集团|事务所|学院|大学)'
        ),
        4,
        '实填投标人名称',
    ),
    (
        re.compile(
            r'(?:法定代表人|被授权(?:代理)?人|委托代理人)\s*[：:]\s*[\u4e00-\u9fa5]{2,5}'
            r'(?:\s*[（(](?:签字|盖章|签字或盖章)[）)])?'
        ),
        2,
        '实填法人/授权人姓名',
    ),
    (
        re.compile(
            r'(?:我公司|本公司|我方|我单位)\s*'
            r'(?:郑重声明|完全响应|完全满足|承诺|严格按照|愿以|拟派|已仔细阅读)'
        ),
        3,
        '第一人称应答承诺',
    ),
    (
        re.compile(r'(?:技术|商务|实质性|采购需求)(?:规格)?偏离表[\s\S]{0,600}?(?:无偏离|正偏离|完全满足|完全响应)'),
        3,
        '实填偏离表响应',
    ),
    (
        re.compile(r'开标一览表[\s\S]{0,400}?(?:人民币|￥|¥|\d[\d,]{2,}(?:\.\d+)?\s*(?:万元|元))'),
        3,
        '实填开标一览表报价',
    ),
    (
        re.compile(r'从业人员\s*\d+\s*人|营业收入为\s*[\d,.]+\s*万元|资产总额为\s*[\d,.]+\s*万元'),
        3,
        '实填中小企业声明函数据',
    ),
    (
        re.compile(r'投\s*标\s*函[\s\S]{0,300}?致\s*[：:]\s*[\u4e00-\u9fa5（）()]{3,35}'),
        3,
        '实填投标函抬头',
    ),
    (
        re.compile(
            r'投标总(?:报)?价\s*[：:]\s*(?:人民币|￥|¥|大写|小写)?\s*'
            r'(?:[壹贰叁肆伍陆柒捌玖拾佰仟万亿]{2,}|\d[\d,]{2,})'
        ),
        2,
        '实填投标总报价',
    ),
)


def detect_tender_bid_role(text: str) -> dict[str, Any]:
    """E49 C1：0-Token 快速判定单份文档真实角色（'tender' / 'bid' / 'unknown'）。

    仅读取前 25,000 字，刻意避开文档尾部以免吃到招标书后附空白「投标文件格式」范本。
    """
    raw = text or ''
    head_cover = raw[:2500]
    head = raw[:25000]

    t_score = 0
    b_score = 0
    t_ev: list[str] = []
    b_ev: list[str] = []

    if _COVER_TENDER_ROLE_RE.search(head_cover):
        t_score += 5
        t_ev.append('封面:招标/采购文件')
    if _COVER_BID_ROLE_RE.search(head_cover):
        b_score += 5
        b_ev.append('封面:投标/响应文件')

    for pat, weight, label in _TENDER_ROLE_RULES:
        if pat.search(head):
            t_score += weight
            t_ev.append(label)

    # 若前文存在招标书「第X章 投标文件格式」，截去其后空白范本段以免招标书误加投标分
    m_tmpl = _TENDER_TEMPLATE_CHAPTER_RE.search(head)
    head_for_bid = head[:m_tmpl.start()] if (m_tmpl and m_tmpl.start() > 1500) else head

    for pat, weight, label in _BID_ROLE_RULES:
        if pat.search(head_for_bid):
            b_score += weight
            b_ev.append(label)

    if t_score >= b_score + 4:
        role = 'tender'
    elif b_score >= t_score + 4:
        role = 'bid'
    else:
        role = 'unknown'

    return {
        'role': role,
        'tender_score': t_score,
        'bid_score': b_score,
        'tender_evidence': t_ev,
        'bid_evidence': b_ev,
    }


def check_tender_bid_role_swap(
    tender_text: str,
    bid_text: str,
    *,
    margin: int = 4,
) -> dict[str, Any]:
    """E49 C1：双向校核上传槽位与真实文书角色；仅当双侧强倒挂时判定传反（is_reversed=True）。"""
    t_res = detect_tender_bid_role(tender_text)
    b_res = detect_tender_bid_role(bid_text)

    left_looks_bid = t_res['bid_score'] >= t_res['tender_score'] + margin
    right_looks_tender = b_res['tender_score'] >= b_res['bid_score'] + margin
    is_reversed = bool(left_looks_bid and right_looks_tender)

    return {
        'is_reversed': is_reversed,
        'tender_slot': t_res,
        'bid_slot': b_res,
        'tender_detected_role': t_res['role'],
        'bid_detected_role': b_res['role'],
        'tender_evidence': t_res['bid_evidence'] if is_reversed else t_res['tender_evidence'],
        'bid_evidence': b_res['tender_evidence'] if is_reversed else b_res['bid_evidence'],
    }

