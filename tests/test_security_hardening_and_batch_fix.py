# -*- coding: utf-8 -*-
"""第一批与第二批安全加固及生产运维优化回归测试。

覆盖清单：
1. P0-1：/api/files 对 composer / similarity / deliver(clean-bid & batch) 严格按租户与表归属隔离，防跨租户越权；
2. P0-2：POST /api/reports/batch-zip 返回的 download_url 端到端下载 200 + 跨租户 404 + 过期 ZIP 自动清理；
3. 500 兜底异常处理器通过 logger.exception 记录堆栈（不吞日志）；
4. User.token_version 随改密/重置密码/禁用/角色部门变更自增并即时吊销旧令牌，兼容老库平滑补列；
5. 上传流式分块读在超过 _MAX_UPLOAD_BYTES 时立即中断且不把超大文件全量读入内存；
6. /api/health 与 /api/auth/health 数据库 SELECT 1 探活（正常 200，断库 503）；
7. Nginx 安全头/Gzip/静态缓存、前端路由懒加载与 docker-compose.prod.yml 生产覆写契约。
"""
from __future__ import annotations

import io
import logging
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import zipfile

from docx import Document
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect
import yaml

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from backend.auth import create_token, hash_password
import backend.database as db_mod
from backend.database import PROJECT_ROOT, get_db
from backend.main import create_app
from backend.models import (
    BidCheckTask,
    BidComposeDraft,
    SimilarityReport,
    Tenant,
    User,
    ensure_users_columns,
)
import backend.routers.checks as checks_mod
import backend.routers.reports as reports_mod
from backend.utils.uploads import read_upload_bytes_limited


def _make_docx_bytes(lines: list[str]) -> bytes:
    doc = Document()
    for line in lines:
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _setup_two_tenants(tmp_path: Path, db_name: str):
    db_file = tmp_path / db_name
    app = create_app(database_url=f"sqlite:///{db_file.as_posix()}", auto_init_db=True)
    return app


def _ensure_bob(session) -> tuple[int, int]:
    tenant_b = session.query(Tenant).filter_by(name='弱电智能化工程部').first()
    if tenant_b is None:
        tenant_b = Tenant(name='弱电智能化工程部', is_active=True)
        session.add(tenant_b)
        session.flush()
    user_b = session.query(User).filter_by(username='bob_sec_b').first()
    if user_b is None:
        user_b = User(
            tenant_id=tenant_b.id,
            username='bob_sec_b',
            password_hash=hash_password('BidGuard2026!'),
            display_name='鲍勃（二部）',
            role='member',
            is_active=True,
        )
        session.add(user_b)
        session.commit()
    return int(tenant_b.id), int(user_b.id)


# ── 1. P0-1 & P0-2：/api/files 跨租户越权封堵 + batch-zip 下载与过期清理 ─────

