# -*- coding: utf-8 -*-
"""E52 · 技术指标图文强绑定与偏离表正文 PAGEREF 动态页码卡 全链路验收测试。

覆盖验证以下核心契约与 5 条架构修偏：
1. 租户隔离与防造假/魔数锁：指标截图绑定目录与 manifest 按 `tenant_id` 严格隔离，跨租户 404/不可见，路径穿越 422，`caption`/`feature_tags` 强制经 `_BID_MONEY_RE` 防造假；
2. 部门业务员自维护权限与全局删条清孤儿：`POST/DELETE /api/composer/indicators/entries/{indicator_id}/media` 开放给普通部门业务员（`Depends(get_current_user)`）并记 `AuditLog`；管理员删全球指标时调用 `purge_indicator_entry_media(..., tenant_id=None)` 清扫全部租户孤儿图；
3. 防盲插与按需重导保留 E39 证照扫描图：`media_candidates` 默认 `selected=False`，勾选并通过 `PUT /drafts/{id}/media-selections`（深拷贝 + `flag_modified`）清缓存后，重导 `.docx` 从 `CompanyCertificate` 内存回填 `attachment_path`（E39 证照图与 E52 选图并存），绝不把宿主机路径写回 DB；
4. 暗标脱敏时序后置与隐图合规：`s4_blocks -> s5_blocks` 确定性映射在 `blind_bid_mode` `_san()` 后执行，偏离行 `target_heading` 自动完成脱敏，且 `hide_logo_media` 时跳过两类嵌图；
5. OOXML 书签不冲突与动态页码域：注入 `<w:bookmarkStart>`/`<w:bookmarkEnd>` 前扫描正文与页眉/页脚最大整型 `w:id` 从 `max_id + 1`（至少 1）递增，适配 E46 企业母版套打；偏离表第 6 列输出 `PAGEREF bg_resp_NNN \\h` 并注入 `<w:updateFields w:val="true"/>`。
"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import shutil
import sys
import zipfile

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from fastapi.testclient import TestClient
from PIL import Image
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from backend.main import create_app
import backend.routers.composer as composer_router
from core.bid_composer import compose_bid_blueprint, export_composed_bid_docx
import core.indicator_library as indicator_lib_mod
from core.indicator_library import (
    IndicatorLibraryProvider,
    attach_indicator_media,
    delete_indicator_media,
    list_indicator_media_for_tenant,
    purge_indicator_entry_media,
    resolve_indicator_media_file,
)


def _login_headers(client: TestClient, username: str, password: str = 'BidGuard2026!') -> dict[str, str]:
    resp = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert resp.status_code == 200, resp.text
    return {'Authorization': f"Bearer {resp.json()['token']}"}


def _make_img_bytes(fmt: str = 'PNG', size: tuple[int, int] = (120, 80), color: tuple[int, int, int] = (24, 144, 255)) -> bytes:
    buf = io.BytesIO()
    im = Image.new('RGB', size, color=color)
    im.save(buf, format=fmt)
    return buf.getvalue()


def _copy_isolated_lib(tmp_path: Path) -> Path:
    real_lib = indicator_lib_mod.DEFAULT_INDICATOR_LIBRARY_DIR
    iso_lib = tmp_path / 'indicator_library'
    iso_lib.mkdir(parents=True, exist_ok=True)
    for src in real_lib.glob('*_indicators.json'):
        shutil.copyfile(src, iso_lib / src.name)
    return iso_lib


def _make_maas_tender_docx(path: Path, *, include_blind_word: bool = False) -> Path:
    doc = Document()
    doc.add_paragraph('项目名称：大模型 MaaS 平台算力服务与Token计量采购项目')
    doc.add_paragraph('采购编号：BG-2026-E52')
    doc.add_paragraph('采购人名称：某大学人工智能学院')
    doc.add_paragraph('最高限价：人民币 850000 元')
    doc.add_paragraph('第三章 资格要求：投标人须提供有效企业法人营业执照。')
    doc.add_paragraph('第四章 采购需求')
    doc.add_paragraph('★1.投标人须提供 MaaS 平台 Token 输入输出与上下文缓存精细化计量计费及额度预警能力。')
    doc.add_paragraph('2.售后服务要求：提供 7×24 小时常规技术支持响应。')
    doc.add_paragraph('评分细则：')
    if include_blind_word:
        doc.add_paragraph('1. 星图智算核心产品 MaaS Token 计量规则与额度管控（30分）：详细说明计量账单与预警能力。')
    else:
        doc.add_paragraph('1. MaaS 平台 Token 计量规则与分项计费管理方案（30分）：详细说明计量账单与预警能力。')
    doc.add_paragraph('2. 售后服务保障方案（20分）：明确巡检与应急机制。')
    doc.save(str(path))
    return path


def _make_prebookmarked_template(path: Path) -> Path:
    doc = Document()
    p_hdr = doc.sections[0].header.paragraphs[0]
    p_hdr.add_run('{{project_name}} · 保密投标母版')
    bm_h_s = OxmlElement('w:bookmarkStart')
    bm_h_s.set(qn('w:id'), '12')
    bm_h_s.set(qn('w:name'), 'tpl_hdr_mark')
    bm_h_e = OxmlElement('w:bookmarkEnd')
    bm_h_e.set(qn('w:id'), '12')
    p_hdr._p.insert(0, bm_h_s)
    p_hdr._p.append(bm_h_e)

    p_body = doc.add_paragraph('封面项目：{{project_name}}（编号：{{project_code}}）')
    bm_b_s = OxmlElement('w:bookmarkStart')
    bm_b_s.set(qn('w:id'), '7')
    bm_b_s.set(qn('w:name'), 'tpl_body_mark')
    bm_b_e = OxmlElement('w:bookmarkEnd')
    bm_b_e.set(qn('w:id'), '7')
    p_body._p.insert(0, bm_b_s)
    p_body._p.append(bm_b_e)

    doc.add_paragraph('{{BIDGUARD_BODY}}')
    doc.save(str(path))
    return path


def test_e52_indicator_media_core_isolation_money_lock_and_purge(tmp_path):
    iso_lib = _copy_isolated_lib(tmp_path)
    media_dir = tmp_path / 'indicator_media'
    png_bytes = _make_img_bytes('PNG', (160, 90), (16, 185, 129))
    jpg_bytes = _make_img_bytes('JPEG', (100, 60), (59, 130, 246))

    # 1. _BID_MONEY_RE 防造假锁拦截 caption 与 feature_tags，及扩展名魔数校验
    with pytest.raises(ValueError, match='人民币报价'):
        attach_indicator_media(
            1, 'maas', 'maas_token_metering_billing', 'shot.png', png_bytes,
            caption='单价 ¥12000 元大屏截图', library_dir=iso_lib, media_dir=media_dir,
        )
    with pytest.raises(ValueError, match='人民币报价'):
        attach_indicator_media(
            1, 'maas', 'maas_token_metering_billing', 'shot.png', png_bytes,
            caption='Token计量面板', feature_tags=['报价18万元'], library_dir=iso_lib, media_dir=media_dir,
        )
    with pytest.raises(ValueError):
        attach_indicator_media(
            1, 'maas', 'maas_token_metering_billing', 'fake.png', b'NOT_A_PNG_IMAGE',
            caption='伪造PNG', library_dir=iso_lib, media_dir=media_dir,
        )

    # 2. 租户 1 上传截图；租户 2 严禁可见或读取
    a1 = attach_indicator_media(
        1, 'maas', 'maas_token_metering_billing', 'token_dash.png', png_bytes,
        caption='Token 三阶计量账单大屏', feature_tags='Token计量,缓存计费',
        library_dir=iso_lib, media_dir=media_dir,
    )
    assert a1['asset_id'].startswith('img_')
    assert a1['width'] == 160 and a1['height'] == 90
    assert a1['media_url'] == f"/api/composer/indicators/media/maas/maas_token_metering_billing/{a1['asset_id']}"

    t1_map = list_indicator_media_for_tenant(1, line='maas', media_dir=media_dir)
    t2_map = list_indicator_media_for_tenant(2, line='maas', media_dir=media_dir)
    assert len(t1_map.get(('maas', 'maas_token_metering_billing'), [])) == 1
    assert len(t2_map.get(('maas', 'maas_token_metering_billing'), [])) == 0

    with pytest.raises(FileNotFoundError):
        resolve_indicator_media_file(2, 'maas', 'maas_token_metering_billing', a1['asset_id'], media_dir=media_dir)
    with pytest.raises(ValueError):
        resolve_indicator_media_file(1, 'maas', '../bad_ind', a1['asset_id'], media_dir=media_dir)

    # 3. IndicatorLibraryProvider 仅返回当前 tenant_id 绑定截图（且绝不泄漏宿主机绝对路径）
    prov_t1 = IndicatorLibraryProvider(biz_line='maas', library_dir=iso_lib, tenant_id=1, media_dir=media_dir)
    prov_t2 = IndicatorLibraryProvider(biz_line='maas', library_dir=iso_lib, tenant_id=2, media_dir=media_dir)
    hits_t1 = prov_t1.retrieve('MaaS 平台 Token 输入输出与缓存计量规则', top_k=2, min_score=0.1)
    hits_t2 = prov_t2.retrieve('MaaS 平台 Token 输入输出与缓存计量规则', top_k=2, min_score=0.1)
    assert any(len(h.get('media_assets') or []) == 1 for h in hits_t1)
    assert all(len(h.get('media_assets') or []) == 0 for h in hits_t2)
    assert str(media_dir) not in json.dumps(hits_t1, ensure_ascii=False)

    # 4. 租户 2 也绑图后，admin 全局删条调用 purge_indicator_entry_media(tenant_id=None) 跨全部租户清孤儿
    a2 = attach_indicator_media(
        2, 'maas', 'maas_token_metering_billing', 'token_t2.jpg', jpg_bytes,
        caption='租户2计量图', library_dir=iso_lib, media_dir=media_dir,
    )
    purged = purge_indicator_entry_media(line='maas', indicator_id='maas_token_metering_billing', tenant_id=None, media_dir=media_dir)
    assert purged == 2
    assert list_indicator_media_for_tenant(1, media_dir=media_dir) == {}
    assert list_indicator_media_for_tenant(2, media_dir=media_dir) == {}
    assert not (media_dir / '1' / 'maas' / 'maas_token_metering_billing').exists()
    assert not (media_dir / '2' / 'maas' / 'maas_token_metering_billing').exists()


def test_e52_blueprint_anti_blind_insert_pageref_template_ids_and_blind_order(tmp_path):
    iso_lib = _copy_isolated_lib(tmp_path)
    media_dir = tmp_path / 'indicator_media'
    png_bytes = _make_img_bytes('PNG', (140, 80), (14, 165, 233))
    attach_indicator_media(
        1, 'maas', 'maas_token_metering_billing', 'dash.png', png_bytes,
        caption='MaaS Token 计量配置中心', feature_tags=['Token', '计量', '计费'],
        library_dir=iso_lib, media_dir=media_dir,
    )

    tender_p = _make_maas_tender_docx(tmp_path / 'tender_maas.docx')
    prov = IndicatorLibraryProvider(biz_line='maas', library_dir=iso_lib, tenant_id=1, media_dir=media_dir)

    # 1. 主标定位 + 防盲插：media_candidates 默认全为 selected=False；s4 偏离行锚定 s5 章节与书签
    bp = compose_bid_blueprint(
        tender_p,
        bid_role='main',
        use_ai=False,
        knowledge_provider=prov,
    )
    assert bp.bid_role == 'main'
    assert bp.stats.get('bid_role') == 'main'
    assert any('主标技术方案终审提醒' in str(m.get('field') or '') for m in bp.manual_checklist)

    sec_dev = next(s for s in bp.sections if s.section_id == 'sec_deviation')
    sec_sco = next(s for s in bp.sections if s.section_id == 'sec_scoring')
    s5_topics = [b for b in sec_sco.content_blocks if b.get('kind') in ('ai_chapter', 'scoring_topic')]
    assert s5_topics[0]['bookmark_name'] == 'bg_resp_001'
    cands = s5_topics[0].get('media_candidates') or []
    assert len(cands) >= 1
    assert all(mc.get('selected') is False for mc in cands)

    dev_rows = [b for b in sec_dev.content_blocks if b.get('kind') == 'deviation_row']
    assert len(dev_rows) >= 1
    assert dev_rows[0]['target_bookmark'] == 'bg_resp_001'
    assert dev_rows[0]['target_heading']

    # 2. 未勾选导出：保留 `[待人工插图：...]`、无 S5 嵌图、6 列表含 PAGEREF 域与 updateFields
    out_unselected = export_composed_bid_docx(bp, tmp_path / 'unselected.docx', tenant_id=1, media_dir=media_dir)
    doc_unsel = Document(str(out_unselected))
    dev_tbl = next(t for t in doc_unsel.tables if len(t.columns) == 6 and '投标响应页码' in [c.text for c in t.rows[0].cells])
    row1_xml = dev_tbl.rows[1].cells[5]._tc.xml
    assert 'PAGEREF bg_resp_001 \\h' in row1_xml
    assert doc_unsel.settings.element.find(qn('w:updateFields')) is not None
    assert doc_unsel.settings.element.find(qn('w:updateFields')).get(qn('w:val')) == 'true'
    assert any('[待人工插图：' in p.text for p in doc_unsel.paragraphs)
    with zipfile.ZipFile(str(out_unselected), 'r') as zf:
        assert [n for n in zf.namelist() if n.startswith('word/media/')] == []

    # 3. 勾选后套打含既有书签 ID(7 / 12) 的 E46 母版：书签 ID 从 max_id+1 (=13) 递增零冲突 + 真实嵌图带图题
    bp_dict = bp.to_dict()
    bp_dict['sections'][4]['content_blocks'][0]['media_candidates'][0]['selected'] = True
    prebookmarked_tpl = _make_prebookmarked_template(tmp_path / 'pre_bm_tpl.docx')
    out_tpl = export_composed_bid_docx(
        bp_dict, tmp_path / 'tpl_selected.docx',
        template_docx_path=prebookmarked_tpl, tenant_id=1, media_dir=media_dir,
    )
    doc_tpl = Document(str(out_tpl))
    body_bm_starts = list(doc_tpl.element.iter(qn('w:bookmarkStart')))
    bm_by_name = {bm.get(qn('w:name')): int(bm.get(qn('w:id'))) for bm in body_bm_starts}
    assert bm_by_name['tpl_body_mark'] == 7
    assert bm_by_name['bg_resp_001'] >= 13
    assert len({int(bm.get(qn('w:id'))) for bm in body_bm_starts}) == len(body_bm_starts)
    assert doc_tpl.settings.element.find(qn('w:updateFields')).get(qn('w:val')) == 'true'
    assert any('图 1：MaaS Token 计量配置中心' in p.text for p in doc_tpl.paragraphs)
    with zipfile.ZipFile(str(out_tpl), 'r') as zf:
        assert len([n for n in zf.namelist() if n.startswith('word/media/')]) == 1

    # 4. 暗标脱敏时序验证：target_heading 取已完成 _san() 的第五部分章节名，且 hide_logo_media 禁嵌图
    blind_tender = _make_maas_tender_docx(tmp_path / 'blind_tender.docx', include_blind_word=True)
    bp_blind = compose_bid_blueprint(
        blind_tender,
        use_ai=False,
        blind_bid_mode=True,
        blind_custom_words=['星图智算核心产品'],
        knowledge_provider=prov,
    )
    b_dev = next(s for s in bp_blind.sections if s.section_id == 'sec_deviation').content_blocks[0]
    assert b_dev['target_bookmark'] == 'bg_resp_001'
    assert '星图智算核心产品' not in str(b_dev['target_heading'])
    assert '[已按暗标屏蔽]' in str(b_dev['target_heading'])

    bp_blind_dict = bp_blind.to_dict()
    bp_blind_dict['sections'][4]['content_blocks'][0]['media_candidates'][0]['selected'] = True
    out_blind = export_composed_bid_docx(bp_blind_dict, tmp_path / 'blind_out.docx', tenant_id=1, media_dir=media_dir)
    doc_blind = Document(str(out_blind))
    assert any('暗标模式纯文字占位：已按暗标规则隐去配图' in p.text for p in doc_blind.paragraphs)
    with zipfile.ZipFile(str(out_blind), 'r') as zf:
        assert [n for n in zf.namelist() if n.startswith('word/media/')] == []


def test_e52_api_member_media_selections_backfill_cert_and_admin_purge(tmp_path, monkeypatch):
    iso_lib = _copy_isolated_lib(tmp_path)
    media_dir = tmp_path / 'indicator_media'
    monkeypatch.setattr(indicator_lib_mod, 'DEFAULT_INDICATOR_LIBRARY_DIR', iso_lib)
    monkeypatch.setattr(indicator_lib_mod, 'DEFAULT_INDICATOR_MEDIA_DIR', media_dir)

    tender_p = _make_maas_tender_docx(tmp_path / 'e52_api_tender.docx')
    png_ind = _make_img_bytes('PNG', (150, 90), (234, 88, 12))
    png_cert = _make_img_bytes('PNG', (180, 120), (34, 197, 94))

    db_file = tmp_path / 'e52_api.db'
    app = create_app(database_url=f"sqlite:///{db_file.as_posix()}", auto_init_db=True)
    created_cert_id: int | None = None
    created_draft_id: int | None = None

    with TestClient(app) as tc:
        admin_h = _login_headers(tc, 'admin')
        member_h = _login_headers(tc, 'liming')

        # 建二租户普通业务员验证租户隔离
        r_t2 = tc.post('/api/auth/tenants', headers=admin_h, json={'name': 'E52二租户隔离部'})
        assert r_t2.status_code in (200, 201), r_t2.text
        t2_id = int(r_t2.json()['id'])
        r_u2 = tc.post(
            '/api/auth/users', headers=admin_h,
            json={'username': 'e52_t2_member', 'password': 'Password123!', 'tenant_id': t2_id, 'role': 'member'},
        )
        assert r_u2.status_code in (200, 201), r_u2.text
        t2_h = _login_headers(tc, 'e52_t2_member', 'Password123!')

        try:
            # 1. 普通部门成员可直接上传并读回自身租户的指标截图（非 require_admin）
            r_up = tc.post(
                '/api/composer/indicators/entries/maas_token_metering_billing/media',
                headers=member_h,
                data={'line': 'maas', 'caption': 'API部门截图Token大屏', 'feature_tags': 'Token,计量,账单'},
                files={'file': ('api_tok.png', png_ind, 'image/png')},
            )
            assert r_up.status_code == 200, r_up.text
            asset = r_up.json()
            aid = asset['asset_id']
            assert asset['caption'] == 'API部门截图Token大屏'

            r_fetch = tc.get(asset['media_url'], headers=member_h)
            assert r_fetch.status_code == 200
            assert r_fetch.headers.get('x-content-type-options') == 'nosniff'
            assert r_fetch.content == png_ind

            # 跨租户不可读、不可删 -> 404
            assert tc.get(asset['media_url'], headers=t2_h).status_code == 404
            assert tc.delete(
                f"/api/composer/indicators/entries/maas_token_metering_billing/media/{aid}",
                headers=t2_h, params={'line': 'maas'},
            ).status_code == 404

            # 2. 为租户 1 上传企业证照扫描件（验证重导不丢 E39 证照图）
            r_cert = tc.post(
                '/api/rules/certificates', headers=member_h,
                json={'cert_name': '企业法人营业执照', 'cert_no': 'LIC-E52', 'is_long_term': True},
            )
            assert r_cert.status_code == 200, r_cert.text
            created_cert_id = int(r_cert.json()['id'])
            r_c_att = tc.post(
                f"/api/rules/certificates/{created_cert_id}/attachment", headers=member_h,
                files={'file': ('e52_biz_lic.png', png_cert, 'image/png')},
            )
            assert r_c_att.status_code == 200, r_c_att.text

            # 获取 MaaS 专精 Skill
            r_skills = tc.get('/api/composer/skills', headers=member_h)
            assert r_skills.status_code == 200
            maas_skill = next(s for s in r_skills.json()['items'] if s.get('biz_line') == 'maas')

            # 3. 同步生成主标草稿：初始 media_candidates[*].selected=False，首次下载仅含 E39 证照 1 张图
            r_gen = tc.post(
                '/api/composer/generate', headers=member_h,
                data={
                    'compose_mode': 'skeleton_v1',
                    'bid_role': 'main',
                    'skill_id': str(maas_skill['id']),
                    'use_ai': 'false',
                    'use_indicator_library': 'true',
                    'async_run': 'false',
                },
                files=[('tender_file', ('e52_api_tender.docx', tender_p.read_bytes(), 'application/octet-stream'))],
            )
            assert r_gen.status_code == 200, r_gen.text
            draft = r_gen.json()
            created_draft_id = int(draft['id'])
            assert draft['bid_role'] == 'main'
            assert 'attachment_path' not in json.dumps(draft, ensure_ascii=False)

            r_dl_init = tc.get(f"/api/composer/drafts/{created_draft_id}/download", headers=member_h)
            assert r_dl_init.status_code == 200
            with zipfile.ZipFile(io.BytesIO(r_dl_init.content), 'r') as zf:
                assert len([n for n in zf.namelist() if n.startswith('word/media/')]) == 1

            # 4. 勾选章节配图 -> PUT /media-selections（flag_modified 落库 + 清缓存）-> 重导同时保留 E39 证照图与 E52 配图
            sec_sco = next(s for s in draft['blueprint']['sections'] if s['section_id'] == 'sec_scoring')
            blk_with_mc = next(
                b for b in sec_sco['content_blocks']
                if any(m.get('asset_id') == aid for m in (b.get('media_candidates') or []))
            )
            blk_key = blk_with_mc.get('chapter_id') or blk_with_mc.get('topic_id') or blk_with_mc.get('bookmark_name')

            r_sel = tc.put(
                f"/api/composer/drafts/{created_draft_id}/media-selections", headers=member_h,
                json={'selections': [{
                    'section_id': 'sec_scoring',
                    'block_id': blk_key,
                    'indicator_id': 'maas_token_metering_billing',
                    'asset_id': aid,
                    'selected': True,
                }]},
            )
            assert r_sel.status_code == 200, r_sel.text
            r_get = tc.get(f"/api/composer/drafts/{created_draft_id}", headers=member_h)
            assert r_get.status_code == 200
            refetched_mc = next(
                m
                for s in r_get.json()['blueprint']['sections'] if s['section_id'] == 'sec_scoring'
                for b in s['content_blocks']
                for m in (b.get('media_candidates') or [])
                if m.get('asset_id') == aid
            )
            assert refetched_mc['selected'] is True

            # 触发按需重导并检查 2 张图均内嵌（E39 内存回填未泄露进 DB）
            r_dl_regen = tc.get(f"/api/composer/drafts/{created_draft_id}/download", headers=member_h)
            assert r_dl_regen.status_code == 200
            with zipfile.ZipFile(io.BytesIO(r_dl_regen.content), 'r') as zf:
                media_names = [n for n in zf.namelist() if n.startswith('word/media/')]
                assert len(media_names) == 2, f"期望保留 E39 证照图 + 新增 E52 指标截图共 2 张，实际: {media_names}"
            r_get_after = tc.get(f"/api/composer/drafts/{created_draft_id}", headers=member_h)
            assert 'attachment_path' not in json.dumps(r_get_after.json(), ensure_ascii=False)

            # 5. 普通用户解绑单图 & admin 全局删条跨租户清孤儿 + AuditLog 校验
            r_del_m = tc.delete(
                f"/api/composer/indicators/entries/maas_token_metering_billing/media/{aid}",
                headers=member_h, params={'line': 'maas'},
            )
            assert r_del_m.status_code == 200

            r_new_ind = tc.post(
                '/api/composer/indicators/entries', headers=admin_h,
                json={
                    'line': 'common',
                    'indicator_id': 'temp_e52_purge_ind',
                    'category': '技术方案',
                    'indicator_name': 'E52全局清理测试指标',
                    'standard_response': '具备完整高可用容灾切换能力，保障系统稳定运行。',
                },
            )
            assert r_new_ind.status_code == 200, r_new_ind.text
            up_t1 = tc.post(
                '/api/composer/indicators/entries/temp_e52_purge_ind/media', headers=member_h,
                data={'line': 'common', 'caption': 'T1图'},
                files={'file': ('t1.png', png_ind, 'image/png')},
            )
            up_t2 = tc.post(
                '/api/composer/indicators/entries/temp_e52_purge_ind/media', headers=t2_h,
                data={'line': 'common', 'caption': 'T2图'},
                files={'file': ('t2.png', png_ind, 'image/png')},
            )
            assert up_t1.status_code == 200 and up_t2.status_code == 200
            assert (media_dir / '1' / 'common' / 'temp_e52_purge_ind').is_dir()
            assert (media_dir / str(t2_id) / 'common' / 'temp_e52_purge_ind').is_dir()

            r_del_ind = tc.delete(
                '/api/composer/indicators/entries/temp_e52_purge_ind',
                headers=admin_h, params={'line': 'common'},
            )
            assert r_del_ind.status_code == 200
            assert not (media_dir / '1' / 'common' / 'temp_e52_purge_ind').exists()
            assert not (media_dir / str(t2_id) / 'common' / 'temp_e52_purge_ind').exists()

            # 422 拦截非法 bid_role
            r_bad_role = tc.post(
                '/api/composer/generate', headers=member_h,
                data={
                    'compose_mode': 'skeleton_v1',
                    'bid_role': 'invalid_role',
                    'use_ai': 'false',
                },
                files=[('tender_file', ('bad.docx', tender_p.read_bytes(), 'application/octet-stream'))],
            )
            assert r_bad_role.status_code == 422
            assert r_bad_role.json()['detail']['code'] == 'INVALID_BID_ROLE'

            # 校验审计动作
            r_aud = tc.get('/api/reports/audit-logs', headers=admin_h, params={'page_size': 50})
            assert r_aud.status_code == 200, r_aud.text
            actions = {item['action'] for item in r_aud.json()['items']}
            assert 'indicator_media_upload' in actions
            assert 'indicator_media_delete' in actions
            assert 'composer_media_selections_update' in actions
        finally:
            if created_draft_id is not None:
                tc.delete(f"/api/composer/drafts/{created_draft_id}", headers=member_h)
            if created_cert_id is not None:
                tc.delete(f"/api/rules/certificates/{created_cert_id}", headers=member_h)
