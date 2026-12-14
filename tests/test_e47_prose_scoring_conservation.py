# -*- coding: utf-8 -*-
"""E47 · 段落型非表格评分细则提取精修卡专项单元测试（0 Token 离线可跑）。"""
from __future__ import annotations

from decimal import Decimal
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

from docx import Document
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from core.bid_scorer import collect_scoring_criteria_items
from core.llm_gateway import LLMClient
from core.tender_extractor import (
    build_review_checklist,
    detect_declared_scoring_total,
    suppress_parent_rollup_criteria,
)
from core.tender_llm import extract_scoring_with_llm


class _MockResp:
    def __init__(self, content: str):
        self.content = content
        self.model = 'mock-flash'
        self.prompt_tokens = 10
        self.completion_tokens = 10
        self.cost_estimate = 0.0


def test_e47_llm_client_temperature_passthrough_and_e22_compat(monkeypatch):
    """验证 LLMClient.chat(temperature=0.0) 透传、缺省保持 0.2、拒参降级重试及旧桩签名兼容。"""
    monkeypatch.setattr('time.sleep', lambda _s: None)
    cfg = {
        'provider': 'private',
        'base_url': 'http://127.0.0.1:9999/v1',
        'models': {'flagship': 'f1', 'flash': 'fl1'},
        'chat_options': {'reasoning_effort': 'low'},
        'pricing': {},
    }
    client = LLMClient(cfg, api_key='fake-key')
    seen_temps: list[float] = []
    fail_zero = {'enabled': False}

    class _FakeCompletions:
        def create(self, **kwargs):
            temp = kwargs.get('temperature')
            seen_temps.append(temp)
            if fail_zero['enabled'] and temp == 0.0:
                raise RuntimeError("400 Bad Request: invalid temperature 0.0 for model")
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='[]'))],
                usage=SimpleNamespace(prompt_tokens=4, completion_tokens=2),
            )

    client.client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))
    client.use_openai = True

    client.chat([{'role': 'user', 'content': 'hi'}], model_tier='flash')
    assert seen_temps[-1] == 0.2

    client.chat([{'role': 'user', 'content': 'hi'}], model_tier='flash', temperature=0.0)
    assert seen_temps[-1] == 0.0

    # 上游拒收 temperature=0.0 时回退至 0.2 重试成功
    fail_zero['enabled'] = True
    seen_temps.clear()
    resp = client.chat([{'role': 'user', 'content': 'hi'}], model_tier='flash', temperature=0.0)
    assert resp.content == '[]'
    assert seen_temps == [0.0, 0.2]

    # 兼容不接收 temperature 形参的旧式 FakeLLM 桩
    class _LegacyStub:
        def __init__(self):
            self.calls = 0

        def chat(self, messages, model_tier='flash'):
            self.calls += 1
            return _MockResp('[]')

        def total_usage(self):
            return {'calls': self.calls}

    stub = _LegacyStub()
    doc = Document()
    doc.add_paragraph('第五章 评标办法\n评分标准：总分100分。\n技术方案（100分）：按方案完整度评分。')
    tmp = Path('tests/_tmp_e47_legacy.docx')
    try:
        doc.save(str(tmp))
        res = extract_scoring_with_llm(str(tmp), client=stub)
        assert res['scoring_llm_usage']['calls'] >= 1
    finally:
        tmp.unlink(missing_ok=True)


