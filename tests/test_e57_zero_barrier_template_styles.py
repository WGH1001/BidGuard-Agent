# -*- coding: utf-8 -*-
"""E57 · 企业母版零门槛升级与样式落地卡 全链路验收测试。

验证范围（对齐 docs/cards/E57-企业母版零门槛升级与样式落地卡.md）：
1. style_only 样式真落地与零污染：全新空白 Document() 渲染，零旧正文/零旧图片/零旧作者元数据残留，
   精确落地页边距、H1~H4 字体字号加粗、正文行距与首行缩进、表格字体字号；支持单章补写与暗标模式
   （暗标素颜规范绝对优先，无封面/页眉/彩色/底纹/粗斜体）；
2. cover_and_style 中文占位符精确白名单与跨 Run 保样替换：识别 8 个中文占位符，普通 【...】 原样放行且
   不报 unknown_placeholders；保留封面/页眉页脚与页面设置，新章节按提取样式渲染；原 {{...}} 100% 兼容；
3. 标准空白中文母版内存动态下载 GET /api/composer/templates/sample-docx；
4. API 全生命周期：历史标书上传自动推荐 style_only、老 manifest.json 缺省平滑回退 cover_and_style、
   PATCH 模式切换 + AuditLog、暗标/单章互斥边界（cover_and_style 422、style_only 200）、
   以及草稿冻结 template_mode & template_style_spec（模板删除后触发按需重导仍严格还原版式）。
"""
from __future__ import annotations

import base64
import io
import json
import os
from pathlib import Path
import sys
from typing import Any

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import backend.database as db_mod
from backend.main import create_app
from backend.models import AuditLog
import backend.routers.composer as composer_router
from core.bid_composer import (
    build_sample_company_template_docx,
    compose_bid_blueprint,
    export_composed_bid_docx,
    inspect_docx_template,
)
from core.doc_formatter import extract_docx_style_profile

# 1x1 像素透明 PNG，用于检验 style_only 模式绝不残留原样稿图片
_TINY_PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
)


def _login_headers(client: TestClient, username: str, password: str = 'BidGuard2026!') -> dict[str, str]:
    resp = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert resp.status_code == 200, resp.text
    return {'Authorization': f"Bearer {resp.json()['token']}"}


def _set_run_zh_font(run, font_zh: str, size_pt: float, bold: bool = False, color_hex: str | None = None) -> None:
    run.font.name = font_zh
    run._r.get_or_add_rPr().get_or_add_rFonts().set(qn('w:eastAsia'), font_zh)
    run.font.size = Pt(size_pt)
    run.bold = bold
    if color_hex:
        run.font.color.rgb = RGBColor.from_string(color_hex)


def _get_run_zh_font(run) -> str:
    rPr = run._r.find(qn('w:rPr'))
    if rPr is not None:
        rFonts = rPr.find(qn('w:rFonts'))
        if rFonts is not None:
            ea = rFonts.get(qn('w:eastAsia'))
            if ea:
                return str(ea)
    return str(run.font.name or '')


def _collect_all_doc_text(doc: Document) -> str:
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
    doc.add_paragraph('项目名称：智慧医疗数据安全治理采购项目')
    doc.add_paragraph('采购编号：BG-2026-057')
    doc.add_paragraph('采购人名称：南京市某医院信息科')
    doc.add_paragraph('开标日期：2026年12月30日')
    doc.add_paragraph('最高限价：人民币 880000 元')
    doc.add_paragraph('第四章 采购需求')
    doc.add_paragraph('★1.投标人须具备有效期内的营业执照及 ISO27001 信息安全管理体系认证。')
    doc.add_paragraph('评分细则：')
    doc.add_paragraph('1. 技术方案与总体架构（30分）：结合业务场景阐述高可用与安全防护架构。')
    doc.add_paragraph('2. 实施与运维保障（20分）：明确响应时长与本地化服务团队。')
    doc.save(str(path))
    return path