def test_p0_api_files_cross_tenant_blocked_and_batch_zip_download_works(tmp_path: Path, monkeypatch):
    monkeypatch.setenv('BIDGUARD_FORCE_ZERO_TOKEN', '1')
    monkeypatch.setenv('SEED_DEMO_DATA', '1')
    app = _setup_two_tenants(tmp_path, 'test_p0_files.db')

    created_files: list[Path] = []
    with TestClient(app) as tc:
        r_a = tc.post('/api/auth/login', json={'username': 'liming', 'password': 'BidGuard2026!'})
        assert r_a.status_code == 200
        tok_a = r_a.json()['token']
        tenant_a_id = int(r_a.json()['user']['tenant_id'])
        hdrs_a = {'Authorization': f'Bearer {tok_a}'}

        sess = db_mod.SessionLocal()
        try:
            tenant_b_id, user_b_id = _ensure_bob(sess)
            # 构造租户 A 名下一个 id == tenant_b_id 的任务，复现旧逻辑把 filename 首段误当 task.id 的攻击前提
            conflict_task_a = sess.query(BidCheckTask).filter_by(id=tenant_b_id).first()
            if conflict_task_a is None:
                conflict_task_a = BidCheckTask(
                    id=tenant_b_id,
                    tenant_id=tenant_a_id,
                    user_id=int(r_a.json()['user']['id']),
                    task_type='pre_check',
                    title='租户A碰撞ID任务',
                    status='delivered',
                    progress=100,
                )
                sess.add(conflict_task_a)
                sess.flush()

            task_b = BidCheckTask(
                tenant_id=tenant_b_id,
                user_id=user_b_id,
                task_type='pre_check',
                title='租户B私有体检任务',
                status='delivered',
                progress=100,
            )
            draft_b = BidComposeDraft(
                tenant_id=tenant_b_id,
                user_id=user_b_id,
                title='租户B机密标书初稿',
                status='completed',
                progress=100,
                tender_filename='t.docx',
                tender_path='data/uploads/placeholder.docx',
                compose_mode='skeleton_v1',
                blueprint_json={},
                output_path='',
                stats_json={},
            )
            sim_b = SimilarityReport(
                tenant_id=tenant_b_id,
                user_id=user_b_id,
                title='租户B交叉比对报告',
                status='completed',
                progress=100,
                bidders_json=[],
                pair_matrix_json=[],
                findings_json=[],
            )
            sess.add_all([task_b, draft_b, sim_b])
            sess.commit()
            sess.refresh(task_b)
            sess.refresh(draft_b)
            sess.refresh(sim_b)
            task_b_id = int(task_b.id)
            draft_b_id = int(draft_b.id)
            sim_b_id = int(sim_b.id)
        finally:
            sess.close()

        r_b = tc.post('/api/auth/login', json={'username': 'bob_sec_b', 'password': 'BidGuard2026!'})
        assert r_b.status_code == 200
        hdrs_b = {'Authorization': f"Bearer {r_b.json()['token']}"}

        try:
            comp_file = (PROJECT_ROOT / 'output' / 'composer' / f"{tenant_b_id}_{draft_b_id}_投标文件初稿骨架.docx").resolve()
            sim_file = (PROJECT_ROOT / 'output' / 'similarity' / f"{tenant_b_id}_{sim_b_id}_similarity_report.docx").resolve()
            clean_file = (PROJECT_ROOT / 'output' / 'deliver' / f"{tenant_b_id}_{task_b_id}_修订定稿版投标书.docx").resolve()
            batch_b_file = (PROJECT_ROOT / 'output' / 'deliver' / 'batch' / str(tenant_b_id) / 'batch_20261120_000000_000001_交付包.zip').resolve()
            dev_b_file = (PROJECT_ROOT / 'output' / 'deviation' / f"{task_b_id}_偏离表.docx").resolve()
            stats_b_file = (PROJECT_ROOT / 'output' / 'deviation' / f"{task_b_id}_stats.json").resolve()
            orphan_a_file = (PROJECT_ROOT / 'output' / 'composer' / f"{tenant_a_id}_999999_投标文件初稿骨架.docx").resolve()

            for p, content in (
                (comp_file, b'PK_SECRET_COMPOSER_B'),
                (sim_file, b'PK_SECRET_SIMILARITY_B'),
                (clean_file, b'PK_SECRET_CLEAN_B'),
                (batch_b_file, b'PK_SECRET_BATCH_B'),
                (dev_b_file, b'PK_SECRET_DEV_B'),
                (stats_b_file, b'{"secret": true}'),
                (orphan_a_file, b'PK_ORPHAN_A'),
            ):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(content)
                created_files.append(p)

            # P0-1：租户 A 即使名下有 id == tenant_b_id 的任务，也绝不能读取租户 B 的任何产物
            for forbidden_url in (
                f"/api/files/output/composer/{comp_file.name}",
                f"/api/files/output/similarity/{sim_file.name}",
                f"/api/files/output/deliver/{clean_file.name}",
                f"/api/files/output/deliver/batch/{tenant_b_id}/{batch_b_file.name}",
                f"/api/files/output/deviation/{dev_b_file.name}",
                f"/api/files/output/deviation/{stats_b_file.name}",
                f"/api/files/output/composer/{orphan_a_file.name}",
            ):
                resp = tc.get(forbidden_url, headers=hdrs_a)
                assert resp.status_code == 404, f"越权未拦截: {forbidden_url} -> {resp.status_code}"

            # 租户 B 合法读取自己的偏离表 docx（200），但内部 sidecar stats.json 仍受阻断（404）
            assert tc.get(f"/api/files/output/deviation/{dev_b_file.name}", headers=hdrs_b).status_code == 200
            assert tc.get(f"/api/files/output/deviation/{stats_b_file.name}", headers=hdrs_b).status_code == 404

            # P0-2：租户 A 发起真实批量打包并请求 download_url -> 必须 200 返回合法 ZIP，且租户 B 访问返回 404
            t_bytes = _make_docx_bytes(['第一章 采购需求', '★1. 投标人须提供三年质保。'])
            b_bytes = _make_docx_bytes(['第一章 响应', '★1. 投标人须提供三年质保。（完全响应）'])
            r_chk = tc.post(
                '/api/checks',
                headers=hdrs_a,
                files={
                    'tender_file': ('t.docx', t_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
                    'bid_file': ('b.docx', b_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
                },
                data={'title': '批量下载回归任务', 'auto_run': 'false'},
            )
            assert r_chk.status_code == 200
            tid_a = int(r_chk.json()['id'])
            assert tc.post(f"/api/checks/{tid_a}/run?sync=true", headers=hdrs_a).status_code == 200

            r_batch = tc.post(
                '/api/reports/batch-zip',
                headers=hdrs_a,
                json={'task_ids': [tid_a], 'include': ['original', 'signoff']},
            )
            assert r_batch.status_code == 200, r_batch.text
            b_data = r_batch.json()
            batch_a_abs = (PROJECT_ROOT / b_data['zip_path']).resolve()
            created_files.append(batch_a_abs)

            r_dl_a = tc.get(b_data['download_url'], headers=hdrs_a)
            assert r_dl_a.status_code == 200, r_dl_a.text
            assert r_dl_a.content[:2] == b'PK'
            with zipfile.ZipFile(io.BytesIO(r_dl_a.content), 'r') as zf:
                assert any(n.endswith('0_投标书原件.docx') for n in zf.namelist())
                assert any(n.endswith('3_封标前人工终核签字确认单.docx') for n in zf.namelist())

            # 跨租户 B 尝试下载租户 A 的 batch-zip download_url -> 严格 404
            assert tc.get(b_data['download_url'], headers=hdrs_b).status_code == 404

            tc.delete(f"/api/checks/{tid_a}", headers=hdrs_a)
        finally:
            for p in created_files:
                p.unlink(missing_ok=True)


def test_expired_batch_zip_cleanup(tmp_path: Path):
    deliver_root = (PROJECT_ROOT / 'output' / 'deliver').resolve()
    batch_dir = (deliver_root / 'batch' / '99901').resolve()
    batch_dir.mkdir(parents=True, exist_ok=True)

    old_nested = batch_dir / 'batch_expired_test_交付包.zip'
    old_legacy = deliver_root / 'batch_legacy_expired_test_交付包.zip'
    fresh_nested = batch_dir / 'batch_fresh_test_交付包.zip'

    try:
        for p in (old_nested, old_legacy, fresh_nested):
            p.write_bytes(b'PK_TEST')

        old_ts = time.time() - 7200
        os.utime(old_nested, (old_ts, old_ts))
        os.utime(old_legacy, (old_ts, old_ts))

        removed = reports_mod._cleanup_expired_batch_zips(max_age_seconds=3600)
        assert removed >= 2
        assert not old_nested.exists()
        assert not old_legacy.exists()
        assert fresh_nested.exists()
    finally:
        old_nested.unlink(missing_ok=True)
        old_legacy.unlink(missing_ok=True)
        fresh_nested.unlink(missing_ok=True)
        try:
            batch_dir.rmdir()
        except OSError:
            pass


# ── 2. 500 兜底异常处理器必须记录完整堆栈 ───────────────────────────────────

def test_unhandled_500_exception_logs_stacktrace(tmp_path: Path, caplog):
    app = _setup_two_tenants(tmp_path, 'test_500_log.db')

    @app.post('/__test_probe_500_boom')
    def _boom_route():
        raise RuntimeError('boom_probe_500_sentinel')

    with caplog.at_level(logging.ERROR, logger='backend.main'):
        with TestClient(app, raise_server_exceptions=False) as tc:
            resp = tc.post('/__test_probe_500_boom')

    assert resp.status_code == 500
    assert resp.json()['detail']['code'] == 'INTERNAL_ERROR'
    assert 'RuntimeError' in resp.json()['detail']['message']

    matching = [
        rec for rec in caplog.records
        if rec.name == 'backend.main' and 'Unhandled exception on POST /__test_probe_500_boom' in rec.getMessage()
    ]
    assert len(matching) == 1
    assert matching[0].exc_info is not None
    assert 'boom_probe_500_sentinel' in str(matching[0].exc_info[1])


# ── 3. User.token_version 吊销旧令牌 + 老库平滑补列 ───────────────────────────

def test_token_version_revokes_on_password_change_reset_disable_and_legacy_migration(tmp_path: Path, monkeypatch):
    monkeypatch.setenv('SEED_DEMO_DATA', '1')

    # (a) 模拟缺少 token_version 的老库 SQLite，验证平滑补列与幂等
    legacy_db = tmp_path / 'legacy_users.db'
    with sqlite3.connect(str(legacy_db)) as conn:
        conn.execute('CREATE TABLE tenants (id INTEGER PRIMARY KEY, name VARCHAR(128) NOT NULL)')
        conn.execute(
            'CREATE TABLE users ('
            'id INTEGER PRIMARY KEY, '
            'tenant_id INTEGER NOT NULL, '
            'username VARCHAR(64) NOT NULL, '
            'password_hash VARCHAR(128) NOT NULL, '
            'display_name VARCHAR(128) NOT NULL DEFAULT "", '
            'role VARCHAR(16) NOT NULL DEFAULT "member", '
            'is_active BOOLEAN NOT NULL DEFAULT 1'
            ')'
        )
        conn.execute('INSERT INTO tenants (id, name) VALUES (1, "老部门")')
        conn.execute('INSERT INTO users (id, tenant_id, username, password_hash) VALUES (1, 1, "legacy_u", "x")')
        conn.commit()

    legacy_eng = create_engine(f"sqlite:///{legacy_db.as_posix()}")
    try:
        assert ensure_users_columns(legacy_eng) == ['token_version']
        assert ensure_users_columns(legacy_eng) == []
        cols = {c['name'] for c in inspect(legacy_eng).get_columns('users')}
        assert 'token_version' in cols
    finally:
        legacy_eng.dispose()

    # (b) 端到端验证：改密 / 管理员重置密码 / 禁用再启用 后旧令牌立即 401 TOKEN_REVOKED
    app = _setup_two_tenants(tmp_path, 'test_token_revocation.db')
    with TestClient(app) as tc:
        r_admin = tc.post('/api/auth/login', json={'username': 'admin', 'password': 'BidGuard2026!'})
        assert r_admin.status_code == 200
        admin_h = {'Authorization': f"Bearer {r_admin.json()['token']}"}

        # 新建测试账号
        r_cu = tc.post(
            '/api/auth/users',
            headers=admin_h,
            json={
                'username': 'tv_tester',
                'display_name': '令牌版本测试员',
                'password': 'InitPass123!',
                'role': 'member',
                'tenant_id': 1,
            },
        )
        assert r_cu.status_code == 200
        uid = int(r_cu.json()['id'])

        r_l1 = tc.post('/api/auth/login', json={'username': 'tv_tester', 'password': 'InitPass123!'})
        assert r_l1.status_code == 200
        tok1 = r_l1.json()['token']
        hdrs1 = {'Authorization': f'Bearer {tok1}'}
        assert tc.get('/api/auth/me', headers=hdrs1).status_code == 200

        # 兼容性检查：无 token_version 的旧格式令牌在 db.token_version==1 时放行，一旦版本升级立刻失效
        legacy_no_tv_tok = create_token(uid=uid, tenant=1, role='member', username='tv_tester')
        assert tc.get('/api/auth/me', headers={'Authorization': f'Bearer {legacy_no_tv_tok}'}).status_code == 200

        # 1) 用户自行修改密码 -> tok1 与 legacy_no_tv_tok 立即返回 401 TOKEN_REVOKED
        r_cp = tc.post(
            '/api/auth/change_password',
            headers=hdrs1,
            json={'old_password': 'InitPass123!', 'new_password': 'NewPass456!'},
        )
        assert r_cp.status_code == 200
        for old_tok in (tok1, legacy_no_tv_tok):
            r_rev = tc.get('/api/auth/me', headers={'Authorization': f'Bearer {old_tok}'})
            assert r_rev.status_code == 401
            assert r_rev.json()['detail']['code'] == 'TOKEN_REVOKED'

        # 用新密码重新登录拿到 tok2
        r_l2 = tc.post('/api/auth/login', json={'username': 'tv_tester', 'password': 'NewPass456!'})
        assert r_l2.status_code == 200
        tok2 = r_l2.json()['token']
        hdrs2 = {'Authorization': f'Bearer {tok2}'}
        assert tc.get('/api/auth/me', headers=hdrs2).status_code == 200

        # 2) 管理员重置密码 -> tok2 立即 401 TOKEN_REVOKED
        assert tc.post(
            f"/api/auth/users/{uid}/reset-password",
            headers=admin_h,
            json={'new_password': 'AdminReset789!'},
        ).status_code == 200
        r_rev2 = tc.get('/api/auth/me', headers=hdrs2)
        assert r_rev2.status_code == 401
        assert r_rev2.json()['detail']['code'] == 'TOKEN_REVOKED'

        r_l3 = tc.post('/api/auth/login', json={'username': 'tv_tester', 'password': 'AdminReset789!'})
        assert r_l3.status_code == 200
        tok3 = r_l3.json()['token']
        hdrs3 = {'Authorization': f'Bearer {tok3}'}
        assert tc.get('/api/auth/me', headers=hdrs3).status_code == 200

        # 3) 管理员禁用 -> 401 USER_DISABLED；随后管理员重新启用 -> 禁用前旧令牌 tok3 依然 401 TOKEN_REVOKED
        assert tc.patch(f"/api/auth/users/{uid}", headers=admin_h, json={'is_active': False}).status_code == 200
        r_dis = tc.get('/api/auth/me', headers=hdrs3)
        assert r_dis.status_code == 401
        assert r_dis.json()['detail']['code'] == 'USER_DISABLED'

        assert tc.patch(f"/api/auth/users/{uid}", headers=admin_h, json={'is_active': True}).status_code == 200
        r_rev3 = tc.get('/api/auth/me', headers=hdrs3)
        assert r_rev3.status_code == 401
        assert r_rev3.json()['detail']['code'] == 'TOKEN_REVOKED'

        # 4) 管理员变更角色 / 所属部门 -> 旧令牌立即 401 TOKEN_REVOKED
        r_l4 = tc.post('/api/auth/login', json={'username': 'tv_tester', 'password': 'AdminReset789!'})
        assert r_l4.status_code == 200
        tok4 = r_l4.json()['token']
        assert tc.patch(f"/api/auth/users/{uid}", headers=admin_h, json={'role': 'admin'}).status_code == 200
        r_rev4 = tc.get('/api/auth/me', headers={'Authorization': f'Bearer {tok4}'})
        assert r_rev4.status_code == 401
        assert r_rev4.json()['detail']['code'] == 'TOKEN_REVOKED'

        r_l5 = tc.post('/api/auth/login', json={'username': 'tv_tester', 'password': 'AdminReset789!'})
        assert r_l5.status_code == 200
        tok5 = r_l5.json()['token']
        assert tc.patch(f"/api/auth/users/{uid}", headers=admin_h, json={'tenant_id': 2}).status_code == 200
        r_rev5 = tc.get('/api/auth/me', headers={'Authorization': f'Bearer {tok5}'})
        assert r_rev5.status_code == 401
        assert r_rev5.json()['detail']['code'] == 'TOKEN_REVOKED'


# ── 4. 上传流式分块读取并在超限时立即中断（防内存打爆）───────────────────────

def test_streaming_upload_aborts_immediately_over_limit(tmp_path: Path, monkeypatch):
    # (a) 单元级验证：构造 50MB 虚拟流，限制 1024 字节，验证流式落盘与受限内存读取均立即中止
    class _HugeVirtualStream:
        def __init__(self, total_size: int):
            self.remaining = total_size
            self.bytes_read = 0

        def seek(self, pos: int) -> int:
            return 0

        def read(self, n: int = -1) -> bytes:
            if self.remaining <= 0:
                return b''
            take = self.remaining if (n is None or n < 0) else min(n, self.remaining)
            self.remaining -= take
            self.bytes_read += take
            return b'x' * take

    fake_stream = _HugeVirtualStream(50 * 1024 * 1024)
    fake_upload = UploadFile(file=fake_stream, filename='huge_evil.docx')  # type: ignore[arg-type]
    with monkeypatch.context() as m:
        m.setattr(checks_mod, '_MAX_UPLOAD_BYTES', 1024)
        m.setattr(checks_mod, '_UPLOADS_ROOT', tmp_path.resolve())
        with pytest.raises(HTTPException) as exc_info:
            checks_mod._save_validated_upload(fake_upload, tenant_id=1, task_id=888, role_prefix='tender')

    assert exc_info.value.status_code == 422
    assert exc_info.value.detail['code'] == 'FILE_TOO_LARGE'
    assert fake_stream.bytes_read <= 2048  # 超过 1024 立即中止，绝未读完 50MB
    assert not (tmp_path / '1' / '888' / 'tender.docx').exists()

    fake_mem_stream = _HugeVirtualStream(50 * 1024 * 1024)
    fake_mem_upload = UploadFile(file=fake_mem_stream, filename='huge_skill.md')  # type: ignore[arg-type]
    with pytest.raises(HTTPException) as mem_exc:
        read_upload_bytes_limited(
            fake_mem_upload,
            max_bytes=1024,
            empty_message='empty',
            too_large_message='too large',
        )
    assert mem_exc.value.status_code == 422
    assert mem_exc.value.detail['code'] == 'FILE_TOO_LARGE'
    assert fake_mem_stream.bytes_read <= 2048

    # (b) 端到端 HTTP 验证：POST /api/checks 上传第二份超限文件时返回 422 且清理第一份文件
    http_uploads_root = (tmp_path / 'http_uploads').resolve()
    monkeypatch.setattr(checks_mod, 'PROJECT_ROOT', tmp_path.resolve())
    monkeypatch.setattr(checks_mod, '_UPLOADS_ROOT', http_uploads_root)
    monkeypatch.setattr(checks_mod, '_MAX_UPLOAD_BYTES', 1024)
    app = _setup_two_tenants(tmp_path, 'test_stream_upload.db')
    with TestClient(app) as tc:
        r_login = tc.post('/api/auth/login', json={'username': 'admin', 'password': 'BidGuard2026!'})
        hdrs = {'Authorization': f"Bearer {r_login.json()['token']}"}

        r_up = tc.post(
            '/api/checks',
            headers=hdrs,
            files={
                'tender_file': ('small.txt', b'valid small tender', 'text/plain'),
                'bid_file': ('big.txt', b'B' * 2048, 'text/plain'),
            },
        )
        assert r_up.status_code == 422
        assert r_up.json()['detail']['code'] == 'FILE_TOO_LARGE'
        # 确认第一份文件已随异常清理且无挂起任务落库
        assert tc.get('/api/checks', headers=hdrs).json()['total'] == 0
        assert not (http_uploads_root / '1' / '1').exists()


# ── 5. /api/health 与 /api/auth/health 数据库 SELECT 1 探活 ──────────────────

def test_health_endpoints_probe_database_liveness(tmp_path: Path):
    app = _setup_two_tenants(tmp_path, 'test_health_db.db')
    with TestClient(app) as tc:
        for path in ('/api/health', '/api/auth/health'):
            r_ok = tc.get(path)
            assert r_ok.status_code == 200
            body = r_ok.json()
            assert body['status'] == 'ok'
            assert body['database'] == 'ok'

        class _BrokenSession:
            def execute(self, *_args, **_kwargs):
                raise RuntimeError('simulated postgres outage')

            def close(self):
                pass

        def _broken_db():
            yield _BrokenSession()

        app.dependency_overrides[get_db] = _broken_db
        try:
            for path in ('/api/health', '/api/auth/health'):
                r_err = tc.get(path)
                assert r_err.status_code == 503
                body = r_err.json()
                assert body['status'] == 'degraded'
                assert body['database'] == 'error'
        finally:
            app.dependency_overrides.pop(get_db, None)


# ── 6. Nginx 安全头/Gzip/缓存、前端路由懒加载、docker-compose.prod.yml 契约 ─

def test_nginx_lazy_routes_and_prod_compose_contracts():
    nginx_conf = (PROJECT_ROOT / 'deploy' / 'nginx' / 'nginx.conf').read_text(encoding='utf-8')
    assert 'server_tokens off;' in nginx_conf
    assert 'gzip on;' in nginx_conf
    assert 'X-Frame-Options' in nginx_conf
    assert 'X-Content-Type-Options' in nginx_conf
    assert 'Content-Security-Policy' in nginx_conf
    assert 'Cache-Control' in nginx_conf
    assert 'proxy_buffering off;' in nginx_conf
    assert 'client_max_body_size 100m;' in nginx_conf

    router_ts = (PROJECT_ROOT / 'frontend' / 'src' / 'router' / 'index.ts').read_text(encoding='utf-8')
    assert not re.search(r'^import\s+\w+View\s+from\s+', router_ts, flags=re.MULTILINE)
    lazy_imports = re.findall(r"\(\)\s*=>\s*import\('@/views/\w+\.vue'\)", router_ts)
    assert len(lazy_imports) == 14

    prod_compose = yaml.safe_load((PROJECT_ROOT / 'docker-compose.prod.yml').read_text(encoding='utf-8'))
    assert isinstance(prod_compose, dict) and 'services' in prod_compose
    app_env_lines = [str(x) for x in prod_compose['services']['app']['environment']]
    assert 'DEBUG=0' in app_env_lines
    assert 'SHOW_DEMO_LOGIN=0' in app_env_lines
    assert 'ENABLE_API_DOCS=0' in app_env_lines
    assert any('AUTH_SECRET=${AUTH_SECRET:?' in line for line in app_env_lines)
    assert any('ADMIN_INITIAL_PASSWORD=${ADMIN_INITIAL_PASSWORD:?' in line for line in app_env_lines)
    assert any('POSTGRES_PASSWORD:?' in line for line in app_env_lines)
    assert 'SEED_DEMO_DATA=${SEED_DEMO_DATA:-0}' in app_env_lines
    assert 'STRICT_INNER_MODEL_ONLY=${STRICT_INNER_MODEL_ONLY:-0}' in app_env_lines
    assert 'POSTGRES_PASSWORD' in prod_compose['services']['postgres']['environment']