def test_e47_table_and_prose_price_auto_stitching(tmp_path):
    """验证表格技术商务分 + 表外正文价格分自动拼合至 100.00 守恒。"""
    doc = Document()
    doc.add_paragraph('第五章 评标办法')
    doc.add_paragraph('综合评分法，满分100分。')
    doc.add_paragraph('价格分（30分）：采用低价优先法计算，满足招标文件要求且投标价格最低的投标报价为评标基准价。')
    tb = doc.add_table(rows=3, cols=4)
    for idx, h in enumerate(('序号', '评审因素', '评分标准', '分值')):
        tb.rows[0].cells[idx].text = h
    tb.rows[1].cells[0].text, tb.rows[1].cells[1].text, tb.rows[1].cells[2].text, tb.rows[1].cells[3].text = (
        '1', '技术方案', '根据整体架构与实施方案综合评分', '55',
    )
    tb.rows[2].cells[0].text, tb.rows[2].cells[1].text, tb.rows[2].cells[2].text, tb.rows[2].cells[3].text = (
        '2', '商务资质', '根据履约业绩与企业资质评分', '45',
    )
    # 故意改商务为 15 分，使表内 55+15=70 分，价格 30 分位于正文段落
    tb.rows[2].cells[3].text = '15'

    p = tmp_path / 'table_plus_prose_price.docx'
    doc.save(str(p))

    checklist = build_review_checklist(str(p))
    assert checklist['score_conservation']['balanced'] is True
    assert checklist['score_conservation']['items_sum'] == '100.00'
    assert checklist['score_conservation']['merged_price_from_prose'] is True

    # 同时验证 extract_scoring_with_llm 在仅 LLM 抽得技术+商务 70 分时，能自动拼合正文价格分并守恒
    txt_p = tmp_path / 'prose_only_missing_price.txt'
    txt_p.write_text(
        '第五章 评标方法与评分标准\n评分办法：综合评分法，总分100分。\n'
        '一、技术方案（55分）：根据方案详细程度评审。\n'
        '二、商务资信（15分）：依据类似业绩与证书核定。\n'
        '三、价格分（30分）：满足要求且最低价者得满分。\n',
        encoding='utf-8',
        newline='\n',
    )

    class _NoPriceLLM:
        def __init__(self):
            self.calls = 0
            self.temps = []

        def chat(self, messages, model_tier='flash', temperature=None, **kw):
            self.calls += 1
            self.temps.append(temperature)
            return _MockResp(json.dumps([
                {'factor': '技术方案', 'detail': '一、技术方案（55分）：根据方案详细程度评审。', 'score': '55', 'score_max': 55},
                {'factor': '商务资信', 'detail': '二、商务资信（15分）：依据类似业绩与证书核定。', 'score': '15', 'score_max': 15},
            ], ensure_ascii=False))

        def total_usage(self):
            return {'calls': self.calls}

    llm = _NoPriceLLM()
    res = extract_scoring_with_llm(str(txt_p), client=llm)
    assert llm.calls == 1
    assert llm.temps == [0.0]
    assert res['score_conservation']['balanced'] is True
    assert res['score_conservation']['items_sum'] == '100.00'
    assert res['score_conservation']['merged_price_from_prose'] is True