def _make_historical_bid_docx(path: Path, sentinel: str = '绝不能出现在新标书里的历史项目旧正文内容_SECRET_057') -> Path:
    """构造带历史正文(>=12段)、旧图片、旧作者元数据与明确版式规范的历史标书样稿。"""
    doc = Document()
    doc.core_properties.author = 'OldCompanySecretAuthor'
    sec = doc.sections[0]
    sec.top_margin = Mm(31)
    sec.bottom_margin = Mm(29)
    sec.left_margin = Mm(30)
    sec.right_margin = Mm(24)

    # 插入旧图片
    p_img = doc.add_paragraph()
    p_img.add_run().add_picture(io.BytesIO(_TINY_PNG), width=Mm(10))

    # H1~H4 明确样式
    h1 = doc.add_heading('', level=1)
    _set_run_zh_font(h1.add_run('第一章 历史项目技术方案'), '黑体', 18, bold=True)
    h2 = doc.add_heading('', level=2)
    _set_run_zh_font(h2.add_run('1.1 历史总体架构'), '楷体', 15, bold=True)
    h3 = doc.add_heading('', level=3)
    _set_run_zh_font(h3.add_run('1.1.1 历史核心模块'), '仿宋', 13, bold=True)
    h4 = doc.add_heading('', level=4)
    _set_run_zh_font(h4.add_run('1.1.1.1 历史子项说明'), '宋体', 12, bold=True)

    # 12 段历史正文（楷体 12.5pt，1.75 倍行距，首行缩进 2 字符）
    for i in range(12):
        p = doc.add_paragraph()
        p.paragraph_format.line_spacing = 1.75
        p.paragraph_format.first_line_indent = Pt(25)
        r = p.add_run(f'{sentinel} 第{i + 1}段：历史某政务云二期项目详细实施方案与架构说明，含旧项目名称与旧数据。')
        _set_run_zh_font(r, '楷体', 12.5, bold=False)

    # 历史表格（黑体 9pt）
    tbl = doc.add_table(rows=2, cols=2)
    for row in tbl.rows:
        for cell in row.cells:
            p = cell.paragraphs[0]
            r = p.add_run('历史表格单元格内容')
            _set_run_zh_font(r, '黑体', 9, bold=False)

    doc.save(str(path))
    return path


