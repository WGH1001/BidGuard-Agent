# -*- coding: utf-8 -*-
"""E51 · 查重分组、可视化直跳对照与公开围标规则扩充全链路验收测试。

覆盖 E51 全部拍板核心项：
1. extract_file_fingerprint 纯只读零副作用（jpeg->jpg、emf previewable=False、docx offsets / PDF pages）
   与 analyze_bid_similarity 按需落盘（单报告 60 组截断 truncated=True，上下文敏感号脱敏）；
2. 分组对比（商务组/技术组互不串扰、单文件组跳过记 skipped_groups + SINGLE_FILE_GROUP_SKIPPED）、
   全组均 <2 份时在 db.flush() 和写盘之前拦截返回 422 NO_COMPARABLE_GROUP；
3. 公开围标规则防误报扩充：CUSTOM_KEYWORD_COLLISION、SAME_DOC_TOOL_PRODUCER（过滤 MS Word/WPS）、
   SAME_REVISION_AUTHOR（w:ins/comments.xml）、ABNORMAL_ZERO_PRICE_SYNC（Decimal + 免费项豁免）；
4. 老库迁移（ensure_similarity_reports_columns + apply_sqlite_pragmas 均挂接 _E51_SIMILARITY_NEW_COLS）、
   /rerun 保留 group_name/custom_keywords 并清旧 media/、/export 透传单标敏感词与跳组信息、
   /media/{image_key} 租户隔离/路径穿越 422/nosniff 与非网页图下载、DELETE 级联删盘。
"""
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import zipfile

from docx import Document
from docx.shared import Inches
from fastapi.testclient import TestClient
import pymupdf
from sqlalchemy import create_engine, inspect as sa_inspect, text

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from backend.main import create_app
from backend.models import SimilarityReport, apply_sqlite_pragmas, ensure_similarity_reports_columns
from core.bid_similarity import (
    MAX_EXTRACTED_MEDIA_PER_REPORT,
    analyze_bid_similarity,
    export_similarity_report_docx,
    extract_file_fingerprint,
)


def _login_headers(tc: TestClient, username: str, password: str = 'BidGuard2026!') -> dict[str, str]:
    r = tc.post('/api/auth/login', json={'username': username, 'password': password})
    assert r.status_code == 200, r.text
    return {'Authorization': f"Bearer {r.json()['token']}"}


def _make_distinct_png(label: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=140, height=70)
    page.insert_text((10, 40), label, fontsize=12)
    raw = page.get_pixmap(dpi=90).tobytes('png')
    doc.close()
    return raw


def _make_jpeg_bytes(label: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=120, height=60)
    page.insert_text((12, 36), label, fontsize=12)
    pix = page.get_pixmap(dpi=90)
    raw = pix.tobytes('jpg')
    doc.close()
    return raw


def _make_fake_emf_bytes() -> bytes:
    # 含标准 EMF 头签名与偏移 40 处 ' EMF'，长度 >= 64 字节
    buf = bytearray(128)
    buf[0:4] = b'\x01\x00\x00\x00'
    buf[40:44] = b' EMF'
    return bytes(buf)


def _rewrite_docx_zip_entries(path: Path, replacements: dict[str, bytes]) -> None:
    tmp_bytes = path.read_bytes()
    out_buf = BytesIO()
    with zipfile.ZipFile(BytesIO(tmp_bytes), 'r') as zin, zipfile.ZipFile(out_buf, 'w', zipfile.ZIP_DEFLATED) as zout:
        written = set()
        for item in zin.infolist():
            data = replacements.get(item.filename, zin.read(item.filename))
            zout.writestr(item, data)
            written.add(item.filename)
        for k, v in replacements.items():
            if k not in written:
                zout.writestr(k, v)
    path.write_bytes(out_buf.getvalue())


