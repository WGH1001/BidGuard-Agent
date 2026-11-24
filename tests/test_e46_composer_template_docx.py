# -*- coding: utf-8 -*-
"""E46 · F8 企业自有 `.docx` 母版上传与样式套打卡 全链路验收测试。

验证范围（对齐 docs/cards/E46-F8企业自有docx母版上传与样式套打卡.md §3）：
1. 跨 <w:r> Run 拆分保样替换与全区域覆盖（正文段落 + 纵向合并 cell._tc 去重表格 + 页眉/页脚），零残留裸 {{...}}；
2. 缺失字段回退 `[待人工填报：...]`、双 {{BIDGUARD_BODY}} 防重插锁、分块锚点原位插入与无锚点文末分页追加；
3. 前后端硬互斥（blind_bid_mode=True / compose_scope='section' + template_id -> 422）、流式限流 422 FILE_TOO_LARGE、魔数/解析校验 422 INVALID_TEMPLATE_DOCX、多租户 404 隔离与零宿主绝对路径泄漏。
"""
from __future__ import annotations

import io
import os
from pathlib import Path
import sys

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from fastapi.testclient import TestClient
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from backend.main import create_app
import backend.routers.composer as composer_router
from core.bid_composer import (
    compose_bid_blueprint,
    export_composed_bid_docx,
    inspect_docx_template,
)


def _login_headers(client: TestClient, username: str, password: str = 'BidGuard2026!') -> dict[str, str]:
    resp = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert resp.status_code == 200, resp.text
    return {'Authorization': f"Bearer {resp.json()['token']}"}


def _collect_all_doc_text(doc: Document) -> str:
    """收集正文 + cell._tc 去重表格 + 全部节页眉页脚的可见文本。"""
    chunks: list[str] = []
    seen_tc: set[Any] = set()

    def _walk(container) -> None:
        for p in getattr(container, 'paragraphs', None) or []:
            if p.text:
                chunks.append(p.text)
        for tbl in getattr(container, 'tables', None) or []:
            for row in tbl.rows:
                for cell in row.cells:
                    if cell._tc in seen_tc:
                        continue
                    seen_tc.add(cell._tc)
                    _walk(cell)

    _walk(doc)
    for sec in doc.sections:
        for attr in (
            'header',
            'footer',
            'first_page_header',
            'first_page_footer',
            'even_page_header',
            'even_page_footer',
        ):
            hf = getattr(sec, attr, None)
            if hf is not None:
                _walk(hf)
    return '\n'.join(chunks)


def _make_sample_tender_docx(path: Path) -> Path:
    doc = Document()
    doc.add_paragraph('项目名称：智慧固废监管平台建设采购项目')
    doc.add_paragraph('采购编号：BG-2026-046')
    doc.add_paragraph('采购人名称：江苏某市政务服务中心')
    doc.add_paragraph('最高限价：人民币 1200000 元')
    doc.add_paragraph('第四章 采购需求')
    doc.add_paragraph('★1.投标人须具备有效期内的营业执照及 ISO9001 质量管理体系认证。')
    doc.add_paragraph('评分细则：')
    doc.add_paragraph('1. 技术方案与架构设计（30分）：结合业务场景阐述高可用架构。')
    doc.add_paragraph('2. 售后服务与运维保障（20分）：明确响应时长与本地化支持。')
    doc.save(str(path))
    return path


def _set_cell_vmerge(cell, val: str | None) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    vm = OxmlElement('w:vMerge')
    if val is not None:
        vm.set(qn('w:val'), val)
    tcPr.append(vm)