def test_e57_style_only_real_layout_zero_leak_and_blind_section(tmp_path):
    """验证 style_only 样式真落地、零旧正文/旧图/旧元数据残留，以及单章与暗标素颜优先。"""
    tender_p = _make_sample_tender_docx(tmp_path / 'tender.docx')
    sentinel = '绝不能出现在新标书里的历史项目旧正文内容_SECRET_057'
    hist_p = _make_historical_bid_docx(tmp_path / 'history_bid.docx', sentinel=sentinel)

    sampled = extract_docx_style_profile(str(hist_p))
    spec = sampled['spec']
    assert sampled['stats']['body_samples'] >= 12
    assert abs(float(spec['margins_mm']['top']) - 31.0) <= 0.6
    assert abs(float(spec['margins_mm']['left']) - 30.0) <= 0.6
    assert spec['body']['font_zh'] == '楷体'
    assert abs(float(spec['body']['size_pt']) - 12.5) <= 0.2
    assert abs(float(spec['body']['line_spacing']) - 1.75) <= 0.1
    assert spec['headings']['h1']['font_zh'] == '黑体'
    assert abs(float(spec['headings']['h1']['size_pt']) - 18.0) <= 0.2
    assert spec['table']['font_zh'] == '黑体'
    assert abs(float(spec['table']['size_pt']) - 9.0) <= 0.2

    # 1. 全书 style_only 渲染（template_docx_path=None + style_profile_spec=spec）
    bp = compose_bid_blueprint(str(tender_p), use_ai=False)
    out_style = tmp_path / 'out_style_only.docx'
    export_composed_bid_docx(bp, out_style, template_docx_path=None, style_profile_spec=spec)

    doc = Document(str(out_style))
    all_text = _collect_all_doc_text(doc)
    assert sentinel not in all_text
    assert '历史某政务云二期项目' not in all_text
    assert len(doc.inline_shapes) == 0
    assert (doc.core_properties.author or '') != 'OldCompanySecretAuthor'

    sec0 = doc.sections[0]
    assert abs(sec0.top_margin.mm - 31.0) <= 0.6
    assert abs(sec0.bottom_margin.mm - 29.0) <= 0.6
    assert abs(sec0.left_margin.mm - 30.0) <= 0.6
    assert abs(sec0.right_margin.mm - 24.0) <= 0.6

    # 检查 H1 / H2 / 正文 / 表格样式真落地
    h1_paras = [p for p in doc.paragraphs if p.style and p.style.name == 'Heading 1' and p.runs]
    assert h1_paras, '应包含 Heading 1 章节标题'
    assert _get_run_zh_font(h1_paras[0].runs[0]) == '黑体'
    assert abs(h1_paras[0].runs[0].font.size.pt - 18.0) <= 0.2
    assert h1_paras[0].runs[0].bold is True

    body_paras = [
        p for p in doc.paragraphs
        if p.style and p.style.name == 'Normal'
        and p.runs
        and p.paragraph_format.line_spacing
        and abs(float(p.paragraph_format.line_spacing) - 1.75) <= 0.1
    ]
    assert body_paras, '应包含按提取行距(1.75)渲染的正文段落'
    assert any(_get_run_zh_font(r) == '楷体' and r.font.size and abs(r.font.size.pt - 12.5) <= 0.2 for p in body_paras for r in p.runs)
    assert any(p.paragraph_format.first_line_indent and p.paragraph_format.first_line_indent.pt > 15 for p in body_paras)

    assert doc.tables, '应包含报价/偏离等标准表格'
    tbl_runs = [r for tbl in doc.tables for row in tbl.rows for cell in row.cells for p in cell.paragraphs for r in p.runs if r.text.strip()]
    assert tbl_runs
    assert any(_get_run_zh_font(r) == '黑体' and r.font.size and abs(r.font.size.pt - 9.0) <= 0.2 for r in tbl_runs)

    # 2. 单章补写 + style_only
    bp_sec = compose_bid_blueprint(
        str(tender_p),
        use_ai=False,
        compose_scope='section',
        target_section_topic='技术方案',
    )
    out_sec = tmp_path / 'out_section_style_only.docx'
    export_composed_bid_docx(bp_sec, out_sec, template_docx_path=None, style_profile_spec=spec)
    doc_sec = Document(str(out_sec))
    assert abs(doc_sec.sections[0].top_margin.mm - 31.0) <= 0.6
    assert sentinel not in _collect_all_doc_text(doc_sec)

    # 3. 暗标模式 + style_only：暗标素颜规范绝对优先
    bp_blind = compose_bid_blueprint(str(tender_p), use_ai=False, blind_bid_mode=True)
    out_blind = tmp_path / 'out_blind_style_only.docx'
    export_composed_bid_docx(bp_blind, out_blind, template_docx_path=None, style_profile_spec=spec)
    doc_blind = Document(str(out_blind))
    assert len(doc_blind.inline_shapes) == 0
    for s in doc_blind.sections:
        assert not (s.header.paragraphs and any(p.text.strip() for p in s.header.paragraphs))
        assert not (s.footer.paragraphs and any(p.text.strip() for p in s.footer.paragraphs))
    for p in doc_blind.paragraphs:
        for r in p.runs:
            if not r.text.strip():
                continue
            assert not r.bold, f'暗标模式不应出现加粗：{r.text}'
            assert not r.italic, f'暗标模式不应出现斜体：{r.text}'
            if r.font.color and r.font.color.rgb is not None:
                assert str(r.font.color.rgb) == '000000'
    for tbl in doc_blind.tables:
        for row in tbl.rows:
            for cell in row.cells:
                tcPr = cell._tc.find(qn('w:tcPr'))
                if tcPr is not None:
                    assert tcPr.find(qn('w:shd')) is None


