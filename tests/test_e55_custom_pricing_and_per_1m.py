# -*- coding: utf-8 -*-
"""E55 · 自定义模型单价配置与百万 Token 计价口径升级卡验收测试（全量 0-Token 离线可跑）。

覆盖：
1. config/models.yaml 切换元/百万 Tokens 后 catalog 结构（含 unit 与新旧键）、去尾零格式化、
   旧千 Token 键 ×1000 兼容与新键优先解析；
2. 三层单价优先级（用户自定义 > models.yaml > 未定价）、部分自定义回退、显式填 0 免费语义、
   以及 _resolve_model_pricing 忽略 currency/unit 元信息键；
3. 老库平滑加列 ensure_user_model_configs_e55_columns / apply_sqlite_pragmas 与旧行 NULL 防御；
4. /api/model-config 校验 422、Optional 保留/覆盖语义、GET 未配置也返回 default_pricing_catalog；
5. resolve_effective_llm_client 透传自定义单价触发计费，/api/reports/usage-summary 的
   pricing_unit / pricing_source 三态与统一免责声明。
"""
from __future__ import annotations

from decimal import Decimal
import os
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import backend.database as db_mod
from backend.database import Base, get_engine, get_session_factory, init_db
from backend.main import create_app
from backend.models import (
    AuditLog,
    LlmUsageLog,
    Tenant,
    User,
    UserModelConfig,
    ensure_user_model_configs_e55_columns,
)
from backend.routers.model_config import _row_to_out
from backend.worker import resolve_effective_llm_client
from backend.utils.crypto import encrypt_api_key
from core.llm_gateway import (
    LLMClient,
    _parse_pricing_entry,
    _resolve_model_pricing,
    build_client_from_user_config,
    get_effective_pricing_catalog,
)


class _FakeCompletions:
    """固定返回 1000 输入 + 1000 输出 Tokens，便于精确核验不同单价下的成本。"""

    def create(self, **_kwargs):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content='ok'))],
            usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=1000),
        )


class _FakeEmbeddings:
    def create(self, **kwargs):
        return SimpleNamespace(
            data=[SimpleNamespace(index=i, embedding=[0.1, 0.2]) for i in range(len(kwargs['input']))],
            usage=SimpleNamespace(prompt_tokens=40),
        )


def _attach_fake_client(client: LLMClient) -> LLMClient:
    client.use_openai = True
    client.client = SimpleNamespace(
        chat=SimpleNamespace(completions=_FakeCompletions()),
        embeddings=_FakeEmbeddings(),
    )
    return client


def _login_headers(tc: TestClient, username: str, password: str) -> dict[str, str]:
    r = tc.post('/api/auth/login', json={'username': username, 'password': password})
    assert r.status_code == 200, r.text
    return {'Authorization': f"Bearer {r.json()['token']}"}


# ── 1. Catalog 百万口径、去尾零、旧键兼容 ───────────────────────────────────