def _make_docx(
    path: Path,
    paragraphs: list[str],
    *,
    author: str = '',
    table_rows: list[list[str]] | None = None,
    images: list[tuple[str, bytes]] | None = None,
) -> Path:
    doc = Document()
    if author:
        doc.core_properties.author = author
    for p in paragraphs:
        doc.add_paragraph(p)
    if table_rows:
        tbl = doc.add_table(rows=len(table_rows), cols=len(table_rows[0]))
        for r_i, row in enumerate(table_rows):
            for c_i, val in enumerate(row):
                tbl.cell(r_i, c_i).text = val
    doc.save(str(path))
    if images:
        # 注入指定扩展名（包括 .jpeg / .emf）媒体并与 document.xml 绑定，确保兼容测试任意图片后缀
        with zipfile.ZipFile(BytesIO(path.read_bytes()), 'r') as zin:
            rels_xml = zin.read('word/_rels/document.xml.rels').decode('utf-8')
            doc_xml = zin.read('word/document.xml').decode('utf-8')
            ct_xml = zin.read('[Content_Types].xml').decode('utf-8')

        extra_entries: dict[str, bytes] = {}
        rels_insert: list[str] = []
        paras_insert: list[str] = []
        for idx, (fname, blob) in enumerate(images, 1):
            rid = f"rIdE51_{idx}"
            target = f"media/{fname}"
            extra_entries[f"word/{target}"] = blob
            rels_insert.append(
                f'<Relationship Id="{rid}" '
                f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
                f'Target="{target}"/>'
            )
            paras_insert.append(
                f'<w:p><w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
                f'<wp:extent cx="914400" cy="457200"/><a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                f'<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
                f'<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:blipFill>'
                f'<a:blip xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:embed="{rid}"/>'
                f'</pic:blipFill></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>'
            )
            ext = Path(fname).suffix.lstrip('.').lower()
            if f'Extension="{ext}"' not in ct_xml:
                ct_xml = ct_xml.replace(
                    '</Types>',
                    f'<Default Extension="{ext}" ContentType="application/octet-stream"/></Types>',
                )

        rels_xml = rels_xml.replace('</Relationships>', ''.join(rels_insert) + '</Relationships>')
        doc_xml = doc_xml.replace('</w:body>', ''.join(paras_insert) + '</w:body>')
        extra_entries['word/_rels/document.xml.rels'] = rels_xml.encode('utf-8')
        extra_entries['word/document.xml'] = doc_xml.encode('utf-8')
        extra_entries['[Content_Types].xml'] = ct_xml.encode('utf-8')
        _rewrite_docx_zip_entries(path, extra_entries)
    return path


# ── 1. 纯只读、jpeg->jpg、emf previewable=False、60 组截断与上下文脱敏 ─────────