def test_e57_cover_and_style_chinese_placeholders_whitelist_and_split_runs(tmp_path):
    """验证中文占位符精确白名单、跨 Run 替换、普通 【...】 原样放行，以及封面保留 + 提取样式渲染。"""
    tender_p = _make_sample_tender_docx(tmp_path / 'tender.docx')
    tpl_p = tmp_path / 'cn_cover_tpl.docx'

    tpl = Document()
    sec = tpl.sections[0]
    sec.top_margin = Mm(33)
    sec.bottom_margin = Mm(28)
    sec.header.paragraphs[0].text = '企业专属页眉 · 【项目名称】'

    p_title = tpl.add_paragraph()
    _set_run_zh_font(p_title.add_run('某科技集团投标文件封面'), '黑体', 20, bold=True)

    # 跨 3 个 Run 拆分的 【项目名称】
    p_proj = tpl.add_paragraph()
    r0 = p_proj.add_run('项目名称：【项目')
    _set_run_zh_font(r0, '微软雅黑', 14, bold=True, color_hex='1D4ED8')
    r1 = p_proj.add_run('名')
    r2 = p_proj.add_run('称】')
    _set_run_zh_font(r2, '微软雅黑', 14, bold=False)

    # 其他白名单中文占位符
    tpl.add_paragraph('项目编号：【项目编号】')
    tpl.add_paragraph('采购人：【采购人】')
    tpl.add_paragraph('开标日期：【开标日期】')

    # 普通中文方括号文本（绝不能被误判为 unknown_placeholders，也不得被替换）
    tpl.add_paragraph('【重要提示：请加盖投标人公章】')
    tpl.add_paragraph('【保密级别：内部】')
    tpl.add_page_break()

    # 若干正文样段供提取样式（仿宋 13pt / 1.6 倍行距）
    for idx in range(3):
        p_s = tpl.add_paragraph()
        p_s.paragraph_format.line_spacing = 1.6
        _set_run_zh_font(p_s.add_run(f'封面编制说明条款{idx + 1}：本投标文件严格响应招标文件各项实质性条款要求。'), '仿宋', 13)

    # 中文正文插入锚点
    tpl.add_paragraph('【正文插入处】')
    tpl.save(str(tpl_p))

    insp = inspect_docx_template(tpl_p)
    assert set(insp['placeholders_detected']) >= {
        '【项目名称】',
        '【项目编号】',
        '【采购人】',
        '【开标日期】',
        '【正文插入处】',
    }
    assert insp['unknown_placeholders'] == [], f"普通【...】不应误报：{insp['unknown_placeholders']}"
    assert '【正文插入处】' in insp['content_anchors']
    assert insp['has_header_footer'] is True

    sampled = extract_docx_style_profile(str(tpl_p))
    bp = compose_bid_blueprint(str(tender_p), use_ai=False)
    out_p = tmp_path / 'out_cn_cover.docx'
    export_composed_bid_docx(bp, out_p, template_docx_path=tpl_p, style_profile_spec=sampled['spec'])

    out_doc = Document(str(out_p))
    all_text = _collect_all_doc_text(out_doc)
    assert '某科技集团投标文件封面' in all_text
    assert '智慧医疗数据安全治理采购项目' in all_text
    assert 'BG-2026-057' in all_text
    assert '南京市某医院信息科' in all_text
    assert '2026-12-30' in all_text
    assert '企业专属页眉 · 智慧医疗数据安全治理采购项目' in all_text
    # 白名单占位符已全部替换清零
    for tok in ('【项目名称】', '【项目编号】', '【采购人】', '【开标日期】', '【正文插入处】'):
        assert tok not in all_text
    # 非白名单普通 【...】 原样保留
    assert '【重要提示：请加盖投标人公章】' in all_text
    assert '【保密级别：内部】' in all_text
    # 原封面页边距保持
    assert abs(out_doc.sections[0].top_margin.mm - 33.0) <= 0.6
    # 新插正文按提取样式(仿宋 13pt / 1.6 倍行距)渲染
    styled_body = [
        p for p in out_doc.paragraphs
        if p.paragraph_format.line_spacing
        and abs(float(p.paragraph_format.line_spacing) - 1.6) <= 0.1
        and any(_get_run_zh_font(r) == '仿宋' and r.font.size and abs(r.font.size.pt - 13.0) <= 0.2 for r in p.runs)
    ]
    assert len(styled_body) >= 4


