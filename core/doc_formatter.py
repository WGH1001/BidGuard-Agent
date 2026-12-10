# -*- coding: utf-8 -*-
"""E53 · 百页合标动态排版引擎（Stage A 招标排版规范抽取 + Stage B 确定性 OOXML 无损重排）。

工程铁律：
1. 原上传 `.docx` 逐字节不动（只读解析），导出写入全新副本并通过同目录临时文件 + `os.replace` 原子落盘；
2. 严禁 LLM 改写标书正文：LLM 仅可参与阶段 A 从招标局部窗口（<= 12,000 字）结构化抽取《排版规范 JSON》，
   且每项提取结果强制经 `quote_verifier.verify_quote` 核验，未过核验一律回退国标/通用默认预设；
3. 阶段 B 七重高危版式保护白名单：
   ① 封面区（首分节或大字居中封面）；② 横向节（landscape）；③ 全页/内嵌图片段（禁加首行缩进/禁固定值切图）；
   ④ `w:numPr` 自动编号（不毁序号、不覆写悬挂缩进）；⑤ 既有 `w:bookmarkStart`/`PAGEREF`/`TOC`/公式节点（原位保活）；
   ⑥ 正文与表格字号严格分离（不把小字宽表强行撑大，强化 `w:tblHeader` 与 `w:cantSplit`，严格按 `cell._tc` 去重）；
   ⑦ 两级保守标题识别（仅识别强样式 `Heading/标题 1~4/outlineLvl` 与无编号多级数字/章标题，严禁误升 `1.`/`（1）`）。
4. 修改样式与 Run `<w:rFonts>` 时必须同步删除 `w:eastAsiaTheme`/`w:asciiTheme`/`w:hAnsiTheme`/`w:cstheme`，
   并注入文档级 `<w:updateFields w:val="true"/>`。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Optional
import uuid

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor

from core.parser import parse_document
from core.quote_verifier import normalize_zh, verify_quote

_W_NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
_M_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/math'
_V_NS = 'urn:schemas-microsoft-com:vml'

_OMATH_TAG = f"{{{_M_NS}}}oMath"
_OMATH_PARA_TAG = f"{{{_M_NS}}}oMathPara"
_V_SHAPE_TAG = f"{{{_V_NS}}}shape"
_V_IMAGEDATA_TAG = f"{{{_V_NS}}}imagedata"

_THEME_FONT_ATTRS = (
    qn('w:eastAsiaTheme'),
    qn('w:asciiTheme'),
    qn('w:hAnsiTheme'),
    qn('w:cstheme'),
    qn('w:csTheme'),
)

_PROTECTED_RUN_TAGS = (
    qn('w:drawing'),
    qn('w:pict'),
    qn('w:object'),
    qn('w:fldChar'),
    qn('w:instrText'),
    _OMATH_TAG,
    _OMATH_PARA_TAG,
    _V_SHAPE_TAG,
    _V_IMAGEDATA_TAG,
)

_BLIND_STRIP_RPR_TAGS = (
    qn('w:b'),
    qn('w:bCs'),
    qn('w:i'),
    qn('w:iCs'),
    qn('w:u'),
    qn('w:highlight'),
    qn('w:shadow'),
    qn('w:outline'),
    qn('w:emboss'),
    qn('w:imprint'),
)

CN_FONT_SIZE_PT_MAP: dict[str, float] = {
    '初号': 42.0,
    '小初': 36.0,
    '一号': 26.0,
    '小一': 24.0,
    '二号': 22.0,
    '小二': 18.0,
    '三号': 16.0,
    '小三': 15.0,
    '四号': 14.0,
    '小四': 12.0,
    '五号': 10.5,
    '小五': 9.0,
    '六号': 7.5,
}

FORMAT_PRESETS: dict[str, dict[str, Any]] = {
    'gov_standard': {
        'preset_id': 'gov_standard',
        'preset_name': '国标政采公文风（推荐）',
        'description': '仿宋小四正文、黑体三号/四号标题、1.5 倍行距、公文标准页边距，表格维持 9.5pt 独立小字号与跨页重复表头。',
        'paper_size': 'A4',
        'margins_mm': {'top': 37.0, 'bottom': 35.0, 'left': 28.0, 'right': 26.0},
        'headings': {
            'h1': {'font_zh': '黑体', 'size_pt': 16.0, 'bold': True, 'space_before_pt': 12.0, 'space_after_pt': 6.0, 'color_hex': '0F172A'},
            'h2': {'font_zh': '黑体', 'size_pt': 14.0, 'bold': True, 'space_before_pt': 8.0, 'space_after_pt': 4.0, 'color_hex': '0F172A'},
            'h3': {'font_zh': '仿宋', 'size_pt': 14.0, 'bold': True, 'space_before_pt': 6.0, 'space_after_pt': 3.0, 'color_hex': '0F172A'},
            'h4': {'font_zh': '仿宋', 'size_pt': 12.0, 'bold': True, 'space_before_pt': 4.0, 'space_after_pt': 2.0, 'color_hex': '0F172A'},
        },
        'body': {
            'font_zh': '仿宋',
            'font_en': 'Times New Roman',
            'size_pt': 12.0,
            'line_spacing': 1.5,
            'first_line_indent_chars': 2.0,
            'space_before_pt': 0.0,
            'space_after_pt': 4.0,
        },
        'table': {
            'separate_font_size': True,
            'preserve_existing_smaller_font': True,
            'font_zh': '仿宋',
            'size_pt': 9.5,
            'repeat_header_row': True,
            'prevent_row_split': True,
        },
        'header_footer': {
            'apply_header_footer': False,
            'header_text': '',
            'show_page_number': True,
            'different_first_page': True,
        },
        'protection': {
            'protect_cover_zone': True,
            'protect_landscape_sections': True,
            'protect_media_paragraphs': True,
            'protect_list_numbering': True,
            'protect_fields_and_bookmarks': True,
            'blind_mode_strip': False,
        },
        'insert_toc_if_missing': False,
    },
    'bid_compact': {
        'preset_id': 'bid_compact',
        'preset_name': '标准投标书紧凑版',
        'description': '宋体五号（10.5pt）正文、1.35 倍行距、1 英寸标准边距，适合 100~200 页合标控制页数与清晰密排。',
        'paper_size': 'A4',
        'margins_mm': {'top': 25.4, 'bottom': 25.4, 'left': 25.4, 'right': 25.4},
        'headings': {
            'h1': {'font_zh': '黑体', 'size_pt': 16.0, 'bold': True, 'space_before_pt': 10.0, 'space_after_pt': 5.0, 'color_hex': '0F172A'},
            'h2': {'font_zh': '黑体', 'size_pt': 14.0, 'bold': True, 'space_before_pt': 7.0, 'space_after_pt': 3.5, 'color_hex': '0F172A'},
            'h3': {'font_zh': '黑体', 'size_pt': 12.0, 'bold': True, 'space_before_pt': 5.0, 'space_after_pt': 2.5, 'color_hex': '0F172A'},
            'h4': {'font_zh': '宋体', 'size_pt': 10.5, 'bold': True, 'space_before_pt': 3.0, 'space_after_pt': 2.0, 'color_hex': '0F172A'},
        },
        'body': {
            'font_zh': '宋体',
            'font_en': 'Times New Roman',
            'size_pt': 10.5,
            'line_spacing': 1.35,
            'first_line_indent_chars': 2.0,
            'space_before_pt': 0.0,
            'space_after_pt': 3.0,
        },
        'table': {
            'separate_font_size': True,
            'preserve_existing_smaller_font': True,
            'font_zh': '宋体',
            'size_pt': 9.0,
            'repeat_header_row': True,
            'prevent_row_split': True,
        },
        'header_footer': {
            'apply_header_footer': False,
            'header_text': '',
            'show_page_number': True,
            'different_first_page': True,
        },
        'protection': {
            'protect_cover_zone': True,
            'protect_landscape_sections': True,
            'protect_media_paragraphs': True,
            'protect_list_numbering': True,
            'protect_fields_and_bookmarks': True,
            'blind_mode_strip': False,
        },
        'insert_toc_if_missing': False,
    },
    'tech_modern': {
        'preset_id': 'tech_modern',
        'preset_name': '现代技术方案风',
        'description': '微软雅黑正文 10.5pt 配深蓝层级标题（1E40AF），适合政企信息化/云计算/AI 技术标统一样式。',
        'paper_size': 'A4',
        'margins_mm': {'top': 25.0, 'bottom': 25.0, 'left': 26.0, 'right': 24.0},
        'headings': {
            'h1': {'font_zh': '微软雅黑', 'size_pt': 15.0, 'bold': True, 'space_before_pt': 10.0, 'space_after_pt': 5.0, 'color_hex': '1E40AF'},
            'h2': {'font_zh': '微软雅黑', 'size_pt': 13.0, 'bold': True, 'space_before_pt': 7.0, 'space_after_pt': 3.5, 'color_hex': '1E40AF'},
            'h3': {'font_zh': '微软雅黑', 'size_pt': 11.5, 'bold': True, 'space_before_pt': 5.0, 'space_after_pt': 2.5, 'color_hex': '0F172A'},
            'h4': {'font_zh': '微软雅黑', 'size_pt': 10.5, 'bold': True, 'space_before_pt': 3.0, 'space_after_pt': 2.0, 'color_hex': '0F172A'},
        },
        'body': {
            'font_zh': '微软雅黑',
            'font_en': 'Arial',
            'size_pt': 10.5,
            'line_spacing': 1.35,
            'first_line_indent_chars': 2.0,
            'space_before_pt': 0.0,
            'space_after_pt': 4.0,
        },
        'table': {
            'separate_font_size': True,
            'preserve_existing_smaller_font': True,
            'font_zh': '微软雅黑',
            'size_pt': 9.0,
            'repeat_header_row': True,
            'prevent_row_split': True,
        },
        'header_footer': {
            'apply_header_footer': False,
            'header_text': '',
            'show_page_number': True,
            'different_first_page': True,
        },
        'protection': {
            'protect_cover_zone': True,
            'protect_landscape_sections': True,
            'protect_media_paragraphs': True,
            'protect_list_numbering': True,
            'protect_fields_and_bookmarks': True,
            'blind_mode_strip': False,
        },
        'insert_toc_if_missing': False,
    },
    'blind_plain': {
        'preset_id': 'blind_plain',
        'preset_name': '暗标素颜合规风',
        'description': '全黑素颜字体、清空页眉页脚、剥离显式底纹与彩色高亮点、禁插新目录，同时严守不删正文文字与图片红线。',
        'paper_size': 'A4',
        'margins_mm': {'top': 25.4, 'bottom': 25.4, 'left': 25.4, 'right': 25.4},
        'headings': {
            'h1': {'font_zh': '仿宋', 'size_pt': 14.0, 'bold': False, 'space_before_pt': 10.0, 'space_after_pt': 4.0, 'color_hex': '000000'},
            'h2': {'font_zh': '仿宋', 'size_pt': 12.0, 'bold': False, 'space_before_pt': 6.0, 'space_after_pt': 3.0, 'color_hex': '000000'},
            'h3': {'font_zh': '仿宋', 'size_pt': 12.0, 'bold': False, 'space_before_pt': 4.0, 'space_after_pt': 2.0, 'color_hex': '000000'},
            'h4': {'font_zh': '仿宋', 'size_pt': 12.0, 'bold': False, 'space_before_pt': 3.0, 'space_after_pt': 2.0, 'color_hex': '000000'},
        },
        'body': {
            'font_zh': '仿宋',
            'font_en': 'Times New Roman',
            'size_pt': 12.0,
            'line_spacing': 1.5,
            'first_line_indent_chars': 2.0,
            'space_before_pt': 0.0,
            'space_after_pt': 4.0,
        },
        'table': {
            'separate_font_size': True,
            'preserve_existing_smaller_font': True,
            'font_zh': '仿宋',
            'size_pt': 9.5,
            'repeat_header_row': True,
            'prevent_row_split': True,
        },
        'header_footer': {
            'apply_header_footer': True,
            'header_text': '',
            'show_page_number': False,
            'different_first_page': False,
        },
        'protection': {
            'protect_cover_zone': True,
            'protect_landscape_sections': True,
            'protect_media_paragraphs': True,
            'protect_list_numbering': True,
            'protect_fields_and_bookmarks': True,
            'blind_mode_strip': True,
        },
        'insert_toc_if_missing': False,
    },
}

_FORMAT_WINDOW_ANCHOR_RE = re.compile(
    r'投标文件(?:的)?(?:编制|格式|装订|编写|排版|构成)'
    r'|暗标(?:编制|评审|格式|要求|规定)'
    r'|页面设置|排版要求|格式要求|字体[与和及]?字号|行距|行间距|页边距'
    r'|宋体|仿宋|黑体|楷体|微软雅黑|三号|小三|四号|小四|五号|小五'
)

_RE_BODY_FONT_SIZE = re.compile(
    r'(?:正\s*文|内\s*容|一般文字|文字部分)[^。\n；;]{0,36}?(仿宋(?:_GB2312)?|宋体|黑体|楷体(?:_GB2312)?|微软雅黑)'
    r'(?:[^。\n；;]{0,16}?(初号|小初|一号|小一|二号|小二|三号|小三|四号|小四|五号|小五|\d{1,2}(?:\.\d)?\s*(?:pt|磅|号)))?',
    re.IGNORECASE,
)
_RE_FONT_ANYWHERE = re.compile(r'(仿宋(?:_GB2312)?|宋体|黑体|楷体(?:_GB2312)?|微软雅黑)')
_RE_SIZE_ANYWHERE = re.compile(r'(初号|小初|一号|小一|二号|小二|三号|小三|四号|小四|五号|小五|\d{1,2}(?:\.\d)?\s*(?:pt|磅))', re.IGNORECASE)
_RE_HEADING_FMT = re.compile(
    r'(?:(?P<lvl>[一二三四1-4])\s*级\s*标题|大\s*标题|章\s*标题)[^。\n；;]{0,40}',
    re.IGNORECASE,
)
_RE_LINE_SPACING = re.compile(
    r'(?:行\s*距|行\s*间\s*距)\s*(?:为|采用|不小于|设为|统一为)?\s*'
    r'(?:(单倍|双倍|1\.5倍|1\.25倍|(\d(?:\.\d{1,2})?)\s*倍)|(?:固定值\s*(\d{1,2}(?:\.\d)?)\s*磅))',
)
_RE_MARGIN_SIDE = re.compile(
    r'(上|下|左|右)(?:页边距|边距)?\s*(?:为|[:：])?\s*(\d{1,2}(?:\.\d+)?)\s*(cm|厘米|mm|毫米)',
    re.IGNORECASE,
)
_RE_INDENT = re.compile(r'首行缩进\s*(\d(?:\.\d)?)\s*(?:个)?字(?:符)?')

_TIER2_H1_RE = re.compile(r'^第[一二三四五六七八九十百0-9]+[章部分篇](?:\s+|[^\da-zA-Z]|$)')
_TIER2_H4_RE = re.compile(r'^\d{1,2}\.\d{1,2}\.\d{1,2}\.\d{1,2}(?:\s*[\u4e00-\u9fffA-Za-z])')
_TIER2_H3_RE = re.compile(r'^\d{1,2}\.\d{1,2}\.\d{1,2}(?:\s*[\u4e00-\u9fffA-Za-z])')
_TIER2_H2_RE = re.compile(r'^\d{1,2}\.\d{1,2}(?:\s*[\u4e00-\u9fffA-Za-z])')
_TIER2_FORBIDDEN_PREFIX_RE = re.compile(r'^(?:\d+\s*[.](?!\d)|\d+\s*、|[(（]\s*[0-9一二三四五六七八九十]+\s*[)）]|[一二三四五六七八九十]+\s*、)')
_SENTENCE_END_PUNCT = frozenset('。！？；：.!?;:,，')
_TOC_LEADER_RE = re.compile(r'\.{4,}|\t\d+$')

_COVER_KEYWORD_RE = re.compile(
    r'(?:投\s*标\s*文\s*件|投\s*标\s*函|正\s*本|副\s*本|项\s*目\s*名\s*称|采\s*购\s*编\s*号|项\s*目\s*编\s*号'
    r'|采\s*购\s*人|招\s*标\s*人|投\s*标\s*人|法定代表人|委托代理人|日\s*期|年\s*月)'
)

_HEX6_RE = re.compile(r'^[0-9A-Fa-f]{6}$')


def _clamp_float(val: Any, low: float, high: float, default: float) -> float:
    try:
        v = float(val)
    except (TypeError, ValueError):
        return default
    if v != v:  # NaN guard
        return default
    return round(max(low, min(high, v)), 2)


def _clean_font_name(raw: Any, default: str) -> str:
    txt = re.sub(r'[\r\n\t<>]+', '', str(raw or '')).strip()[:40]
    return txt or default


def _clean_hex_color(raw: Any, default: str = '0F172A') -> str:
    cleaned = str(raw or '').strip().lstrip('#').upper()
    return cleaned if _HEX6_RE.fullmatch(cleaned) else default


def _hex_to_rgb(hex_str: str, fallback: RGBColor = RGBColor(0x0F, 0x17, 0x2A)) -> RGBColor:
    cleaned = _clean_hex_color(hex_str, '')
    if not cleaned:
        return fallback
    return RGBColor(int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def parse_cn_or_pt_font_size(raw: Any, *, default: float = 12.0) -> float:
    """将中文字号（三号/小四/五号等）或磅值字符串确定性换算为 pt，并做安全范围钳位。"""
    if isinstance(raw, (int, float)):
        return _clamp_float(raw, 7.5, 36.0, default)
    txt = str(raw or '').strip()
    if not txt:
        return default
    for cn_name, pt_val in CN_FONT_SIZE_PT_MAP.items():
        if cn_name in txt:
            return pt_val
    m = re.search(r'(\d{1,2}(?:\.\d)?)', txt)
    if m:
        return _clamp_float(m.group(1), 7.5, 36.0, default)
    return default


def normalize_doc_layout_spec(
    raw: Any = None,
    *,
    base_preset: str = 'gov_standard',
) -> dict[str, Any]:
    """合并并安全钳位排版规范 JSON（缺失或越界字段回退国标/指定预设）。"""
    raw_dict = raw if isinstance(raw, dict) else {}
    req_preset = str(raw_dict.get('preset_id') or base_preset or 'gov_standard').strip()
    if req_preset not in FORMAT_PRESETS:
        req_preset = 'gov_standard'
    spec = copy.deepcopy(FORMAT_PRESETS[req_preset])

    spec['paper_size'] = 'A4'
    raw_margins = raw_dict.get('margins_mm') if isinstance(raw_dict.get('margins_mm'), dict) else {}
    for side in ('top', 'bottom', 'left', 'right'):
        spec['margins_mm'][side] = _clamp_float(
            raw_margins.get(side),
            10.0,
            45.0,
            spec['margins_mm'][side],
        )

    raw_headings = raw_dict.get('headings') if isinstance(raw_dict.get('headings'), dict) else {}
    for lvl in ('h1', 'h2', 'h3', 'h4'):
        h_in = raw_headings.get(lvl) if isinstance(raw_headings.get(lvl), dict) else {}
        h_dst = spec['headings'][lvl]
        h_dst['font_zh'] = _clean_font_name(h_in.get('font_zh'), h_dst['font_zh'])
        h_dst['size_pt'] = _clamp_float(h_in.get('size_pt'), 10.5, 26.0, h_dst['size_pt'])
        if 'bold' in h_in:
            h_dst['bold'] = bool(h_in['bold'])
        h_dst['space_before_pt'] = _clamp_float(h_in.get('space_before_pt'), 0.0, 36.0, h_dst['space_before_pt'])
        h_dst['space_after_pt'] = _clamp_float(h_in.get('space_after_pt'), 0.0, 24.0, h_dst['space_after_pt'])
        h_dst['color_hex'] = _clean_hex_color(h_in.get('color_hex'), h_dst['color_hex'])

    raw_body = raw_dict.get('body') if isinstance(raw_dict.get('body'), dict) else {}
    b_dst = spec['body']
    b_dst['font_zh'] = _clean_font_name(raw_body.get('font_zh'), b_dst['font_zh'])
    b_dst['font_en'] = _clean_font_name(raw_body.get('font_en'), b_dst['font_en'])
    b_dst['size_pt'] = _clamp_float(raw_body.get('size_pt'), 9.0, 16.0, b_dst['size_pt'])
    b_dst['line_spacing'] = _clamp_float(raw_body.get('line_spacing'), 1.0, 2.5, b_dst['line_spacing'])
    b_dst['first_line_indent_chars'] = _clamp_float(
        raw_body.get('first_line_indent_chars'), 0.0, 4.0, b_dst['first_line_indent_chars'],
    )
    b_dst['space_before_pt'] = _clamp_float(raw_body.get('space_before_pt'), 0.0, 18.0, b_dst['space_before_pt'])
    b_dst['space_after_pt'] = _clamp_float(raw_body.get('space_after_pt'), 0.0, 18.0, b_dst['space_after_pt'])

    raw_table = raw_dict.get('table') if isinstance(raw_dict.get('table'), dict) else {}
    t_dst = spec['table']
    for bk in ('separate_font_size', 'preserve_existing_smaller_font', 'repeat_header_row', 'prevent_row_split'):
        if bk in raw_table:
            t_dst[bk] = bool(raw_table[bk])
    t_dst['font_zh'] = _clean_font_name(raw_table.get('font_zh'), t_dst['font_zh'])
    t_dst['size_pt'] = _clamp_float(raw_table.get('size_pt'), 7.5, 12.0, t_dst['size_pt'])

    raw_hf = raw_dict.get('header_footer') if isinstance(raw_dict.get('header_footer'), dict) else {}
    hf_dst = spec['header_footer']
    if 'apply_header_footer' in raw_hf:
        hf_dst['apply_header_footer'] = bool(raw_hf['apply_header_footer'])
    if 'header_text' in raw_hf and raw_hf['header_text'] is not None:
        hf_dst['header_text'] = re.sub(r'[\r\n\t]+', ' ', str(raw_hf['header_text'])).strip()[:100]
    if 'show_page_number' in raw_hf:
        hf_dst['show_page_number'] = bool(raw_hf['show_page_number'])
    if 'different_first_page' in raw_hf:
        hf_dst['different_first_page'] = bool(raw_hf['different_first_page'])

    raw_prot = raw_dict.get('protection') if isinstance(raw_dict.get('protection'), dict) else {}
    p_dst = spec['protection']
    for pk in (
        'protect_cover_zone',
        'protect_landscape_sections',
        'protect_media_paragraphs',
        'protect_list_numbering',
        'protect_fields_and_bookmarks',
        'blind_mode_strip',
    ):
        if pk in raw_prot:
            p_dst[pk] = bool(raw_prot[pk])

    if 'insert_toc_if_missing' in raw_dict:
        spec['insert_toc_if_missing'] = bool(raw_dict['insert_toc_if_missing'])

    if p_dst['blind_mode_strip']:
        spec['insert_toc_if_missing'] = False
        hf_dst['apply_header_footer'] = True
        hf_dst['header_text'] = ''
        hf_dst['show_page_number'] = False
        for lvl in ('h1', 'h2', 'h3', 'h4'):
            spec['headings'][lvl]['bold'] = False
            spec['headings'][lvl]['color_hex'] = '000000'

    return spec


def locate_format_spec_windows(full_text: str, *, max_chars: int = 12000) -> list[dict[str, Any]]:
    """0-Token 扫描招标文件，定位“投标文件格式/编制装订/字体行距边距”局部窗口并合并限长。"""
    lines = (full_text or '').splitlines()
    if not lines:
        return []
    hit_ranges: list[tuple[int, int]] = []
    n = len(lines)
    for idx, line in enumerate(lines):
        if _FORMAT_WINDOW_ANCHOR_RE.search(line or ''):
            lo = max(0, idx - 2)
            hi = min(n, idx + 8)
            hit_ranges.append((lo, hi))
    if not hit_ranges:
        return []

    merged: list[tuple[int, int]] = []
    for lo, hi in sorted(hit_ranges):
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))

    windows: list[dict[str, Any]] = []
    used = 0
    for lo, hi in merged:
        snippet = '\n'.join(lines[lo:hi]).strip()
        if not snippet:
            continue
        rem = max_chars - used
        if rem <= 80:
            break
        if len(snippet) > rem:
            snippet = snippet[:rem]
        windows.append({'start_line': lo + 1, 'end_line': hi, 'text': snippet})
        used += len(snippet)
    return windows


def _extract_layout_regex(window_text: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """0-Token 确定性提取中文字号、字体、行距与页边距并附原文句溯源。"""
    updates: dict[str, Any] = {}
    evidence: list[dict[str, Any]] = []
    if not window_text.strip():
        return updates, evidence

    lines = [ln.strip() for ln in window_text.splitlines() if ln.strip()]

    def _add_ev(field_key: str, summary: str, quote: str, source: str = 'regex') -> None:
        q = quote.strip()[:220]
        verified = verify_quote(q, window_text)
        if verified:
            evidence.append({
                'field_key': field_key,
                'summary': summary,
                'quote': q,
                'quote_verified': True,
                'source': source,
            })

    for ln in lines:
        m_body = _RE_BODY_FONT_SIZE.search(ln)
        if m_body and 'body.font_zh' not in updates:
            font_zh = m_body.group(1)
            size_raw = m_body.group(2)
            b_upd = updates.setdefault('body', {})
            b_upd['font_zh'] = font_zh
            _add_ev('body.font_zh', f"正文字体：{font_zh}", ln)
            if size_raw:
                pt_val = parse_cn_or_pt_font_size(size_raw, default=12.0)
                b_upd['size_pt'] = _clamp_float(pt_val, 9.0, 16.0, 12.0)
                _add_ev('body.size_pt', f"正文字号：{size_raw}（{b_upd['size_pt']}pt）", ln)

        m_head = _RE_HEADING_FMT.search(ln)
        if m_head:
            lvl_raw = (m_head.group('lvl') or '1').strip()
            lvl_map = {'一': 'h1', '1': 'h1', '二': 'h2', '2': 'h2', '三': 'h3', '3': 'h3', '四': 'h4', '4': 'h4'}
            h_key = lvl_map.get(lvl_raw, 'h1')
            span = m_head.group(0)
            m_hf = _RE_FONT_ANYWHERE.search(span)
            m_hs = _RE_SIZE_ANYWHERE.search(span)
            if m_hf or m_hs:
                hd_dst = updates.setdefault('headings', {}).setdefault(h_key, {})
                if m_hf:
                    hd_dst['font_zh'] = m_hf.group(1)
                    _add_ev(f"headings.{h_key}.font_zh", f"{h_key.upper()} 标题字体：{m_hf.group(1)}", ln)
                if m_hs:
                    pt_h = _clamp_float(parse_cn_or_pt_font_size(m_hs.group(1), default=14.0), 10.5, 26.0, 14.0)
                    hd_dst['size_pt'] = pt_h
                    _add_ev(f"headings.{h_key}.size_pt", f"{h_key.upper()} 标题字号：{m_hs.group(1)}（{pt_h}pt）", ln)

        m_ls = _RE_LINE_SPACING.search(ln)
        if m_ls:
            b_upd = updates.setdefault('body', {})
            if m_ls.group(1) == '单倍':
                b_upd['line_spacing'] = 1.15
            elif m_ls.group(1) == '双倍':
                b_upd['line_spacing'] = 2.0
            elif m_ls.group(1) == '1.5倍':
                b_upd['line_spacing'] = 1.5
            elif m_ls.group(1) == '1.25倍':
                b_upd['line_spacing'] = 1.25
            elif m_ls.group(2):
                b_upd['line_spacing'] = _clamp_float(m_ls.group(2), 1.0, 2.5, 1.5)
            elif m_ls.group(3):
                pt_ls = _clamp_float(m_ls.group(3), 12.0, 36.0, 22.0)
                b_upd['line_spacing'] = _clamp_float(pt_ls / 16.0, 1.0, 2.5, 1.5)
            if 'line_spacing' in b_upd:
                _add_ev('body.line_spacing', f"正文行距：{b_upd['line_spacing']} 倍", ln)

        for m_mg in _RE_MARGIN_SIDE.finditer(ln):
            side_cn, val_str, unit = m_mg.group(1), m_mg.group(2), m_mg.group(3).lower()
            side_map = {'上': 'top', '下': 'bottom', '左': 'left', '右': 'right'}
            side_key = side_map.get(side_cn)
            if not side_key:
                continue
            mm_val = float(val_str) * (10.0 if unit in ('cm', '厘米') else 1.0)
            mm_clamped = _clamp_float(mm_val, 10.0, 45.0, 25.4)
            updates.setdefault('margins_mm', {})[side_key] = mm_clamped
            _add_ev(f"margins_mm.{side_key}", f"{side_cn}页边距：{mm_clamped}mm", ln)

        m_ind = _RE_INDENT.search(ln)
        if m_ind:
            ind_val = _clamp_float(m_ind.group(1), 0.0, 4.0, 2.0)
            updates.setdefault('body', {})['first_line_indent_chars'] = ind_val
            _add_ev('body.first_line_indent_chars', f"首行缩进：{ind_val} 字符", ln)

    return updates, evidence


def _parse_json_object(raw: str) -> Optional[dict[str, Any]]:
    txt = (raw or '').strip()
    if not txt:
        return None
    if txt.startswith('```'):
        txt = re.sub(r'^```(?:json)?\s*', '', txt)
        txt = re.sub(r'\s*```$', '', txt)
    try:
        obj = json.loads(txt)
        return obj if isinstance(obj, dict) else None
    except Exception:
        m = re.search(r'\{[\s\S]+\}', txt)
        if not m:
            return None
        try:
            obj = json.loads(m.group(0))
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None


def _extract_layout_with_llm(
    client: Any,
    window_text: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """受控调用 LLM 从局部窗口抽取排版 JSON，所有字段必须通过 quote_verifier.verify_quote() 方可采纳。"""
    if client is None or not window_text.strip():
        return {}, []
    prompt = (
        "你是招投标排版规范结构化抽取助手。请严格根据下方【招标文件局部片段】，提取投标文件的明确排版要求。\n"
        "严禁猜测或编造原文未写的数字或字体！每一项提取必须给出【招标原文中一字不差的原句】作为 evidence_quote。\n"
        "请只输出一个 JSON 对象，格式如下（未提及的字段置 null）：\n"
        "{\n"
        '  "margins_mm": {"top": null, "bottom": null, "left": null, "right": null, "evidence_quote": ""},\n'
        '  "body": {"font_zh": null, "size": null, "line_spacing": null, "first_line_indent_chars": null, "evidence_quote": ""},\n'
        '  "headings": {\n'
        '    "h1": {"font_zh": null, "size": null, "evidence_quote": ""},\n'
        '    "h2": {"font_zh": null, "size": null, "evidence_quote": ""},\n'
        '    "h3": {"font_zh": null, "size": null, "evidence_quote": ""}\n'
        "  },\n"
        '  "table": {"font_zh": null, "size": null, "evidence_quote": ""},\n'
        '  "blind_mode_strip": {"value": null, "evidence_quote": ""}\n'
        "}\n\n"
        f"【招标文件局部片段】\n{window_text[:12000]}"
    )
    try:
        resp = client.chat([{'role': 'user', 'content': prompt}], model_tier='flash', temperature=0.0)
        parsed = _parse_json_object(str(getattr(resp, 'content', '') or ''))
    except Exception:
        return {}, []
    if not parsed:
        return {}, []

    updates: dict[str, Any] = {}
    evidence: list[dict[str, Any]] = []

    def _check_ev(raw_q: Any) -> tuple[str, bool]:
        q = str(raw_q or '').strip()[:240]
        return q, bool(q and verify_quote(q, window_text))

    mg_raw = parsed.get('margins_mm')
    if isinstance(mg_raw, dict):
        q, ok = _check_ev(mg_raw.get('evidence_quote'))
        if ok:
            mg_upd: dict[str, float] = {}
            for side in ('top', 'bottom', 'left', 'right'):
                if mg_raw.get(side) is not None:
                    mg_upd[side] = _clamp_float(mg_raw.get(side), 10.0, 45.0, 25.4)
            if mg_upd:
                updates['margins_mm'] = mg_upd
                evidence.append({'field_key': 'margins_mm', 'summary': f"页边距：{mg_upd}", 'quote': q, 'quote_verified': True, 'source': 'tender_quote'})

    body_raw = parsed.get('body')
    if isinstance(body_raw, dict):
        q, ok = _check_ev(body_raw.get('evidence_quote'))
        if ok:
            b_upd: dict[str, Any] = {}
            if body_raw.get('font_zh'):
                b_upd['font_zh'] = _clean_font_name(body_raw['font_zh'], '仿宋')
            if body_raw.get('size') is not None:
                b_upd['size_pt'] = _clamp_float(parse_cn_or_pt_font_size(body_raw['size'], default=12.0), 9.0, 16.0, 12.0)
            if body_raw.get('line_spacing') is not None:
                b_upd['line_spacing'] = _clamp_float(body_raw['line_spacing'], 1.0, 2.5, 1.5)
            if body_raw.get('first_line_indent_chars') is not None:
                b_upd['first_line_indent_chars'] = _clamp_float(body_raw['first_line_indent_chars'], 0.0, 4.0, 2.0)
            if b_upd:
                updates['body'] = b_upd
                evidence.append({'field_key': 'body', 'summary': f"正文格式：{b_upd}", 'quote': q, 'quote_verified': True, 'source': 'tender_quote'})

    h_raw = parsed.get('headings')
    if isinstance(h_raw, dict):
        for lvl in ('h1', 'h2', 'h3'):
            sub = h_raw.get(lvl)
            if not isinstance(sub, dict):
                continue
            q, ok = _check_ev(sub.get('evidence_quote'))
            if not ok:
                continue
            h_upd: dict[str, Any] = {}
            if sub.get('font_zh'):
                h_upd['font_zh'] = _clean_font_name(sub['font_zh'], '黑体')
            if sub.get('size') is not None:
                h_upd['size_pt'] = _clamp_float(parse_cn_or_pt_font_size(sub['size'], default=14.0), 10.5, 26.0, 14.0)
            if h_upd:
                updates.setdefault('headings', {})[lvl] = h_upd
                evidence.append({'field_key': f"headings.{lvl}", 'summary': f"{lvl.upper()} 标题：{h_upd}", 'quote': q, 'quote_verified': True, 'source': 'tender_quote'})

    t_raw = parsed.get('table')
    if isinstance(t_raw, dict):
        q, ok = _check_ev(t_raw.get('evidence_quote'))
        if ok:
            t_upd: dict[str, Any] = {}
            if t_raw.get('font_zh'):
                t_upd['font_zh'] = _clean_font_name(t_raw['font_zh'], '仿宋')
            if t_raw.get('size') is not None:
                t_upd['size_pt'] = _clamp_float(parse_cn_or_pt_font_size(t_raw['size'], default=9.5), 7.5, 12.0, 9.5)
            if t_upd:
                updates['table'] = t_upd
                evidence.append({'field_key': 'table', 'summary': f"表格格式：{t_upd}", 'quote': q, 'quote_verified': True, 'source': 'tender_quote'})

    bm_raw = parsed.get('blind_mode_strip')
    if isinstance(bm_raw, dict) and bm_raw.get('value') is True:
        q, ok = _check_ev(bm_raw.get('evidence_quote'))
        if ok:
            updates.setdefault('protection', {})['blind_mode_strip'] = True
            evidence.append({'field_key': 'protection.blind_mode_strip', 'summary': '暗标素颜格式要求', 'quote': q, 'quote_verified': True, 'source': 'tender_quote'})

    return updates, evidence


def extract_tender_layout_spec(
    tender_path: str | Path,
    *,
    client: Any = None,
    base_preset: str = 'gov_standard',
) -> dict[str, Any]:
    """阶段 A：从招标文件（.docx/.pdf/.txt）局部窗口抽取带原文溯源的《排版规范 JSON》，缺失项安全回退默认预设。"""
    t_path = Path(tender_path)
    if not t_path.is_file():
        raise FileNotFoundError(f"招标文件不存在：{tender_path}")
    ext = t_path.suffix.lower()
    if ext not in ('.docx', '.pdf', '.txt'):
        raise ValueError(f"不支持的招标文件格式：{ext}（仅支持 .docx / .pdf / .txt）")

    parsed = parse_document(str(t_path), ocr_images=False)
    full_text = parsed.text or ''
    windows = locate_format_spec_windows(full_text)
    window_text = '\n'.join(w['text'] for w in windows)

    preset_clean = base_preset if base_preset in FORMAT_PRESETS else 'gov_standard'
    merged_raw: dict[str, Any] = {'preset_id': preset_clean}
    field_sources: dict[str, dict[str, Any]] = {}
    evidence_items: list[dict[str, Any]] = []

    regex_updates, regex_ev = _extract_layout_regex(window_text)
    if regex_updates:
        merged_raw = _deep_merge_dicts(merged_raw, regex_updates)
        evidence_items.extend(regex_ev)
        for ev in regex_ev:
            field_sources[ev['field_key']] = {
                'source': 'regex',
                'quote': ev['quote'],
                'quote_verified': True,
            }

    llm_used = False
    if client is not None and window_text.strip():
        llm_updates, llm_ev = _extract_layout_with_llm(client, window_text)
        if llm_updates:
            llm_used = True
            merged_raw = _deep_merge_dicts(merged_raw, llm_updates)
            evidence_items.extend(llm_ev)
            for ev in llm_ev:
                field_sources[ev['field_key']] = {
                    'source': 'tender_quote',
                    'quote': ev['quote'],
                    'quote_verified': True,
                }

    spec = normalize_doc_layout_spec(merged_raw, base_preset=preset_clean)
    if llm_used:
        extraction_mode = 'tender_llm'
    elif evidence_items:
        extraction_mode = 'tender_regex'
    else:
        extraction_mode = 'preset_fallback'

    return {
        'preset_id': spec['preset_id'],
        'extraction_mode': extraction_mode,
        'spec': spec,
        'field_sources': field_sources,
        'evidence_items': evidence_items,
        'matched_window_count': len(windows),
    }


def _deep_merge_dicts(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_dicts(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


# ── Stage B · OOXML 保护判定、主题字体剥离与无损重排核心 ───────────────────────


def _strip_theme_font_attrs(rFonts) -> None:
    for attr in _THEME_FONT_ATTRS:
        if attr in rFonts.attrib:
            del rFonts.attrib[attr]


def _set_rFonts_explicit(rPr, *, font_zh: str, font_en: str) -> None:
    rFonts = rPr.find(qn('w:rFonts'))
    if rFonts is None:
        rFonts = OxmlElement('w:rFonts')
        rPr.insert(0, rFonts)
    _strip_theme_font_attrs(rFonts)
    rFonts.set(qn('w:ascii'), font_en)
    rFonts.set(qn('w:hAnsi'), font_en)
    rFonts.set(qn('w:eastAsia'), font_zh)
    rFonts.set(qn('w:cs'), font_zh)


def _set_rPr_size_pt(rPr, size_pt: float) -> None:
    half_pts = str(int(round(float(size_pt) * 2)))
    for tag_name in ('w:sz', 'w:szCs'):
        el = rPr.find(qn(tag_name))
        if el is None:
            el = OxmlElement(tag_name)
            rPr.append(el)
        el.set(qn('w:val'), half_pts)


def _set_rPr_color_hex(rPr, hex6: str) -> None:
    clean_hex = _clean_hex_color(hex6, '000000')
    col = rPr.find(qn('w:color'))
    if col is None:
        col = OxmlElement('w:color')
        rPr.append(col)
    col.set(qn('w:val'), clean_hex)
    for attr in ('themeColor', 'themeShade', 'themeTint'):
        qname = qn(f'w:{attr}')
        if qname in col.attrib:
            del col.attrib[qname]


def _set_rPr_bold(rPr, bold: bool) -> None:
    for tag_name in ('w:b', 'w:bCs'):
        el = rPr.find(qn(tag_name))
        if bold:
            if el is None:
                el = OxmlElement(tag_name)
                rPr.append(el)
            if qn('w:val') in el.attrib:
                del el.attrib[qn('w:val')]
        else:
            if el is not None:
                rPr.remove(el)


def _format_single_run_element(
    r_el,
    *,
    font_zh: str,
    font_en: str,
    size_pt: Optional[float] = None,
    bold: Optional[bool] = None,
    color_hex: Optional[str] = None,
    strip_bold_italic: bool = False,
) -> None:
    rPr = r_el.find(qn('w:rPr'))
    if rPr is None:
        rPr = OxmlElement('w:rPr')
        r_el.insert(0, rPr)
    _set_rFonts_explicit(rPr, font_zh=font_zh, font_en=font_en)
    if size_pt is not None:
        _set_rPr_size_pt(rPr, size_pt)
    if bold is not None:
        _set_rPr_bold(rPr, bold)
    if color_hex is not None:
        _set_rPr_color_hex(rPr, color_hex)
    if strip_bold_italic:
        for tag in _BLIND_STRIP_RPR_TAGS:
            for el in list(rPr.findall(tag)):
                rPr.remove(el)


def _run_has_protected_child(r_el) -> bool:
    for tag in _PROTECTED_RUN_TAGS:
        if r_el.find('.//' + tag) is not None:
            return True
    return False


def _format_paragraph_runs_safe(
    p_el,
    *,
    font_zh: str,
    font_en: str,
    size_pt: Optional[float] = None,
    bold: Optional[bool] = None,
    color_hex: Optional[str] = None,
    strip_bold_italic: bool = False,
) -> int:
    """安全更新段落内非保护 Run 的字体/字号，严格跳过含绘图/域/公式及位于复杂域边界内的 Run。"""
    updated = 0
    fld_depth = 0
    for child in list(p_el):
        if child.tag in (_OMATH_TAG, _OMATH_PARA_TAG, qn('w:fldSimple')):
            continue
        if child.tag != qn('w:r'):
            continue
        has_begin = any(fc.get(qn('w:fldCharType')) == 'begin' for fc in child.iter(qn('w:fldChar')))
        has_end = any(fc.get(qn('w:fldCharType')) == 'end' for fc in child.iter(qn('w:fldChar')))
        if has_begin:
            fld_depth += 1
        in_field = (fld_depth > 0) or has_begin or has_end
        if has_end:
            fld_depth = max(0, fld_depth - 1)
        if in_field or _run_has_protected_child(child):
            continue
        _format_single_run_element(
            child,
            font_zh=font_zh,
            font_en=font_en,
            size_pt=size_pt,
            bold=bold,
            color_hex=color_hex,
            strip_bold_italic=strip_bold_italic,
        )
        updated += 1
    return updated


def _extract_rPr_size_pt(rPr) -> Optional[float]:
    if rPr is None:
        return None
    sz = rPr.find(qn('w:sz'))
    if sz is None:
        sz = rPr.find(qn('w:szCs'))
    if sz is None:
        return None
    try:
        val = float(sz.get(qn('w:val')) or 0) / 2.0
        return round(val, 2) if val > 0 else None
    except (ValueError, TypeError):
        return None


def _build_style_maps(
    doc: Document,
) -> tuple[dict[str, bool], dict[str, Optional[int]], dict[str, Optional[float]], Optional[float]]:
    """预解析 styles.xml 继承链：判定各样式是否携带 w:numPr、w:outlineLvl（0..3）与原继承字号 pt。"""
    styles_by_id: dict[str, Any] = {}
    for st in doc.styles:
        el = getattr(st, '_element', None)
        if el is None:
            continue
        sid = el.get(qn('w:styleId'))
        if sid:
            styles_by_id[sid] = el

    doc_default_pt: Optional[float] = None
    styles_el = getattr(doc.styles, 'element', None)
    if styles_el is not None:
        dd = styles_el.find(qn('w:docDefaults'))
        if dd is not None:
            rpr_def = dd.find(qn('w:rPrDefault'))
            if rpr_def is not None:
                doc_default_pt = _extract_rPr_size_pt(rpr_def.find(qn('w:rPr')))

    num_pr_cache: dict[str, bool] = {}
    outline_cache: dict[str, Optional[int]] = {}
    size_cache: dict[str, Optional[float]] = {}

    def _resolve_num_pr(sid: str, visiting: set[str]) -> bool:
        if sid in num_pr_cache:
            return num_pr_cache[sid]
        if sid in visiting or sid not in styles_by_id:
            return False
        visiting.add(sid)
        el = styles_by_id[sid]
        pPr = el.find(qn('w:pPr'))
        has_np = pPr is not None and pPr.find(qn('w:numPr')) is not None
        if not has_np:
            bo = el.find(qn('w:basedOn'))
            if bo is not None:
                parent_id = bo.get(qn('w:val')) or ''
                has_np = _resolve_num_pr(parent_id, visiting)
        num_pr_cache[sid] = has_np
        return has_np

    def _resolve_outline(sid: str, visiting: set[str]) -> Optional[int]:
        if sid in outline_cache:
            return outline_cache[sid]
        if sid in visiting or sid not in styles_by_id:
            return None
        visiting.add(sid)
        el = styles_by_id[sid]
        pPr = el.find(qn('w:pPr'))
        lvl_val: Optional[int] = None
        if pPr is not None:
            ol = pPr.find(qn('w:outlineLvl'))
            if ol is not None:
                try:
                    cand = int(str(ol.get(qn('w:val')) or '').strip())
                    if 0 <= cand <= 3:
                        lvl_val = cand
                except (ValueError, TypeError):
                    pass
        if lvl_val is None:
            bo = el.find(qn('w:basedOn'))
            if bo is not None:
                parent_id = bo.get(qn('w:val')) or ''
                lvl_val = _resolve_outline(parent_id, visiting)
        outline_cache[sid] = lvl_val
        return lvl_val

    def _resolve_size(sid: str, visiting: set[str]) -> Optional[float]:
        if sid in size_cache:
            return size_cache[sid]
        if sid in visiting or sid not in styles_by_id:
            return doc_default_pt
        visiting.add(sid)
        el = styles_by_id[sid]
        sz_pt = _extract_rPr_size_pt(el.find(qn('w:rPr')))
        if sz_pt is None:
            bo = el.find(qn('w:basedOn'))
            if bo is not None:
                parent_id = bo.get(qn('w:val')) or ''
                sz_pt = _resolve_size(parent_id, visiting)
            else:
                sz_pt = doc_default_pt
        size_cache[sid] = sz_pt
        return sz_pt

    for sid in styles_by_id:
        _resolve_num_pr(sid, set())
        _resolve_outline(sid, set())
        _resolve_size(sid, set())
    return num_pr_cache, outline_cache, size_cache, doc_default_pt


def _para_style_id(p_el) -> str:
    pPr = p_el.find(qn('w:pPr'))
    if pPr is None:
        return ''
    ps = pPr.find(qn('w:pStyle'))
    return str(ps.get(qn('w:val')) or '') if ps is not None else ''


def _para_has_num_pr(p_el, style_num_map: dict[str, bool]) -> bool:
    pPr = p_el.find(qn('w:pPr'))
    if pPr is not None and pPr.find(qn('w:numPr')) is not None:
        return True
    sid = _para_style_id(p_el)
    return bool(sid and style_num_map.get(sid))


def _para_has_hanging_indent(p_el) -> bool:
    pPr = p_el.find(qn('w:pPr'))
    if pPr is None:
        return False
    ind = pPr.find(qn('w:ind'))
    if ind is None:
        return False
    raw_h = ind.get(qn('w:hanging')) or ind.get(qn('w:hangingChars'))
    if raw_h is None:
        return False
    try:
        return float(raw_h) > 0
    except (ValueError, TypeError):
        return False


def _para_has_media(p_el) -> bool:
    for tag in (qn('w:drawing'), qn('w:pict'), qn('w:object'), _V_SHAPE_TAG, _V_IMAGEDATA_TAG):
        if p_el.find('.//' + tag) is not None:
            return True
    return False


def _para_has_bookmark(p_el) -> bool:
    return (
        p_el.find('.//' + qn('w:bookmarkStart')) is not None
        or p_el.find('.//' + qn('w:bookmarkEnd')) is not None
    )


def _para_has_field(p_el) -> bool:
    return (
        p_el.find('.//' + qn('w:fldChar')) is not None
        or p_el.find('.//' + qn('w:instrText')) is not None
        or p_el.find('.//' + qn('w:fldSimple')) is not None
    )


def _para_has_toc_field(p_el) -> bool:
    for instr in p_el.iter(qn('w:instrText')):
        if 'TOC' in str(instr.text or '').upper():
            return True
    for fs in p_el.iter(qn('w:fldSimple')):
        if 'TOC' in str(fs.get(qn('w:instr')) or '').upper():
            return True
    return False


def _doc_has_toc_field(doc: Document) -> bool:
    body = doc.element.body
    if body is None:
        return False
    for p_el in body.iter(qn('w:p')):
        if _para_has_toc_field(p_el):
            return True
    return False


def _get_explicit_para_text(p_el) -> str:
    return ''.join(t.text or '' for t in p_el.iter(qn('w:t')))


def _detect_cover_elements(doc: Document) -> tuple[set[Any], set[Any]]:
    """保守识别封面区（首分节特征或前 25 段大字/居中/封面签署表），防止误洗封面样式。"""
    body_el = doc.element.body
    if body_el is None:
        return set(), set()
    cover_paras: set[Any] = set()
    cover_tables: set[Any] = set()
    children = list(body_el)

    # 策略 1：多节文档优先识别首个 w:sectPr 之前是否构成独立封面节
    first_sect_idx: Optional[int] = None
    for idx, child in enumerate(children):
        if child.tag == qn('w:p'):
            pPr = child.find(qn('w:pPr'))
            if pPr is not None and pPr.find(qn('w:sectPr')) is not None:
                first_sect_idx = idx
                break
    if first_sect_idx is not None and len(doc.sections) > 1:
        pre_sect_children = children[:first_sect_idx + 1]
        p_cnt = sum(1 for el in pre_sect_children if el.tag == qn('w:p'))
        t_cnt = sum(1 for el in pre_sect_children if el.tag == qn('w:tbl'))
        all_txt = ' '.join(_get_explicit_para_text(el) for el in pre_sect_children if el.tag == qn('w:p'))
        looks_like_real_chapter = bool(re.search(r'第[一二三四五六七八九十]+章|^\s*\d+\.\d+\s+[\u4e00-\u9fff]{3,}', all_txt, re.MULTILINE))
        if p_cnt <= 35 and t_cnt <= 2 and not looks_like_real_chapter:
            for el in pre_sect_children:
                if el.tag == qn('w:p'):
                    cover_paras.add(el)
                elif el.tag == qn('w:tbl'):
                    cover_tables.add(el)
            return cover_paras, cover_tables

    # 策略 2：前 25 个元素内的大字/居中封面块或小封面信息表
    candidate_p: list[Any] = []
    candidate_t: list[Any] = []
    seen_cover_signal = False
    for child in children[:25]:
        if child.tag == qn('w:p'):
            txt = _get_explicit_para_text(child).strip()
            pPr = child.find(qn('w:pPr'))
            jc_el = pPr.find(qn('w:jc')) if pPr is not None else None
            is_center = jc_el is not None and str(jc_el.get(qn('w:val')) or '').lower() == 'center'
            has_big_sz = False
            for sz_el in child.iter(qn('w:sz')):
                try:
                    if int(str(sz_el.get(qn('w:val')) or 0)) >= 30:  # >= 15pt
                        has_big_sz = True
                        break
                except (ValueError, TypeError):
                    pass
            has_page_br = any(str(br.get(qn('w:type')) or '').lower() == 'page' for br in child.iter(qn('w:br')))
            if len(txt) >= 65 and not is_center and not has_big_sz:
                break
            if re.match(r'^第[一二三四五六七八九十]+章', txt) and seen_cover_signal:
                break
            if is_center or has_big_sz or _COVER_KEYWORD_RE.search(txt):
                seen_cover_signal = True
                candidate_p.append(child)
            elif not txt and seen_cover_signal:
                candidate_p.append(child)
            if has_page_br and seen_cover_signal:
                break
        elif child.tag == qn('w:tbl'):
            rows = child.findall(qn('w:tr'))
            if len(rows) <= 8:
                t_txt = ''.join(t.text or '' for t in child.iter(qn('w:t')))
                if _COVER_KEYWORD_RE.search(t_txt):
                    seen_cover_signal = True
                    candidate_t.append(child)
                    continue
            break

    if seen_cover_signal:
        cover_paras.update(candidate_p)
        cover_tables.update(candidate_t)
    return cover_paras, cover_tables


def _classify_heading_level(
    para,
    *,
    is_cover: bool,
    has_num_pr: bool,
    has_media: bool,
    style_outline_map: dict[str, Optional[int]],
) -> Optional[str]:
    """两级保守标题识别（严禁把单级 `1.` / `（1）` 或长句误升为标题）。"""
    p_el = para._p
    st_name = str(getattr(getattr(para, 'style', None), 'name', '') or '').strip().lower()
    sid = _para_style_id(p_el).strip().lower()

    tier1_map = {
        'heading 1': 'h1', 'heading1': 'h1', '标题 1': 'h1', '标题1': 'h1',
        'heading 2': 'h2', 'heading2': 'h2', '标题 2': 'h2', '标题2': 'h2',
        'heading 3': 'h3', 'heading3': 'h3', '标题 3': 'h3', '标题3': 'h3',
        'heading 4': 'h4', 'heading4': 'h4', '标题 4': 'h4', '标题4': 'h4',
    }
    for key in (st_name, sid):
        if key in tier1_map:
            return tier1_map[key]

    pPr = p_el.find(qn('w:pPr'))
    if pPr is not None:
        ol = pPr.find(qn('w:outlineLvl'))
        if ol is not None:
            try:
                v = int(str(ol.get(qn('w:val')) or '').strip())
                if 0 <= v <= 3:
                    return f"h{v + 1}"
            except (ValueError, TypeError):
                pass
    raw_sid = _para_style_id(p_el)
    if raw_sid and raw_sid in style_outline_map and style_outline_map[raw_sid] is not None:
        return f"h{int(style_outline_map[raw_sid]) + 1}"

    # 二级保守兜底：仅对非封面、非表格、无 w:numPr、无图、<= 45 字且无句末标点的独立段生效
    if is_cover or has_num_pr or has_media:
        return None
    txt = (para.text or '').strip()
    if not txt or len(txt) > 45:
        return None
    if txt[-1] in _SENTENCE_END_PUNCT:
        return None
    if txt.startswith('[待人工') or _TOC_LEADER_RE.search(txt):
        return None
    if _TIER2_H1_RE.match(txt):
        return 'h1'
    if _TIER2_FORBIDDEN_PREFIX_RE.match(txt):
        return None
    if _TIER2_H4_RE.match(txt):
        return 'h4'
    if _TIER2_H3_RE.match(txt):
        return 'h3'
    if _TIER2_H2_RE.match(txt):
        return 'h2'
    return None


def _get_effective_run_size_pt(
    r_el,
    p_el,
    style_size_map: dict[str, Optional[float]],
    doc_default_pt: Optional[float],
) -> Optional[float]:
    direct_pt = _extract_rPr_size_pt(r_el.find(qn('w:rPr')))
    if direct_pt is not None:
        return direct_pt
    sid = _para_style_id(p_el)
    if sid and sid in style_size_map:
        return style_size_map[sid]
    return doc_default_pt


def _set_paragraph_spacing_and_indent(
    p_el,
    *,
    line_spacing: Optional[float] = None,
    space_before_pt: Optional[float] = None,
    space_after_pt: Optional[float] = None,
    first_line_indent_chars: Optional[float] = None,
    keep_next: Optional[bool] = None,
    outline_lvl: Optional[int] = None,
) -> None:
    pPr = p_el.find(qn('w:pPr'))
    if pPr is None:
        pPr = OxmlElement('w:pPr')
        p_el.insert(0, pPr)

    if line_spacing is not None or space_before_pt is not None or space_after_pt is not None:
        sp = pPr.find(qn('w:spacing'))
        if sp is None:
            sp = OxmlElement('w:spacing')
            pPr.append(sp)
        if line_spacing is not None:
            sp.set(qn('w:line'), str(int(round(line_spacing * 240))))
            sp.set(qn('w:lineRule'), 'auto')
        if space_before_pt is not None:
            sp.set(qn('w:before'), str(int(round(space_before_pt * 20))))
        if space_after_pt is not None:
            sp.set(qn('w:after'), str(int(round(space_after_pt * 20))))

    if first_line_indent_chars is not None:
        ind = pPr.find(qn('w:ind'))
        if ind is None:
            ind = OxmlElement('w:ind')
            pPr.append(ind)
        chars_hundreds = int(round(first_line_indent_chars * 100))
        if chars_hundreds > 0:
            ind.set(qn('w:firstLineChars'), str(chars_hundreds))
            if qn('w:firstLine') in ind.attrib:
                del ind.attrib[qn('w:firstLine')]
        else:
            for attr in (qn('w:firstLineChars'), qn('w:firstLine')):
                if attr in ind.attrib:
                    del ind.attrib[attr]

    if keep_next is True:
        if pPr.find(qn('w:keepNext')) is None:
            pPr.append(OxmlElement('w:keepNext'))

    if outline_lvl is not None and pPr.find(qn('w:outlineLvl')) is None:
        ol = OxmlElement('w:outlineLvl')
        ol.set(qn('w:val'), str(outline_lvl))
        pPr.append(ol)


def _update_document_styles(doc: Document, spec: dict[str, Any]) -> None:
    """更新 Normal 与 Heading 1~4 样式（同步清除 Theme 字体属性并仅改字体/字号/颜色）。"""
    body_cfg = spec['body']
    blind = bool(spec['protection']['blind_mode_strip'])

    def _apply_style(st_names: tuple[str, ...], *, font_zh: str, font_en: str, size_pt: float, bold: Optional[bool], color_hex: Optional[str]) -> None:
        for st in doc.styles:
            name_low = str(getattr(st, 'name', '') or '').strip().lower()
            el = getattr(st, '_element', None)
            sid_low = str(el.get(qn('w:styleId')) or '').strip().lower() if el is not None else ''
            if name_low not in st_names and sid_low not in st_names:
                continue
            if el is None:
                continue
            rPr = el.find(qn('w:rPr'))
            if rPr is None:
                rPr = OxmlElement('w:rPr')
                el.append(rPr)
            _set_rFonts_explicit(rPr, font_zh=font_zh, font_en=font_en)
            _set_rPr_size_pt(rPr, size_pt)
            if bold is not None:
                _set_rPr_bold(rPr, bold)
            if color_hex is not None:
                _set_rPr_color_hex(rPr, color_hex)

    _apply_style(
        ('normal', '正文'),
        font_zh=body_cfg['font_zh'],
        font_en=body_cfg['font_en'],
        size_pt=body_cfg['size_pt'],
        bold=None,
        color_hex='000000' if blind else None,
    )

    headings_cfg = spec['headings']
    lvl_aliases = {
        'h1': ('heading 1', 'heading1', '标题 1', '标题1'),
        'h2': ('heading 2', 'heading2', '标题 2', '标题2'),
        'h3': ('heading 3', 'heading3', '标题 3', '标题3'),
        'h4': ('heading 4', 'heading4', '标题 4', '标题4'),
    }
    for lvl, names in lvl_aliases.items():
        h_cfg = headings_cfg[lvl]
        _apply_style(
            names,
            font_zh=h_cfg['font_zh'],
            font_en=body_cfg['font_en'],
            size_pt=h_cfg['size_pt'],
            bold=False if blind else bool(h_cfg['bold']),
            color_hex='000000' if blind else h_cfg['color_hex'],
        )


def _apply_blind_ooxml_strip(doc: Document) -> None:
    """E53 暗标无损素颜剥离：严禁删改正文文字、图片或已有 TOC，仅清底纹/高亮/粗斜体及非黑颜色。"""
    roots = [doc.element.body, doc.styles.element]
    for root in roots:
        if root is None:
            continue
        for shd in list(root.iter(qn('w:shd'))):
            parent = shd.getparent()
            if parent is not None:
                parent.remove(shd)
        for tag in _BLIND_STRIP_RPR_TAGS:
            for el in list(root.iter(tag)):
                parent = el.getparent()
                if parent is not None:
                    parent.remove(el)
        for col in list(root.iter(qn('w:color'))):
            col.set(qn('w:val'), '000000')
            for attr in ('themeColor', 'themeShade', 'themeTint'):
                qname = qn(f'w:{attr}')
                if qname in col.attrib:
                    del col.attrib[qname]


def _clear_section_headers_footers(sec) -> int:
    cleared = 0
    for attr in (
        'header',
        'footer',
        'first_page_header',
        'first_page_footer',
        'even_page_header',
        'even_page_footer',
    ):
        hf = getattr(sec, attr, None)
        if hf is None:
            continue
        for p in list(getattr(hf, 'paragraphs', None) or []):
            p.text = ''
            cleared += 1
        seen_tc: set[Any] = set()
        for tbl in getattr(hf, 'tables', None) or []:
            for row in tbl.rows:
                for cell in row.cells:
                    if cell._tc in seen_tc:
                        continue
                    seen_tc.add(cell._tc)
                    for p in list(cell.paragraphs):
                        p.text = ''
                        cleared += 1
    return cleared


def _append_page_number_field(para, *, font_zh: str, font_en: str) -> None:
    for prefix, instr_txt, suffix in (('第 ', ' PAGE ', ' 页'), (' / 共 ', ' NUMPAGES ', ' 页')):
        r_pre = para.add_run(prefix)
        _format_single_run_element(r_pre._r, font_zh=font_zh, font_en=font_en, size_pt=9.0, color_hex='475569')

        r_b = para.add_run()
        fb = OxmlElement('w:fldChar')
        fb.set(qn('w:fldCharType'), 'begin')
        r_b._r.append(fb)

        r_i = para.add_run()
        ins = OxmlElement('w:instrText')
        ins.set(qn('xml:space'), 'preserve')
        ins.text = instr_txt
        r_i._r.append(ins)

        r_s = para.add_run()
        fs = OxmlElement('w:fldChar')
        fs.set(qn('w:fldCharType'), 'separate')
        r_s._r.append(fs)

        r_v = para.add_run('1')
        _format_single_run_element(r_v._r, font_zh=font_zh, font_en=font_en, size_pt=9.0, color_hex='475569')

        r_e = para.add_run()
        fe = OxmlElement('w:fldChar')
        fe.set(qn('w:fldCharType'), 'end')
        r_e._r.append(fe)

        r_suf = para.add_run(suffix)
        _format_single_run_element(r_suf._r, font_zh=font_zh, font_en=font_en, size_pt=9.0, color_hex='475569')


def _apply_sections_and_headers_footers(
    doc: Document,
    spec: dict[str, Any],
    *,
    has_cover_first_sec: bool,
) -> tuple[int, int, int, list[dict[str, str]]]:
    margins = spec['margins_mm']
    hf_cfg = spec['header_footer']
    blind = bool(spec['protection']['blind_mode_strip'])
    protect_landscape = bool(spec['protection']['protect_landscape_sections'])
    body_font = spec['body']['font_zh']
    body_en = spec['body']['font_en']

    sec_updated = 0
    landscape_protected = 0
    hf_updated = 0
    samples: list[dict[str, str]] = []

    for s_idx, sec in enumerate(doc.sections):
        w_val = int(sec.page_width or 0)
        h_val = int(sec.page_height or 0)
        is_landscape = (sec.orientation == WD_ORIENT.LANDSCAPE) or (w_val > 0 and h_val > 0 and w_val > h_val)
        if is_landscape and protect_landscape:
            landscape_protected += 1
            if len(samples) < 12:
                samples.append({
                    'kind': 'landscape_section',
                    'summary': f"第 {s_idx + 1} 节为横向版面，已完整保留纸张方向与页边距",
                })
        elif not (has_cover_first_sec and s_idx == 0 and len(doc.sections) > 1):
            sec.orientation = WD_ORIENT.PORTRAIT
            sec.page_width = Mm(210.0)
            sec.page_height = Mm(297.0)
            sec.top_margin = Mm(margins['top'])
            sec.bottom_margin = Mm(margins['bottom'])
            sec.left_margin = Mm(margins['left'])
            sec.right_margin = Mm(margins['right'])
            sec_updated += 1

        if blind:
            sec.different_first_page_header_footer = False
            if _clear_section_headers_footers(sec) > 0:
                hf_updated += 1
        elif hf_cfg['apply_header_footer']:
            sec.different_first_page_header_footer = bool(hf_cfg['different_first_page'])
            if hf_cfg['header_text']:
                hdr = sec.header.paragraphs[0] if sec.header.paragraphs else sec.header.add_paragraph()
                hdr.text = ''
                hdr.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                r_hdr = hdr.add_run(hf_cfg['header_text'])
                _format_single_run_element(r_hdr._r, font_zh=body_font, font_en=body_en, size_pt=9.0, color_hex='475569')
                hf_updated += 1
            if hf_cfg['show_page_number']:
                ftr = sec.footer.paragraphs[0] if sec.footer.paragraphs else sec.footer.add_paragraph()
                if not _para_has_field(ftr._p):
                    ftr.text = ''
                    ftr.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    _append_page_number_field(ftr, font_zh=body_font, font_en=body_en)
                    hf_updated += 1

    return sec_updated, landscape_protected, hf_updated, samples


def _insert_toc_block_after_cover(
    doc: Document,
    spec: dict[str, Any],
    cover_paras: set[Any],
    cover_tables: set[Any],
) -> set[int]:
    """仅当文档尚无 TOC 域、非暗标模式且显式启用 insert_toc_if_missing 时插入 TOC，并返回新增顶层下标集合。"""
    body_el = doc.element.body
    if body_el is None:
        return set()

    h1_cfg = spec['headings']['h1']
    body_cfg = spec['body']
    toc_ps: list[Any] = []

    p_title = doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _set_paragraph_spacing_and_indent(
        p_title._p, line_spacing=1.35, space_before_pt=6.0, space_after_pt=8.0, first_line_indent_chars=0.0,
    )
    r_title = p_title.add_run('目  录')
    _format_single_run_element(
        r_title._r,
        font_zh=h1_cfg['font_zh'],
        font_en=body_cfg['font_en'],
        size_pt=h1_cfg['size_pt'],
        bold=bool(h1_cfg['bold']),
        color_hex=h1_cfg['color_hex'],
    )
    toc_ps.append(p_title._p)

    p_toc = doc.add_paragraph()
    r_b = p_toc.add_run()
    fb = OxmlElement('w:fldChar')
    fb.set(qn('w:fldCharType'), 'begin')
    r_b._r.append(fb)
    r_i = p_toc.add_run()
    ins = OxmlElement('w:instrText')
    ins.set(qn('xml:space'), 'preserve')
    ins.text = ' TOC \\o "1-3" \\h \\z \\u '
    r_i._r.append(ins)
    r_s = p_toc.add_run()
    fs = OxmlElement('w:fldChar')
    fs.set(qn('w:fldCharType'), 'separate')
    r_s._r.append(fs)
    r_hint = p_toc.add_run('[打开 Word 按 Ctrl+A 后按 F9 自动更新目录页码]')
    _format_single_run_element(r_hint._r, font_zh=body_cfg['font_zh'], font_en=body_cfg['font_en'], size_pt=10.0, color_hex='64748B')
    r_e = p_toc.add_run()
    fe = OxmlElement('w:fldChar')
    fe.set(qn('w:fldCharType'), 'end')
    r_e._r.append(fe)
    toc_ps.append(p_toc._p)

    p_brk = doc.add_paragraph()
    r_brk = p_brk.add_run()
    br = OxmlElement('w:br')
    br.set(qn('w:type'), 'page')
    r_brk._r.append(br)
    toc_ps.append(p_brk._p)

    # 定位封面最后一个元素的后继位置（从 body 末尾移过去）
    children = list(body_el)
    insert_before_el: Any = None
    last_cover_idx = -1
    for idx, ch in enumerate(children):
        if ch in cover_paras or ch in cover_tables:
            last_cover_idx = idx
    if last_cover_idx >= 0:
        for cand in children[last_cover_idx + 1:]:
            if cand not in toc_ps and cand.tag != qn('w:sectPr'):
                insert_before_el = cand
                break
    else:
        for cand in children:
            if cand not in toc_ps and cand.tag != qn('w:sectPr'):
                insert_before_el = cand
                break

    if insert_before_el is not None:
        for tp in toc_ps:
            insert_before_el.addprevious(tp)

    final_children = list(body_el)
    return {final_children.index(tp) for tp in toc_ps if tp in final_children}


def _ensure_docx_update_fields(doc: Document) -> None:
    settings_el = doc.settings.element
    upd = settings_el.find(qn('w:updateFields'))
    if upd is None:
        upd = OxmlElement('w:updateFields')
        settings_el.append(upd)
    upd.set(qn('w:val'), 'true')


def _collect_doc_integrity_fingerprint(
    doc: Document,
    *,
    exclude_body_indices: Optional[set[int]] = None,
) -> dict[str, Any]:
    """采集严格自洽的守恒指纹：正文文本仅统计原有正文段落+cell._tc去重单元格（不含页眉页脚与本次新插TOC）。"""
    body_el = doc.element.body
    skip_idxs = exclude_body_indices or set()
    text_parts: list[str] = []
    tbl_count = 0
    unique_tc_count = 0
    seen_tc: set[Any] = set()

    def _walk_table(tbl_el) -> None:
        nonlocal tbl_count, unique_tc_count
        tbl_count += 1
        for tr in tbl_el.findall(qn('w:tr')):
            for tc in tr.findall(qn('w:tc')):
                if tc in seen_tc:
                    continue
                seen_tc.add(tc)
                unique_tc_count += 1
                for ch in list(tc):
                    if ch.tag == qn('w:p'):
                        t = _get_explicit_para_text(ch).strip()
                        if t:
                            text_parts.append(t)
                    elif ch.tag == qn('w:tbl'):
                        _walk_table(ch)

    if body_el is not None:
        for idx, ch in enumerate(list(body_el)):
            if idx in skip_idxs:
                continue
            if ch.tag == qn('w:p'):
                t = _get_explicit_para_text(ch).strip()
                if t:
                    text_parts.append(t)
            elif ch.tag == qn('w:tbl'):
                _walk_table(ch)

    joined_norm = normalize_zh('\n'.join(text_parts))
    text_sha = hashlib.sha256(joined_norm.encode('utf-8')).hexdigest()

    img_count = 0
    num_pr_count = 0
    bm_count = 0
    field_count = 0
    if body_el is not None:
        for tag in (qn('w:drawing'), qn('w:pict'), qn('w:object')):
            img_count += len(list(body_el.iter(tag)))
        num_pr_count = len(list(body_el.iter(qn('w:numPr'))))
        bm_count = len(list(body_el.iter(qn('w:bookmarkStart'))))
        for idx, ch in enumerate(list(body_el)):
            if idx in skip_idxs:
                continue
            field_count += len(list(ch.iter(qn('w:instrText')))) + len(list(ch.iter(qn('w:fldSimple'))))

    return {
        'text_chars': len(joined_norm),
        'text_sha256': text_sha,
        'image_count': img_count,
        'table_count': tbl_count,
        'unique_tc_count': unique_tc_count,
        'num_pr_count': num_pr_count,
        'bookmark_count': bm_count,
        'field_count': field_count,
    }


def _collect_table_p_elements(doc: Document) -> set[Any]:
    body_el = doc.element.body
    out: set[Any] = set()
    if body_el is None:
        return out
    for tbl_el in body_el.iter(qn('w:tbl')):
        for p_el in tbl_el.iter(qn('w:p')):
            out.add(p_el)
    return out


def _format_tables(
    doc: Document,
    spec: dict[str, Any],
    *,
    cover_tables: set[Any],
    style_num_map: dict[str, bool],
    style_size_map: dict[str, Optional[float]],
    doc_default_pt: Optional[float],
) -> dict[str, int]:
    """严格按 cell._tc 本体去重重排业务表格（保持小字号不撑大，注入 tblHeader 与 cantSplit，并统计表内保护段）。"""
    tbl_cfg = spec['table']
    body_cfg = spec['body']
    blind = bool(spec['protection']['blind_mode_strip'])
    protect_num_pr = bool(spec['protection']['protect_list_numbering'])
    protect_media = bool(spec['protection']['protect_media_paragraphs'])
    protect_fields = bool(spec['protection']['protect_fields_and_bookmarks'])

    header_repeated = 0
    rows_cant_split = 0
    runs_formatted = 0
    smaller_kept = 0
    tbl_media = 0
    tbl_num_pr = 0
    tbl_bookmark = 0
    tbl_field = 0

    seen_tbl: set[Any] = set()
    seen_tc: set[Any] = set()

    def _walk(tbl) -> None:
        nonlocal header_repeated, rows_cant_split, runs_formatted, smaller_kept
        nonlocal tbl_media, tbl_num_pr, tbl_bookmark, tbl_field
        t_el = tbl._tbl
        if t_el in seen_tbl:
            return
        seen_tbl.add(t_el)
        if t_el in cover_tables:
            return

        row_count = len(tbl.rows)
        col_count = len(tbl.columns) if tbl.rows else 0
        if row_count >= 2 and col_count >= 2 and tbl_cfg['repeat_header_row']:
            first_row_tcs: list[Any] = []
            seen_first: set[Any] = set()
            for c in tbl.rows[0].cells:
                if c._tc not in seen_first:
                    seen_first.add(c._tc)
                    first_row_tcs.append(c)
            avg_len = (
                sum(len((c.text or '').strip()) for c in first_row_tcs) / max(1, len(first_row_tcs))
            )
            if avg_len <= 40.0:
                trPr0 = tbl.rows[0]._tr.get_or_add_trPr()
                if trPr0.find(qn('w:tblHeader')) is None:
                    trPr0.append(OxmlElement('w:tblHeader'))
                    header_repeated += 1

        for row in tbl.rows:
            row_tcs: list[Any] = []
            seen_r_tc: set[Any] = set()
            for cell in row.cells:
                if cell._tc not in seen_r_tc:
                    seen_r_tc.add(cell._tc)
                    row_tcs.append(cell)

            if tbl_cfg['prevent_row_split']:
                row_chars = sum(len((c.text or '').strip()) for c in row_tcs)
                if row_chars <= 800:
                    trPr = row._tr.get_or_add_trPr()
                    if trPr.find(qn('w:cantSplit')) is None:
                        trPr.append(OxmlElement('w:cantSplit'))
                        rows_cant_split += 1

            for cell in row_tcs:
                if cell._tc in seen_tc:
                    continue
                seen_tc.add(cell._tc)
                for p in cell.paragraphs:
                    p_el = p._p
                    raw_media = _para_has_media(p_el)
                    raw_np = _para_has_num_pr(p_el, style_num_map)
                    has_media = protect_media and raw_media
                    has_np = protect_num_pr and (raw_np or _para_has_hanging_indent(p_el))
                    if raw_media and protect_media:
                        tbl_media += 1
                    if raw_np and protect_num_pr:
                        tbl_num_pr += 1
                    if protect_fields and _para_has_bookmark(p_el):
                        tbl_bookmark += 1
                    if protect_fields and _para_has_field(p_el):
                        tbl_field += 1
                    if not has_media and not has_np:
                        _set_paragraph_spacing_and_indent(
                            p_el,
                            line_spacing=1.15,
                            space_before_pt=1.0,
                            space_after_pt=1.0,
                            first_line_indent_chars=0.0,
                        )
                    if has_media:
                        continue
                    fld_depth = 0
                    for child in list(p_el):
                        if child.tag in (_OMATH_TAG, _OMATH_PARA_TAG, qn('w:fldSimple')):
                            continue
                        if child.tag != qn('w:r'):
                            continue
                        has_b = any(fc.get(qn('w:fldCharType')) == 'begin' for fc in child.iter(qn('w:fldChar')))
                        has_e = any(fc.get(qn('w:fldCharType')) == 'end' for fc in child.iter(qn('w:fldChar')))
                        if has_b:
                            fld_depth += 1
                        in_fld = (fld_depth > 0) or has_b or has_e
                        if has_e:
                            fld_depth = max(0, fld_depth - 1)
                        if in_fld or _run_has_protected_child(child):
                            continue
                        target_sz: Optional[float] = tbl_cfg['size_pt'] if tbl_cfg['separate_font_size'] else body_cfg['size_pt']
                        if tbl_cfg['separate_font_size'] and tbl_cfg['preserve_existing_smaller_font']:
                            orig_pt = _get_effective_run_size_pt(child, p_el, style_size_map, doc_default_pt)
                            if orig_pt is not None and orig_pt <= float(tbl_cfg['size_pt']) + 0.01:
                                target_sz = orig_pt
                                smaller_kept += 1
                        _format_single_run_element(
                            child,
                            font_zh=tbl_cfg['font_zh'],
                            font_en=body_cfg['font_en'],
                            size_pt=target_sz,
                            color_hex='000000' if blind else None,
                            strip_bold_italic=blind,
                        )
                        runs_formatted += 1
                for nested in cell.tables:
                    _walk(nested)

    for top_tbl in doc.tables:
        _walk(top_tbl)
    return {
        'header_repeated': header_repeated,
        'rows_cant_split': rows_cant_split,
        'runs_formatted': runs_formatted,
        'smaller_kept': smaller_kept,
        'media_paragraphs': tbl_media,
        'num_pr_paragraphs': tbl_num_pr,
        'bookmark_paragraphs': tbl_bookmark,
        'field_paragraphs': tbl_field,
    }


def reformat_docx_document(
    input_docx_path: str | Path,
    output_docx_path: str | Path,
    spec: Optional[dict[str, Any]] = None,
    *,
    base_preset: str = 'gov_standard',
) -> dict[str, Any]:
    """阶段 B：确定性 OOXML 全书无损重排（原件逐字节不动 + 原子写盘 + 守恒与保护审计报告）。"""
    t0 = time.monotonic()
    in_p = Path(input_docx_path)
    if not in_p.is_file():
        raise FileNotFoundError(f"待排版投标文件不存在：{input_docx_path}")
    if in_p.suffix.lower() != '.docx':
        raise ValueError(f"仅支持重排 .docx 文档，不支持：{in_p.suffix}")

    clean_spec = normalize_doc_layout_spec(spec, base_preset=base_preset)
    prot = clean_spec['protection']
    body_cfg = clean_spec['body']
    headings_cfg = clean_spec['headings']
    blind = bool(prot['blind_mode_strip'])

    doc = Document(str(in_p))
    pre_digest = _collect_doc_integrity_fingerprint(doc)
    existing_toc = _doc_has_toc_field(doc)

    cover_paras: set[Any] = set()
    cover_tables: set[Any] = set()
    if prot['protect_cover_zone']:
        cover_paras, cover_tables = _detect_cover_elements(doc)

    style_num_map, style_outline_map, style_size_map, doc_default_pt = _build_style_maps(doc)
    table_p_elements = _collect_table_p_elements(doc)

    # 先判定 Section 0 是否完整属于封面节
    has_cover_first_sec = False
    if cover_paras and len(doc.sections) > 1 and doc.element.body is not None:
        children = list(doc.element.body)
        for ch in children:
            if ch.tag == qn('w:p'):
                pPr = ch.find(qn('w:pPr'))
                if ch in cover_paras and pPr is not None and pPr.find(qn('w:sectPr')) is not None:
                    has_cover_first_sec = True
                    break

    _update_document_styles(doc, clean_spec)
    sec_updated, landscape_protected, hf_updated, samples = _apply_sections_and_headers_footers(
        doc, clean_spec, has_cover_first_sec=has_cover_first_sec,
    )

    headings_styled = 0
    body_paras_styled = 0
    media_protected = 0
    num_pr_protected = 0
    bookmark_protected = 0
    field_protected = 0

    for idx_p, para in enumerate(doc.paragraphs):
        p_el = para._p
        if p_el in table_p_elements:
            continue

        is_cover = p_el in cover_paras
        has_media = _para_has_media(p_el)
        has_num_pr = _para_has_num_pr(p_el, style_num_map)
        has_hang = _para_has_hanging_indent(p_el)
        has_bm = _para_has_bookmark(p_el)
        has_fld = _para_has_field(p_el)

        if has_bm and prot['protect_fields_and_bookmarks']:
            bookmark_protected += 1
        if has_fld and prot['protect_fields_and_bookmarks']:
            field_protected += 1
        if has_num_pr and prot['protect_list_numbering']:
            num_pr_protected += 1
        if has_media and prot['protect_media_paragraphs']:
            media_protected += 1

        if is_cover:
            if len(samples) < 12 and (para.text or '').strip():
                samples.append({'kind': 'cover_paragraph', 'summary': f"保护封面段：{(para.text or '').strip()[:36]}"})
            continue

        if has_media and prot['protect_media_paragraphs']:
            if len(samples) < 12:
                samples.append({'kind': 'media_paragraph', 'summary': f"第 {idx_p + 1} 段含图片/扫描件，跳过缩进与行距压缩"})
            continue

        h_lvl = _classify_heading_level(
            para,
            is_cover=is_cover,
            has_num_pr=has_num_pr,
            has_media=has_media,
            style_outline_map=style_outline_map,
        )
        if h_lvl is not None:
            h_cfg = headings_cfg[h_lvl]
            ol_num = int(h_lvl[1]) - 1
            _format_paragraph_runs_safe(
                p_el,
                font_zh=h_cfg['font_zh'],
                font_en=body_cfg['font_en'],
                size_pt=h_cfg['size_pt'],
                bold=False if blind else bool(h_cfg['bold']),
                color_hex='000000' if blind else h_cfg['color_hex'],
                strip_bold_italic=blind,
            )
            _set_paragraph_spacing_and_indent(
                p_el,
                line_spacing=1.25,
                space_before_pt=h_cfg['space_before_pt'],
                space_after_pt=h_cfg['space_after_pt'],
                first_line_indent_chars=None if (has_num_pr or has_hang) else 0.0,
                keep_next=True,
                outline_lvl=ol_num,
            )
            headings_styled += 1
            continue

        # 正文段落重排（对 w:numPr / 悬挂缩进段落禁止注入 firstLineChars，也跳过无文本纯换行空段）
        txt_clean = (para.text or '').strip()
        if not txt_clean:
            continue
        _format_paragraph_runs_safe(
            p_el,
            font_zh=body_cfg['font_zh'],
            font_en=body_cfg['font_en'],
            size_pt=body_cfg['size_pt'],
            color_hex='000000' if blind else None,
            strip_bold_italic=blind,
        )
        pPr = p_el.find(qn('w:pPr'))
        jc_el = pPr.find(qn('w:jc')) if pPr is not None else None
        is_centered = jc_el is not None and str(jc_el.get(qn('w:val')) or '').lower() == 'center'
        indent_val: Optional[float]
        if (has_num_pr or has_hang) and prot['protect_list_numbering']:
            indent_val = None
        elif is_centered and len(txt_clean) <= 40:
            indent_val = None
        else:
            indent_val = body_cfg['first_line_indent_chars']

        _set_paragraph_spacing_and_indent(
            p_el,
            line_spacing=body_cfg['line_spacing'],
            space_before_pt=body_cfg['space_before_pt'],
            space_after_pt=body_cfg['space_after_pt'],
            first_line_indent_chars=indent_val,
        )
        body_paras_styled += 1

    tbl_stats = _format_tables(
        doc,
        clean_spec,
        cover_tables=cover_tables,
        style_num_map=style_num_map,
        style_size_map=style_size_map,
        doc_default_pt=doc_default_pt,
    )
    tbl_hdr_cnt = tbl_stats['header_repeated']
    tbl_split_cnt = tbl_stats['rows_cant_split']
    tbl_runs_cnt = tbl_stats['runs_formatted']
    smaller_kept = tbl_stats['smaller_kept']
    media_protected += tbl_stats['media_paragraphs']
    num_pr_protected += tbl_stats['num_pr_paragraphs']
    bookmark_protected += tbl_stats['bookmark_paragraphs']
    field_protected += tbl_stats['field_paragraphs']

    inserted_toc_indices: set[int] = set()
    toc_inserted = 0
    if clean_spec['insert_toc_if_missing'] and not blind and not existing_toc:
        inserted_toc_indices = _insert_toc_block_after_cover(doc, clean_spec, cover_paras, cover_tables)
        if inserted_toc_indices:
            toc_inserted = 1

    if blind:
        _apply_blind_ooxml_strip(doc)

    _ensure_docx_update_fields(doc)

    out_p = Path(output_docx_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = out_p.parent / f".{out_p.stem}.{uuid.uuid4().hex[:8]}.docx.tmp"
    try:
        doc.save(str(tmp_p))
        os.replace(str(tmp_p), str(out_p))
    finally:
        tmp_p.unlink(missing_ok=True)

    # 重开落盘文件校验：确认可无错读取 + 守恒对比
    doc_post = Document(str(out_p))
    post_digest = _collect_doc_integrity_fingerprint(doc_post, exclude_body_indices=inserted_toc_indices)

    added_page_fields = 0
    if not blind and clean_spec['header_footer']['apply_header_footer'] and clean_spec['header_footer']['show_page_number']:
        added_page_fields = hf_updated
    fields_strict_ok = (
        post_digest['field_count'] >= pre_digest['field_count']
        if (toc_inserted > 0 or added_page_fields > 0)
        else post_digest['field_count'] == pre_digest['field_count']
    )
    integrity_passed = (
        pre_digest['text_chars'] == post_digest['text_chars']
        and pre_digest['text_sha256'] == post_digest['text_sha256']
        and pre_digest['image_count'] == post_digest['image_count']
        and pre_digest['table_count'] == post_digest['table_count']
        and pre_digest['unique_tc_count'] == post_digest['unique_tc_count']
        and pre_digest['num_pr_count'] == post_digest['num_pr_count']
        and post_digest['bookmark_count'] >= pre_digest['bookmark_count']
        and fields_strict_ok
    )

    warnings: list[str] = []
    if blind:
        if post_digest['image_count'] > 0:
            warnings.append(
                f"当前文档正文保留有 {post_digest['image_count']} 处内嵌图片；暗标无损重排严禁删除正文原图，若招标禁止暗标出现任何图片请人工核对删减。"
            )
        if existing_toc:
            warnings.append(
                "当前文档原本已包含自动目录（TOC），暗标重排遵循无损红线未删改已有内容；若招标严禁暗标附带目录请人工复核删除。"
            )
    if not integrity_passed:
        warnings.append('检测到重排前后文本或结构指纹存在差异，请下载前核对原件与副本差异。')

    elapsed_ms = max(1, int(round((time.monotonic() - t0) * 1000)))
    return {
        'output_path': str(out_p),
        'elapsed_ms': elapsed_ms,
        'integrity_check': {
            'passed': bool(integrity_passed),
            'pre_text_chars': pre_digest['text_chars'],
            'post_text_chars': post_digest['text_chars'],
            'pre_text_sha256': pre_digest['text_sha256'],
            'post_text_sha256': post_digest['text_sha256'],
            'pre_image_count': pre_digest['image_count'],
            'post_image_count': post_digest['image_count'],
            'pre_table_count': pre_digest['table_count'],
            'post_table_count': post_digest['table_count'],
            'pre_unique_tc_count': pre_digest['unique_tc_count'],
            'post_unique_tc_count': post_digest['unique_tc_count'],
            'pre_num_pr_count': pre_digest['num_pr_count'],
            'post_num_pr_count': post_digest['num_pr_count'],
            'pre_bookmark_count': pre_digest['bookmark_count'],
            'post_bookmark_count': post_digest['bookmark_count'],
            'pre_field_count': pre_digest['field_count'],
            'post_field_count': post_digest['field_count'],
        },
        'modified_counts': {
            'sections_updated': sec_updated,
            'headings_styled': headings_styled,
            'body_paragraphs_styled': body_paras_styled,
            'tables_header_repeated': tbl_hdr_cnt,
            'table_rows_cant_split': tbl_split_cnt,
            'table_runs_formatted': tbl_runs_cnt,
            'headers_footers_updated': hf_updated,
            'toc_inserted': toc_inserted,
        },
        'protected_counts': {
            'cover_paragraphs': len(cover_paras),
            'cover_tables': len(cover_tables),
            'landscape_sections': landscape_protected,
            'media_paragraphs': media_protected,
            'num_pr_paragraphs': num_pr_protected,
            'bookmark_paragraphs': bookmark_protected,
            'field_paragraphs': field_protected,
            'smaller_table_cells_kept': smaller_kept,
        },
        'protected_samples': samples[:12],
        'warnings': warnings,
    }