def test_e55_catalog_per_1m_formatting_and_legacy_parsing():
    catalog = get_effective_pricing_catalog()
    assert catalog['currency'] == 'CNY'
    assert catalog['unit'] == 'per_1m_tokens'
    models = catalog['models']
    assert models['GLM-5.3-Flash'] == {
        'prompt_per_1m': '0.8',
        'completion_per_1m': '2.8',
        'prompt': '0.0008',
        'completion': '0.0028',
    }
    assert models['DeepSeek-V4.1-Flash-1017'] == {
        'prompt_per_1m': '2',
        'completion_per_1m': '8',
        'prompt': '0.002',
        'completion': '0.008',
    }
    assert models['GLM-5.2-Inner'] == {
        'prompt_per_1m': '0.028',
        'completion_per_1m': '0.1',
        'prompt': '0.000028',
        'completion': '0.0001',
    }

    # 新键优先；新键一侧为 None 且另一侧也无效时回落旧键 ×1000；旧键单边补 0
    assert _parse_pricing_entry({'prompt': 0.002, 'completion': 0.008}) == (Decimal('2'), Decimal('8'))
    assert _parse_pricing_entry({'prompt_per_1m': '1.5', 'completion_per_1m': '6.0'}) == (
        Decimal('1.5'), Decimal('6'),
    )
    assert _parse_pricing_entry({'prompt_per_1m': None, 'prompt': 0.002, 'completion': 0.008}) == (
        Decimal('2'), Decimal('8'),
    )
    assert _parse_pricing_entry({'prompt': 0.002}) == (Decimal('2'), Decimal('0'))
    assert _parse_pricing_entry({'prompt_per_1m': '1.5'}) == (Decimal('1.5'), Decimal('0'))
    assert _parse_pricing_entry({'unit': 'per_1m_tokens'}) is None
    assert _parse_pricing_entry('not-a-dict') is None

    # 元信息键 currency/unit 不得被误判为实例模型，仍应回退 catalog 命中
    events: list[dict] = []
    c_meta = LLMClient(
        {
            'models': {'flash': 'GLM-5.3-Flash'},
            'pricing': {'currency': 'CNY', 'unit': 'per_1m_tokens'},
        },
        'sk-test',
        usage_hook=events.append,
    )
    _attach_fake_client(c_meta)
    c_meta.chat([{'role': 'user', 'content': 'meta'}], model_tier='flash')
    assert events[-1]['pricing_matched'] is True
    assert events[-1]['estimated_cost'] == '0.003600'

    # 三种模型百万口径精确计费与 E54 数值完全一致
    for model_name, expected in (
        ('GLM-5.3-Flash', '0.003600'),
        ('DeepSeek-V4.1-Flash-1017', '0.010000'),
        ('GLM-5.2-Inner', '0.000128'),
    ):
        c = LLMClient({'models': {'flash': model_name}, 'pricing': {}}, 'sk-test', usage_hook=events.append)
        _attach_fake_client(c)
        c.chat([{'role': 'user', 'content': 'per1m'}], model_tier='flash')
        assert events[-1]['estimated_cost'] == expected
        assert events[-1]['pricing_matched'] is True

    # 旧千 Token 字典直接注入 LLMClient 仍精确算费
    c_legacy = LLMClient(
        {
            'models': {'flash': 'Legacy-Model'},
            'pricing': {'Legacy-Model': {'prompt': '0.002', 'completion': '0.008'}},
        },
        'sk-test',
        usage_hook=events.append,
    )
    _attach_fake_client(c_legacy)
    c_legacy.chat([{'role': 'user', 'content': 'legacy'}], model_tier='flash')
    assert events[-1]['estimated_cost'] == '0.010000'
    assert events[-1]['pricing_matched'] is True


def test_e55_catalog_fallback_paths_include_unit(tmp_path: Path, monkeypatch):
    import core.llm_gateway as gw

    monkeypatch.setattr(gw, 'CONFIG_PATH', tmp_path / 'missing_models.yaml')
    cat_missing = get_effective_pricing_catalog()
    assert cat_missing == {'currency': 'CNY', 'unit': 'per_1m_tokens', 'models': {}}

    bad_yaml = tmp_path / 'bad_models.yaml'
    bad_yaml.write_text('envs: []\n', encoding='utf-8', newline='\n')
    monkeypatch.setattr(gw, 'CONFIG_PATH', bad_yaml)
    cat_bad = get_effective_pricing_catalog()
    assert cat_bad['unit'] == 'per_1m_tokens'
    assert cat_bad['models'] == {}


# ── 2. 三层优先级、部分自定义回退与显式 0 免费 ─────────────────────────────

