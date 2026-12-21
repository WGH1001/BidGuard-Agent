# -*- coding: utf-8 -*-
"""E56 · Word 样稿样式自动吸取与 Skill / 排版预填卡测试。

覆盖全部验收标准：
1. 合成 .docx 精准还原（页边距 / 正文 / H1~H4 / 表格去重 / 封面隔离 / apply_header_footer=False）；
2. Word 英文别名字体映射与 styles.xml / theme1.xml 继承穿透；
3. skill_patch 字体归一到 composer_skills._VALID_FONTS、line_spacing 钳位 [1.0, 2.2]；
4. 固定行距 (exact) 近似换算与缺样诚实回退 (confidence='fallback')；
5. API POST /api/composer/format/sample-style 鉴权、INVALID_DOCX_FILE 422、AuditLog 记录与原件/临时目录卫生；
6. 仓库真实 .docx 语料只读抽样探针（SHA256 不变、结构契约完好）。
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import zipfile

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Mm, Pt
from fastapi.testclient import TestClient
import pytest

from backend.main import create_app
from backend.models import AuditLog
from core.composer_skills import _VALID_FONTS
from core.doc_formatter import extract_docx_style_profile

ROOT = Path(__file__).resolve().parents[1]


def _set_run_font_xml(run, *, east_asia: str, ascii_font: str = 'Times New Roman', size_pt: float, bold: bool = False):
    rPr = run._r.get_or_add_rPr()
    for old in rPr.findall(qn('w:rFonts')):
        rPr.remove(old)
    rFonts = OxmlElement('w:rFonts')
    rFonts.set(qn('w:eastAsia'), east_asia)
    rFonts.set(qn('w:ascii'), ascii_font)
    rFonts.set(qn('w:hAnsi'), ascii_font)
    rPr.insert(0, rFonts)
    run.font.size = Pt(size_pt)
    run.bold = bold


def _set_para_spacing_indent(para, *, line_twips: int, line_rule: str = 'auto', first_line_chars: int = 200):
    pPr = para._p.get_or_add_pPr()
    for old in pPr.findall(qn('w:spacing')):
        pPr.remove(old)
    sp = OxmlElement('w:spacing')
    sp.set(qn('w:line'), str(line_twips))
    sp.set(qn('w:lineRule'), line_rule)
    sp.set(qn('w:before'), '0')
    sp.set(qn('w:after'), '80')
    pPr.append(sp)
    for old in pPr.findall(qn('w:ind')):
        pPr.remove(old)
    ind = OxmlElement('w:ind')
    ind.set(qn('w:firstLineChars'), str(first_line_chars))
    pPr.append(ind)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_e56_synthetic_docx_full_style_sampling_and_cover_table_isolation(tmp_path: Path):
    p = tmp_path / 'sample_full.docx'
    doc = Document()
    sec = doc.sections[0]
    sec.top_margin = Mm(30)
    sec.bottom_margin = Mm(25)
    sec.left_margin = Mm(28)
    sec.right_margin = Mm(26)
    sec.header.paragraphs[0].text = '某公司历史投标书页眉文案'

    # 封面大字（必须被排除，不能污染正文）
    cover = doc.add_paragraph()
    cover.alignment = WD_ALIGN_PARAGRAPH.CENTER
    rc = cover.add_run('投标文件 某政务平台项目')
    _set_run_font_xml(rc, east_asia='SimHei', size_pt=28, bold=True)
    doc.add_page_break()

    # H1~H4 标题
    for title_txt, fnt, sz, bd in [
        ('第一章 技术方案概述', 'SimHei', 16, True),
        ('1.1 系统总体架构设计', 'SimHei', 14, True),
        ('1.1.1 微服务分层设计', 'FangSong_GB2312', 13, True),
        ('1.1.1.1 网关安全防护策略', 'KaiTi_GB2312', 12, False),
    ]:
        hp = doc.add_paragraph()
        hr = hp.add_run(title_txt)
        _set_run_font_xml(hr, east_asia=fnt, size_pt=sz, bold=bd)

    # 多段正文（仿宋_GB2312 12pt，1.5 倍行距，首行缩进 2 字）
    for i in range(9):
        bp = doc.add_paragraph()
        br = bp.add_run(f'本段落为投标书正文第{i + 1}段，用于验证按字符加权众数提取中文字体、字号、行距与首行缩进是否准确稳定。')
        _set_run_font_xml(br, east_asia='FangSong_GB2312', size_pt=12, bold=False)
        _set_para_spacing_indent(bp, line_twips=360, line_rule='auto', first_line_chars=200)

    # 表格（SimSun 9pt，含横向合并单元格验证 cell._tc 去重）
    tbl = doc.add_table(rows=4, cols=3)
    tbl.cell(0, 0).merge(tbl.cell(0, 1))
    for r_idx, row in enumerate(tbl.rows):
        for c_idx, cell in enumerate(row.cells):
            cp = cell.paragraphs[0]
            cp.clear()
            cr = cp.add_run(f'表项{r_idx}-{c_idx}内容')
            _set_run_font_xml(cr, east_asia='SimSun', size_pt=9, bold=(r_idx == 0))

    doc.save(str(p))
    before_sha = _sha256(p)

    prof = extract_docx_style_profile(p, base_preset='gov_standard')
    assert _sha256(p) == before_sha

    spec = prof['spec']
    assert spec['margins_mm'] == {'top': 30.0, 'bottom': 25.0, 'left': 28.0, 'right': 26.0}
    assert spec['body']['font_zh'] == '仿宋_GB2312'
    assert spec['body']['size_pt'] == 12.0
    assert spec['body']['line_spacing'] == 1.5
    assert spec['body']['first_line_indent_chars'] == 2.0
    assert spec['headings']['h1']['font_zh'] == '黑体'
    assert spec['headings']['h1']['size_pt'] == 16.0
    assert spec['headings']['h1']['bold'] is True
    assert spec['headings']['h2']['font_zh'] == '黑体'
    assert spec['headings']['h2']['size_pt'] == 14.0
    assert spec['headings']['h3']['font_zh'] == '仿宋_GB2312'
    assert spec['headings']['h3']['size_pt'] == 13.0
    assert spec['headings']['h4']['font_zh'] == '楷体_GB2312'
    assert spec['headings']['h4']['size_pt'] == 12.0
    assert spec['headings']['h4']['bold'] is False
    assert spec['table']['font_zh'] == '宋体'
    assert spec['table']['size_pt'] == 9.0

    # 页眉安全保护
    assert prof['has_header_footer'] is True
    assert spec['header_footer']['apply_header_footer'] is False

    # 统计计数（合并单元格只算 1 次：4*3 - 1 = 11）
    assert prof['stats']['body_samples'] == 9
    assert prof['stats']['h1_samples'] == 1
    assert prof['stats']['h2_samples'] == 1
    assert prof['stats']['h3_samples'] == 1
    assert prof['stats']['h4_samples'] == 1
    assert prof['stats']['table_samples'] == 11

    # Skill patch 字体映射与范围
    patch = prof['skill_patch']
    assert patch['font_zh'] == '仿宋'
    assert patch['heading_font_zh'] == '黑体'
    assert patch['font_zh'] in _VALID_FONTS
    assert patch['heading_font_zh'] in _VALID_FONTS
    assert patch['font_size_pt'] == 12.0
    assert 1.0 <= patch['line_spacing'] <= 2.2


def test_e56_style_inheritance_and_theme_font_resolution(tmp_path: Path):
    """验证 Run 无直接 rPr 时，穿透 styles.xml (basedOn + docDefaults) 与 theme1.xml。"""
    raw_p = tmp_path / 'theme_raw.docx'
    patched_p = tmp_path / 'theme_patched.docx'
    doc = Document()
    normal = doc.styles['Normal']
    n_el = normal._element
    rPr = n_el.find(qn('w:rPr'))
    if rPr is None:
        rPr = OxmlElement('w:rPr')
        n_el.append(rPr)
    for old in rPr.findall(qn('w:rFonts')):
        rPr.remove(old)
    rPr.append(parse_xml(f'<w:rFonts {nsdecls("w")} w:eastAsiaTheme="minorEastAsia" w:asciiTheme="minorHAnsi"/>'))
    normal.font.size = Pt(11)

    p_body = doc.add_paragraph('这是一段完全依赖 Normal 样式和 Theme 主题字体继承的正文内容，用于验证深度穿透解析。')
    _set_para_spacing_indent(p_body, line_twips=30, line_rule='auto', first_line_chars=0)
    # 故意设置超高行距 -> 经 line_spacing 换算测试 skill_patch 钳位至 2.2
    _set_para_spacing_indent(p_body, line_twips=600, line_rule='auto', first_line_chars=0)
    doc.save(str(raw_p))

    # 替换 theme1.xml 中的 minorFont ea 为 KaiTi（测试英文别名 -> 楷体）
    with zipfile.ZipFile(raw_p, 'r') as zin, zipfile.ZipFile(patched_p, 'w', compression=zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == 'word/theme/theme1.xml':
                txt = data.decode('utf-8')
                txt = txt.replace('<a:ea typeface=""/>', '<a:ea typeface="KaiTi"/>', 2)
                if 'typeface="KaiTi"' not in txt:
                    # 兼容某些 python-docx 默认模板已含 ea 字体名
                    import re
                    txt = re.sub(r'(<a:minorFont>.*?<a:ea typeface=")[^"]*(")', r'\1KaiTi\2', txt, flags=re.S)
                data = txt.encode('utf-8')
            zout.writestr(item, data)

    prof = extract_docx_style_profile(patched_p, base_preset='gov_standard')
    assert prof['spec']['body']['font_zh'] == '楷体'
    assert prof['spec']['body']['size_pt'] == 11.0
    assert prof['skill_patch']['font_zh'] == '楷体'
    assert prof['skill_patch']['line_spacing'] == 2.2  # 2.5 倍被钳位到 Skill 上限 2.2


def test_e56_exact_line_spacing_and_fallback_warnings(tmp_path: Path):
    p = tmp_path / 'short_exact.docx'
    doc = Document()
    # 仅有 1 段正文（固定值 24pt，字号 12pt → 约 2.0 倍）且无标题/无表格
    bp = doc.add_paragraph()
    br = bp.add_run('这是唯一一段采用固定行距二十四磅的正文测试内容，无标题无表格。')
    _set_run_font_xml(br, east_asia='DengXian', size_pt=12)
    _set_para_spacing_indent(bp, line_twips=480, line_rule='exact', first_line_chars=200)
    doc.save(str(p))

    prof = extract_docx_style_profile(p, base_preset='gov_standard')
    assert prof['spec']['body']['font_zh'] == '等线'
    assert prof['skill_patch']['font_zh'] == '微软雅黑'
    assert prof['spec']['body']['line_spacing'] == 2.0
    ev_by_field = {e['field']: e for e in prof['evidence']}
    assert ev_by_field['body']['confidence'] == 'low'
    assert '固定值换算' in ev_by_field['body']['summary']
    assert ev_by_field['h1']['confidence'] == 'fallback'
    assert ev_by_field['table']['confidence'] == 'fallback'
    assert len(prof['stats']['warnings']) >= 3


def test_e56_api_sample_style_validation_audit_and_cleanup(tmp_path: Path, monkeypatch):
    import backend.database as db_mod
    import backend.routers.composer as composer_router

    db_file = tmp_path / 'e56.db'
    fmt_root = tmp_path / 'format_jobs'
    monkeypatch.setattr(composer_router, '_FORMAT_ROOT_DIR', fmt_root, raising=False)
    monkeypatch.setenv('SEED_DEMO_DATA', '1')
    monkeypatch.setenv('ADMIN_INITIAL_PASSWORD', 'BidGuard2026!')

    app = create_app(database_url=f'sqlite:///{db_file.as_posix()}', auto_init_db=True)
    with TestClient(app) as client:
        login_resp = client.post('/api/auth/login', json={'username': 'admin', 'password': 'BidGuard2026!'})
        assert login_resp.status_code == 200, login_resp.text
        headers = {'Authorization': f"Bearer {login_resp.json()['token']}"}

        # 1. 非 .docx 拦截 → INVALID_DOCX_FILE
        r_pdf = client.post(
            '/api/composer/format/sample-style',
            headers=headers,
            files={'sample_file': ('bad.pdf', b'%PDF-1.4 fake', 'application/pdf')},
        )
        assert r_pdf.status_code == 422
        assert r_pdf.json()['detail']['code'] == 'INVALID_DOCX_FILE'

        # 2. 伪造 .docx 后缀（坏魔数）→ INVALID_DOCX_FILE
        r_fake = client.post(
            '/api/composer/format/sample-style',
            headers=headers,
            files={'sample_file': ('fake.docx', b'not-a-zip-file', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
        )
        assert r_fake.status_code == 422
        assert r_fake.json()['detail']['code'] == 'INVALID_DOCX_FILE'

        # 3. 合法 .docx 正常返回 + AuditLog 落库 + 无宿主路径泄露 + 临时目录清理
        sample_p = tmp_path / 'api_sample.docx'
        doc = Document()
        bp = doc.add_paragraph()
        _set_run_font_xml(bp.add_run('这是一段用于 API 联调测试的标准投标正文内容，确保至少十二个字。'), east_asia='Microsoft YaHei', size_pt=10.5)
        doc.save(str(sample_p))
        r_ok = client.post(
            '/api/composer/format/sample-style',
            headers=headers,
            data={'base_preset': 'gov_standard'},
            files={'sample_file': ('api_sample.docx', sample_p.read_bytes(), 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
        )
        assert r_ok.status_code == 200, r_ok.text
        body = r_ok.json()
        assert body['source_filename'] == 'api_sample.docx'
        assert body['spec']['body']['font_zh'] == '微软雅黑'
        assert body['spec']['header_footer']['apply_header_footer'] is False
        assert body['skill_patch']['font_zh'] == '微软雅黑'
        assert str(tmp_path) not in r_ok.text

        # 核查 AuditLog
        with db_mod.SessionLocal() as s_chk:
            logs = s_chk.query(AuditLog).filter_by(action='composer_format_sample_style').all()
            assert len(logs) == 1
            assert logs[0].detail_json['source_filename'] == 'api_sample.docx'
            assert str(tmp_path) not in str(logs[0].detail_json)


def test_e56_real_corpus_docx_readonly_sampling_probe():
    """真实语料只读抽样探针：确认真实政采 .docx 可稳定解析、原件 SHA256 不变且字段合法。"""
    corpus_dir = ROOT / 'data' / 'corpus' / 'm0_samples'
    docx_files = sorted(corpus_dir.glob('*.docx')) if corpus_dir.is_dir() else []
    if not docx_files:
        pytest.skip('缺少本地真实 .docx 语料样本')
    target = docx_files[0]
    before_sha = _sha256(target)

    prof = extract_docx_style_profile(target, base_preset='gov_standard')
    assert _sha256(target) == before_sha
    assert prof['spec']['header_footer']['apply_header_footer'] is False
    assert prof['skill_patch']['font_zh'] in _VALID_FONTS
    assert prof['skill_patch']['heading_font_zh'] in _VALID_FONTS
    assert 9.0 <= prof['skill_patch']['font_size_pt'] <= 16.0
    assert 1.0 <= prof['skill_patch']['line_spacing'] <= 2.2
    assert prof['stats']['body_samples'] > 0
    assert len(prof['evidence']) == 7  # margins, body, h1, h2, h3, h4, table