def test_e47_parent_rollup_suppression_and_bounded_retry_honest_warning(tmp_path):
    """验证父子汇总抑制、max_retries=1 上限重抽，以及仍不守恒时绝不凑分并诚实告警。"""
    assert detect_declared_scoring_total('本包评分总分100分，按综合得分由高到低排序。') == Decimal('100.00')

    raw_items = [
        {'section': '技术', 'factor': '技术部分', 'score_max': 55, 'detail': '技术部分合计55分'},
        {'section': '技术', 'factor': '方案', 'score_max': 25, 'detail': '方案25分'},
        {'section': '技术', 'factor': '实施', 'score_max': 30, 'detail': '实施30分'},
        {'section': '商务', 'factor': '商务', 'score_max': 15, 'detail': '商务15分'},
        {'section': '价格', 'factor': '价格', 'score_max': 30, 'detail': '价格30分'},
    ]
    kept, dropped = suppress_parent_rollup_criteria(raw_items, Decimal('100.00'))
    assert dropped == ['技术部分']
    assert len(kept) == 4
    assert sum(Decimal(str(x['score_max'])) for x in kept) == Decimal('100.00')

    tender = tmp_path / 'retry_case.txt'
    tender.write_text(
        '第五章 评标方法与评标标准\n评分办法：综合评分法，满分100分。\n'
        '价格分：最低价得30分。\n'
        '技术方案：方案完整得40分。\n'
        '售后保障：响应及时得15分。\n'
        '项目业绩：每份5分最高15分。\n',
        encoding='utf-8',
        newline='\n',
    )

    # 场景 A：首轮漏抽“项目业绩(15)”+“售后保障(15)”合 70 分 -> 自动触发 1 次重抽补齐至 100.00
    replies_ok = [
        json.dumps([
            {'factor': '价格分', 'detail': '价格分：最低价得30分。', 'score': '30', 'score_max': 30},
            {'factor': '技术方案', 'detail': '技术方案：方案完整得40分。', 'score': '40', 'score_max': 40},
        ], ensure_ascii=False),
        json.dumps([
            {'factor': '价格分', 'detail': '价格分：最低价得30分。', 'score': '30', 'score_max': 30},
            {'factor': '技术方案', 'detail': '技术方案：方案完整得40分。', 'score': '40', 'score_max': 40},
            {'factor': '售后保障', 'detail': '售后保障：响应及时得15分。', 'score': '15', 'score_max': 15},
            {'factor': '项目业绩', 'detail': '项目业绩：每份5分最高15分。', 'score': '15', 'score_max': 15},
        ], ensure_ascii=False),
    ]

    class _ReplayLLM:
        def __init__(self, seq):
            self.seq = list(seq)
            self.calls = 0

        def chat(self, messages, model_tier='flash', temperature=None):
            self.calls += 1
            return _MockResp(self.seq.pop(0))

        def total_usage(self):
            return {'calls': self.calls}

    llm_ok = _ReplayLLM(replies_ok)
    res_ok = extract_scoring_with_llm(str(tender), client=llm_ok)
    assert llm_ok.calls == 2
    assert res_ok['score_conservation']['retry_attempted'] is True
    assert res_ok['score_conservation']['balanced'] is True
    assert res_ok['score_conservation']['items_sum'] == '100.00'

    # 场景 B：重抽仍为 85 分且夹带未过溯源幻觉项 -> 严禁再重抽或强凑 100 分，清空幻觉项并诚实告警
    replies_bad = [
        json.dumps([
            {'factor': '价格分', 'detail': '价格分：最低价得30分。', 'score': '30', 'score_max': 30},
            {'factor': '技术方案', 'detail': '技术方案：方案完整得40分。', 'score': '40', 'score_max': 40},
        ], ensure_ascii=False),
        json.dumps([
            {'factor': '价格分', 'detail': '价格分：最低价得30分。', 'score': '30', 'score_max': 30},
            {'factor': '技术方案', 'detail': '技术方案：方案完整得40分。', 'score': '40', 'score_max': 40},
            {'factor': '售后保障', 'detail': '售后保障：响应及时得15分。', 'score': '15', 'score_max': 15},
            {'factor': '编造项', 'detail': '这是完全编造的不在原文中的扣分描述', 'score': '15', 'score_max': 15},
        ], ensure_ascii=False),
    ]
    llm_bad = _ReplayLLM(replies_bad)
    res_bad = extract_scoring_with_llm(str(tender), client=llm_bad)
    assert llm_bad.calls == 2  # max_retries=1 硬上限，绝不无限重抽
    assert res_bad['score_conservation']['retry_attempted'] is True
    assert res_bad['score_conservation']['balanced'] is False
    assert res_bad['score_conservation']['items_sum'] == '85.00'
    assert res_bad['score_conservation']['warning']
    fake_rows = [it for it in res_bad['scoring_prose'] if it.get('factor') == '编造项']
    assert fake_rows and fake_rows[0]['quote_verified'] is False and fake_rows[0]['detail'] == ''