def test_e46_cross_run_preserve_style_vmerge_headers_and_dedup_anchors(tmp_path):
    """验证跨 <w:r> 保样替换、纵向合并表格 cell._tc 去重、页眉页脚替换与重复锚点防重插。"""
    tpl_path = tmp_path / 'company_tpl.docx'
    tpl = Document()
    tpl.add_paragraph('企业内部保密投标文件模板封面')

    # 1. 跨 3 个 <w:r> 拆分的 {{project_name}}，首个 Run 设红色微软雅黑
    p_name = tpl.add_paragraph()
    r0 = p_name.add_run('项目名称：{{')
    r0.font.name = '微软雅黑'
    r0._r.get_or_add_rPr().get_or_add_rFonts().set(qn('w:eastAsia'), '微软雅黑')
    r0.font.color.rgb = RGBColor(0xFF, 0x00, 0x00)
    r0.font.size = Pt(14)
    r0.bold = True
    r1 = p_name.add_run('project_')
    r1.font.color.rgb = RGBColor(0x00, 0x00, 0xFF)
    r2 = p_name.add_run('name}}（内部终审稿）')
    r2.italic = True

    # 2. 含纵向合并单元格的封面信息表
    tbl = tpl.add_table(rows=2, cols=2)
    tbl.rows[0].cells[0].text = '项目编号'
    tbl.rows[0].cells[1].text = '{{project_code}}'
    _set_cell_vmerge(tbl.rows[0].cells[1], 'restart')
    tbl.rows[1].cells[0].text = '补充说明'
    _set_cell_vmerge(tbl.rows[1].cells[1], None)

    # 3. 页眉/页脚占位符
    sec0 = tpl.sections[0]
    sec0.header.paragraphs[0].text = '采购人：{{buyer_name}}'
    sec0.footer.paragraphs[0].text = '开标时间：{{open_date}}'

    # 4. 故意放置两处 {{BIDGUARD_BODY}} 检验防重插锁
    tpl.add_paragraph('{{BIDGUARD_BODY}}')
    tpl.add_paragraph('中间模板保留声明段落')
    tpl.add_paragraph('{{BIDGUARD_BODY}}')
    tpl.save(str(tpl_path))

    scan = inspect_docx_template(tpl_path)
    assert scan['has_header_footer'] is True
    for expected in ('{{project_name}}', '{{project_code}}', '{{buyer_name}}', '{{open_date}}', '{{BIDGUARD_BODY}}'):
        assert expected in scan['placeholders_detected']

    tender_p = _make_sample_tender_docx(tmp_path / 'tender.docx')
    bp = compose_bid_blueprint(tender_p, use_ai=False)
    bp_dict = bp.to_dict()
    bp_dict['project_name'] = '智慧固废协同监管项目'
    bp_dict['project_code'] = 'JSZC-2026-888'
    bp_dict['buyer_name'] = '江苏省生态环境厅'
    bp_dict['open_date'] = '2026-12-01'

    out_p = tmp_path / 'out_with_tpl.docx'
    export_composed_bid_docx(bp_dict, out_p, template_docx_path=tpl_path)
    out_doc = Document(str(out_p))

    full_text = _collect_all_doc_text(out_doc)
    assert '{{' not in full_text and '}}' not in full_text
    assert '智慧固废协同监管项目（内部终审稿）' in full_text
    assert 'JSZC-2026-888' in full_text
    assert '采购人：江苏省生态环境厅' in full_text
    assert '开标时间：2026-12-01' in full_text
    assert '企业内部保密投标文件模板封面' in full_text

    # 验证首 Run 红色微软雅黑样式保留
    hit_p = next(p for p in out_doc.paragraphs if '智慧固废协同监管项目' in p.text)
    first_non_empty_r = next(r for r in hit_p.runs if r.text)
    assert first_non_empty_r.font.name == '微软雅黑'
    assert first_non_empty_r.font.color.rgb == RGBColor(0xFF, 0x00, 0x00)
    assert first_non_empty_r.bold is True

    # 验证双 {{BIDGUARD_BODY}} 只插入了一次（第五部分仅出现一次）
    assert full_text.count('第五部分 技术与商务实施方案') == 1