def test_e51_readonly_fingerprint_media_cap_ext_norm_and_context_masking(tmp_path: Path):
    jpeg_bytes = _make_jpeg_bytes('IMG-JPEG')
    emf_bytes = _make_fake_emf_bytes()
    shared_text = (
        '我方采用两地三中心云原生安全底座，并由核心工程师团队承担七乘二十四小时现场驻场运维保障服务，'
        '所有节点实行国密算法加解密并与省政务云统一审计接口实时对齐。'
    )
    doc_a = _make_docx(
        tmp_path / 'a_img.docx',
        [f'前导联系人手机号13912345678说明。{shared_text}后续证件310104199005121234补充。'],
        author='alpha_writer',
        images=[('seal.jpeg', jpeg_bytes), ('arch.emf', emf_bytes)],
    )
    doc_b = _make_docx(
        tmp_path / 'b_img.docx',
        [f'另起开头引言片段信息。{shared_text}另起收尾说明文字段落。'],
        author='beta_writer',
        images=[('logo.JPEG', jpeg_bytes), ('diagram.emf', emf_bytes)],
    )

    # 1) extract_file_fingerprint 纯只读且归一化 jpeg->jpg、emf previewable=False
    fp_a = extract_file_fingerprint(doc_a)
    assert fp_a['media_count'] == 2
    exts = {m['ext']: m for m in fp_a['media_meta'].values()}
    assert 'jpg' in exts and 'jpeg' not in exts
    assert exts['jpg']['previewable'] is True
    assert exts['jpg']['width'] and exts['jpg']['height']
    assert len(exts['jpg']['offsets']) >= 1
    assert 'emf' in exts and exts['emf']['previewable'] is False

    # 2) 不传 media_output_dir 时零落盘且前后文强制脱敏
    res_no_dir = analyze_bid_similarity([
        {'label': '甲', 'path': doc_a},
        {'label': '乙', 'path': doc_b},
    ])
    p0 = res_no_dir['pair_matrix'][0]['shared_passages'][0]
    assert '139****5678' in p0['a_context_before']
    assert '13912345678' not in str(res_no_dir)
    assert '310***********1234' in p0['a_context_after']
    assert '310104199005121234' not in str(res_no_dir)
    img_finding_no_dir = next(f for f in res_no_dir['findings'] if f['code'] == 'SAME_EMBEDDED_IMAGE')
    assert img_finding_no_dir['detail']['matched_images'][0]['image_key'] is None

    # 3) 65 张碰撞图测试单报告上限 MAX_EXTRACTED_MEDIA_PER_REPORT=60 截断
    many_imgs = [(f'pic_{i:02d}.png', _make_distinct_png(f'IMG-{i:02d}')) for i in range(65)]
    cap_a = _make_docx(tmp_path / 'cap_a.docx', ['投标文件甲内容正文'], author='u1', images=many_imgs)
    cap_b = _make_docx(tmp_path / 'cap_b.docx', ['投标文件乙内容正文'], author='u2', images=many_imgs)
    media_out = tmp_path / 'extracted_media'
    res_cap = analyze_bid_similarity(
        [{'label': '甲', 'path': cap_a}, {'label': '乙', 'path': cap_b}],
        media_output_dir=media_out,
    )
    files_written = list(media_out.iterdir())
    assert len(files_written) == MAX_EXTRACTED_MEDIA_PER_REPORT == 60
    cap_f = next(f for f in res_cap['findings'] if f['code'] == 'SAME_EMBEDDED_IMAGE')
    assert cap_f['detail']['truncated'] is True
    assert cap_f['detail']['total_matched_count'] == 65
    assert len(cap_f['detail']['matched_images']) == 60


# ── 2. 分组对比、单文件组跳过、以及前置 422 NO_COMPARABLE_GROUP ──────────────

