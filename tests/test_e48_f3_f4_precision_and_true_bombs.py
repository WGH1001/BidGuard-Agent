# -*- coding: utf-8 -*-
"""E48 · F3/F4 废标真雷扩展（声明函实体/排期 T+n）与附条件条款降级及偏离拆码卡单元测试。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from backend.worker import resolve_f3_suggestion, resolve_f4_category_and_suggestion
from core.deviation_exporter import _format_deviation_label
from core.parser import parse_document
from core.qualification_scanner import (
    extract_bidder_company_name,
    extract_tender_buyer_and_sme_policy,
    scan_qualifications,
)
from core.response_checker import (
    _check_schedule_t_plus_contradictions,
    check_bid_self_contradictions,
    check_star_responses,
    run_response_check,
)
from core.tender_extractor import build_review_checklist


ROOT = Path(__file__).resolve().parents[1]


class _FakeLLM:
    def __init__(self, payload: dict):
        self.payload = payload

    def chat(self, messages, model_tier='flash', **kwargs):
        return SimpleNamespace(content=json.dumps(self.payload, ensure_ascii=False))


def test_e48_declaration_entity_mismatch_and_sme_escalation():
    tender_sme = (
        '采购人：北京交通大学\n'
        '2.落实政府采购政策需满足的资格要求：本项目专门面向中小企业采购。\n'
    )
    bid_self_fill = (
        '投标人名称（盖章）：安易科技（北京）有限公司\n'
        '9、中小企业声明函（货物）\n'
        '本公司（联合体）郑重声明，本公司（联合体）参加 安易科技（北京）有限公司 '
        '的 北京交通大学数据库项目 采购活动，提供的货物全部由符合政策要求的中小企业制造。\n'
    )
    assert extract_tender_buyer_and_sme_policy(tender_sme)['is_sme_dedicated'] is True
    assert extract_bidder_company_name(bid_self_fill) == '安易科技（北京）有限公司'

    fs_self = scan_qualifications(bid_self_fill, '2026-12-01', tender_text=tender_sme)
    decl_self = [f for f in fs_self if f['code'] == 'DECLARATION_ENTITY_MISMATCH']
    assert len(decl_self) == 1
    assert decl_self[0]['severity'] == 'error'
    assert decl_self[0]['quote_verified'] is True
    assert '安易科技（北京）有限公司' in decl_self[0]['quote']

    # 第三方错填：非专门面向中小企业时 warning，专门面向时升级 error
    tender_open = '采购人：示例大学\n本项目非专门面向中小企业采购。\n'
    bid_other = (
        '投标人公章：某乙公司\n'
        '本公司参加 甲公司 的 示例采购项目 采购活动。\n'
    )
    fs_open = [f for f in scan_qualifications(bid_other, '2026-12-01', tender_text=tender_open)
               if f['code'] == 'DECLARATION_ENTITY_MISMATCH']
    assert len(fs_open) == 1 and fs_open[0]['severity'] == 'warning'

    fs_ded = [f for f in scan_qualifications(bid_other, '2026-12-01', tender_text=tender_sme.replace('北京交通大学', '示例大学'))
              if f['code'] == 'DECLARATION_ENTITY_MISMATCH']
    assert len(fs_ded) == 1 and fs_ded[0]['severity'] == 'error'

    # 正确填写采购人、空白占位与（不适用）小节零误报
    bid_ok = (
        '投标人名称（盖章）：安易科技（北京）有限公司\n'
        '9、中小企业声明函（货物）\n'
        '本公司参加 北京交通大学 的 数据库项目 采购活动。\n'
        '10、《监狱、戒毒企业声明函》（不适用）\n'
        '2.本公司参加        单位的       项目采购活动。\n'
    )
    fs_ok = [f for f in scan_qualifications(bid_ok, '2026-12-01', tender_text=tender_sme)
             if f['code'] == 'DECLARATION_ENTITY_MISMATCH']
    assert fs_ok == []
    assert '采购单位' in resolve_f3_suggestion(decl_self[0])


def test_e48_schedule_t_plus_contradiction_and_false_positive_guards():
    tender = '三、交付时间和地点\n交付时间：自合同签订生效后3 个月内。\n'
    bid_conflict = (
        '项目实施规划：\n'
        '召开启动会：完成启动会（计划起止时间：T+5—T+5）。\n'
        '设备到货验收：完成到货验收（计划起止时间：T+10—T+15）。\n'
        '9\n'
        'T+105日内我公司与用户完成项目终验工作。\n'
        'T+90日内\n'
    )
    fs = check_bid_self_contradictions(bid_conflict, tender_text=tender)
    sched_fs = [f for f in fs if f.get('param') == 'schedule_t_plus']
    assert len(sched_fs) == 1
    assert sched_fs[0]['code'] == 'CONTRADICTION'
    assert sched_fs[0]['severity'] == 'error'
    assert sched_fs[0]['quote_verified'] is True
    assert '3 个月内' in sched_fs[0]['tender_quote']
    assert 'T+105日内' in sched_fs[0]['bid_quote']

    # 时区 / 演练分钟小时 / 割接钟点 / 资金T+1清算 必须零误报
    bid_clean = (
        '采用 GMT+8 与 UTC+8 标准时间。\n'
        '商户资金T+1自动清算到账。\n'
        '应急演练：第一阶段(T+0分钟)报警，第二阶段(T+30分钟)恢复。\n'
        '割接窗口：T+0h 至 T+24h 保障，T+1日 03:00-05:00 切换路由。\n'
        '里程碑：T+15日内完成部署；T+90日内完成项目终验。\n'
    )
    assert _check_schedule_t_plus_contradictions(bid_clean, tender_text=tender) == []


def test_e48_conditional_clause_downgrade_and_code_split():
    tender_text = (
        '一、如采购的产品属于强制采购的，投标人必须为投标产品出具由国家确定的认证机构出具的、'
        '处于有效期之内的认证证书，否则其投标将被视为无效投标。\n'
    )
    bid_text = (
        '11 附件：节能产品、环境标志产品的证明材料（无）\n'
        '一、如采购的产品属于强制采购的，投标人必须为投标产品出具由国家确定的认证机构出具的、'
        '处于有效期之内的认证证书，否则其投标将被视为无效投标。\n'
    )
    reqs = [{
        'mark': '',
        'clause_no': '一、',
        'text': tender_text.strip(),
        'full_text': tender_text.strip(),
        'start': 0,
        'end': len(tender_text.strip()),
        'kind': 'wording',
        'clause_role': 'requirement',
    }]

    # 1) 0-Token 路径降级为 NEED_MANUAL (warning)
    out_det = check_star_responses(tender_text, bid_text, requirements=reqs, client=None)
    assert len(out_det['findings']) == 1
    assert out_det['findings'][0]['code'] == 'NEED_MANUAL'
    assert out_det['findings'][0]['severity'] == 'warning'
    assert '（无）' in out_det['findings'][0]['bid_quote']

    # 2) LLM 即使误判 CONTRADICTION，也被确定性降级为 NEED_MANUAL
    fake_llm = _FakeLLM({
        'status': 'CONTRADICTION',
        'tender_quote': tender_text.strip(),
        'bid_quote': '11 附件：节能产品、环境标志产品的证明材料（无）',
        'reason': '未出具认证证书',
    })
    out_llm = check_star_responses(tender_text, bid_text, requirements=reqs, client=fake_llm)
    assert len(out_llm['findings']) == 1
    assert out_llm['findings'][0]['code'] == 'NEED_MANUAL'
    assert out_llm['findings'][0]['severity'] == 'warning'

    # 3) NEGATIVE_DEVIATION vs CONTRADICTION 类别/建议拆分与偏离导出
    cat_nm, sug_nm = resolve_f4_category_and_suggestion({'code': 'NEED_MANUAL', 'clause_no': '一、'})
    assert '附条件' in cat_nm and '强制采购' in sug_nm

    cat_neg, sug_neg = resolve_f4_category_and_suggestion({
        'code': 'NEGATIVE_DEVIATION', 'mark': '★', 'clause_no': '1.1', 'scope': 'tender_vs_bid',
    })
    assert cat_neg == '★条款响应核验'
    assert '负偏离参数' in sug_neg and '前后章节承诺' not in sug_neg

    cat_int, sug_int = resolve_f4_category_and_suggestion({
        'code': 'CONTRADICTION', 'scope': 'bid_internal', 'param': 'schedule_t_plus',
    })
    assert cat_int == '前后承诺矛盾检测'
    assert '进度排期表' in sug_int

    lbl_nm, is_neg_nm = _format_deviation_label('NEED_MANUAL', {})
    lbl_nd, is_neg_nd = _format_deviation_label('NEGATIVE_DEVIATION', {'mark': '★'})
    assert is_neg_nm is False and '前提' in lbl_nm
    assert is_neg_nd is True and '响应冲突' in lbl_nd


def test_e48_real_corpus_04_bombs_and_02_schedule_clean():
    p04_ten = ROOT / 'data/corpus/m0_samples/标记版本（发售版）04包-北京交通大学数据库稳定性运行测试与优化 _招标文件10.23 (1).pdf'
    p04_bid = ROOT / 'data/corpus/truebids/安易—04包-工业物性数据应用开发平台.docx'
    p02_ten = ROOT / 'data/corpus/m0_samples/（发售版）02包-北京交通大学数据库稳定性运行测试与优化 _招标文件10.23.pdf'
    p02_bid = ROOT / 'data/corpus/truebids/安易—02包.docx'
    if not (p04_ten.is_file() and p04_bid.is_file() and p02_ten.is_file() and p02_bid.is_file()):
        pytest.skip('缺少北交大 04/02 包真实语料')

    t04_txt = parse_document(str(p04_ten), ocr_images=False).text
    b04_txt = parse_document(str(p04_bid), ocr_images=False).text
    t02_txt = parse_document(str(p02_ten), ocr_images=False).text
    b02_txt = parse_document(str(p02_bid), ocr_images=False).text

    # 1) 安易 04 包必抓两颗真雷 + 节能（无）降级 NEED_MANUAL
    f3_04 = [
        f for f in scan_qualifications(b04_txt, '2024-11-12', tender_text=t04_txt)
        if f['code'] == 'DECLARATION_ENTITY_MISMATCH'
    ]
    assert len(f3_04) == 1
    assert f3_04[0]['severity'] == 'error'
    assert f3_04[0]['quote_verified'] is True

    f4_04_sched = [
        f for f in check_bid_self_contradictions(b04_txt, tender_text=t04_txt)
        if f.get('param') == 'schedule_t_plus'
    ]
    assert len(f4_04_sched) == 1
    assert f4_04_sched[0]['code'] == 'CONTRADICTION'
    assert f4_04_sched[0]['severity'] == 'error'
    assert '105' in f4_04_sched[0]['message'] and '90' in f4_04_sched[0]['message']

    ck04 = build_review_checklist(str(p04_ten))
    reqs04 = ck04['marked_clauses'] + ck04['invalid_bid_clauses']
    star04 = check_star_responses(t04_txt, b04_txt, requirements=reqs04, client=None)
    nm04 = [f for f in star04['findings'] if f['code'] == 'NEED_MANUAL']
    assert len(nm04) >= 1
    assert all(f['severity'] == 'warning' for f in nm04)

    # 2) 安易 02 包排期零误报（注：02 包声明函原文同样错填安易科技，属同源真雷非误报）
    f4_02_sched = [
        f for f in check_bid_self_contradictions(b02_txt, tender_text=t02_txt)
        if f.get('param') == 'schedule_t_plus'
    ]
    assert f4_02_sched == []