def test_e46_missing_meta_fallback_split_anchors_and_append_end(tmp_path):
    """验证缺失字段回退槽位、分块锚点原位插入及无锚点文末分页追加。"""
    # A. 缺失字段 + 分块锚点 ({{BIDGUARD_PRICE}} / {{BIDGUARD_DEVIATION}} / {{BIDGUARD_CERTS}} / {{BIDGUARD_BODY}})
    tpl_split = tmp_path / 'tpl_split.docx'
    d1 = Document()
    d1.add_paragraph('编号：{{project_code}} ｜ 日期：{{open_date}} ｜ 甲方：{{buyer_name}}')
    d1.add_paragraph('--- 资质插槽 ---')
    d1.add_paragraph('{{BIDGUARD_CERTS}}')
    d1.add_paragraph('--- 报价插槽 ---')
    d1.add_paragraph('{{BIDGUARD_PRICE}}')
    d1.add_paragraph('--- 偏离插槽 ---')
    d1.add_paragraph('{{BIDGUARD_DEVIATION}}')
    d1.add_paragraph('--- 正文插槽 ---')
    d1.add_paragraph('{{BIDGUARD_BODY}}')
    d1.save(str(tpl_split))

    tender_p = _make_sample_tender_docx(tmp_path / 'tender2.docx')
    bp = compose_bid_blueprint(tender_p, use_ai=False).to_dict()
    bp['project_code'] = ''
    bp['open_date'] = None
    bp['buyer_name'] = ''

    out_split = tmp_path / 'out_split.docx'
    export_composed_bid_docx(bp, out_split, template_docx_path=tpl_split)
    txt_split = _collect_all_doc_text(Document(str(out_split)))
    assert '{{' not in txt_split and '}}' not in txt_split
    assert '[待人工填报：项目编号]' in txt_split
    assert '[待人工填报：开标日期]' in txt_split
    assert '[待人工填报：采购人名称]' in txt_split
    # 分块各出现一次且有序
    pos_certs = txt_split.index('第二部分 资格审查与企业资质证明文件')
    pos_price = txt_split.index('第三部分 开标一览表与分项报价占位（合规锁账）')
    pos_dev = txt_split.index('第四部分 实质性条款（★/▲）响应与技术/商务偏离表')
    pos_scoring = txt_split.index('第五部分 技术与商务实施方案')
    assert pos_certs < pos_price < pos_dev < pos_scoring
    assert txt_split.count('第三部分 开标一览表与分项报价占位（合规锁账）') == 1

    # B. 无任何 {{BIDGUARD_*}} 内容锚点 -> 文末分页追加
    tpl_no_anchor = tmp_path / 'tpl_no_anchor.docx'
    d2 = Document()
    d2.add_paragraph('企业封面固定页 {{project_name}}')
    d2.save(str(tpl_no_anchor))
    out_append = tmp_path / 'out_append.docx'
    export_composed_bid_docx(bp, out_append, template_docx_path=tpl_no_anchor)
    doc_append = Document(str(out_append))
    txt_append = _collect_all_doc_text(doc_append)
    assert '企业封面固定页' in txt_append
    assert '第五部分 技术与商务实施方案' in txt_append
    assert txt_append.index('企业封面固定页') < txt_append.index('第五部分 技术与商务实施方案')

    # C. core 层直调硬互斥防线
    with pytest.raises(ValueError, match='BLIND_BID_TEMPLATE_CONFLICT'):
        compose_bid_blueprint(tender_p, use_ai=False, blind_bid_mode=True, template_docx_path=tpl_no_anchor)
    with pytest.raises(ValueError, match='SECTION_COMPOSE_TEMPLATE_UNSUPPORTED'):
        compose_bid_blueprint(
            tender_p,
            use_ai=False,
            compose_scope='section',
            target_section_topic='技术方案',
            template_docx_path=tpl_no_anchor,
        )
    with pytest.raises(ValueError, match='BLIND_BID_TEMPLATE_CONFLICT'):
        export_composed_bid_docx({**bp, 'blind_bid_mode': True}, tmp_path / 'nope.docx', template_docx_path=tpl_no_anchor)