def test_e51_grouping_single_group_skip_and_pre_flush_422(tmp_path: Path, monkeypatch):
    monkeypatch.setenv('SEED_DEMO_DATA', '1')
    shared_body = (
        '我们设计的分布式推理集群支持多机多卡 RDMA 高速互联以及智能负载均衡动态调度机制，'
        '能够在三秒内实现故障计算节点自动隔离并完成训练任务无缝恢复迁移。'
    )
    comm_a = _make_docx(tmp_path / 'c1.docx', ['商务文件一：报价及响应承诺。' + shared_body], author='comm_a')
    comm_b = _make_docx(tmp_path / 'c2.docx', ['商务文件二：公司介绍与业绩表。'], author='comm_b')
    tech_a = _make_docx(tmp_path / 't1.docx', ['技术文件一：架构设计说明。' + shared_body], author='tech_a')
    tech_b = _make_docx(tmp_path / 't2.docx', ['技术文件二：独立实施方案。'], author='tech_b')
    lone_c = _make_docx(tmp_path / 'lone.docx', ['独立文件：售后补充附件。'], author='lone_c')

    # 同组才比对：shared_body 只出现在 商务组 c1 与 技术组 t1，跨组不得误匹配
    res = analyze_bid_similarity([
        {'label': '商A', 'group_name': '商务组', 'path': comm_a, 'rel_path': 'x/c1.docx'},
        {'label': '商B', 'group_name': '商务组', 'path': comm_b, 'rel_path': 'x/c2.docx'},
        {'label': '技A', 'group_name': '技术组', 'path': tech_a, 'rel_path': 'x/t1.docx'},
        {'label': '技B', 'group_name': '技术组', 'path': tech_b, 'rel_path': 'x/t2.docx'},
        {'label': '独C', 'group_name': '独立组', 'path': lone_c, 'rel_path': 'x/lone.docx'},
    ])
    assert len(res['pair_matrix']) == 2
    assert {p['group_name'] for p in res['pair_matrix']} == {'商务组', '技术组'}
    assert all(p['shared_passage_count'] == 0 for p in res['pair_matrix'])
    assert len(res['skipped_groups']) == 1
    assert res['skipped_groups'][0]['group_name'] == '独立组'
    assert any(f['code'] == 'SINGLE_FILE_GROUP_SKIPPED' for f in res['findings'])
    assert res['bidders'][0]['group_name'] == '商务组'
    assert res['bidders'][0]['rel_path'] == 'x/c1.docx'

    # API 前置 422 NO_COMPARABLE_GROUP：各组均为 1 份时，不 flush DB、不落盘任何上传目录
    db_file = tmp_path / 'e51_pre_check.db'
    app = create_app(database_url=f"sqlite:///{db_file.as_posix()}", auto_init_db=True)
    with TestClient(app) as tc:
        admin_h = _login_headers(tc, 'admin')
        sim_root = Path(__file__).resolve().parents[1] / 'data' / 'uploads' / 'similarity' / '1'
        before_dirs = {p.name for p in sim_root.iterdir()} if sim_root.is_dir() else set()

        r422 = tc.post(
            '/api/similarity/compare',
            headers=admin_h,
            data={'groups_json': json.dumps(['商务组', '技术组'])},
            files=[
                ('bid_files', ('c1.docx', comm_a.read_bytes(), 'application/octet-stream')),
                ('bid_files', ('t1.docx', tech_a.read_bytes(), 'application/octet-stream')),
            ],
        )
        assert r422.status_code == 422
        assert r422.json()['detail']['code'] == 'NO_COMPARABLE_GROUP'
        assert tc.get('/api/similarity', headers=admin_h).json()['total'] == 0
        after_dirs = {p.name for p in sim_root.iterdir()} if sim_root.is_dir() else set()
        assert after_dirs == before_dirs


# ── 3. 自定义敏感词、公开围标规则与低误报护栏 ──────────────────────────────────