def test_e55_three_layer_priority_partial_fallback_and_zero_price():
    events: list[dict] = []
    client = build_client_from_user_config(
        base_url='http://10.0.2.81:3000/v1',
        api_key='sk-test',
        model_flash='DeepSeek-V4.1-Flash-1017',
        model_flagship='Qwen3-32B-Local',
        custom_pricing={
            'Qwen3-32B-Local': {'prompt_per_1m': '1.5', 'completion_per_1m': '6.0'},
        },
    )
    assert client._pricing_fallback_to_catalog is True
    client.set_usage_hook(events.append)
    _attach_fake_client(client)

    # flagship 命中用户自定义单价：1000*1.5/1e6 + 1000*6/1e6 = 0.007500
    client.chat([{'role': 'user', 'content': 'custom'}], model_tier='flagship')
    assert events[-1]['estimated_cost'] == '0.007500'
    assert events[-1]['pricing_matched'] is True

    # flash 未自定义 -> 回退 models.yaml 预设价：0.002 + 0.008 = 0.010000
    client.chat([{'role': 'user', 'content': 'catalog'}], model_tier='flash')
    assert events[-1]['estimated_cost'] == '0.010000'
    assert events[-1]['pricing_matched'] is True

    # 显式填 0 -> pricing_matched=True, estimated_cost='0.000000', unpriced_calls=0
    c_zero = build_client_from_user_config(
        base_url='http://10.0.2.81:3000/v1',
        api_key='sk-test',
        model_flash='Free-Local-7B',
        custom_pricing={
            'Free-Local-7B': {'prompt_per_1m': '0', 'completion_per_1m': '0'},
        },
    )
    c_zero.set_usage_hook(events.append)
    _attach_fake_client(c_zero)
    c_zero.chat([{'role': 'user', 'content': 'free'}], model_tier='flash')
    assert events[-1]['pricing_matched'] is True
    assert events[-1]['estimated_cost'] == '0.000000'
    usage = c_zero.total_usage()
    assert usage['priced_calls'] == 1
    assert usage['unpriced_calls'] == 0
    assert usage['cost_decimal'] == '0.000000'

    # 未配置且 catalog 也无 -> 未定价
    c_unknown = build_client_from_user_config(
        base_url='http://10.0.2.81:3000/v1',
        api_key='sk-test',
        model_flash='Unknown-Private-9B',
    )
    c_unknown.set_usage_hook(events.append)
    _attach_fake_client(c_unknown)
    c_unknown.chat([{'role': 'user', 'content': 'unknown'}], model_tier='flash')
    assert events[-1]['pricing_matched'] is False
    assert events[-1]['estimated_cost'] is None
    assert c_unknown.total_usage()['unpriced_calls'] == 1

    # _resolve_model_pricing 对 fallback_to_catalog 开关与 meta 键的显式校验
    p = _resolve_model_pricing(
        {'currency': 'CNY', 'unit': 'per_1m_tokens'},
        'DeepSeek-V4.1-Flash-1017',
    )
    assert p[2] is True and p[0] == Decimal('2') and p[1] == Decimal('8')


# ── 3. 老库平滑加列、PRAGMA 旁路与旧行 NULL 防御 ────────────────────────────