def test_e46_api_template_lifecycle_mutex_streaming_limit_and_tenant_isolation(tmp_path, monkeypatch):
    """验证 API 上传/查询/删除、流式限流、魔数校验、暗标/单章 422 硬互斥及跨租户 404 隔离。"""
    tpl_root = (tmp_path / 'composer_templates').resolve()
    monkeypatch.setattr(composer_router, '_COMPOSER_TEMPLATES_ROOT', tpl_root)

    # 准备合法企业母版
    tpl_path = tmp_path / 'api_tpl.docx'
    d = Document()
    d.sections[0].header.paragraphs[0].text = 'XX集团标准投标页眉 · {{buyer_name}}'
    d.add_paragraph('项目名称：{{project_name}}（编号：{{project_code}}）')
    d.add_paragraph('{{BIDGUARD_BODY}}')
    d.save(str(tpl_path))
    tpl_bytes = tpl_path.read_bytes()

    tender_p = _make_sample_tender_docx(tmp_path / 'api_tender.docx')
    tender_bytes = tender_p.read_bytes()

    db_file = tmp_path / 'e46_api.db'
    app = create_app(database_url=f"sqlite:///{db_file.as_posix()}", auto_init_db=True)
    with TestClient(app) as tc:
        admin_h = _login_headers(tc, 'admin')
        # 获取或创建一个非 tenant 1 的租户账号验证隔离
        r_tenants = tc.get('/api/auth/tenants', headers=admin_h)
        assert r_tenants.status_code == 200, r_tenants.text
        t_raw = r_tenants.json()
        t_list = t_raw if isinstance(t_raw, list) else (t_raw.get('items') or [])
        other_tid = next((int(t['id']) for t in t_list if int(t['id']) != 1), None)
        if other_tid is None:
            r_ct = tc.post('/api/auth/tenants', headers=admin_h, json={'name': 'E46隔离二部门'})
            assert r_ct.status_code in (200, 201), r_ct.text
            other_tid = int(r_ct.json()['id'])
        r_cu = tc.post(
            '/api/auth/users',
            headers=admin_h,
            json={'username': 'e46_t2_user', 'password': 'Password123!', 'tenant_id': other_tid, 'role': 'member'},
        )
        assert r_cu.status_code in (200, 201), r_cu.text
        t2_h = _login_headers(tc, 'e46_t2_user', 'Password123!')

        # 1. 伪造 .docx 与流式体积超限校验
        r_bad_magic = tc.post(
            '/api/composer/templates',
            headers=admin_h,
            files=[('file', ('fake.docx', b'not-a-zip-file-content', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'))],
        )
        assert r_bad_magic.status_code == 422
        assert r_bad_magic.json()['detail']['code'] == 'INVALID_TEMPLATE_DOCX'

        monkeypatch.setattr(composer_router, '_MAX_TEMPLATE_BYTES', 1024)
        r_too_big = tc.post(
            '/api/composer/templates',
            headers=admin_h,
            files=[('file', ('big.docx', b'PK\x03\x04' + b'x' * 2048, 'application/octet-stream'))],
        )
        assert r_too_big.status_code == 422
        assert r_too_big.json()['detail']['code'] == 'FILE_TOO_LARGE'
        monkeypatch.setattr(composer_router, '_MAX_TEMPLATE_BYTES', 50 * 1024 * 1024)

        # 2. 正常上传母版 & 列表查询（不含宿主绝对路径）
        r_up = tc.post(
            '/api/composer/templates',
            headers=admin_h,
            data={'name': '公司VI标准母版'},
            files=[('file', ('vi_tpl.docx', tpl_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'))],
        )
        assert r_up.status_code == 200, r_up.text
        up_data = r_up.json()
        tpl_id = up_data['template_id']
        assert tpl_id.startswith('tpl_')
        assert up_data['name'] == '公司VI标准母版'
        assert up_data['has_header_footer'] is True
        assert '{{project_name}}' in up_data['placeholders_detected']
        assert '{{BIDGUARD_BODY}}' in up_data['placeholders_detected']
        assert 'file_rel_path' not in up_data
        assert str(tmp_path) not in r_up.text

        r_list = tc.get('/api/composer/templates', headers=admin_h)
        assert r_list.status_code == 200
        assert any(it['template_id'] == tpl_id for it in r_list.json()['items'])

        # 3. 跨租户不可见、不可引用、不可删除 -> 404
        assert tc.get('/api/composer/templates', headers=t2_h).json()['total'] == 0
        r_t2_del = tc.delete(f"/api/composer/templates/{tpl_id}", headers=t2_h)
        assert r_t2_del.status_code == 404
        r_t2_gen = tc.post(
            '/api/composer/generate',
            headers=t2_h,
            data={'template_id': tpl_id, 'use_ai': 'false'},
            files=[('tender_file', ('t2.docx', tender_bytes, 'application/octet-stream'))],
        )
        assert r_t2_gen.status_code == 404

        # 4. 前置硬互斥：暗标 + 母版 -> 422 BLIND_BID_TEMPLATE_CONFLICT
        r_mutex_blind = tc.post(
            '/api/composer/generate',
            headers=admin_h,
            data={'template_id': tpl_id, 'blind_bid_mode': 'true', 'use_ai': 'false'},
            files=[('tender_file', ('t.docx', tender_bytes, 'application/octet-stream'))],
        )
        assert r_mutex_blind.status_code == 422
        assert r_mutex_blind.json()['detail']['code'] == 'BLIND_BID_TEMPLATE_CONFLICT'

        # 5. 前置硬互斥：单章专项 + 母版 -> 422 SECTION_COMPOSE_TEMPLATE_UNSUPPORTED
        r_mutex_sec = tc.post(
            '/api/composer/generate',
            headers=admin_h,
            data={'template_id': tpl_id, 'compose_scope': 'section', 'target_section_topic': '技术方案', 'use_ai': 'false'},
            files=[('tender_file', ('t.docx', tender_bytes, 'application/octet-stream'))],
        )
        assert r_mutex_sec.status_code == 422
        assert r_mutex_sec.json()['detail']['code'] == 'SECTION_COMPOSE_TEMPLATE_UNSUPPORTED'

        # 6. 套用母版正常同步生成 & 下载（无宿主路径外泄）
        r_gen = tc.post(
            '/api/composer/generate',
            headers=admin_h,
            data={'template_id': tpl_id, 'use_ai': 'false', 'async_run': 'false'},
            files=[('tender_file', ('api_tender.docx', tender_bytes, 'application/octet-stream'))],
        )
        assert r_gen.status_code == 200, r_gen.text
        gen_data = r_gen.json()
        assert gen_data['template_id'] == tpl_id
        assert gen_data['template_name'] == '公司VI标准母版'
        assert str(tmp_path) not in r_gen.text

        r_dl = tc.get(gen_data['download_url'], headers=admin_h)
        assert r_dl.status_code == 200
        dl_doc = Document(io.BytesIO(r_dl.content))
        dl_text = _collect_all_doc_text(dl_doc)
        assert 'XX集团标准投标页眉 · 江苏某市政务服务中心' in dl_text
        assert '智慧固废监管平台建设采购项目（编号：BG-2026-046）' in dl_text
        assert '{{' not in dl_text and '}}' not in dl_text
        assert tc.delete(f"/api/composer/drafts/{gen_data['id']}", headers=admin_h).status_code == 200

        # 7. 删除母版清理文件与清单
        r_del = tc.delete(f"/api/composer/templates/{tpl_id}", headers=admin_h)
        assert r_del.status_code == 200
        assert tc.get('/api/composer/templates', headers=admin_h).json()['total'] == 0