def test_e51_custom_keywords_and_public_collusion_rules_with_guards(tmp_path: Path):
    tender_p = _make_docx(
        tmp_path / 'tender_free.docx',
        ['分项要求：原厂三年驻场维保（免费赠送，不单独计费）；数据迁移服务须明确分项报价。'],
        author='buyer_01',
    )
    rows_a = [
        ['序号', '项目名称', '数量', '单价(元)', '合价(元)'],
        ['1', '原厂三年驻场维保', '1', '0.00', '0.00'],       # 招标含免费赠送，应豁免
        ['2', '数据迁移服务', '1', '0.00', '0.00'],           # 异常 0 元同步
        ['3', '核心交换模块授权', '1', '0.01', '0.01'],       # 异常 0.01 元同步
        ['4', '机柜集成服务', '1', '12000.00', '12000.00'],
    ]
    rows_b = [
        ['序号', '项目名称', '数量', '单价(元)', '合价(元)'],
        ['1', '原厂三年驻场维保', '1', '0.00', '0.00'],
        ['2', '数据迁移服务', '1', '0.00', '0.00'],
        ['3', '核心交换模块授权', '1', '0.01', '0.01'],
        ['4', '机柜集成服务', '1', '14500.00', '14500.00'],
    ]
    d1 = _make_docx(
        tmp_path / 'k1.docx',
        ['投标人甲正文。历史业主星辰政数局联系人13611112222，内部代号XY-TOKEN。'],
        author='writer_1',
        table_rows=rows_a,
    )
    d2 = _make_docx(
        tmp_path / 'k2.docx',
        ['投标人乙正文。同时提及星辰政数局，另附独家标记词SOLO-MARK。'],
        author='writer_2',
        table_rows=rows_b,
    )

    # 注入自定义模板名 + Word w:ins 修订作者与批注作者（同时测试 MS Word 默认不误报而自定义 Template 报警）
    for idx_doc, (dp, rev_date) in enumerate(((d1, '2026-09-10T11:20:10Z'), (d2, '2026-09-10T11:20:35Z'))):
        with zipfile.ZipFile(BytesIO(dp.read_bytes()), 'r') as zin:
            app_xml = zin.read('docProps/app.xml').decode('utf-8')
            doc_xml = zin.read('word/document.xml').decode('utf-8')
            rels_xml = zin.read('word/_rels/document.xml.rels').decode('utf-8')
            ct_xml = zin.read('[Content_Types].xml').decode('utf-8')

        app_xml = app_xml.replace('Normal.dotm', 'SecretAgency_Custom.dotm')
        app_xml = app_xml.replace('Microsoft Macintosh Word', 'Microsoft Office Word')
        doc_xml = doc_xml.replace(
            '</w:body>',
            f'<w:p><w:ins w:id="9" w:author="代写顾问张工" w:date="{rev_date}">'
            f'<w:r><w:t>修订补充内容{idx_doc}</w:t></w:r></w:ins></w:p></w:body>',
        )
        comments_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:comment w:id="1" w:author="复核专员李工" w:date="2026-09-10T11:25:00Z">'
            '<w:p><w:r><w:t>待调整</w:t></w:r></w:p></w:comment></w:comments>'
        ).encode('utf-8')
        if 'comments.xml' not in rels_xml:
            rels_xml = rels_xml.replace(
                '</Relationships>',
                '<Relationship Id="rIdCommE51" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" Target="comments.xml"/></Relationships>',
            )
        if '/word/comments.xml' not in ct_xml:
            ct_xml = ct_xml.replace(
                '</Types>',
                '<Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/></Types>',
            )
        _rewrite_docx_zip_entries(dp, {
            'docProps/app.xml': app_xml.encode('utf-8'),
            'word/document.xml': doc_xml.encode('utf-8'),
            'word/_rels/document.xml.rels': rels_xml.encode('utf-8'),
            '[Content_Types].xml': ct_xml.encode('utf-8'),
            'word/comments.xml': comments_xml,
        })

    res = analyze_bid_similarity(
        [{'label': '甲司', 'path': d1}, {'label': '乙司', 'path': d2}],
        tender_path=tender_p,
        custom_keywords='星辰政数局, SOLO-MARK，XY-TOKEN',
    )
    by_code = {f['code']: f for f in res['findings']}
    assert 'CUSTOM_KEYWORD_COLLISION' in by_code
    assert by_code['CUSTOM_KEYWORD_COLLISION']['detail']['keywords'] == ['星辰政数局']
    assert '13611112222' not in str(res['keyword_hits_summary'])
    assert '136****2222' in str(res['keyword_hits_summary'])
    assert len(res['keyword_hits_summary']) == 2

    # SAME_DOC_TOOL_PRODUCER 捕获定制 Template 但过滤通用 Microsoft Office Word
    assert 'SAME_DOC_TOOL_PRODUCER' in by_code
    tool_fields = {t['field'] for t in by_code['SAME_DOC_TOOL_PRODUCER']['detail']['matched_tools']}
    assert 'template' in tool_fields
    assert 'application' not in tool_fields

    # SAME_REVISION_AUTHOR 捕获代写修订人与批注人
    assert 'SAME_REVISION_AUTHOR' in by_code
    assert by_code['SAME_REVISION_AUTHOR']['severity'] == 'error'
    assert '代写顾问张工' in by_code['SAME_REVISION_AUTHOR']['detail']['matched_authors']

    # ABNORMAL_ZERO_PRICE_SYNC 捕获数据迁移与核心交换模块，且豁免“原厂三年驻场维保”
    assert 'ABNORMAL_ZERO_PRICE_SYNC' in by_code
    z_names = [it['name'] for it in by_code['ABNORMAL_ZERO_PRICE_SYNC']['detail']['sample_items']]
    assert '数据迁移服务' in z_names and '核心交换模块授权' in z_names
    assert '原厂三年驻场维保' not in z_names

    # PDF 多页同图页码收集 + 定制 producer 报警 vs 通用 ReportLab 豁免
    pdf_png = _make_distinct_png('PDF-SEAL')
    pdf_a = tmp_path / 'p_a.pdf'
    pdf_b = tmp_path / 'p_b.pdf'
    pdf_g1 = tmp_path / 'pg_1.pdf'
    pdf_g2 = tmp_path / 'pg_2.pdf'
    font_p = Path(r'C:\Windows\Fonts\msyh.ttc')
    for idx_p, (pp, prod_name, txt_body) in enumerate((
        (pdf_a, 'CustomTenderPDFSuite 3.0', '甲方定制 PDF 技术实施方案正文，说明云原生底座部署与测试验证流程，涵盖设备交付验收与维保说明。' * 4),
        (pdf_b, 'CustomTenderPDFSuite 3.0', '乙方另行编制技术服务细则正文，涵盖巡检保障体系与人员配置安排，包括年度系统升级与故障响应约定。' * 4),
        (pdf_g1, 'ReportLab PDF Library', '丙方独立 PDF 文档内容示例，覆盖系统功能测试验收与培训大纲，提供完整技术指标测试方案说明。' * 4),
        (pdf_g2, 'ReportLab PDF Library', '丁方独立 PDF 文档内容示例，阐述硬件供货周期与接口集成方案，包含现场调试步骤与安全审计规定。' * 4),
    )):
        pdoc = pymupdf.open()
        pg1 = pdoc.new_page()
        if font_p.is_file():
            pg1.insert_font(fontname='cjk', fontfile=str(font_p))
            pg1.insert_text((72, 90), txt_body[:150], fontsize=11, fontname='cjk')
        else:
            pg1.insert_text((72, 90), f'Bid PDF Page 1 content {idx_p} ' * 12, fontsize=11)
        if pp in (pdf_a, pdf_b):
            pg1.insert_image(pymupdf.Rect(72, 300, 140, 368), stream=pdf_png)

        pg2 = pdoc.new_page()
        if font_p.is_file():
            pg2.insert_font(fontname='cjk', fontfile=str(font_p))
            pg2.insert_text((72, 90), txt_body[150:], fontsize=11, fontname='cjk')
        else:
            pg2.insert_text((72, 90), f'Bid PDF Page 2 content {idx_p} ' * 12, fontsize=11)
        if pp in (pdf_a, pdf_b):
            pg2.insert_image(pymupdf.Rect(72, 300, 140, 368), stream=pdf_png)
        pdoc.set_metadata({'author': f'p_author_{idx_p}', 'creator': 'PyMuPDF', 'producer': prod_name})
        pdoc.save(str(pp))
        pdoc.close()

    fp_pa = extract_file_fingerprint(pdf_a)
    pdf_img_meta = next(iter(fp_pa['media_meta'].values()))
    assert pdf_img_meta['pages'] == [1, 2]

    res_pdf_custom = analyze_bid_similarity([{'label': 'PDF甲', 'path': pdf_a}, {'label': 'PDF乙', 'path': pdf_b}])
    pdf_codes_custom = {f['code'] for f in res_pdf_custom['findings']}
    assert 'SAME_DOC_TOOL_PRODUCER' in pdf_codes_custom
    img_pdf = next(f for f in res_pdf_custom['findings'] if f['code'] == 'SAME_EMBEDDED_IMAGE')
    assert img_pdf['detail']['matched_images'][0]['a_page'] == 1

    res_pdf_generic = analyze_bid_similarity([{'label': 'PDF丙', 'path': pdf_g1}, {'label': 'PDF丁', 'path': pdf_g2}])
    assert 'SAME_DOC_TOOL_PRODUCER' not in {f['code'] for f in res_pdf_generic['findings']}