def test_e55_legacy_db_migration_pragma_and_none_guard(tmp_path: Path):
    assert len(Base.metadata.tables) == 15

    # (a) 裸 ensure 函数补列 + 幂等
    legacy_engine = create_engine('sqlite:///:memory:')
    with legacy_engine.begin() as conn:
        conn.execute(
            text(
                'CREATE TABLE user_model_configs ('
                'id INTEGER PRIMARY KEY AUTOINCREMENT, '
                'user_id INTEGER NOT NULL UNIQUE, '
                'base_url VARCHAR(256) NOT NULL, '
                'api_key_encrypted TEXT NOT NULL, '
                'model_flash VARCHAR(128) NOT NULL, '
                'model_flagship VARCHAR(128), '
                'supports_reasoning_effort BOOLEAN NOT NULL DEFAULT 0'
                ')'
            )
        )
    added = ensure_user_model_configs_e55_columns(legacy_engine)
    assert added == ['custom_pricing_json']
    assert ensure_user_model_configs_e55_columns(legacy_engine) == []
    legacy_engine.dispose()

    # (b) get_engine -> apply_sqlite_pragmas 连接旁路自动补列
    legacy_db = tmp_path / 'legacy_e55_pragma.db'
    conn = sqlite3.connect(str(legacy_db))
    conn.execute(
        'CREATE TABLE user_model_configs ('
        'id INTEGER PRIMARY KEY AUTOINCREMENT, '
        'user_id INTEGER NOT NULL UNIQUE, '
        'base_url VARCHAR(256) NOT NULL, '
        'api_key_encrypted TEXT NOT NULL, '
        'model_flash VARCHAR(128) NOT NULL, '
        'model_flagship VARCHAR(128), '
        'supports_reasoning_effort BOOLEAN NOT NULL DEFAULT 0'
        ')'
    )
    conn.commit()
    conn.close()
    eng = get_engine(f"sqlite:///{legacy_db.as_posix()}")
    try:
        with eng.connect() as c:
            c.exec_driver_sql('SELECT 1')
        cols = {col['name'] for col in inspect(eng).get_columns('user_model_configs')}
        assert 'custom_pricing_json' in cols
    finally:
        eng.dispose()

    # (c) 旧行 NULL 读取防御：老库补列后旧行读出 None，_row_to_out 返回空自定义单价 + 默认目录
    mem_engine = create_engine('sqlite:///:memory:')
    with mem_engine.begin() as conn:
        conn.execute(
            text(
                'CREATE TABLE user_model_configs ('
                'id INTEGER PRIMARY KEY AUTOINCREMENT, '
                'user_id INTEGER NOT NULL UNIQUE, '
                'base_url VARCHAR(256) NOT NULL, '
                'api_key_encrypted TEXT NOT NULL, '
                'model_flash VARCHAR(128) NOT NULL, '
                'model_flagship VARCHAR(128), '
                'model_embedding VARCHAR(128), '
                'supports_reasoning_effort BOOLEAN NOT NULL DEFAULT 0, '
                'supports_vision BOOLEAN NOT NULL DEFAULT 0, '
                'created_at DATETIME, updated_at DATETIME'
                ')'
            )
        )
    assert ensure_user_model_configs_e55_columns(mem_engine) == ['custom_pricing_json']
    SessionMaker = sessionmaker(bind=mem_engine, autocommit=False, autoflush=False)
    with SessionMaker() as s:
        s.execute(
            text(
                'INSERT INTO user_model_configs '
                '(user_id, base_url, api_key_encrypted, model_flash, model_flagship, '
                'supports_reasoning_effort, supports_vision) '
                'VALUES (1, :url, :enc, :flash, :flash, 0, 0)'
            ),
            {
                'url': 'http://10.0.2.81:3000/v1',
                'enc': encrypt_api_key('sk-e55-none-9988'),
                'flash': 'GLM-5.3-Flash',
            },
        )
        s.commit()
        old_row = s.query(UserModelConfig).filter_by(user_id=1).one()
        assert old_row.custom_pricing_json is None
        out = _row_to_out(old_row)
        assert out.configured is True
        assert out.custom_pricing == {}
        assert out.default_pricing_catalog.get('unit') == 'per_1m_tokens'
        assert 'GLM-5.3-Flash' in out.default_pricing_catalog.get('models', {})
    mem_engine.dispose()


# ── 4. /api/model-config 校验、保留/清空语义与默认目录回显 ──────────────────