def test_e57_sample_template_api_lifecycle_mutex_and_frozen_reexport(tmp_path, monkeypatch):
    """验证样例母版下载、上传自动识别、老 manifest 兼容、PATCH 切换+审计、互斥边界与模板删除后按需重导冻结。"""
    db_file = tmp_path / 'e57.db'
    tpl_root = (tmp_path / 'tpl_store').resolve()
    upload_root = (tmp_path / 'composer_uploads').resolve()
    output_root = (tmp_path / 'composer_outputs').resolve()
    monkeypatch.setattr(composer_router, '_COMPOSER_TEMPLATES_ROOT', tpl_root)
    monkeypatch.setattr(composer_router, '_COMPOSER_UPLOADS_ROOT', upload_root)
    monkeypatch.setattr(composer_router, '_COMPOSER_OUTPUT_ROOT', output_root)
    monkeypatch.setattr(composer_router, 'PROJECT_ROOT', tmp_path.resolve())

    # 同步内存辅助函数先单测
    sample_bytes = build_sample_company_template_docx()
    assert sample_bytes.startswith(b'PK\x03\x04')
    sample_doc = Document(io.BytesIO(sample_bytes))
    sample_text = _collect_all_doc_text(sample_doc)
    assert '【项目名称】' in sample_text
    assert '【正文插入处】' in sample_text

    app = create_app(database_url=f'sqlite:///{db_file.as_posix()}', auto_init_db=True)
    with TestClient(app) as client:
        headers = _login_headers(client, 'admin')

        # 1. GET /api/composer/templates/sample-docx 下载标准空白母版并回传上传
        r_sample = client.get('/api/composer/templates/sample-docx', headers=headers)
        assert r_sample.status_code == 200
        assert r_sample.content.startswith(b'PK\x03\x04')

        r_up_cover = client.post(
            '/api/composer/templates',
            headers=headers,
            files={
                'file': (
                    '标准空白母版.docx',
                    r_sample.content,
                    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                )
            },
            data={'name': '标准空白封面母版'},
        )
        assert r_up_cover.status_code == 200, r_up_cover.text
        cover_tpl = r_up_cover.json()
        assert cover_tpl['template_mode'] == 'cover_and_style'
        assert cover_tpl['auto_recommended_mode'] == 'cover_and_style'
        assert cover_tpl['unknown_placeholders'] == []
        assert cover_tpl['style_summary']
        assert isinstance(cover_tpl['style_profile_spec'], dict)

        # 2. 上传历史标书样稿（含 12 段正文、无锚点）→ 自动推荐 style_only
        hist_p = _make_historical_bid_docx(tmp_path / 'hist_upload.docx')
        r_up_hist = client.post(
            '/api/composer/templates',
            headers=headers,
            files={
                'file': (
                    '历史中标标书.docx',
                    hist_p.read_bytes(),
                    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                )
            },
            data={'name': '历史标书样稿'},
        )
        assert r_up_hist.status_code == 200, r_up_hist.text
        hist_tpl = r_up_hist.json()
        assert hist_tpl['template_mode'] == 'style_only'
        assert hist_tpl['auto_recommended_mode'] == 'style_only'
        assert hist_tpl['body_samples'] >= 12
        assert '楷体' in hist_tpl['style_summary']

        # 3. 注入一条老版本 manifest.json（缺少 E57 新字段）→ 列表默认平滑兼容 cover_and_style
        manifest_path = tpl_root / '1' / 'manifest.json'
        items = json.loads(manifest_path.read_text(encoding='utf-8'))
        legacy_file = tpl_root / '1' / 'tpl_legacy_001.docx'
        legacy_file.write_bytes(sample_bytes)
        items.append(
            {
                'template_id': 'tpl_legacy_001',
                'name': '旧版历史母版',
                'original_filename': 'legacy.docx',
                'file_rel_path': '1/tpl_legacy_001.docx',
                'size_bytes': len(sample_bytes),
                'placeholders_detected': ['{{project_name}}'],
                'unknown_placeholders': [],
                'content_anchors': ['BIDGUARD_BODY'],
                'has_header_footer': False,
                'created_at': '2026-10-01T00:00:00+00:00',
            }
        )
        manifest_path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding='utf-8')
        r_list = client.get('/api/composer/templates', headers=headers)
        assert r_list.status_code == 200
        legacy_out = next(x for x in r_list.json()['items'] if x['template_id'] == 'tpl_legacy_001')
        assert legacy_out['template_mode'] == 'cover_and_style'
        assert legacy_out['body_samples'] == 0

        # 4. PATCH 切换模式（style_only -> cover_and_style -> style_only）+ 审计校验
        r_patch_1 = client.patch(
            f"/api/composer/templates/{hist_tpl['template_id']}",
            headers=headers,
            json={'template_mode': 'cover_and_style', 'name': '历史标书样稿_已改名'},
        )
        assert r_patch_1.status_code == 200, r_patch_1.text
        assert r_patch_1.json()['template_mode'] == 'cover_and_style'
        assert r_patch_1.json()['name'] == '历史标书样稿_已改名'

        r_patch_2 = client.patch(
            f"/api/composer/templates/{hist_tpl['template_id']}",
            headers=headers,
            json={'template_mode': 'style_only'},
        )
        assert r_patch_2.status_code == 200
        assert r_patch_2.json()['template_mode'] == 'style_only'

        # 校验 AuditLog 记录了 update_composer_template
        with db_mod.SessionLocal() as s_chk:
            logs = s_chk.query(AuditLog).filter_by(action='update_composer_template').all()
            assert len(logs) >= 2

        # 5. 互斥边界校验
        tender_p = _make_sample_tender_docx(tmp_path / 'api_tender.docx')
        tender_bytes = tender_p.read_bytes()

        # 5a. cover_and_style + 暗标 -> 422 BLIND_BID_TEMPLATE_CONFLICT
        r_blk_blind = client.post(
            '/api/composer/generate',
            headers=headers,
            files={'tender_file': ('tender.docx', tender_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
            data={
                'template_id': cover_tpl['template_id'],
                'blind_bid_mode': 'true',
                'use_ai': 'false',
                'async_run': 'false',
            },
        )
        assert r_blk_blind.status_code == 422
        assert r_blk_blind.json()['detail']['code'] == 'BLIND_BID_TEMPLATE_CONFLICT'

        # 5b. cover_and_style + 单章 -> 422 SECTION_COMPOSE_TEMPLATE_UNSUPPORTED
        r_blk_sec = client.post(
            '/api/composer/generate',
            headers=headers,
            files={'tender_file': ('tender.docx', tender_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
            data={
                'template_id': cover_tpl['template_id'],
                'compose_scope': 'section',
                'target_section_topic': '技术方案',
                'use_ai': 'false',
                'async_run': 'false',
            },
        )
        assert r_blk_sec.status_code == 422
        assert r_blk_sec.json()['detail']['code'] == 'SECTION_COMPOSE_TEMPLATE_UNSUPPORTED'

        # 5c. style_only + 暗标 -> 200
        r_ok_blind = client.post(
            '/api/composer/generate',
            headers=headers,
            files={'tender_file': ('tender.docx', tender_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
            data={
                'template_id': hist_tpl['template_id'],
                'blind_bid_mode': 'true',
                'use_ai': 'false',
                'async_run': 'false',
            },
        )
        assert r_ok_blind.status_code == 200, r_ok_blind.text
        assert r_ok_blind.json()['template_mode'] == 'style_only'

        # 5d. style_only + 单章 -> 200
        r_ok_sec = client.post(
            '/api/composer/generate',
            headers=headers,
            files={'tender_file': ('tender.docx', tender_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
            data={
                'template_id': hist_tpl['template_id'],
                'compose_scope': 'section',
                'target_section_topic': '技术方案',
                'use_ai': 'false',
                'async_run': 'false',
            },
        )
        assert r_ok_sec.status_code == 200, r_ok_sec.text
        assert r_ok_sec.json()['template_mode'] == 'style_only'

        # 6. 全书 style_only 生成 → 删除母版 → 触发按需重导 → 冻结样式仍 100% 还原且零旧正文残留
        r_gen = client.post(
            '/api/composer/generate',
            headers=headers,
            files={'tender_file': ('tender.docx', tender_bytes, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
            data={
                'template_id': hist_tpl['template_id'],
                'use_ai': 'false',
                'async_run': 'false',
            },
        )
        assert r_gen.status_code == 200, r_gen.text
        draft_id = r_gen.json()['id']
        assert r_gen.json()['template_mode'] == 'style_only'

        # 删除原模板
        r_del = client.delete(f"/api/composer/templates/{hist_tpl['template_id']}", headers=headers)
        assert r_del.status_code == 200

        # 模拟 E52 选图更新触发磁盘旧 docx 失效（强制按需重导）
        r_ms = client.put(
            f'/api/composer/drafts/{draft_id}/media-selections',
            headers=headers,
            json={'selections': []},
        )
        assert r_ms.status_code == 200, r_ms.text

        # 重新下载，应使用冻结在 stats_json / blueprint 里的 template_style_spec 重导
        r_dl = client.get(f'/api/composer/drafts/{draft_id}/download', headers=headers)
        assert r_dl.status_code == 200, r_dl.text
        rebuilt_doc = Document(io.BytesIO(r_dl.content))
        assert abs(rebuilt_doc.sections[0].top_margin.mm - 31.0) <= 0.6
        assert abs(rebuilt_doc.sections[0].left_margin.mm - 30.0) <= 0.6
        rebuilt_text = _collect_all_doc_text(rebuilt_doc)
        assert '绝不能出现在新标书里的历史项目旧正文内容_SECRET_057' not in rebuilt_text
        assert len(rebuilt_doc.inline_shapes) == 0