# ── 4. 数据库迁移、API 媒体鉴权/穿越、rerun 清旧图与恢复、export 透传、删盘 ───

def test_e51_db_migration_and_full_api_lifecycle(tmp_path: Path, monkeypatch):
    monkeypatch.setenv('SEED_DEMO_DATA', '1')

    # 1) 验证 ensure_similarity_reports_columns 与 apply_sqlite_pragmas 同时平滑补齐 E51 两列
    for mode in ('explicit_ensure', 'pragma_hook'):
        legacy_db = tmp_path / f"legacy_{mode}.db"
        eng = create_engine(f"sqlite:///{legacy_db.as_posix()}")
        with eng.begin() as conn:
            conn.execute(text(
                "CREATE TABLE similarity_reports ("
                "id INTEGER PRIMARY KEY, tenant_id INTEGER, user_id INTEGER, title VARCHAR(256), "
                "status VARCHAR(24), progress INTEGER, stage_detail VARCHAR(256), "
                "error_msg TEXT, ai_review_json JSON, started_at TIMESTAMP, finished_at TIMESTAMP)"
            ))
        if mode == 'explicit_ensure':
            added = ensure_similarity_reports_columns(eng)
            assert set(added) == {'custom_keywords_json', 'analysis_meta_json'}
            assert ensure_similarity_reports_columns(eng) == []
            eng.dispose()
        else:
            eng.dispose()
            eng2 = create_engine(f"sqlite:///{legacy_db.as_posix()}")
            apply_sqlite_pragmas(eng2)
            with eng2.connect() as c:
                c.execute(text("SELECT 1"))
            cols = {c['name'] for c in sa_inspect(eng2).get_columns('similarity_reports')}
            assert {'custom_keywords_json', 'analysis_meta_json'} <= cols
            eng2.dispose()

    # 2) 全链路 API：分组 + 碰撞 PNG/EMF + 敏词 + 媒体鉴权 + 穿越 + export + rerun + delete
    db_file = tmp_path / 'e51_api.db'
    app = create_app(database_url=f"sqlite:///{db_file.as_posix()}", auto_init_db=True)
    png_bytes = _make_distinct_png('STAMP-OK')
    emf_bytes = _make_fake_emf_bytes()

    b_a = _make_docx(
        tmp_path / 'api_a.docx',
        ['技术组甲：包含排查敏词ALPHA_SECRET与独立实施说明。'],
        author='tech_a',
        images=[('stamp.jpeg', _make_jpeg_bytes('STAMP-JPG')), ('seal.png', png_bytes), ('vec.emf', emf_bytes)],
    )
    b_b = _make_docx(
        tmp_path / 'api_b.docx',
        ['技术组乙：包含另行表述方案与共同图片证据。'],
        author='tech_b',
        images=[('stamp2.jpeg', _make_jpeg_bytes('STAMP-JPG')), ('seal2.png', png_bytes), ('vec2.emf', emf_bytes)],
    )
    b_c = _make_docx(
        tmp_path / 'api_c.docx',
        ['商务组单份文件，应当作为跳过组保留。'],
        author='comm_c',
    )

    with TestClient(app) as tc:
        admin_h = _login_headers(tc, 'admin')
        u2 = tc.post(
            '/api/auth/users',
            headers=admin_h,
            json={'username': 't2_e51', 'password': 'Password123!', 'tenant_id': 2, 'role': 'member'},
        )
        assert u2.status_code == 200
        t2_h = _login_headers(tc, 't2_e51', 'Password123!')

        r_cmp = tc.post(
            '/api/similarity/compare',
            headers=admin_h,
            data={
                'title': 'E51分组可视化验证',
                'labels_json': json.dumps(['技甲', '技乙', '商单']),
                'groups_json': json.dumps(['技术组', '技术组', '商务组']),
                'custom_keywords': 'ALPHA_SECRET, NOT_FOUND_KW',
            },
            files=[
                ('bid_files', ('api_a.docx', b_a.read_bytes(), 'application/octet-stream')),
                ('bid_files', ('api_b.docx', b_b.read_bytes(), 'application/octet-stream')),
                ('bid_files', ('api_c.docx', b_c.read_bytes(), 'application/octet-stream')),
            ],
        )
        assert r_cmp.status_code == 200, r_cmp.text
        detail = r_cmp.json()
        rid = detail['id']
        assert detail['custom_keywords'] == ['ALPHA_SECRET', 'NOT_FOUND_KW']
        assert len(detail['skipped_groups']) == 1 and detail['skipped_groups'][0]['group_name'] == '商务组'
        assert len(detail['keyword_hits_summary']) == 1
        assert detail['pair_matrix'][0]['group_name'] == '技术组'
        assert detail['pair_matrix'][0]['shared_image_count'] == 3

        # 刷新详情仍完整返回 custom_keywords 与 analysis_meta 汇总
        detail_get = tc.get(f'/api/similarity/{rid}', headers=admin_h).json()
        assert detail_get['skipped_groups'] == detail['skipped_groups']
        assert detail_get['keyword_hits_summary'] == detail['keyword_hits_summary']

        img_f = next(f for f in detail['findings'] if f['code'] == 'SAME_EMBEDDED_IMAGE')
        matched_imgs = img_f['detail']['matched_images']
        png_item = next(m for m in matched_imgs if m['ext'] == 'png')
        emf_item = next(m for m in matched_imgs if m['ext'] == 'emf')
        assert emf_item['previewable'] is False
        assert png_item['previewable'] is True and png_item['image_key'].endswith('.png')

        # 媒体接口：本租户预览、emf 下载流、跨租户 404、路径穿越 422
        r_png = tc.get(f"/api/similarity/{rid}/media/{png_item['image_key']}", headers=admin_h)
        assert r_png.status_code == 200
        assert r_png.headers.get('content-type', '').startswith('image/png')
        assert r_png.headers.get('x-content-type-options') == 'nosniff'

        r_emf = tc.get(f"/api/similarity/{rid}/media/{emf_item['image_key']}", headers=admin_h)
        assert r_emf.status_code == 200
        assert 'application/octet-stream' in (r_emf.headers.get('content-type') or '')

        assert tc.get(f"/api/similarity/{rid}/media/{png_item['image_key']}", headers=t2_h).status_code == 404
        assert tc.get(f"/api/similarity/{rid}/media/..%2F..%2Fsecret.png", headers=admin_h).status_code == 422
        assert tc.get(f"/api/similarity/{rid}/media/bad!key.png", headers=admin_h).status_code == 422

        # 导出 .docx 透传分组、单标敏感词命中与跳组信息
        r_exp = tc.get(f'/api/similarity/{rid}/export', headers=admin_h)
        assert r_exp.status_code == 200
        exp_doc = Document(BytesIO(r_exp.content))
        exp_txt = '\n'.join(
            [p.text for p in exp_doc.paragraphs]
            + [c.text for t in exp_doc.tables for r in t.rows for c in r.cells]
        )
        assert '技术组' in exp_txt
        assert 'ALPHA_SECRET' in exp_txt
        assert '跳组提示' in exp_txt

        # /rerun 前写入遗留脏图，验证重跑前清空旧 media/ 且保留 group_name 与 custom_keywords
        proj_root = Path(__file__).resolve().parents[1]
        media_dir = proj_root / 'data' / 'uploads' / 'similarity' / '1' / str(rid) / 'media'
        stale_file = media_dir / 'deadbeef12345678.png'
        stale_file.write_bytes(b'stale')
        assert stale_file.is_file()

        r_rerun = tc.post(f'/api/similarity/{rid}/rerun', headers=admin_h)
        assert r_rerun.status_code == 200, r_rerun.text
        # 等异步重跑落盘收口
        import time
        deadline = time.monotonic() + 15.0
        rerun_detail = r_rerun.json()
        while rerun_detail.get('status') in ('queued', 'running') and time.monotonic() < deadline:
            time.sleep(0.2)
            rerun_detail = tc.get(f'/api/similarity/{rid}', headers=admin_h).json()
        assert rerun_detail['status'] == 'completed'
        assert not stale_file.exists()
        assert rerun_detail['custom_keywords'] == ['ALPHA_SECRET', 'NOT_FOUND_KW']
        assert len(rerun_detail['skipped_groups']) == 1

        # 删除报告级联清盘（连同 media/）
        up_dir = proj_root / 'data' / 'uploads' / 'similarity' / '1' / str(rid)
        assert up_dir.is_dir()
        assert tc.delete(f'/api/similarity/{rid}', headers=admin_h).status_code == 200
        assert not up_dir.exists()