def test_e55_model_config_api_validation_and_persistence(tmp_path: Path):
    db_file = tmp_path / 'e55_model_config_api.db'
    app = create_app(database_url=f"sqlite:///{db_file.as_posix()}", auto_init_db=True)

    with TestClient(app) as tc:
        headers = _login_headers(tc, 'admin', 'BidGuard2026!')

        # 1. 未配置时也返回 default_pricing_catalog
        r0 = tc.get('/api/model-config', headers=headers)
        assert r0.status_code == 200, r0.text
        d0 = r0.json()
        assert d0['configured'] is False
        assert d0['custom_pricing'] == {}
        assert d0['default_pricing_catalog']['unit'] == 'per_1m_tokens'
        assert d0['default_pricing_catalog']['models']['GLM-5.3-Flash']['prompt_per_1m'] == '0.8'

        base_payload = {
            'base_url': 'http://10.0.2.81:3000/v1',
            'api_key': 'sk-e55-model-config-key-1234',
            'model_flash': 'Qwen3-32B-Local',
            'model_flagship': 'GLM-5.3-Flash',
            'model_embedding': 'BAAI/bge-m3',
            'supports_reasoning_effort': False,
            'supports_vision': False,
        }

        # 2. 非法单价一律 422
        invalid_cases = [
            {'Demo-Model': {'prompt_per_1m': '-1'}},
            {'Demo-Model': {'prompt_per_1m': 'NaN'}},
            {'Demo-Model': {'completion_per_1m': 'Infinity'}},
            {'Demo-Model': {'prompt_per_1m': '100000.000001'}},
            {'Demo-Model': {'prompt_per_1m': '0.1234567'}},
            {'A' * 129: {'prompt_per_1m': '1'}},
            {f'Model-{i}': {'prompt_per_1m': '1'} for i in range(17)},
        ]
        for bad in invalid_cases:
            r_bad = tc.put('/api/model-config', headers=headers, json={**base_payload, 'custom_pricing': bad})
            assert r_bad.status_code == 422, f'应拒绝非法单价 {bad!r}: {r_bad.status_code} {r_bad.text}'

        # 3. 合法保存：去空白/去尾零、单边补 0、全空剔除；显式 0 保留
        r_save = tc.put(
            '/api/model-config',
            headers=headers,
            json={
                **base_payload,
                'custom_pricing': {
                    '  Qwen3-32B-Local  ': {'prompt_per_1m': '1.500000', 'completion_per_1m': ' 6.0 '},
                    'DeepSeek-V4.1-Flash-1017': {'prompt_per_1m': '2', 'completion_per_1m': ''},
                    'Free-Local-7B': {'prompt_per_1m': '0', 'completion_per_1m': '0'},
                    'Blank-Model': {'prompt_per_1m': '   ', 'completion_per_1m': None},
                },
            },
        )
        assert r_save.status_code == 200, r_save.text
        saved = r_save.json()
        assert saved['custom_pricing'] == {
            'Qwen3-32B-Local': {'prompt_per_1m': '1.5', 'completion_per_1m': '6'},
            'DeepSeek-V4.1-Flash-1017': {'prompt_per_1m': '2', 'completion_per_1m': '0'},
            'Free-Local-7B': {'prompt_per_1m': '0', 'completion_per_1m': '0'},
        }
        assert saved['default_pricing_catalog']['unit'] == 'per_1m_tokens'

        # GET 回显一致，审计记录模型数
        r_get = tc.get('/api/model-config', headers=headers)
        assert r_get.status_code == 200
        assert r_get.json()['custom_pricing'] == saved['custom_pricing']

        with db_mod.SessionLocal() as sess:
            aud = (
                sess.query(AuditLog)
                .filter_by(action='model_config_save')
                .order_by(AuditLog.id.desc())
                .first()
            )
            assert aud is not None
            assert aud.detail_json.get('custom_pricing_models') == 3

        # 4. 再次 PUT 不传 custom_pricing（None）-> 保留库内旧值
        r_keep = tc.put(
            '/api/model-config',
            headers=headers,
            json={
                'base_url': 'http://10.0.2.81:3000/v1',
                'model_flash': 'Qwen3-32B-Local',
                'model_flagship': 'GLM-5.3-Flash',
                'supports_reasoning_effort': False,
                'supports_vision': False,
            },
        )
        assert r_keep.status_code == 200, r_keep.text
        assert r_keep.json()['custom_pricing'] == saved['custom_pricing']

        # 5. 显式传 {} -> 覆盖清空
        r_clear = tc.put(
            '/api/model-config',
            headers=headers,
            json={
                'base_url': 'http://10.0.2.81:3000/v1',
                'model_flash': 'Qwen3-32B-Local',
                'model_flagship': 'GLM-5.3-Flash',
                'supports_reasoning_effort': False,
                'supports_vision': False,
                'custom_pricing': {},
            },
        )
        assert r_clear.status_code == 200, r_clear.text
        assert r_clear.json()['custom_pricing'] == {}


# ── 5. worker 透传自定义单价触发真实计费 + usage-summary 三态口径 ───────────

