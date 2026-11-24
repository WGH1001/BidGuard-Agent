# -*- coding: utf-8 -*-
"""E49 · F1/F4 极速防卡死（截断窗+心跳+退避+向量批控）与双书传反拦截 专项验收测试（0 Token 离线可跑）。"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

from docx import Document
from fastapi.testclient import TestClient
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import backend.routers.checks as checks_router_mod
import backend.worker as worker_mod
import core.hybrid_retriever as hybrid_mod
from backend.database import Base, PROJECT_ROOT, get_engine, get_session_factory
from backend.main import create_app
from backend.models import BidCheckTask, BidFinding, Tenant
from backend.worker import BidTaskWorker, _PipelineCancelled, _cleanup_task_deviation_artifacts
from core.hybrid_retriever import hybrid_retrieve_windows, reset_hybrid_stats
from core.llm_gateway import LLMClient, build_client_from_user_config
from core.parser import parse_document
from core.quote_verifier import verify_quote
from core.response_checker import _compress_f4_prompt_inputs, check_star_responses
from core.tender_extractor import (
    check_tender_bid_role_swap,
    detect_tender_bid_role,
    extract_chapter4_procurement_requirements,
)
from core.tender_llm import (
    _build_f1_judgment_window,
    extract_tender_with_llm,
    structure_candidate,
)

ROOT = Path(__file__).resolve().parents[1]

CORPUS_14_PAIRS: list[tuple[str, str, str]] = [
    (
        '04包',
        'data/corpus/m0_samples/标记版本（发售版）04包-北京交通大学数据库稳定性运行测试与优化 _招标文件10.23 (1).pdf',
        'data/corpus/truebids/安易—04包-工业物性数据应用开发平台.docx',
    ),
    (
        '02包',
        'data/corpus/m0_samples/（发售版）02包-北京交通大学数据库稳定性运行测试与优化 _招标文件10.23.pdf',
        'data/corpus/truebids/安易—02包.docx',
    ),
    (
        '亳州docx',
        'data/corpus/m0_samples/BZSJ2026CG193_亳州学院智慧校园低代码平台软件开发.pdf',
        'data/corpus/sim_bids/投标文件_亳州学院智慧校园低代码平台软件开发.docx',
    ),
    (
        '亳州pdf',
        'data/corpus/m0_samples/BZSJ2026CG193_亳州学院智慧校园低代码平台软件开发.pdf',
        'data/corpus/sim_bids/投标文件_亳州学院智慧校园低代码平台软件开发.pdf',
    ),
    (
        '南京四院',
        'data/corpus/m0_samples/JSZC-320192-JZCG-G2026-0053_南京医科大四院数智病理信息系统.docx',
        'data/corpus/sim_bids/投标文件_南京医科大四院数智病理.docx',
    ),
    (
        '徐州文旅',
        'data/corpus/m0_samples/JSZC-320303-ZJZB-G2026-0116_徐州智慧文旅信息系统集成_采购文件.docx',
        'data/corpus/sim_bids/投标文件_徐州智慧文旅信息系统集成.docx',
    ),
    (
        '无锡新吴',
        'data/corpus/m0_samples/JSZC-320214-CXZX-G2026-0016_无锡新吴自然资源规划系统国产化改造.docx',
        'data/corpus/sim_bids/投标文件_无锡新吴自然资源规划.docx',
    ),
    (
        '无锡梁溪',
        'data/corpus/m0_samples/JSZC-320213-JZCG-G2026-0013_无锡梁溪数字档案馆系统建设.docx',
        'data/corpus/sim_bids/投标文件_无锡梁溪数字档案馆.docx',
    ),
    (
        '江苏固废',
        'data/corpus/m0_samples/JSZC-320000-SCZX-G2026-0525_江苏省固废管理信息系统对标提升.docx',
        'data/corpus/sim_bids/投标文件_江苏固废管理信息系统.docx',
    ),
    (
        '江苏科技',
        'data/corpus/m0_samples/JSZC-320000-SCZX-G2026-0484_江苏省科技型企业一件事软件开发.docx',
        'data/corpus/sim_bids/投标文件_江苏科技型企业一件事.docx',
    ),
    (
        '滁州托育',
        'data/corpus/m0_samples/czsjcg202610-032_滁州城职院数智托育数字化转型.docx',
        'data/corpus/sim_bids/投标文件_滁州城职院数智托育.docx',
    ),
    (
        '滁州物业',
        'data/corpus/m0_samples/czsjcg202610-014_滁州物业维修资金系统整合迁移.pdf',
        'data/corpus/sim_bids/投标文件_滁州物业维修资金系统整合迁移.docx',
    ),
    (
        '芜湖无为',
        'data/corpus/m0_samples/WH09CG2026FW0137_芜湖无为市档案数字化加工_第一册专用部分.pdf',
        'data/corpus/sim_bids/投标文件_芜湖无为市档案数字化加工.docx',
    ),
    (
        '连云港',
        'data/corpus/m0_samples/JSZC-320700-JZCG-G2026-0143_连云港数智公积金信息系统.docx',
        'data/corpus/sim_bids/投标文件_连云港数智公积金信息系统.docx',
    ),
]


def _make_docx_bytes(lines: list[str]) -> bytes:
    doc = Document()
    for ln in lines:
        doc.add_paragraph(ln)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ── A1: Pattern C 分段收口（合成超长段 + 真语料江苏固废/徐州文旅） ─────────

def test_e49_a1_pattern_c_splits_oversized_blocks_with_exact_offsets():
    # 1) 合成无子节头 >4300 字超长块（含换行段落）必须按 <=1800 字收口切分且偏移逐字命中原文
    para_lines = [
        f"第{i:02d}项系统功能要求：支持生态环境大数据全流程业务归集、权限隔离与日志审计追踪处理能力。"
        for i in range(1, 95)
    ]
    synthetic = (
        "第四章 采购需求\n"
        "二、详细采购需求\n"
        "● 大平台升级改造模块\n"
        + "\n".join(para_lines)
        + "\n五、评标办法\n"
    )
    items = extract_chapter4_procurement_requirements(synthetic)
    assert len(items) >= 3
    assert max(len(it['text']) for it in items) <= 1800
    for it in items:
        assert synthetic[it['start']:it['end']] == it['text']

    # 2) 真语料验证（江苏固废原 8,443 字巨块、徐州文旅原 22,639 字巨块全部收敛 <=1800 字）
    js_path = ROOT / 'data/corpus/m0_samples/JSZC-320000-SCZX-G2026-0525_江苏省固废管理信息系统对标提升.docx'
    xz_path = ROOT / 'data/corpus/m0_samples/JSZC-320303-ZJZB-G2026-0116_徐州智慧文旅信息系统集成_采购文件.docx'
    if js_path.is_file():
        js_txt = parse_document(str(js_path), ocr_images=False).text
        js_items = extract_chapter4_procurement_requirements(js_txt)
        assert len(js_items) >= 24
        assert max(len(it['text']) for it in js_items) <= 1800
        assert all(js_txt[it['start']:it['end']] == it['text'] for it in js_items)
    if xz_path.is_file():
        xz_txt = parse_document(str(xz_path), ocr_images=False).text
        xz_items = extract_chapter4_procurement_requirements(xz_txt)
        assert len(xz_items) >= 200
        assert max(len(it['text']) for it in xz_items) <= 1800
        assert all(xz_txt[it['start']:it['end']] == it['text'] for it in xz_items)


# ── A2 & A4: F1 判定窗（头部+全部关键后果句+尾部 <=2000）、免默写、>3000 人工标 ──

def test_e49_a2_a4_f1_judgment_window_no_echo_and_need_manual(monkeypatch):
    monkeypatch.delenv('BIDGUARD_BATCH_LLM_TIMEOUT', raising=False)
    mid_conseq = '重要警告：供应商未提供国产化环境承诺函的，否则视为无效投标处理并直接否决其资格。'
    long_cand = (
        '★1. 核心业务平台信创部署规范及性能基线要求。'
        + ('说明性背景需求描述文本。' * 130)
        + mid_conseq
        + ('附加界面视觉与交互细节说明。' * 130)
        + '结尾约束：须在交付前完成三级等保测评。'
    )
    assert len(long_cand) > 3000

    # 1) 判定窗 <= 2000 字且强制囊括中部后果句、头部与尾部
    win = _build_f1_judgment_window(long_cand, long_cand, max_chars=2000)
    assert len(win) <= 2000
    assert '★1. 核心业务平台信创部署规范' in win
    assert '否则视为无效投标处理' in win
    assert '完成三级等保测评' in win

    # 2) 长候选（>=800字）：即使模型按新 prompt 返回 full_text=""，直留 candidate['text'] 且过溯源；>3000 打 need_manual
    seen_prompts: list[str] = []
    seen_chat_kwargs: list[dict] = []

    class _StubClient:
        def chat(self, messages, model_tier='flash', timeout=None, retry_on_timeout=True):
            seen_prompts.append(messages[0]['content'])
            seen_chat_kwargs.append({'timeout': timeout, 'retry_on_timeout': retry_on_timeout})
            return SimpleNamespace(
                content=json.dumps({
                    'is_requirement': True,
                    'clause_type': 'star_param',
                    'consequence': 'veto',
                    'clause_no': '★1.',
                    'full_text': '',
                    'reason': '含强制无效投标后果',
                }, ensure_ascii=False)
            )

    cand = {
        'mark': '★',
        'kind': 'requirement',
        'clause_no': '★1.',
        'text': long_cand,
        'start': 0,
        'end': len(long_cand),
    }
    stub_cli = _StubClient()
    out = structure_candidate(long_cand, cand, stub_cli)
    assert seen_chat_kwargs == [{'timeout': 45.0, 'retry_on_timeout': False}]
    monkeypatch.setenv('BIDGUARD_BATCH_LLM_TIMEOUT', '30')
    structure_candidate(long_cand, cand, stub_cli)
    assert seen_chat_kwargs[-1] == {'timeout': 30.0, 'retry_on_timeout': False}
    assert '严禁重抄全文' in seen_prompts[0]
    assert len(seen_prompts[0]) < 2800
    assert out['quote_verified'] is True
    assert out['full_text'] == long_cand
    assert out['need_manual'] is True
    assert out['manual_note'] == '疑似分段失败，请人工核对该大段'


# ── A3: F1 单条超时/异常精确降级，绝不株连整批，且透传 BaseException ─────────

def test_e49_a3_f1_single_clause_fallback_isolates_failure_and_propagates_cancel(tmp_path):
    t_path = tmp_path / 'f1_isolation.docx'
    doc = Document()
    doc.add_paragraph('第一章 招标需求')
    doc.add_paragraph('★1. 免费质保期不少于 36 个月。')
    doc.add_paragraph('普通说明文字分隔一行。')
    doc.add_paragraph('★2. 须支持达梦 DM8 国产数据库。')
    doc.add_paragraph('普通说明文字分隔一行。')
    doc.add_paragraph('★3. 响应时间不超过 15 分钟。')
    doc.save(str(t_path))

    class _PartialTimeoutClient:
        def __init__(self):
            self._lock = threading.Lock()
            self.calls = 0

        def chat(self, messages, model_tier='flash', timeout=None, retry_on_timeout=True):
            with self._lock:
                self.calls += 1
            prompt = messages[0]['content']
            cand_only = prompt.split('【确定性提取的候选文本】\n', 1)[1].split('\n\n要求：', 1)[0].strip()
            if '达梦 DM8' in cand_only:
                raise RuntimeError('API 请求失败重试耗尽: ReadTimeout')
            return SimpleNamespace(
                content=json.dumps({
                    'is_requirement': True,
                    'clause_type': 'star_param',
                    'consequence': 'veto',
                    'clause_no': '',
                    'full_text': cand_only,
                    'reason': '实质参数',
                }, ensure_ascii=False)
            )

        def total_usage(self):
            return {'calls': self.calls}

    res = extract_tender_with_llm(str(t_path), client=_PartialTimeoutClient())
    items = res['llm_structured']
    assert len(items) == 3
    by_text = {it['text']: it for it in items}
    ok1 = next(v for k, v in by_text.items() if '36 个月' in k)
    fb2 = next(v for k, v in by_text.items() if '达梦 DM8' in k)
    ok3 = next(v for k, v in by_text.items() if '15 分钟' in k)
    assert ok1['structured'] is not None and ok1['quote_verified'] is True
    assert ok3['structured'] is not None and ok3['quote_verified'] is True
    assert fb2['structured'] is None
    assert fb2['quote_verified'] is False
    assert fb2['full_text'] == fb2['text']
    assert fb2['llm_fallback_reason'] == 'RuntimeError'

    # BaseException (_PipelineCancelled) 必须立即穿透，禁止被单条异常捕获吞掉
    class _CancelClient:
        def chat(self, messages, model_tier='flash', timeout=None, retry_on_timeout=True):
            raise _PipelineCancelled('用户中断')

    with pytest.raises(_PipelineCancelled):
        extract_tender_with_llm(str(t_path), client=_CancelClient())


# ── B3: LLMClient.chat 可选超时/重试控制（默认不变、retry_on_timeout=False 保 400 自愈）──

def test_e49_b3_gateway_chat_optional_timeout_retry_and_e40_intact(monkeypatch):
    sleep_calls: list[float] = []
    monkeypatch.setattr('core.llm_gateway.time.sleep', lambda s: sleep_calls.append(s))

    def _build_dummy_client():
        c = build_client_from_user_config(
            base_url='https://gateway.example/v1',
            api_key='sk-test',
            model_flash='glm-5.3-flash',
            supports_reasoning_effort=True,
        )
        c.use_openai = True
        return c

    # 1) 默认调用遇 TimeoutError：保持重试 1 次 + time.sleep(1)（保护 F7/F8）
    c_default = _build_dummy_client()
    attempts_def: list[dict] = []

    class _TimeoutThenOkOpenAI:
        class _Comp:
            @staticmethod
            def create(**kwargs):
                attempts_def.append(kwargs)
                if len(attempts_def) == 1:
                    raise TimeoutError('Request timed out.')
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content='ok'))],
                    usage=SimpleNamespace(prompt_tokens=3, completion_tokens=2),
                )

        chat = SimpleNamespace(completions=_Comp())

    c_default.client = _TimeoutThenOkOpenAI()
    resp_def = c_default.chat([{'role': 'user', 'content': '11010519491231002X 请核验'}], model_tier='flash')
    assert resp_def.content == 'ok'
    assert len(attempts_def) == 2
    assert sleep_calls == [1]
    assert 'timeout' not in attempts_def[0]
    # 确认 E40 出口脱敏仍生效
    assert '11010519491231002X' not in attempts_def[0]['messages'][0]['content']

    # 2) retry_on_timeout=False + timeout=30.0：遇超时立刻上抛、不睡不重试
    sleep_calls.clear()
    c_fast = _build_dummy_client()
    attempts_fast: list[dict] = []

    class _AlwaysTimeoutOpenAI:
        class _Comp:
            @staticmethod
            def create(**kwargs):
                attempts_fast.append(kwargs)
                raise TimeoutError('timed out after 30s')

        chat = SimpleNamespace(completions=_Comp())

    c_fast.client = _AlwaysTimeoutOpenAI()
    with pytest.raises(RuntimeError, match='API 请求失败重试耗尽'):
        c_fast.chat(
            [{'role': 'user', 'content': 'hi'}],
            model_tier='flash',
            timeout=30.0,
            retry_on_timeout=False,
        )
    assert len(attempts_fast) == 1
    assert attempts_fast[0]['timeout'] == 30.0
    assert sleep_calls == []

    # 3) retry_on_timeout=False 遇 HTTP 400 thinking 参数拒收：E22 参数自愈重试依然生效！
    sleep_calls.clear()
    c_heal = _build_dummy_client()
    attempts_heal: list[dict] = []

    class _RejectThinkingThenOkOpenAI:
        class _Comp:
            @staticmethod
            def create(**kwargs):
                attempts_heal.append(kwargs)
                if 'reasoning_effort' in (kwargs.get('extra_body') or {}):
                    raise RuntimeError('400 Bad Request: unsupported parameter reasoning_effort')
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content='healed'))],
                    usage=SimpleNamespace(prompt_tokens=4, completion_tokens=2),
                )

        chat = SimpleNamespace(completions=_Comp())

    c_heal.client = _RejectThinkingThenOkOpenAI()
    resp_heal = c_heal.chat(
        [{'role': 'user', 'content': 'hi'}],
        model_tier='flash',
        reasoning_effort='low',
        timeout=30.0,
        retry_on_timeout=False,
    )
    assert resp_heal.content == 'healed'
    assert len(attempts_heal) == 2
    assert sleep_calls == [1]

    # 4) max_retries=0 时任何普通异常均不重试
    sleep_calls.clear()
    c_no_retry = _build_dummy_client()
    attempts_nr: list[int] = []

    class _GenericErrOpenAI:
        class _Comp:
            @staticmethod
            def create(**kwargs):
                attempts_nr.append(1)
                raise RuntimeError('500 upstream error')

        chat = SimpleNamespace(completions=_Comp())

    c_no_retry.client = _GenericErrOpenAI()
    with pytest.raises(RuntimeError):
        c_no_retry.chat([{'role': 'user', 'content': 'hi'}], model_tier='flash', max_retries=0)
    assert len(attempts_nr) == 1 and sleep_calls == []


# ── B1 & F1 need_manual 透出: worker F4 心跳刷新与 F1 超大块告警 ─────────────

def test_e49_b1_worker_f4_heartbeat_and_f1_need_manual_finding(tmp_path, monkeypatch):
    monkeypatch.setenv('BIDGUARD_FORCE_ZERO_TOKEN', '1')
    t_docx = tmp_path / 't_b1.docx'
    b_docx = tmp_path / 'b_b1.docx'
    td = Document()
    td.add_paragraph('第一章 采购需求')
    td.add_paragraph('★1. 免费质保期不少于 36 个月。')
    td.add_paragraph('普通说明隔离行。')
    td.add_paragraph('★2. 响应时间不超过 15 分钟。')
    td.save(str(t_docx))
    bd = Document()
    bd.add_paragraph('一、投标响应')
    bd.add_paragraph('★1. 免费质保期不少于 36 个月。（完全响应）')
    bd.add_paragraph('★2. 响应时间不超过 15 分钟。（完全响应）')
    bd.save(str(b_docx))

    db_file = tmp_path / 'e49_worker_hb.db'
    eng = get_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(bind=eng)
    SessionMaker = get_session_factory(eng)
    s = SessionMaker()
    try:
        tenant = Tenant(name='E49心跳测试部', is_active=True)
        s.add(tenant)
        s.flush()
        task = BidCheckTask(
            tenant_id=tenant.id,
            task_type='pre_check',
            title='F4心跳测试',
            tender_path=str(t_docx),
            bid_path=str(b_docx),
            config_json={'open_date': '2026-11-28'},
        )
        s.add(task)
        s.commit()
        tid = task.id
    finally:
        s.close()

    huge_text = '★9. 超大疑似未切分需求。' + ('细节描述条款内容。' * 360)
    assert len(huge_text) > 3000

    orig_build = worker_mod.build_review_checklist
    orig_f4 = worker_mod.run_response_check

    def _mock_f1_checklist(fp):
        res = orig_build(fp)
        res['marked_clauses'].append({
            'pattern': 'C',
            'mark': '★',
            'kind': 'requirement',
            'clause_no': '★9.',
            'text': huge_text,
            'full_text': huge_text,
            'start': 0,
            'end': len(huge_text),
            'need_manual': True,
            'manual_note': '疑似分段失败，请人工核对该大段',
        })
        return res

    def _mock_f4(*args, **kwargs):
        cb = kwargs.get('progress_cb')
        if cb is not None:
            cb(0, 2)
            cb(1, 2)
            cb(2, 2)
        return orig_f4(*args, **kwargs)

    monkeypatch.setattr(worker_mod, 'build_review_checklist', _mock_f1_checklist)
    monkeypatch.setattr(worker_mod, 'run_response_check', _mock_f4)

    worker = BidTaskWorker(session_factory=SessionMaker, max_workers=1)
    worker._f1_heartbeat_interval_sec = 0.0
    emitted: list[tuple[str, int, str]] = []
    orig_emit = worker._emit_stage

    def _spy_emit(sess, task_obj, st, prog, det):
        emitted.append((st, int(prog), str(det)))
        return orig_emit(sess, task_obj, st, prog, det)

    monkeypatch.setattr(worker, '_emit_stage', _spy_emit)
    try:
        worker.submit_check_task(tid, sync=True)
        assert any(
            st == 'checking' and prog == 55 and 'F4 正在逐条勾稽双书条款（已核验 1 / 2 条）' in det
            for st, prog, det in emitted
        )
        assert any(
            st == 'checking' and prog == 55 and 'F4 正在逐条勾稽双书条款（已核验 2 / 2 条）' in det
            for st, prog, det in emitted
        )
        s2 = SessionMaker()
        try:
            f1_manual = (
                s2.query(BidFinding)
                .filter_by(task_id=tid, source_module='F1', code='NEED_MANUAL')
                .all()
            )
            assert len(f1_manual) == 1
            assert f1_manual[0].severity == 'warning'
            assert '疑似分段失败' in f1_manual[0].message
        finally:
            s2.close()
    finally:
        _cleanup_task_deviation_artifacts(tid)
        worker.shutdown(wait=False)
        eng.dispose()


# ── B2: F4 压窗去重 + E48 前提条件句强制保留 + 默认并发 8 ─────────────────

def test_e49_b2_f4_prompt_compression_preserves_e48_conditional_and_concurrency_8():
    cond_sent = (
        '如采购的产品属于强制采购的，投标人必须为投标产品出具由国家确定的认证机构出具的、'
        '处于有效期之内的认证证书，否则其投标将被视为无效投标。'
    )
    giant_req = (
        '二、通用硬件与节能环保采购要求说明。'
        + ('常规功能性能说明条款细节。' * 120)
        + cond_sent
        + ('后续验收与档案移交补充约定。' * 120)
        + '请投标人严格执行上述全部规定。'
    )
    assert len(giant_req) > 3000
    giant_t_win = '前导章节标题。\n' + giant_req + '\n后置补充正文。'
    giant_b_win = '前置投标段落。\n' * 100 + '11 附件：节能产品、环境标志产品的证明材料（无）\n' + ('补充应答表行。\n' * 100)

    eff_win, eff_req, eff_bid = _compress_f4_prompt_inputs(
        giant_t_win,
        giant_req,
        giant_b_win,
        '11 附件：节能产品、环境标志产品的证明材料（无）',
    )
    assert len(eff_win) <= 500
    assert len(eff_req) <= 1500
    assert len(eff_bid) <= 1600
    assert '强制采购的' in eff_req and '视为无效投标' in eff_req
    assert '（无）' in eff_bid

    # 端到端在超长附条件条款上同时跑 LLM 与 0-Token 路径，均必须输出 NEED_MANUAL (warning)
    tender_full = giant_t_win
    bid_full = (
        '前置投标段落。\n' * 100
        + '11 附件：节能产品、环境标志产品的证明材料（无）\n'
        + giant_req
        + '\n'
        + ('补充应答表行。\n' * 100)
    )
    reqs = [{
        'mark': '',
        'clause_no': '二、',
        'text': giant_req,
        'full_text': giant_req,
        'start': tender_full.index(giant_req),
        'end': tender_full.index(giant_req) + len(giant_req),
        'kind': 'requirement',
    }]
    out_det = check_star_responses(tender_full, bid_full, requirements=reqs, client=None)
    assert any(f['code'] == 'NEED_MANUAL' and f['severity'] == 'warning' for f in out_det['findings'])

    seen_prompts: list[str] = []

    class _MisjudgeLLM:
        def chat(self, messages, model_tier='flash', timeout=None, retry_on_timeout=True):
            seen_prompts.append(messages[0]['content'])
            return SimpleNamespace(
                content=json.dumps({
                    'status': 'CONTRADICTION',
                    'tender_quote': '简称',
                    'bid_quote': '11 附件：节能产品、环境标志产品的证明材料（无）',
                    'reason': '未提供认证证书',
                }, ensure_ascii=False)
            )

    out_llm = check_star_responses(tender_full, bid_full, requirements=reqs, client=_MisjudgeLLM())
    assert len(seen_prompts[0]) < 4200
    assert '如采购的产品属于强制采购的' in seen_prompts[0]
    assert out_llm['results'][0]['status'] == 'NEED_MANUAL'
    assert out_llm['findings'][0]['code'] == 'NEED_MANUAL'
    assert out_llm['findings'][0]['severity'] == 'warning'
    assert out_llm['results'][0]['tender_quote'] == giant_req  # 长原文直留已溯源 raw_req_quote

    # 验证未设环境变量时默认并发 > 4（可达 8 线程）
    old_env = os.environ.pop('BIDGUARD_F4_CONCURRENCY', None)
    try:
        conc_t_lines: list[str] = []
        conc_b_lines: list[str] = []
        conc_reqs: list[dict] = []
        cursor = 0
        for i in range(1, 10):
            line = f"★{i}. 第{i}项核心并发指标要求系统吞吐量不少于 {1000 + i} TPS。"
            b_line = f"★{i}. 第{i}项核心并发指标要求系统吞吐量不少于 {1000 + i} TPS。（正响应）"
            conc_t_lines.append(line)
            conc_b_lines.append(b_line)
            conc_reqs.append({
                'mark': '★',
                'clause_no': f"★{i}.",
                'text': line,
                'full_text': line,
                'start': cursor,
                'end': cursor + len(line),
                'kind': 'requirement',
            })
            cursor += len(line) + 1
        conc_t = '\n'.join(conc_t_lines)
        conc_b = '\n'.join(conc_b_lines)

        lock = threading.Lock()
        active_now = [0]
        peak_active = [0]

        class _PeakProbeClient:
            def chat(self, messages, model_tier='flash', timeout=None, retry_on_timeout=True):
                with lock:
                    active_now[0] += 1
                    peak_active[0] = max(peak_active[0], active_now[0])
                time.sleep(0.08)
                with lock:
                    active_now[0] -= 1
                return SimpleNamespace(
                    content=json.dumps({
                        'status': 'RESPONSE_OK',
                        'tender_quote': '',
                        'bid_quote': '',
                        'reason': '正响应',
                    }, ensure_ascii=False)
                )

        check_star_responses(conc_t, conc_b, requirements=conc_reqs, client=_PeakProbeClient())
        assert peak_active[0] >= 5
    finally:
        if old_env is not None:
            os.environ['BIDGUARD_F4_CONCURRENCY'] = old_env


# ── B4: hybrid_retriever 32 条分批 embed 与失败降级 Level 1 ─────────────────

def test_e49_b4_hybrid_batch_32_and_embed_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(hybrid_mod, '_CACHE_DIR', tmp_path / 'emb_cache')
    reset_hybrid_stats()

    lines = [
        f"第{i:03d}条 常规办公协同模块功能描述与界面交互规范要求。"
        for i in range(1, 69)
    ] + [
        "第069条 投标响应内容：我方支持系统日志留存至少 180 天且具备双机热备能力。",
        "第070条 投标响应内容：双机热备切换时间不超过 30 秒且系统日志留存完整可审计。",
    ]
    doc_text = '\n'.join(lines)

    batch_sizes: list[int] = []

    class _BatchEmbedClient:
        models = {'embedding': 'emb-test'}

        def embed(self, texts, timeout=15.0):
            batch_sizes.append(len(texts))
            return [[1.0, 0.25, 0.1] for _ in texts]

    hits = hybrid_retrieve_windows('系统日志留存双机热备', doc_text, client=_BatchEmbedClient(), top_k=3)
    assert hits and hits[0]['level'] == 'level2_embedding_rerank'
    # 70 chunks -> 32 + 32 + 6，加上 query [1]
    assert batch_sizes == [32, 32, 6, 1]

    # 任一分批抛 TimeoutError 必须无痛降级 Level 1 BM25
    doc_text_2 = doc_text + '\n第071条 常规界面字体颜色规范。'
    fail_batches: list[int] = []

    class _FailSecondBatchClient:
        models = {'embedding': 'emb-test'}

        def embed(self, texts, timeout=15.0):
            fail_batches.append(len(texts))
            if len(fail_batches) == 2:
                raise TimeoutError('embed batch 2 timed out')
            return [[1.0, 0.25, 0.1] for _ in texts]

    hits_fb = hybrid_retrieve_windows('系统日志留存双机热备', doc_text_2, client=_FailSecondBatchClient(), top_k=3)
    assert hits_fb and hits_fb[0]['level'] == 'level1_bm25_synonym'
    assert fail_batches == [32, 32]

    # 验证 LLMClient.embed 兼容支持 timeout 与不支持 timeout 两种 OpenAI embeddings.create
    c1 = build_client_from_user_config(
        base_url='https://x.example/v1', api_key='k', model_flash='m1', model_embedding='e1'
    )
    c1.use_openai = True
    seen_timeouts: list = []

    class _EmbWithTimeout:
        def create(self, model, input, timeout=None):
            seen_timeouts.append(timeout)
            return SimpleNamespace(
                data=[SimpleNamespace(index=0, embedding=[0.1, 0.2])],
                usage=SimpleNamespace(prompt_tokens=2),
            )

    c1.client = SimpleNamespace(embeddings=_EmbWithTimeout())
    vecs = c1.embed(['测试文本'])
    assert vecs == [[0.1, 0.2]]
    assert seen_timeouts == [15.0]


# ── C1: 全量 14 组真语料角色判定 + POST /api/checks 422 传反拦截与清理 ──────

def test_e49_c1_role_swap_all_14_corpus_pairs():
    for name, tender_rel, bid_rel in CORPUS_14_PAIRS:
        t_path = ROOT / tender_rel
        b_path = ROOT / bid_rel
        if not (t_path.is_file() and b_path.is_file()):
            pytest.skip(f"缺少语料对 {name}")
        t_txt = parse_document(str(t_path), ocr_images=False).text
        b_txt = parse_document(str(b_path), ocr_images=False).text

        t_role = detect_tender_bid_role(t_txt)
        b_role = detect_tender_bid_role(b_txt)
        assert t_role['role'] == 'tender', f"{name} 招标书误判: {t_role}"
        assert b_role['role'] == 'bid', f"{name} 投标书误判: {b_role}"

        fwd = check_tender_bid_role_swap(t_txt, b_txt)
        rev = check_tender_bid_role_swap(b_txt, t_txt)
        assert fwd['is_reversed'] is False, f"{name} 正传被误拦: {fwd}"
        assert rev['is_reversed'] is True, f"{name} 反传漏检: {rev}"


def test_e49_c1_api_upload_swap_guard_and_cleanup(tmp_path):
    wx_t = ROOT / 'data/corpus/m0_samples/JSZC-320214-CXZX-G2026-0016_无锡新吴自然资源规划系统国产化改造.docx'
    wx_b = ROOT / 'data/corpus/sim_bids/投标文件_无锡新吴自然资源规划.docx'
    if wx_t.is_file() and wx_b.is_file():
        t_bytes = wx_t.read_bytes()
        b_bytes = wx_b.read_bytes()
        t_name = wx_t.name
        b_name = wx_b.name
    else:
        t_bytes = _make_docx_bytes([
            '公开招标文件\n第一章 招标公告\n第二章 投标人须知前附表\n第五章 评标办法\n'
            '评标委员会按照招标文件综合评分法评审。\n第六章 投标文件格式\n',
        ])
        b_bytes = _make_docx_bytes([
            '投标文件\n投标人名称：南京测试信息科技有限公司（公章）\n'
            '投 标 函\n致：无锡市政府采购中心\n我公司郑重声明完全响应招标文件全部条款。\n'
            '开标一览表 投标总报价：人民币 1,280,000.00 元\n技术偏离表 无偏离\n',
        ])
        t_name = 'tender.docx'
        b_name = 'bid.docx'

    db_file = tmp_path / 'e49_upload_guard.db'
    app = create_app(database_url=f"sqlite:///{db_file.as_posix()}", auto_init_db=True)
    tenant_upload_dir = (PROJECT_ROOT / 'data' / 'uploads' / '1').resolve()
    before_dirs = set(p.name for p in tenant_upload_dir.iterdir()) if tenant_upload_dir.is_dir() else set()
    created_ids: list[int] = []

    try:
        with TestClient(app) as tc:
            r_login = tc.post('/api/auth/login', json={'username': 'admin', 'password': 'BidGuard2026!'})
            assert r_login.status_code == 200
            hdrs = {'Authorization': f"Bearer {r_login.json()['token']}"}

            # 1) 传反顺序上传 -> 必须 <= 3 秒返回 422 ROLE_REVERSED，并彻底清理临时目录、不落库
            t0 = time.perf_counter()
            r_rev = tc.post(
                '/api/checks',
                headers=hdrs,
                files=[
                    ('tender_file', (b_name, b_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')),
                    ('bid_file', (t_name, t_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')),
                ],
                data={'title': '传反拦截测试'},
            )
            elapsed_rev = time.perf_counter() - t0
            assert r_rev.status_code == 422, r_rev.text
            assert elapsed_rev < 3.0, f"传反校验耗时过高: {elapsed_rev:.2f}s"
            detail = r_rev.json()['detail']
            assert detail['code'] == 'ROLE_REVERSED'
            assert detail['tender_detected_role'] == 'bid'
            assert detail['bid_detected_role'] == 'tender'
            assert tc.get('/api/checks', headers=hdrs).json()['total'] == 0
            after_rev_dirs = set(p.name for p in tenant_upload_dir.iterdir()) if tenant_upload_dir.is_dir() else set()
            assert after_rev_dirs == before_dirs

            # 2) ignore_role_check=true 逃生开关允许强制放行
            r_force = tc.post(
                '/api/checks',
                headers=hdrs,
                files=[
                    ('tender_file', (b_name, b_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')),
                    ('bid_file', (t_name, t_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')),
                ],
                data={'title': '强制忽略传反检查', 'ignore_role_check': 'true'},
            )
            assert r_force.status_code == 200, r_force.text
            created_ids.append(int(r_force.json()['id']))

            # 3) 正常顺序放行
            r_ok = tc.post(
                '/api/checks',
                headers=hdrs,
                files=[
                    ('tender_file', (t_name, t_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')),
                    ('bid_file', (b_name, b_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')),
                ],
                data={'title': '正传放行测试'},
            )
            assert r_ok.status_code == 200, r_ok.text
            created_ids.append(int(r_ok.json()['id']))
    finally:
        for cid in created_ids:
            import shutil
            d = tenant_upload_dir / str(cid)
            if d.is_dir():
                shutil.rmtree(d, ignore_errors=True)