def test_e47_real_corpus_prose_samples_conservation():
    """在真实段落型政采语料上验证 100.00 分守恒且无大类汇总重复计分（只读不改写 ground_truth）。"""
    corpus_dir = Path('data/corpus/m0_samples')
    samples = [
        'JSZC-320213-JZCG-G2026-0013_无锡梁溪数字档案馆系统建设.docx',
        'BZSJ2026CG193_亳州学院智慧校园低代码平台软件开发.pdf',
        'czsjcg202610-014_滁州物业维修资金系统整合迁移.pdf',
    ]
    existing = [corpus_dir / fn for fn in samples if (corpus_dir / fn).is_file()]
    if not existing:
        pytest.skip('缺少本地段落型政采测试语料')

    for p in existing:
        col = collect_scoring_criteria_items(str(p))
        assert col['declared_total_max'] == Decimal('100.00')
        assert col['items_sum'] == Decimal('100.00'), f"{p.name} sum={col['items_sum']}"
        assert col['score_scale_warning'] is None

    lx = corpus_dir / 'JSZC-320213-JZCG-G2026-0013_无锡梁溪数字档案馆系统建设.docx'
    if lx.is_file():
        col_lx = collect_scoring_criteria_items(str(lx))
        factors = [c['factor'] for c in col_lx['criteria']]
        assert any('项目成员能力（项目负责人、技术负责人除外）' in f for f in factors)


def test_e47_merged_parent_subitems_and_total_row_filtered():
    """修复 0484 评分满分变成 144/154：
    1. 表格 no='合计' 且 factor 为空、detail='100' 的总计行必须剔除；
    2. 合并单元格共享同一 factor 且同分值的不同子项（如 5.1/5.3 同 6 分、6.1~6.9 同 5 分）不得被误去重；
    3. 跨来源（scoring_prose）与表格同因子同分值且细则重叠时仍须去重。
    """
    fake_f1 = {
        'scoring_tables': [
            {'no': '1', 'factor': '价格（10分）', 'detail': '最低价优先法', 'score': '10', 'score_max': 10.0},
            {'no': '5', 'factor': '团队实力（23分）', 'detail': '5.1 项目经理持高项和架构师证书得6分', 'score': '6', 'score_max': 6.0},
            {'no': '5', 'factor': '团队实力（23分）', 'detail': '5.2 实施人员高级职称等3项得9分', 'score': '9', 'score_max': 9.0},
            {'no': '5', 'factor': '团队实力（23分）', 'detail': '5.3 售后人员软件评测师和系统集成得6分', 'score': '6', 'score_max': 6.0},
            {'no': '5', 'factor': '团队实力（23分）', 'detail': '5.4 团队人数6人基础上每增3人得1分，最多2分', 'score': '2', 'score_max': 2.0},
            {'no': '6', 'factor': '技术方案（45分）', 'detail': '6.1 提供统一用户对接方案', 'score': '5', 'score_max': 5.0},
            {'no': '6', 'factor': '技术方案（45分）', 'detail': '6.2 提供业务需求分析方案', 'score': '5', 'score_max': 5.0},
            {'no': '合计', 'factor': '', 'detail': '100', 'score': '', 'score_max': None},
        ],
        'scoring_prose': [
            {'factor': '价格（10分）', 'detail': '最低价优先法', 'score': '10', 'score_max': 10.0},
        ],
    }
    col_syn = collect_scoring_criteria_items('nonexistent_stub.docx', f1_res=fake_f1)
    assert col_syn['items_sum'] == Decimal('43.00')
    assert all(c['factor'] != '100' for c in col_syn['criteria'])
    assert len(col_syn['criteria']) == 7

    p_0484 = Path('data/corpus/m0_samples/JSZC-320000-SCZX-G2026-0484_江苏省科技型企业一件事软件开发.docx')
    if p_0484.is_file():
        col_0484 = collect_scoring_criteria_items(str(p_0484))
        assert col_0484['declared_total_max'] == Decimal('100.00')
        assert col_0484['items_sum'] == Decimal('100.00')
        assert len(col_0484['criteria']) == 17
        assert col_0484['score_scale_warning'] is None
        assert all(c['factor'] != '100' for c in col_0484['criteria'])