def test_e55_resolve_client_usage_hook_and_usage_summary_pricing_source(tmp_path: Path, monkeypatch):
    monkeypatch.setenv('STRICT_INNER_MODEL_ONLY', '0')
    monkeypatch.delenv('BIDGUARD_FORCE_ZERO_TOKEN', raising=False)
    db_file = tmp_path / 'e55_worker_summary.db'
    db_url = f"sqlite:///{db_file.as_posix()}"
    eng = init_db(db_url, seed=False)
    SessionMaker = get_session_factory(eng)

    with SessionMaker() as s:
        tenant = s.query(Tenant).first()
        admin = s.query(User).first()
        assert tenant is not None and admin is not None
        tid, uid = int(tenant.id), int(admin.id)
        s.add(
            UserModelConfig(
                user_id=uid,
                base_url='http://10.0.2.81:3000/v1',
                api_key_encrypted=encrypt_api_key('sk-e55-worker-5566'),
                model_flash='Qwen3-32B-Local',
                model_flagship='DeepSeek-V4.1-Flash-1017',
                model_embedding=None,
                custom_pricing_json={
                    'Qwen3-32B-Local': {'prompt_per_1m': '1.5', 'completion_per_1m': '6'},
                },
                supports_reasoning_effort=False,
                supports_vision=False,
            )
        )
        s.commit()

    s_client = SessionMaker()
    client, status = resolve_effective_llm_client(
        s_client,
        uid,
        tenant_id=tid,
        module='check',
        target_id='task:e55',
    )
    assert status == 'done' and isinstance(client, LLMClient)
    assert client._pricing_fallback_to_catalog is True
    _attach_fake_client(client)
    client.chat([{'role': 'user', 'content': 'flagship-catalog'}], model_tier='flagship')
    client.chat([{'role': 'user', 'content': 'flash-custom'}], model_tier='flash')
    s_client.rollback()
    s_client.close()

    with SessionMaker() as s_logs:
        rows = s_logs.query(LlmUsageLog).filter_by(tenant_id=tid, target_id='task:e55').all()
        by_model_logs = {r.model_name: r for r in rows}
        assert by_model_logs['DeepSeek-V4.1-Flash-1017'].pricing_matched is True
        assert Decimal(str(by_model_logs['DeepSeek-V4.1-Flash-1017'].estimated_cost)) == Decimal('0.01')
        assert by_model_logs['Qwen3-32B-Local'].pricing_matched is True
        assert Decimal(str(by_model_logs['Qwen3-32B-Local'].estimated_cost)) == Decimal('0.0075')

        # 补充一条未定价模型明细用于核验 pricing_source='unpriced'
        s_logs.add(
            LlmUsageLog(
                tenant_id=tid,
                user_id=uid,
                module='check',
                target_id='task:e55',
                call_type='chat',
                model_name='Mystery-Model-7B',
                prompt_tokens=100,
                completion_tokens=50,
                total_tokens=150,
                estimated_cost=None,
                currency='CNY',
                pricing_matched=False,
                usage_estimated=False,
            )
        )
        s_logs.commit()
    eng.dispose()

    app = create_app(database_url=db_url, auto_init_db=True)
    with TestClient(app) as tc:
        headers = _login_headers(tc, 'admin', 'BidGuard2026!')
        r_sum = tc.get('/api/reports/usage-summary?days=0&scope=tenant', headers=headers)
        assert r_sum.status_code == 200, r_sum.text
        summary = r_sum.json()
        assert summary['pricing_unit'] == 'per_1m_tokens'
        assert '元 / 百万 Tokens' in summary['pricing_disclaimer']
        assert '历史汇总看板中不单独拆分' in summary['pricing_disclaimer']
        assert summary['pricing_catalog']['unit'] == 'per_1m_tokens'
        assert summary['pricing_catalog']['models']['GLM-5.3-Flash']['prompt_per_1m'] == '0.8'

        by_model = {m['model_name']: m for m in summary['by_model']}
        assert by_model['Qwen3-32B-Local']['pricing_source'] == 'custom'
        assert by_model['Qwen3-32B-Local']['unit_prompt_price'] is None
        assert by_model['Qwen3-32B-Local']['pricing_unit'] == 'per_1m_tokens'
        assert by_model['DeepSeek-V4.1-Flash-1017']['pricing_source'] == 'catalog'
        assert by_model['DeepSeek-V4.1-Flash-1017']['unit_prompt_price'] == '2'
        assert by_model['DeepSeek-V4.1-Flash-1017']['unit_completion_price'] == '8'
        assert by_model['Mystery-Model-7B']['pricing_source'] == 'unpriced'
        assert by_model['Mystery-Model-7B']['estimated_cost'] is None
