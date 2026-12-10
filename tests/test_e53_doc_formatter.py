# -*- coding: utf-8 -*-
"""E53 · 百页合标动态排版引擎 全链路验收与真实语料实弹探针测试。

覆盖范围：
1. 阶段 A：.docx / .pdf（ocr_images=False）规范抽取、中文字号换算、verify_quote 幻觉摘录拦截与 preset_fallback 回退；
2. 阶段 B：七重高危保护白名单（封面区 / 横向节 / 图片段 / w:numPr / bg_resp_001+PAGEREF+TOC+oMath /
   表格字号分离+w:tblHeader+w:cantSplit / 两级保守标题不误伤 `1.` 与 `（1）`）、Theme 字体属性清除、
   `toc_inserted > 0` 剔除后守恒自洽、`blind_mode_strip` 禁删正文图片并附合规 warnings；
3. 真实政采语料实弹探针（输出全写 tmp_path，严禁写入 data/corpus/m0_samples/）：
   直接对 `徐州智慧文旅信息系统集成_采购文件.docx` 与 `连云港数智公积金信息系统.docx` 执行全书重排并校零丢失；
4. 后端 /api/composer/format/* 6 组接口、.pdf 422 拒收、elapsed_ms、倒序列表、跨租户 404、TTL 清理与 AuditLog 留痕。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import zipfile

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Mm, Pt, RGBColor
import pymupdf as fitz
from fastapi.testclient import TestClient
from PIL import Image
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from backend.main import create_app
import backend.routers.composer as composer_router
from core.doc_formatter import (
    CN_FONT_SIZE_PT_MAP,
    extract_tender_layout_spec,
    reformat_docx_document,
)


def _login_headers(client: TestClient, username: str, password: str = 'BidGuard2026!') -> dict[str, str]:
    resp = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert resp.status_code == 200, resp.text
    return {'Authorization': f"Bearer {resp.json()['token']}"}


def _make_png_file(path: Path, size: tuple[int, int] = (140, 90)) -> Path:
    im = Image.new('RGB', size, color=(37, 99, 235))
    im.save(str(path), format='PNG')
    return path


def _make_complex_composite_docx(path: Path, png_path: Path) -> Path:
    doc = Document()

    # 1. Cover Section (Section 0): centered large title + KV table + section break
    p_cov1 = doc.add_paragraph()
    p_cov1.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r_c1 = p_cov1.add_run('智慧城市一期建设项目投标文件（正本）')
    r_c1.font.size = Pt(22)
    r_c1.bold = True

    p_cov2 = doc.add_paragraph()
    p_cov2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r_c2 = p_cov2.add_run('投标人名称：星辰数字科技有限公司')
    r_c2.font.size = Pt(14)

    cov_tbl = doc.add_table(rows=2, cols=2)
    cov_tbl.rows[0].cells[0].text = '项目名称'
    cov_tbl.rows[0].cells[1].text = '智慧城市一期项目'
    cov_tbl.rows[1].cells[0].text = '日期'
    cov_tbl.rows[1].cells[1].text = '2026年12月'

    # 2. Landscape Section (Section 1)
    sec_land = doc.add_section(WD_SECTION.NEW_PAGE)
    sec_land.orientation = WD_ORIENT.LANDSCAPE
    sec_land.page_width = Mm(297)
    sec_land.page_height = Mm(210)
    doc.add_paragraph('横向系统总体拓扑图跨页展示页说明文字。')

    # 3. Main Portrait Section (Section 2)
    sec_main = doc.add_section(WD_SECTION.NEW_PAGE)
    sec_main.orientation = WD_ORIENT.PORTRAIT
    sec_main.page_width = Mm(210)
    sec_main.page_height = Mm(297)

    # Theme attributes + Tier 1/2 headings + non-heading controls
    p_h1 = doc.add_heading('第一部分 综合评审应答总览', level=1)
    bm_s = OxmlElement('w:bookmarkStart')
    bm_s.set(qn('w:id'), '1')
    bm_s.set(qn('w:name'), 'bg_resp_001')
    bm_e = OxmlElement('w:bookmarkEnd')
    bm_e.set(qn('w:id'), '1')
    p_h1._p.insert(1, bm_s)
    p_h1._p.append(bm_e)

    doc.add_paragraph('第一章 总体技术架构方案')   # Tier 2 -> h1
    doc.add_paragraph('1.1 系统设计原则')          # Tier 2 -> h2
    doc.add_paragraph('1.1.1 高可用微服务组件')    # Tier 2 -> h3

    # Theme font trap on regular body paragraph
    p_theme = doc.add_paragraph('这是含主题字体属性的正文测试段落，重排后必须清除 eastAsiaTheme 并改为仿宋。')
    rPr = p_theme.runs[0]._r.get_or_add_rPr()
    rFonts = OxmlElement('w:rFonts')
    rFonts.set(qn('w:asciiTheme'), 'minorHAnsi')
    rFonts.set(qn('w:hAnsiTheme'), 'minorHAnsi')
    rFonts.set(qn('w:eastAsiaTheme'), 'minorEastAsia')
    rFonts.set(qn('w:cstheme'), 'minorBidi')
    rPr.insert(0, rFonts)

    # Should NOT become headings
    doc.add_paragraph('1. 这是第一条说明不应当升为标题')
    doc.add_paragraph('（1）小括号编号条也不应当升为标题')
    doc.add_paragraph('1.2 以句号结尾的句子不应该变成标题。')
    doc.add_paragraph('这是一段字数明显超过四十五个字的普通陈述段落用来验证二级保守标题识别绝不会把长句误判为章节标题。')

    # Real w:numPr paragraph (auto-numbering preserved!)
    p_num = doc.add_paragraph('带自动编号 w:numPr 的列表条款，必须原样保留编号与缩进。')
    numPr_xml = parse_xml(f'<w:numPr {nsdecls("w")}><w:ilvl w:val="0"/><w:numId w:val="5"/></w:numPr>')
    p_num._p.get_or_add_pPr().append(numPr_xml)

    # Math formula + plain run
    p_math = doc.add_paragraph('性能计算公式验证：')
    math_xml = parse_xml(
        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
        '<m:r><m:t>TPS=1000</m:t></m:r></m:oMath>'
    )
    p_math._p.append(math_xml)

    # Media paragraph (image)
    p_img = doc.add_paragraph()
    p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_img.add_run().add_picture(str(png_path), width=Inches(3.2))

    # Data table with small 8.5pt font + PAGEREF bg_resp_001 \h field
    tbl = doc.add_table(rows=2, cols=3)
    headers = ('序号', '技术条款要求', '响应页码引用')
    for ci, htxt in enumerate(headers):
        r0 = tbl.rows[0].cells[ci].paragraphs[0].add_run(htxt)
        r0.font.size = Pt(8.5)
    r_seq = tbl.rows[1].cells[0].paragraphs[0].add_run('1')
    r_seq.font.size = Pt(8.5)
    r_req = tbl.rows[1].cells[1].paragraphs[0].add_run('支持双活高可用容灾切换')
    r_req.font.size = Pt(8.5)

    p_ref = tbl.rows[1].cells[2].paragraphs[0]
    p_ref.add_run('第 ')
    for ftype in ('begin', 'separate', 'end'):
        if ftype == 'separate':
            r_in = p_ref.add_run()
            ins = OxmlElement('w:instrText')
            ins.set(qn('xml:space'), 'preserve')
            ins.text = ' PAGEREF bg_resp_001 \\h '
            r_in._r.append(ins)
        rb = p_ref.add_run()
        fc = OxmlElement('w:fldChar')
        fc.set(qn('w:fldCharType'), ftype)
        rb._r.append(fc)
        if ftype == 'separate':
            p_ref.add_run('8')
    p_ref.add_run(' 页')

    doc.save(str(path))
    return path


def test_e53_stage_a_extract_cn_font_conversion_and_verify_quote_guard(tmp_path):
    assert CN_FONT_SIZE_PT_MAP['三号'] == 16.0
    assert CN_FONT_SIZE_PT_MAP['小四'] == 12.0
    assert CN_FONT_SIZE_PT_MAP['五号'] == 10.5

    # 1. Word 招标文件提取（含 Mock LLM：合法摘录采纳 + 幻觉摘录拦截回退）
    tender_docx = tmp_path / 'tender_fmt.docx'
    d = Document()
    d.add_paragraph('第五章 投标文件格式与装订要求')
    d.add_paragraph('1. 投标文件正文采用仿宋小四号，1.5倍行距，上边距2.5cm，左边距2.0cm。')
    d.add_paragraph('2. 一级标题采用黑体三号；二级标题采用楷体四号居中或左对齐。')
    d.save(str(tender_docx))

    class _FakeLLMClient:
        def chat(self, messages, **_kwargs):
            payload = {
                'body': {
                    'font_zh': '微软雅黑',
                    'size': '小五',
                    'evidence_quote': '投标人必须全部采用微软雅黑小五排版（伪造幻觉句）',
                },
                'headings': {
                    'h2': {
                        'font_zh': '楷体',
                        'size': '四号',
                        'evidence_quote': '2. 一级标题采用黑体三号；二级标题采用楷体四号居中或左对齐。',
                    },
                },
            }
            return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))

    res = extract_tender_layout_spec(tender_docx, client=_FakeLLMClient(), base_preset='gov_standard')
    assert res['extraction_mode'] == 'tender_llm'
    spec = res['spec']
    assert spec['body']['font_zh'] == '仿宋'        # 幻觉 微软雅黑 被拦截，保留原文正则命中的 仿宋
    assert spec['body']['size_pt'] == 12.0          # 小四
    assert spec['body']['line_spacing'] == 1.5
    assert spec['margins_mm']['top'] == 25.0
    assert spec['margins_mm']['left'] == 20.0
    assert spec['headings']['h1']['font_zh'] == '黑体'
    assert spec['headings']['h1']['size_pt'] == 16.0  # 三号
    assert spec['headings']['h2']['font_zh'] == '楷体'
    assert spec['headings']['h2']['size_pt'] == 14.0  # 四号
    assert all(ev['quote_verified'] is True for ev in res['evidence_items'])

    # 2. PDF 招标文件无 LLM 提取（ocr_images=False）
    tender_pdf = tmp_path / 'tender_fmt.pdf'
    pdf_doc = fitz.open()
    pg = pdf_doc.new_page()
    pg.insert_text((40, 80), 'Tender Format Spec / 页面设置：正文采用宋体五号，行距 1.25倍', fontname='china-s', fontsize=12)
    pdf_doc.save(str(tender_pdf))
    pdf_doc.close()

    res_pdf = extract_tender_layout_spec(tender_pdf, client=None)
    assert res_pdf['spec']['body']['font_zh'] == '宋体'
    assert res_pdf['spec']['body']['size_pt'] == 10.5
    assert res_pdf['spec']['body']['line_spacing'] == 1.25

    # 3. 无格式要求招标书回退默认预设
    plain_docx = tmp_path / 'tender_no_fmt.docx'
    d2 = Document()
    d2.add_paragraph('投标人须在开标截止时间前完成电子上传，未约定额外排版参数。')
    d2.save(str(plain_docx))
    res_def = extract_tender_layout_spec(plain_docx)
    assert res_def['extraction_mode'] == 'preset_fallback'
    assert res_def['spec']['preset_id'] == 'gov_standard'


def test_e53_stage_b_protections_theme_strip_headings_and_blind_mode(tmp_path):
    png_p = _make_png_file(tmp_path / 'arch.png')
    src_docx = _make_complex_composite_docx(tmp_path / 'composite_src.docx', png_p)
    src_sha_before = hashlib.sha256(src_docx.read_bytes()).hexdigest()

    # Run 1: 带自动插 TOC 与表格小字号分离的重排
    out_docx = tmp_path / 'composite_formatted.docx'
    rep = reformat_docx_document(
        src_docx,
        out_docx,
        spec={'insert_toc_if_missing': True},
        base_preset='gov_standard',
    )
    assert hashlib.sha256(src_docx.read_bytes()).hexdigest() == src_sha_before
    assert rep['integrity_check']['passed'] is True
    assert rep['modified_counts']['toc_inserted'] == 1
    assert rep['integrity_check']['pre_text_sha256'] == rep['integrity_check']['post_text_sha256']
    assert rep['protected_counts']['cover_paragraphs'] >= 2
    assert rep['protected_counts']['cover_tables'] == 1
    assert rep['protected_counts']['landscape_sections'] == 1
    assert rep['protected_counts']['media_paragraphs'] == 1
    assert rep['protected_counts']['num_pr_paragraphs'] >= 1
    assert rep['protected_counts']['bookmark_paragraphs'] >= 1
    assert rep['protected_counts']['field_paragraphs'] >= 1
    assert rep['protected_counts']['smaller_table_cells_kept'] >= 2

    reloaded = Document(str(out_docx))
    # 横向节保留 width > height
    assert reloaded.sections[1].page_width > reloaded.sections[1].page_height
    # 封面保持居中且无 firstLineChars
    p0_pPr = reloaded.paragraphs[0]._p.find(qn('w:pPr'))
    assert p0_pPr.find(qn('w:jc')).get(qn('w:val')) == 'center'
    assert p0_pPr.find(qn('w:ind')) is None
    # word/settings.xml 注入 updateFields
    upd = reloaded.settings.element.find(qn('w:updateFields'))
    assert upd is not None and upd.get(qn('w:val')) == 'true'

    # 检查主题属性清理 & 标题分级不误伤 `1.` / `（1）` & `numPr` 保护 & `PAGEREF` / `oMath` 留存
    p_by_txt = {p.text.strip(): p for p in reloaded.paragraphs if p.text.strip()}
    p_theme_out = p_by_txt['这是含主题字体属性的正文测试段落，重排后必须清除 eastAsiaTheme 并改为仿宋。']
    rf = p_theme_out.runs[0]._r.find(qn('w:rPr')).find(qn('w:rFonts'))
    assert rf.get(qn('w:eastAsia')) == '仿宋'
    assert rf.get(qn('w:eastAsiaTheme')) is None
    assert rf.get(qn('w:asciiTheme')) is None
    assert rf.get(qn('w:hAnsiTheme')) is None
    assert rf.get(qn('w:cstheme')) is None

    for non_h in ('1. 这是第一条说明不应当升为标题', '（1）小括号编号条也不应当升为标题', '1.2 以句号结尾的句子不应该变成标题。'):
        pPr_nh = p_by_txt[non_h]._p.find(qn('w:pPr'))
        assert pPr_nh is None or pPr_nh.find(qn('w:outlineLvl')) is None

    assert p_by_txt['第一章 总体技术架构方案']._p.find(qn('w:pPr')).find(qn('w:outlineLvl')).get(qn('w:val')) == '0'
    assert p_by_txt['1.1 系统设计原则']._p.find(qn('w:pPr')).find(qn('w:outlineLvl')).get(qn('w:val')) == '1'
    assert p_by_txt['1.1.1 高可用微服务组件']._p.find(qn('w:pPr')).find(qn('w:outlineLvl')).get(qn('w:val')) == '2'

    # w:numPr 完整保留且无 firstLineChars
    p_num_out = p_by_txt['带自动编号 w:numPr 的列表条款，必须原样保留编号与缩进。']
    p_num_pPr = p_num_out._p.find(qn('w:pPr'))
    assert p_num_pPr.find(qn('w:numPr')) is not None
    ind_num = p_num_pPr.find(qn('w:ind'))
    assert ind_num is None or (ind_num.get(qn('w:firstLineChars')) is None and ind_num.get(qn('w:firstLine')) is None)

    # 书签与表格内 PAGEREF 域与小字号保留、tblHeader+cantSplit 注入、oMath 保留
    assert any(bm.get(qn('w:name')) == 'bg_resp_001' for bm in reloaded.element.body.iter(qn('w:bookmarkStart')))
    assert 'PAGEREF bg_resp_001 \\h' in reloaded.tables[1].rows[1].cells[2]._tc.xml
    assert reloaded.tables[1].rows[0].cells[0]._tc.xpath('.//w:sz')[0].get(qn('w:val')) == '17'  # 8.5pt
    assert reloaded.tables[1].rows[0]._tr.find(qn('w:trPr')).find(qn('w:tblHeader')) is not None
    assert reloaded.tables[1].rows[1]._tr.find(qn('w:trPr')).find(qn('w:cantSplit')) is not None
    assert len(list(reloaded.element.body.iter('{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath'))) == 1

    # Run 2: 暗标素颜模式（严禁删正文文字与图片，禁止插 TOC，并对既有图片输出 warning）
    out_blind = tmp_path / 'composite_blind.docx'
    rep_blind = reformat_docx_document(
        src_docx,
        out_blind,
        spec={'insert_toc_if_missing': True},
        base_preset='blind_plain',
    )
    assert rep_blind['integrity_check']['passed'] is True
    assert rep_blind['modified_counts']['toc_inserted'] == 0
    assert rep_blind['integrity_check']['post_image_count'] == 1
    assert any('内嵌图片' in w for w in rep_blind['warnings'])
    doc_b = Document(str(out_blind))
    assert all(el.get(qn('w:val')) == '000000' for el in doc_b.element.body.iter(qn('w:color')))
    assert list(doc_b.element.body.iter(qn('w:shd'))) == []


@pytest.mark.parametrize(
    'corpus_filename',
    [
        'JSZC-320303-ZJZB-G2026-0116_徐州智慧文旅信息系统集成_采购文件.docx',
        'JSZC-320700-JZCG-G2026-0143_连云港数智公积金信息系统.docx',
    ],
)
def test_e53_real_corpus_m0_docx_reformat_probes(tmp_path, corpus_filename):
    corpus_path = Path(__file__).resolve().parents[1] / 'data' / 'corpus' / 'm0_samples' / corpus_filename
    if not corpus_path.is_file():
        pytest.skip(f"真实语料不存在：{corpus_path}")

    pre_mtime = corpus_path.stat().st_mtime
    pre_sha = hashlib.sha256(corpus_path.read_bytes()).hexdigest()

    ext = extract_tender_layout_spec(corpus_path, client=None, base_preset='gov_standard')
    out_path = tmp_path / f"formatted_{corpus_filename}"
    rep = reformat_docx_document(corpus_path, out_path, ext['spec'])

    # 严禁写入 data/corpus/m0_samples/
    assert corpus_path.stat().st_mtime == pre_mtime
    assert hashlib.sha256(corpus_path.read_bytes()).hexdigest() == pre_sha

    assert rep['integrity_check']['passed'] is True
    ic = rep['integrity_check']
    assert ic['pre_text_chars'] == ic['post_text_chars'] > 1000
    assert ic['pre_text_sha256'] == ic['post_text_sha256']
    assert ic['pre_image_count'] == ic['post_image_count']
    assert ic['pre_table_count'] == ic['post_table_count']
    assert ic['pre_unique_tc_count'] == ic['post_unique_tc_count']
    assert ic['pre_num_pr_count'] == ic['post_num_pr_count']

    # python-docx 可零报错重新打开
    reloaded = Document(str(out_path))
    assert len(reloaded.paragraphs) >= 10


def test_e53_api_format_endpoints_isolation_atomic_ttl_and_audit(tmp_path, monkeypatch):
    fmt_root = (tmp_path / 'composer_formats').resolve()
    monkeypatch.setattr(composer_router, '_COMPOSER_FORMAT_ROOT', fmt_root)

    db_file = tmp_path / 'e53_api.db'
    app = create_app(database_url=f"sqlite:///{db_file.as_posix()}", auto_init_db=True)
    png_p = _make_png_file(tmp_path / 'api_fig.png')
    src_docx = _make_complex_composite_docx(tmp_path / 'api_bid_src.docx', png_p)

    tender_pdf = tmp_path / 'api_tender.pdf'
    pdf_doc = fitz.open()
    pg = pdf_doc.new_page()
    pg.insert_text((40, 80), '投标文件格式要求：正文采用宋体五号，行距 1.5倍', fontname='china-s', fontsize=12)
    pdf_doc.save(str(tender_pdf))
    pdf_doc.close()

    with TestClient(app) as tc:
        admin_h = _login_headers(tc, 'admin')
        member_h = _login_headers(tc, 'liming')

        r_t2 = tc.post('/api/auth/tenants', headers=admin_h, json={'name': 'E53隔离二租户'})
        assert r_t2.status_code in (200, 201), r_t2.text
        t2_id = int(r_t2.json()['id'])
        r_u2 = tc.post(
            '/api/auth/users', headers=admin_h,
            json={'username': 'e53_t2_member', 'password': 'Password123!', 'tenant_id': t2_id, 'role': 'member'},
        )
        assert r_u2.status_code in (200, 201), r_u2.text
        t2_h = _login_headers(tc, 'e53_t2_member', 'Password123!')

        # 1. Presets + Extract from .pdf (ocr_images=False)
        r_pre = tc.get('/api/composer/format/presets', headers=member_h)
        assert r_pre.status_code == 200
        assert len(r_pre.json()['presets']) >= 4
        assert r_pre.json()['cn_font_size_pt_map']['小四'] == 12.0

        r_ext = tc.post(
            '/api/composer/format/extract-spec', headers=member_h,
            data={'base_preset': 'gov_standard', 'use_ai': 'false'},
            files=[('tender_file', ('api_tender.pdf', tender_pdf.read_bytes(), 'application/pdf'))],
        )
        assert r_ext.status_code == 200, r_ext.text
        spec_out = r_ext.json()['spec']
        assert spec_out['body']['font_zh'] == '宋体'
        assert spec_out['body']['size_pt'] == 10.5

        # 2. apply 严格拦截 .pdf 与伪造 .docx
        r_bad_pdf = tc.post(
            '/api/composer/format/apply', headers=member_h,
            files=[('bid_file', ('wrong.pdf', tender_pdf.read_bytes(), 'application/pdf'))],
        )
        assert r_bad_pdf.status_code == 422
        assert r_bad_pdf.json()['detail']['code'] == 'INVALID_DOCX_FILE'

        r_bad_magic = tc.post(
            '/api/composer/format/apply', headers=member_h,
            files=[('bid_file', ('fake.docx', b'not-zip-docx', 'application/octet-stream'))],
        )
        assert r_bad_magic.status_code == 422
        assert r_bad_magic.json()['detail']['code'] == 'INVALID_DOCX_FILE'

        # 3. 连续执行两次 apply 并验证倒序返回 + elapsed_ms + 原子输出可读
        r_app1 = tc.post(
            '/api/composer/format/apply', headers=member_h,
            data={'spec_json': json.dumps(spec_out, ensure_ascii=False)},
            files=[('bid_file', ('第一份合标.docx', src_docx.read_bytes(), 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'))],
        )
        assert r_app1.status_code == 200, r_app1.text
        job1 = r_app1.json()
        assert job1['elapsed_ms'] > 0
        assert job1['audit_report']['integrity_check']['passed'] is True
        assert str(tmp_path) not in r_app1.text

        time.sleep(0.02)
        r_app2 = tc.post(
            '/api/composer/format/apply', headers=member_h,
            data={'base_preset': 'bid_compact'},
            files=[('bid_file', ('第二份合标.docx', src_docx.read_bytes(), 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'))],
        )
        assert r_app2.status_code == 200, r_app2.text
        job2 = r_app2.json()

        r_list = tc.get('/api/composer/format/jobs', headers=member_h)
        assert r_list.status_code == 200
        ids = [it['job_id'] for it in r_list.json()['items']]
        assert ids == [job2['job_id'], job1['job_id']]

        # 4. 下载校验 + 跨租户隔离 404
        r_dl = tc.get(job2['download_url'], headers=member_h)
        assert r_dl.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_dl.content), 'r') as zf:
            assert 'word/document.xml' in zf.namelist()
        assert tc.get(job2['download_url'], headers=t2_h).status_code == 404
        assert tc.delete(f"/api/composer/format/jobs/{job2['job_id']}", headers=t2_h).status_code == 404

        # 5. 主动删除 + TTL 过期自动清扫 + AuditLog 检查
        assert tc.delete(f"/api/composer/format/jobs/{job1['job_id']}", headers=member_h).status_code == 200
        assert not (fmt_root / '1' / job1['job_id']).exists()

        meta2_p = fmt_root / '1' / job2['job_id'] / 'meta.json'
        m2 = json.loads(meta2_p.read_text(encoding='utf-8'))
        m2['created_ts'] = time.time() - (25 * 3600)
        meta2_p.write_text(json.dumps(m2, ensure_ascii=False), encoding='utf-8')
        assert composer_router._cleanup_expired_format_jobs() >= 1
        assert not (fmt_root / '1' / job2['job_id']).exists()

        r_aud = tc.get('/api/reports/audit-logs', headers=admin_h, params={'page_size': 50})
        assert r_aud.status_code == 200
        actions = {it['action'] for it in r_aud.json()['items']}
        assert {'composer_format_extract', 'composer_format_apply', 'composer_format_download', 'composer_format_delete'} <= actions
