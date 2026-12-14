# -*- coding: utf-8 -*-
"""E54 · 全链路 Token 用量与参考成本统计卡验收测试（全量 0-Token Mock 离线可跑）。

覆盖：
1. 网关 Decimal 计价（Decimal(str) 零浮点尾差）、大小写不敏感匹配、未定价诚实降级、
   total_usage() 锁内深拷贝 by_model、chat_stream usage_estimated 时机、usage_hook 异常隔离；
2. tmp_path 文件型 WAL SQLite 并发写锁（8 线程 chat + embed）、关闭外层 session 后 SSE 场景安全落库、
   worker.py _reset_task_for_rerun 清空、delivered/cancelled/failed 三终态 llm_usage_json 回填及旧 Mock 兼容；
3. /api/reports/usage-summary 与 /api/reports/usage-logs/export 权限隔离（member 403）、
   tenant/all 作用域对比、Decimal 聚合、UTF-8 BOM CSV 防公式注入与 AuditLog('export_llm_usage')；
4. 老 14 表 SQLite 库运行 init_db() 自动补建 llm_usage_logs 且原表数据零丢失。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

from docx import Document
from fastapi.testclient import TestClient
from sqlalchemy import inspect
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from backend.auth import hash_password
import backend.database as db_mod
from backend.database import Base, get_engine, get_session_factory, init_db
from backend.main import create_app
from backend.models import AuditLog, BidCheckTask, LlmUsageLog, Tenant, User
from backend.worker import (
    BidTaskWorker,
    _build_task_llm_usage_payload,
    resolve_effective_llm_client,
)
from core.llm_gateway import LLMClient, get_effective_pricing_catalog


def _login_headers(tc: TestClient, username: str, password: str = 'BidGuard2026!') -> dict[str, str]:
    r = tc.post('/api/auth/login', json={'username': username, 'password': password})
    assert r.status_code == 200, r.text
    token = r.json()['token']
    return {'Authorization': f'Bearer {token}'}


def _make_fake_client(model_flash: str, model_flagship: str | None = None, pricing: dict | None = None, hook=None) -> LLMClient:
    cfg = {
        'provider': 'private',
        'base_url': 'http://10.0.2.81:3000/v1',
        'models': {
            'flash': model_flash,
            'flagship': model_flagship or model_flash,
            'embedding': 'Custom-Emb-1',
        },
        'pricing': {} if pricing is None else pricing,
    }
    client = LLMClient(cfg, 'fake-key', usage_hook=hook)
    client.use_openai = True
    return client


def test_e54_gateway_decimal_pricing_stream_estimate_deepcopy_and_hook_isolation():
    catalog = get_effective_pricing_catalog()
    assert catalog['currency'] == 'CNY'
    assert 'GLM-5.3-Flash' in catalog['models']
    assert 'DeepSeek-V4.1-Flash-1017' in catalog['models']

    events: list[dict] = []

    def _recording_hook(ev: dict) -> None:
        events.append(dict(ev))

    class _FakeCompletions:
        def create(self, **kwargs):
            if kwargs.get('stream'):
                # 根据输入区分“无 usage（走估算）”和“有 usage”
                msg_text = str(kwargs['messages'][0]['content'])
                if 'NO_USAGE' in msg_text:
                    return iter([
                        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content='你好世界'))], usage=None),
                    ])
                return iter([
                    SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content='OK'))], usage=None),
                    SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=500)),
                ])
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='reply'))],
                usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=1000),
            )

    class _FakeEmbeddings:
        def create(self, **kwargs):
            return SimpleNamespace(
                data=[SimpleNamespace(index=0, embedding=[0.1, 0.2])],
                usage=SimpleNamespace(prompt_tokens=200),
            )

    # 1. 大小写不敏感匹配 + Decimal 精确计算（GLM-5.3-Flash: 0.0008 / 0.0028 每千 Tokens）
    c_glm = _make_fake_client('glm-5.3-flash', hook=_recording_hook)
    c_glm.client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()), embeddings=_FakeEmbeddings())

    c_glm.chat([{'role': 'user', 'content': 'ping'}], model_tier='flash')
    # 1000*0.0008/1000 + 1000*0.0028/1000 = 0.003600
    assert events[-1]['estimated_cost'] == '0.003600'
    assert events[-1]['pricing_matched'] is True
    assert events[-1]['call_type'] == 'chat'
    assert events[-1]['usage_estimated'] is False

    # 2. 流式有 usage -> usage_estimated=False（1000*0.0008/1000 + 500*0.0028/1000 = 0.002200）
    list(c_glm.chat_stream([{'role': 'user', 'content': 'WITH_USAGE'}], model_tier='flash'))
    assert events[-1]['call_type'] == 'chat_stream'
    assert events[-1]['usage_estimated'] is False
    assert events[-1]['estimated_cost'] == '0.002200'

    # 3. 流式无 usage -> usage_estimated=True
    list(c_glm.chat_stream([{'role': 'user', 'content': 'NO_USAGE_STREAM_TEXT'}], model_tier='flash'))
    assert events[-1]['call_type'] == 'chat_stream'
    assert events[-1]['usage_estimated'] is True

    # 4. DeepSeek-V4.1-Flash-1017: 0.002 / 0.008 每千 Tokens
    c_ds = _make_fake_client('DeepSeek-V4.1-Flash-1017', hook=_recording_hook)
    c_ds.client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()), embeddings=_FakeEmbeddings())
    c_ds.chat([{'role': 'user', 'content': 'ds'}], model_tier='flash')
    assert events[-1]['estimated_cost'] == '0.010000'
    assert events[-1]['pricing_matched'] is True

    # 5. 未知私有模型 -> pricing_matched=False, estimated_cost=None, unpriced_calls == 1
    c_unknown = _make_fake_client('Custom-Local-7B', hook=_recording_hook)
    c_unknown.client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()), embeddings=_FakeEmbeddings())
    c_unknown.chat([{'role': 'user', 'content': 'unk'}], model_tier='flash')
    assert events[-1]['pricing_matched'] is False
    assert events[-1]['estimated_cost'] is None
    unk_usage = c_unknown.total_usage()
    assert unk_usage['unpriced_calls'] == 1
    assert unk_usage['priced_calls'] == 0
    assert unk_usage['cost_decimal'] == '0.000000'

    # 6. total_usage() 深拷贝保护（修改返回快照不影响内部状态）
    snap = c_glm.total_usage()
    snap['by_model']['glm-5.3-flash']['calls'] = 99999
    snap2 = c_glm.total_usage()
    assert snap2['by_model']['glm-5.3-flash']['calls'] == 3

    # 7. usage_hook 抛异常被隔离，chat / chat_stream / embed 均正常返回
    def _boom_hook(_ev: dict) -> None:
        raise RuntimeError('db write boom')

    c_glm.set_usage_hook(_boom_hook)
    assert c_glm.chat([{'role': 'user', 'content': 'ok'}]).content == 'reply'
    assert list(c_glm.chat_stream([{'role': 'user', 'content': 'WITH_USAGE'}]))[-1]['type'] == 'final'
    assert len(c_glm.embed(['hello'])) == 1


def test_e54_wal_sqlite_concurrency_closed_session_and_worker_terminal_usage(tmp_path: Path, monkeypatch):
    monkeypatch.setenv('PRIVATE_API_KEY', 'sk-test-e54-private')
    monkeypatch.setenv('MODEL_ENV', 'prod')
    monkeypatch.delenv('BIDGUARD_FORCE_ZERO_TOKEN', raising=False)

    db_file = tmp_path / 'e54_wal.db'
    eng = init_db(f"sqlite:///{db_file.as_posix()}", seed=False)
    SessionMaker = get_session_factory(eng)

    # 1. 准备租户与用户
    s_init = SessionMaker()
    tenant = s_init.query(Tenant).first()
    user = s_init.query(User).first()
    assert tenant is not None and user is not None
    tid, uid = int(tenant.id), int(user.id)

    # 模拟外层 session 关闭后再执行流式/并发调用（qa.py SSE 场景）
    client, status = resolve_effective_llm_client(
        s_init,
        uid,
        tenant_id=tid,
        module='qa',
        target_id='qa:88',
    )
    assert status == 'done' and client is not None
    s_init.rollback()
    s_init.close()

    class _FastFakeCompletions:
        def create(self, **_kwargs):
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='ok'))],
                usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50),
            )

    class _FastFakeEmbeddings:
        def create(self, **kwargs):
            return SimpleNamespace(
                data=[SimpleNamespace(index=i, embedding=[0.2, 0.3]) for i in range(len(kwargs['input']))],
                usage=SimpleNamespace(prompt_tokens=40),
            )

    client.use_openai = True
    client.client = SimpleNamespace(
        chat=SimpleNamespace(completions=_FastFakeCompletions()),
        embeddings=_FastFakeEmbeddings(),
    )
    client.models['embedding'] = 'Custom-Emb-1'

    def _run_one(i: int) -> None:
        client.chat([{'role': 'user', 'content': f'msg {i}'}], model_tier='flash')
        if i % 2 == 0:
            client.embed([f'doc {i}'])

    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(_run_one, i) for i in range(16)]
        for f in futs:
            f.result()

    # 校验全部 16 chat + 8 embed = 24 条记录完整落盘无丢失
    s_chk = SessionMaker()
    try:
        rows = s_chk.query(LlmUsageLog).filter_by(tenant_id=tid, module='qa', target_id='qa:88').all()
        assert len(rows) == 24
        chat_rows = [r for r in rows if r.call_type == 'chat']
        emb_rows = [r for r in rows if r.call_type == 'embed']
        assert len(chat_rows) == 16
        assert len(emb_rows) == 8
        assert all(r.pricing_matched is True and r.estimated_cost is not None for r in chat_rows)
        assert all(r.pricing_matched is False and r.estimated_cost is None for r in emb_rows)
    finally:
        s_chk.close()

    # 2. 简陋旧 Mock 返回兼容校验
    mock_stub = SimpleNamespace(total_usage=lambda: {'calls': 3})
    legacy_payload = _build_task_llm_usage_payload(mock_stub, 'done')
    assert legacy_payload['llm_status'] == 'done'
    assert legacy_payload['calls'] == 3
    assert legacy_payload['total_tokens'] == 0
    assert legacy_payload['pricing_matched'] is False
    assert legacy_payload['estimated_cost'] is None

    # 3. 验证 worker._reset_task_for_rerun 清空旧 llm_usage_json 及 delivered/failed 终态写入
    tender_p = tmp_path / 't.docx'
    bid_p = tmp_path / 'b.docx'
    dt = Document()
    dt.add_paragraph('第一章 招标公告\n预算金额：50万元。\n★1. 质保期不少于 1 年。')
    dt.save(str(tender_p))
    db_doc = Document()
    db_doc.add_paragraph('投标函\n投标总价：48万元。\n完全响应质保期1年要求。')
    db_doc.save(str(bid_p))

    s_t = SessionMaker()
    task = BidCheckTask(
        tenant_id=tid,
        user_id=uid,
        task_type='pre_check',
        title='E54用量回填测试',
        status='delivered',
        progress=100,
        tender_filename='t.docx',
        bid_filename='b.docx',
        tender_path=str(tender_p),
        bid_path=str(bid_p),
        llm_usage_json={'llm_status': 'done', 'total_tokens': 9999},
    )
    s_t.add(task)
    s_t.commit()
    task_id = int(task.id)
    s_t.close()

    worker = BidTaskWorker(session_factory=SessionMaker)
    worker._reset_task_for_rerun(task_id)
    s_after_reset = SessionMaker()
    assert s_after_reset.query(BidCheckTask).filter_by(id=task_id).one().llm_usage_json is None
    s_after_reset.close()

    # 让 worker 跑失败路径（指向缺失文件）验证 failed 终态也写 llm_usage_json
    s_fail = SessionMaker()
    t_fail = s_fail.query(BidCheckTask).filter_by(id=task_id).one()
    t_fail.tender_path = str(tmp_path / 'missing.docx')
    s_fail.commit()
    s_fail.close()
    worker.submit_check_task(task_id, sync=True)
    s_fail_chk = SessionMaker()
    t_after_fail = s_fail_chk.query(BidCheckTask).filter_by(id=task_id).one()
    assert t_after_fail.status == 'failed'
    assert isinstance(t_after_fail.llm_usage_json, dict)
    assert t_after_fail.llm_usage_json['llm_status'] == 'skipped'
    s_fail_chk.close()

    # delivered 路径：mock resolve_effective_llm_client 返回带用量 client
    class _StubTrackedClient:
        def set_usage_hook(self, _cb):
            pass

        def total_usage(self):
            return {
                'prompt_tokens': 1200,
                'completion_tokens': 300,
                'total_tokens': 1500,
                'cost_decimal': '0.004800',
                'currency': 'CNY',
                'calls': 2,
                'priced_calls': 2,
                'unpriced_calls': 0,
                'by_model': {'DeepSeek-V4.1-Flash-1017': {'calls': 2, 'prompt_tokens': 1200, 'completion_tokens': 300, 'total_tokens': 1500, 'cost_decimal': '0.004800', 'pricing_matched': True}},
            }

    import backend.worker as worker_mod
    monkeypatch.setattr(worker_mod, 'resolve_effective_llm_client', lambda *a, **kw: (_StubTrackedClient(), 'done'))
    monkeypatch.setattr(worker_mod, 'extract_tender_with_llm', lambda *a, **kw: {
        'marked_clauses': [], 'invalid_bid_clauses': [], 'qualification_hits': [], 'compliance_hits': [],
        'required_certificates': [], 'scoring_tables': [], 'blind_bid_info': {}, 'score_conservation': {},
    })
    monkeypatch.setattr(worker_mod, 'run_response_check', lambda *a, **kw: {'results': [], 'contradictions': []})

    s_ok = SessionMaker()
    t_ok = s_ok.query(BidCheckTask).filter_by(id=task_id).one()
    t_ok.tender_path = str(tender_p)
    s_ok.commit()
    s_ok.close()

    worker.submit_check_task(task_id, sync=True)
    s_ok_chk = SessionMaker()
    t_done = s_ok_chk.query(BidCheckTask).filter_by(id=task_id).one()
    assert t_done.status == 'delivered'
    assert t_done.llm_usage_json['total_tokens'] == 1500
    assert t_done.llm_usage_json['prompt_tokens'] == 1200
    assert t_done.llm_usage_json['completion_tokens'] == 300
    assert t_done.llm_usage_json['estimated_cost'] == '0.00'
    assert t_done.llm_usage_json['estimated_cost_exact'] == '0.0048'
    assert t_done.llm_usage_json['pricing_matched'] is True
    s_ok_chk.close()

    # cancelled 路径：中断时也写入已消耗的 llm_usage_json
    def _cancel_mid_f1(*a, **kw):
        from backend.worker import _PipelineCancelled
        raise _PipelineCancelled('用户中断')

    monkeypatch.setattr(worker_mod, 'extract_tender_with_llm', _cancel_mid_f1)
    worker.submit_check_task(task_id, sync=True)
    s_c_chk = SessionMaker()
    t_cancelled = s_c_chk.query(BidCheckTask).filter_by(id=task_id).one()
    assert t_cancelled.status == 'failed'
    assert t_cancelled.error_msg == '用户中断'
    assert t_cancelled.llm_usage_json['total_tokens'] == 1500
    assert t_cancelled.llm_usage_json['llm_status'] == 'done'
    s_c_chk.close()
    eng.dispose()


def test_e54_admin_usage_summary_rbac_isolation_and_csv_export(tmp_path: Path):
    db_file = tmp_path / 'e54_api.db'
    db_url = f"sqlite:///{db_file.as_posix()}"
    app = create_app(database_url=db_url, auto_init_db=True)

    with TestClient(app) as tc:
        admin_h = _login_headers(tc, 'admin', 'BidGuard2026!')

        # 造第二部门 + 普通成员 + 多模型/跨天/注入模型名日志
        sess = db_mod.SessionLocal()
        try:
            t1 = sess.query(Tenant).filter_by(id=1).one()
            t2 = Tenant(name='华东测试部', is_active=True)
            sess.add(t2)
            sess.flush()
            member = User(
                tenant_id=t1.id,
                username='e54_member',
                password_hash=hash_password('Member123!'),
                display_name='普通专员',
                role='member',
                is_active=True,
            )
            sess.add(member)
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            sess.add_all([
                LlmUsageLog(
                    tenant_id=t1.id, user_id=1, module='check', target_id='task:1',
                    call_type='chat', model_name='GLM-5.3-Flash',
                    prompt_tokens=1000, completion_tokens=1000, total_tokens=2000,
                    estimated_cost=Decimal('0.003600'), currency='CNY',
                    pricing_matched=True, usage_estimated=False, created_at=now,
                ),
                LlmUsageLog(
                    tenant_id=t1.id, user_id=1, module='qa', target_id='qa:2',
                    call_type='chat_stream', model_name='=CMD()',
                    prompt_tokens=500, completion_tokens=100, total_tokens=600,
                    estimated_cost=None, currency='CNY',
                    pricing_matched=False, usage_estimated=True, created_at=now - timedelta(days=1),
                ),
                LlmUsageLog(
                    tenant_id=t2.id, user_id=None, module='composer', target_id='draft:3',
                    call_type='chat', model_name='DeepSeek-V4.1-Flash-1017',
                    prompt_tokens=2000, completion_tokens=1000, total_tokens=3000,
                    estimated_cost=Decimal('0.012000'), currency='CNY',
                    pricing_matched=True, usage_estimated=False, created_at=now - timedelta(days=40),
                ),
            ])
            sess.commit()
        finally:
            sess.close()

        member_h = _login_headers(tc, 'e54_member', 'Member123!')

        # 1. member 严格 403
        assert tc.get('/api/reports/usage-summary', headers=member_h).status_code == 403
        assert tc.get('/api/reports/usage-logs/export', headers=member_h).status_code == 403

        # 2. admin 默认本部门近 30 天
        r_t1 = tc.get('/api/reports/usage-summary?days=30&scope=tenant', headers=admin_h)
        assert r_t1.status_code == 200, r_t1.text
        d1 = r_t1.json()
        assert d1['total_calls'] == 2
        assert d1['total_tokens'] == 2600
        assert d1['priced_calls'] == 1
        assert d1['unpriced_calls'] == 1
        assert d1['estimated_token_calls'] == 1
        assert d1['estimated_cost'] == '0.00'
        assert d1['estimated_cost_exact'] == '0.0036'
        assert len(d1['by_tenant']) == 1
        assert len(d1['by_module']) == 2
        assert len(d1['daily_trend']) == 2

        # 3. admin 全部门历史对比（days=0）
        r_all = tc.get('/api/reports/usage-summary?days=0&scope=all', headers=admin_h)
        assert r_all.status_code == 200, r_all.text
        da = r_all.json()
        assert da['total_calls'] == 3
        assert da['total_tokens'] == 5600
        assert da['estimated_cost'] == '0.02'
        assert da['estimated_cost_exact'] == '0.0156'
        assert len(da['by_tenant']) == 2

        # 4. CSV 导出 UTF-8 BOM + 公式注入转义 + AuditLog
        r_csv = tc.get('/api/reports/usage-logs/export?days=0&scope=all', headers=admin_h)
        assert r_csv.status_code == 200
        raw_bytes = r_csv.content
        assert raw_bytes.startswith(b'\xef\xbb\xbf')
        text = raw_bytes.decode('utf-8-sig')
        assert "'=CMD()" in text
        assert 'GLM-5.3-Flash' in text
        assert 'DeepSeek-V4.1-Flash-1017' in text

        s_aud = db_mod.SessionLocal()
        try:
            aud = s_aud.query(AuditLog).filter_by(action='export_llm_usage').first()
            assert aud is not None
            assert aud.detail_json['exported_count'] == 3
        finally:
            s_aud.close()


def test_e54_legacy_14_table_db_upgrades_cleanly(tmp_path: Path):
    legacy_db = tmp_path / 'legacy_14.db'
    eng_old = get_engine(f"sqlite:///{legacy_db.as_posix()}")
    # 先用当前 metadata 建表并写入一条租户，再模拟删掉 llm_usage_logs 回到 14 表老库
    Base.metadata.create_all(bind=eng_old)
    with eng_old.begin() as conn:
        conn.exec_driver_sql("INSERT INTO tenants (name, is_active, created_at, updated_at) VALUES ('老库保留部门', 1, '2026-01-01', '2026-01-01')")
        conn.exec_driver_sql("DROP TABLE llm_usage_logs")
    eng_old.dispose()

    conn_chk = sqlite3.connect(str(legacy_db))
    tbls_before = {r[0] for r in conn_chk.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert 'llm_usage_logs' not in tbls_before
    conn_chk.close()

    eng_new = init_db(f"sqlite:///{legacy_db.as_posix()}", seed=False)
    tbls_after = set(inspect(eng_new).get_table_names())
    assert 'llm_usage_logs' in tbls_after
    assert len(tbls_after) == 15

    with eng_new.connect() as conn:
        names = [r[0] for r in conn.exec_driver_sql("SELECT name FROM tenants").fetchall()]
        assert '老库保留部门' in names
    eng_new.dispose()
