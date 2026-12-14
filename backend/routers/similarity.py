# -*- coding: utf-8 -*-
"""E36 + E38 · 第 12 组路由：/api/similarity（不限上限多标书交叉比对、AI语义深层复核、异步队列与导出删盘）。

合规底线：仅提供客观多文件相似度、元数据、图片指纹、实体碰撞（前3后4脱敏）、规律报价与 AI 语义同构排查，
绝不提供任何文本改写洗稿、伪造指纹或规避监管建议。
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import re
import shutil
import time
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from backend.auth import AuthUser, get_current_user, record_audit
from backend.database import PROJECT_ROOT, get_db
from backend.models import SimilarityReport
from backend.utils.uploads import stream_upload_to_path
from backend.schemas import (
    OkResponse,
    SimilarityAiReviewOut,
    SimilarityBidderOut,
    SimilarityFindingOut,
    SimilarityPairOut,
    SimilarityReportDetailOut,
    SimilarityReportListOut,
    SimilarityReportSummaryOut,
)
from backend.worker import PipelineCancelled, call_resolve_effective_llm_client, get_worker, resolve_effective_llm_client
from core.bid_similarity import analyze_bid_similarity, export_similarity_report_docx, normalize_custom_keywords

router = APIRouter(prefix='/api/similarity', tags=['similarity'])

_ALLOWED_EXTS = {'.docx', '.pdf', '.txt'}
_MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # 100MB
_SIMILARITY_UPLOADS_ROOT = (PROJECT_ROOT / 'data' / 'uploads' / 'similarity').resolve()
_SIMILARITY_OUTPUT_ROOT = (PROJECT_ROOT / 'output' / 'similarity').resolve()
_DOCX_MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
_MEDIA_KEY_RE = re.compile(r'^[0-9a-f]{12,64}\.[a-z0-9]{1,5}$')
_PREVIEW_MEDIA_MIME = {
    'png': 'image/png',
    'jpg': 'image/jpeg',
    'gif': 'image/gif',
    'webp': 'image/webp',
    'bmp': 'image/bmp',
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _save_similarity_upload(upload: UploadFile, target_dir: Path, role_prefix: str) -> tuple[str, Path, str]:
    orig_name = Path(upload.filename or f"{role_prefix}.docx").name
    ext = Path(orig_name).suffix.lower()
    if ext not in _ALLOWED_EXTS:
        raise HTTPException(
            status_code=422,
            detail={
                'code': 'UNSUPPORTED_FILE_TYPE',
                'message': f"不支持的文件格式: {ext}，仅支持 .docx/.pdf/.txt",
            },
        )

    target_dir.mkdir(parents=True, exist_ok=True)
    target_file = (target_dir / f"{role_prefix}{ext}").resolve()
    if not target_file.is_relative_to(_SIMILARITY_UPLOADS_ROOT):
        raise HTTPException(
            status_code=422,
            detail={'code': 'PATH_TRAVERSAL', 'message': '非法文件存储路径'},
        )
    stream_upload_to_path(
        upload,
        target_file,
        max_bytes=_MAX_UPLOAD_BYTES,
        empty_message=f"上传的文件 {orig_name} 内容为空",
        too_large_message='上传文件超过 100MB 上限',
    )
    rel_path = target_file.relative_to(PROJECT_ROOT.resolve()).as_posix()
    return orig_name, target_file, rel_path


def _parse_labels_json(raw: Optional[str]) -> list[str]:
    if not raw or not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(x or '').strip() for x in parsed]
    except Exception:
        pass
    return []


def _parse_groups_json(raw: Optional[str], total_count: int) -> list[str]:
    """解析 files 对应的分组映射（支持列表按索引对齐或 dict 按索引字符串对齐），缺省回退 '默认组'。"""
    groups = ['默认组'] * total_count
    if not raw or not raw.strip():
        return groups
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            for idx in range(min(total_count, len(parsed))):
                g = str(parsed[idx] or '').strip()[:32]
                if g:
                    groups[idx] = g
        elif isinstance(parsed, dict):
            for idx in range(total_count):
                if str(idx) in parsed or idx in parsed:
                    val = parsed.get(str(idx), parsed.get(idx))
                    g = str(val or '').strip()[:32]
                    if g:
                        groups[idx] = g
    except Exception:
        pass
    return groups


def _extract_analysis_meta(row: SimilarityReport) -> dict[str, list[dict[str, Any]]]:
    raw_meta = getattr(row, 'analysis_meta_json', None)
    if not isinstance(raw_meta, dict):
        return {'groups_summary': [], 'skipped_groups': [], 'keyword_hits_summary': []}
    return {
        'groups_summary': list(raw_meta.get('groups_summary') or []),
        'skipped_groups': list(raw_meta.get('skipped_groups') or []),
        'keyword_hits_summary': list(raw_meta.get('keyword_hits_summary') or []),
    }


def _get_tenant_report_or_404(db: Session, report_id: int, tenant_id: int) -> SimilarityReport:
    row = (
        db.query(SimilarityReport)
        .filter_by(id=report_id, tenant_id=tenant_id)
        .first()
    )
    if row is None:
        raise HTTPException(
            status_code=404,
            detail={'code': 'SIMILARITY_REPORT_NOT_FOUND', 'message': '比对报告不存在或无权访问'},
        )
    return row


def _to_summary_out(row: SimilarityReport) -> SimilarityReportSummaryOut:
    bidders = list(row.bidders_json or [])
    findings = list(row.findings_json or [])
    max_pct = float(Decimal(str(row.max_similarity_pct if row.max_similarity_pct is not None else '0.00')))
    risk_val = row.risk_level if row.risk_level in ('low', 'medium', 'high') else 'low'
    return SimilarityReportSummaryOut(
        id=row.id,
        tenant_id=row.tenant_id,
        user_id=row.user_id,
        title=row.title,
        status=str(row.status or 'completed'),
        progress=int(row.progress if row.progress is not None else 100),
        stage_detail=str(row.stage_detail or ''),
        error_msg=row.error_msg,
        tender_filename=row.tender_filename,
        bidder_count=len(bidders),
        max_similarity_pct=max_pct,
        risk_level=risk_val,
        finding_count=len(findings),
        created_at=row.created_at.isoformat() if row.created_at else None,
    )


def _to_detail_out(row: SimilarityReport) -> SimilarityReportDetailOut:
    summary = _to_summary_out(row)
    bidders = [SimilarityBidderOut(**b) for b in (row.bidders_json or [])]
    pairs = [SimilarityPairOut(**p) for p in (row.pair_matrix_json or [])]
    findings = [SimilarityFindingOut(**f) for f in (row.findings_json or [])]
    ai_rev_obj = SimilarityAiReviewOut(**row.ai_review_json) if isinstance(row.ai_review_json, dict) else None
    custom_kws = [str(k) for k in (getattr(row, 'custom_keywords_json', None) or []) if str(k).strip()]
    meta = _extract_analysis_meta(row)
    return SimilarityReportDetailOut(
        **summary.model_dump(),
        bidders=bidders,
        pair_matrix=pairs,
        findings=findings,
        ai_review=ai_rev_obj,
        custom_keywords=custom_kws,
        groups_summary=meta['groups_summary'],
        skipped_groups=meta['skipped_groups'],
        keyword_hits_summary=meta['keyword_hits_summary'],
        export_url=f"/api/similarity/{row.id}/export",
    )


@router.post('/compare', response_model=SimilarityReportDetailOut)
def compare_bids(
    bid_files: list[UploadFile] = File(...),
    tender_file: Optional[UploadFile] = File(default=None),
    title: Optional[str] = Form(default=None),
    labels_json: Optional[str] = Form(default=None),
    groups_json: Optional[str] = Form(default=None),
    custom_keywords: Optional[str] = Form(default=None),
    enable_ai_review: bool = Form(default=False),
    async_run: bool = Form(default=False),
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SimilarityReportDetailOut:
    """上传 >=2 份参选投标文件（支持分组与自定义敏感词）执行多维交叉比对与可选 AI 深层语义复核。"""
    if len(bid_files) < 2:
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_BID_FILE_COUNT', 'message': '请至少上传 2 份投标文件进行交叉比对'},
        )

    custom_groups = _parse_groups_json(groups_json, len(bid_files))
    group_counts: dict[str, int] = {}
    for g in custom_groups:
        group_counts[g] = group_counts.get(g, 0) + 1
    if not any(cnt >= 2 for cnt in group_counts.values()):
        raise HTTPException(
            status_code=422,
            detail={'code': 'NO_COMPARABLE_GROUP', 'message': '请至少在同一个比对分组中上传 2 份投标文件'},
        )

    tenant_id = int(current_user.tenant_id)
    user_id = current_user.get('id')
    custom_labels = _parse_labels_json(labels_json)
    parsed_keywords = normalize_custom_keywords(custom_keywords, max_count=50)

    clean_title = (title or '').strip()
    if not clean_title:
        stems = [Path(f.filename or f"标书{idx + 1}").stem for idx, f in enumerate(bid_files[:3])]
        clean_title = f"多标书交叉比对（{' vs '.join(stems)}{' 等' if len(bid_files) > 3 else ''}）"

    report = SimilarityReport(
        tenant_id=tenant_id,
        user_id=user_id,
        title=clean_title[:256],
        status='queued' if async_run else 'running',
        progress=5,
        stage_detail='任务已入队，等待后台交叉比对…' if async_run else '正在执行多标书交叉比对…',
        bidders_json=[],
        pair_matrix_json=[],
        findings_json=[],
        custom_keywords_json=parsed_keywords,
        analysis_meta_json={},
        max_similarity_pct=Decimal('0.00'),
        risk_level='low',
        started_at=_utc_now(),
    )
    db.add(report)
    db.flush()

    report_dir = (_SIMILARITY_UPLOADS_ROOT / str(tenant_id) / str(report.id)).resolve()
    media_dir = (report_dir / 'media').resolve()
    try:
        tender_abs: Optional[Path] = None
        if tender_file is not None and (tender_file.filename or '').strip():
            t_name, t_abs, t_rel = _save_similarity_upload(tender_file, report_dir, 'tender')
            report.tender_filename = t_name
            report.tender_path = t_rel
            tender_abs = t_abs

        bid_specs: list[dict[str, Any]] = []
        for idx, bf in enumerate(bid_files):
            orig_fn, b_abs, b_rel = _save_similarity_upload(bf, report_dir, f"bid_{idx + 1}")
            lbl = (
                custom_labels[idx]
                if idx < len(custom_labels) and custom_labels[idx]
                else Path(orig_fn).stem
            )
            gname = custom_groups[idx]
            bid_specs.append({
                'label': lbl[:64],
                'group_name': gname,
                'filename': orig_fn,
                'path': b_abs,
                'rel_path': b_rel,
            })

        # 预填基础参选名单，便于异步任务进行中列表中即时显示文件份数与分组，并保留 rel_path 供中断后重新比对
        report.bidders_json = [
            {
                'index': i,
                'label': s['label'],
                'group_name': s['group_name'],
                'filename': s['filename'],
                'rel_path': s['rel_path'],
                'chars': 0,
                'net_chars': 0,
                'pages': 1,
                'metadata': {},
                'media_count': 0,
            }
            for i, s in enumerate(bid_specs)
        ]
        db.commit()
        db.refresh(report)
    except HTTPException:
        db.rollback()
        shutil.rmtree(report_dir, ignore_errors=True)
        raise
    except Exception as exc:
        db.rollback()
        shutil.rmtree(report_dir, ignore_errors=True)
        raise HTTPException(
            status_code=422,
            detail={'code': 'SIMILARITY_UPLOAD_FAILED', 'message': f"上传比对文件失败：{exc}"},
        ) from exc

    report_id = int(report.id)
    worker = get_worker()
    job_key = f"similarity:{report_id}"
    sync_error_box: list[Exception] = []

    def _run_similarity_job(cancel_ev) -> None:
        sess: Session = worker.session_factory()
        last_pct = 5
        last_stage = ''
        last_db_ts = 0.0
        try:
            r_row = sess.query(SimilarityReport).filter_by(id=report_id).first()
            if r_row is None or r_row.status not in ('queued', 'running'):
                return
            r_row.status = 'running'
            r_row.progress = 8
            r_row.stage_detail = '准备开始多标书净正文与指纹交叉计算…'
            r_row.updated_at = _utc_now()
            sess.commit()

            llm_client = None
            if enable_ai_review:
                llm_client, _ = call_resolve_effective_llm_client(
                    resolve_effective_llm_client,
                    sess,
                    user_id,
                    tenant_id=tenant_id,
                    module='similarity',
                    target_id=f"similarity:{report_id}",
                )

            def _on_prog(pct: int, detail: str) -> None:
                nonlocal last_pct, last_stage, last_db_ts
                worker.check_cancelled(job_key, cancel_ev)
                now_m = time.monotonic()
                if pct == last_pct and detail == last_stage:
                    return
                if pct - last_pct < 5 and detail == last_stage and (now_m - last_db_ts) < 0.8:
                    return
                last_pct = pct
                last_stage = detail
                last_db_ts = now_m
                cur = sess.query(SimilarityReport).filter_by(id=report_id).first()
                if cur is None or cur.status not in ('queued', 'running'):
                    raise PipelineCancelled('用户中断')
                try:
                    cur.progress = min(98, max(5, int(pct)))
                    cur.stage_detail = str(detail)[:250]
                    cur.updated_at = _utc_now()
                    sess.commit()
                except Exception:
                    sess.rollback()

            result = analyze_bid_similarity(
                bid_specs,
                tender_path=tender_abs,
                enable_ai_review=enable_ai_review,
                client=llm_client,
                progress_cb=_on_prog,
                cancel_check=lambda: worker.check_cancelled(job_key, cancel_ev),
                custom_keywords=parsed_keywords,
                media_output_dir=media_dir,
            )

            worker.check_cancelled(job_key, cancel_ev)
            now_utc = _utc_now()
            r_row = sess.query(SimilarityReport).filter_by(id=report_id).first()
            if r_row is None:
                return
            if r_row.status not in ('queued', 'running'):
                raise PipelineCancelled('用户中断')
            r_row.bidders_json = result['bidders']
            r_row.pair_matrix_json = result['pair_matrix']
            r_row.findings_json = result['findings']
            r_row.ai_review_json = result.get('ai_review')
            r_row.custom_keywords_json = result.get('custom_keywords') or parsed_keywords
            r_row.analysis_meta_json = {
                'groups_summary': result.get('groups_summary') or [],
                'skipped_groups': result.get('skipped_groups') or [],
                'keyword_hits_summary': result.get('keyword_hits_summary') or [],
            }
            r_row.max_similarity_pct = Decimal(str(result['max_similarity_pct']))
            r_row.risk_level = result['risk_level']
            r_row.status = 'completed'
            r_row.progress = 100
            r_row.stage_detail = '交叉比对分析完成'
            r_row.error_msg = None
            r_row.finished_at = now_utc
            r_row.updated_at = now_utc
            sess.commit()

            record_audit(
                sess,
                action='similarity_compare',
                tenant_id=tenant_id,
                user_id=user_id,
                target=f"similarity:{report_id}",
                detail_json={
                    'title': r_row.title,
                    'bidder_count': len(bid_specs),
                    'has_tender_baseline': tender_abs is not None,
                    'enable_ai_review': enable_ai_review,
                    'max_similarity_pct': str(r_row.max_similarity_pct),
                    'risk_level': r_row.risk_level,
                },
            )
        except PipelineCancelled:
            sess.rollback()
            now_utc = _utc_now()
            r_row = sess.query(SimilarityReport).filter_by(id=report_id).first()
            if r_row is not None:
                r_row.status = 'failed'
                r_row.stage_detail = '用户中断'
                r_row.error_msg = '用户中断'
                r_row.finished_at = now_utc
                r_row.updated_at = now_utc
                sess.commit()
        except Exception as exc:
            sess.rollback()
            if not async_run:
                sync_error_box.append(exc)
            now_utc = _utc_now()
            r_row = sess.query(SimilarityReport).filter_by(id=report_id).first()
            if r_row is not None:
                r_row.status = 'failed'
                r_row.error_msg = str(exc)[:500]
                r_row.stage_detail = f"比对失败：{str(exc)[:120]}"
                r_row.finished_at = now_utc
                r_row.updated_at = now_utc
                sess.commit()
        finally:
            sess.close()

    worker.submit_background_job(job_key, _run_similarity_job, sync=(not async_run))

    if not async_run and sync_error_box:
        shutil.rmtree(report_dir, ignore_errors=True)
        row_del = db.query(SimilarityReport).filter_by(id=report_id).first()
        if row_del is not None:
            db.delete(row_del)
            db.commit()
        raise HTTPException(
            status_code=422,
            detail={'code': 'SIMILARITY_ANALYZE_FAILED', 'message': f"标书交叉比对解析失败：{sync_error_box[0]}"},
        )

    db.expire_all()
    fresh = _get_tenant_report_or_404(db, report_id, tenant_id)
    return _to_detail_out(fresh)


@router.post('/{report_id}/rerun', response_model=SimilarityReportDetailOut)
def rerun_similarity_report(
    report_id: int,
    enable_ai_review: Optional[bool] = None,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SimilarityReportDetailOut:
    """对已中断或失败的多标书交叉比对任务原位重新发起比对（复用已上传原件）。"""
    tenant_id = int(current_user.tenant_id)
    user_id = current_user.get('id')
    row = _get_tenant_report_or_404(db, report_id, tenant_id)
    if row.status in ('queued', 'running'):
        raise HTTPException(
            status_code=409,
            detail={'code': 'SIMILARITY_TASK_RUNNING', 'message': '比对任务正在运行中，请勿重复发起'},
        )

    report_dir = (_SIMILARITY_UPLOADS_ROOT / str(tenant_id) / str(report_id)).resolve()
    media_dir = (report_dir / 'media').resolve()
    tender_abs: Optional[Path] = None
    if row.tender_path:
        cand_t = (PROJECT_ROOT / row.tender_path).resolve()
        if cand_t.is_file():
            tender_abs = cand_t

    bid_specs: list[dict[str, Any]] = []
    for idx, b in enumerate(row.bidders_json or []):
        rel_p = str(b.get('rel_path') or '').strip()
        cand_b: Optional[Path] = None
        if rel_p:
            p = (PROJECT_ROOT / rel_p).resolve()
            if p.is_file():
                cand_b = p
        if cand_b is None and report_dir.is_dir():
            matches = sorted(report_dir.glob(f"bid_{idx + 1}.*"))
            if matches and matches[0].is_file():
                cand_b = matches[0]
                rel_p = cand_b.relative_to(PROJECT_ROOT).as_posix()
        if cand_b is None:
            raise HTTPException(
                status_code=422,
                detail={'code': 'SIMILARITY_SOURCE_MISSING', 'message': '原上传投标文件已丢失，请重新上传文件发起比对'},
            )
        bid_specs.append({
            'label': str(b.get('label') or f"标书#{idx + 1}")[:64],
            'group_name': str(b.get('group_name') or '默认组')[:32] or '默认组',
            'filename': str(b.get('filename') or cand_b.name),
            'path': cand_b,
            'rel_path': rel_p,
        })

    if len(bid_specs) < 2:
        raise HTTPException(
            status_code=422,
            detail={'code': 'SIMILARITY_SOURCE_MISSING', 'message': '有效投标文件不足 2 份，请重新上传发起比对'},
        )

    # 重跑前清空旧 media/ 目录防止历史脏图残留
    if media_dir.is_dir() and media_dir.is_relative_to(_SIMILARITY_UPLOADS_ROOT):
        shutil.rmtree(media_dir, ignore_errors=True)

    rerun_keywords = [str(k) for k in (getattr(row, 'custom_keywords_json', None) or []) if str(k).strip()]
    use_ai = bool(enable_ai_review) if enable_ai_review is not None else (row.ai_review_json is not None)
    now_utc = _utc_now()
    row.status = 'queued'
    row.progress = 5
    row.stage_detail = '排队等待重新比对…'
    row.error_msg = None
    row.started_at = now_utc
    row.finished_at = None
    row.updated_at = now_utc
    db.commit()
    db.refresh(row)

    worker = get_worker()
    job_key = f"similarity:{report_id}"

    def _run_rerun_job(cancel_ev) -> None:
        sess: Session = worker.session_factory()
        last_pct = 5
        last_stage = ''
        last_db_ts = 0.0
        try:
            r_row = sess.query(SimilarityReport).filter_by(id=report_id).first()
            if r_row is None or r_row.status not in ('queued', 'running'):
                return
            r_row.status = 'running'
            r_row.progress = 8
            r_row.stage_detail = '准备开始多标书净正文与指纹交叉计算…'
            r_row.updated_at = _utc_now()
            sess.commit()

            llm_client = None
            if use_ai:
                llm_client, _ = call_resolve_effective_llm_client(
                    resolve_effective_llm_client,
                    sess,
                    user_id,
                    tenant_id=tenant_id,
                    module='similarity',
                    target_id=f"similarity:{report_id}",
                )

            def _on_prog(pct: int, detail: str) -> None:
                nonlocal last_pct, last_stage, last_db_ts
                worker.check_cancelled(job_key, cancel_ev)
                now_m = time.monotonic()
                if pct == last_pct and detail == last_stage:
                    return
                if pct - last_pct < 5 and detail == last_stage and (now_m - last_db_ts) < 0.8:
                    return
                last_pct = pct
                last_stage = detail
                last_db_ts = now_m
                cur = sess.query(SimilarityReport).filter_by(id=report_id).first()
                if cur is None or cur.status not in ('queued', 'running'):
                    raise PipelineCancelled('用户中断')
                try:
                    cur.progress = min(98, max(5, int(pct)))
                    cur.stage_detail = str(detail)[:250]
                    cur.updated_at = _utc_now()
                    sess.commit()
                except Exception:
                    sess.rollback()

            result = analyze_bid_similarity(
                bid_specs,
                tender_path=tender_abs,
                enable_ai_review=use_ai,
                client=llm_client,
                progress_cb=_on_prog,
                cancel_check=lambda: worker.check_cancelled(job_key, cancel_ev),
                custom_keywords=rerun_keywords,
                media_output_dir=media_dir,
            )

            worker.check_cancelled(job_key, cancel_ev)
            done_utc = _utc_now()
            r_row = sess.query(SimilarityReport).filter_by(id=report_id).first()
            if r_row is None:
                return
            if r_row.status not in ('queued', 'running'):
                raise PipelineCancelled('用户中断')
            r_row.bidders_json = result['bidders']
            r_row.pair_matrix_json = result['pair_matrix']
            r_row.findings_json = result['findings']
            r_row.ai_review_json = result.get('ai_review')
            r_row.custom_keywords_json = result.get('custom_keywords') or rerun_keywords
            r_row.analysis_meta_json = {
                'groups_summary': result.get('groups_summary') or [],
                'skipped_groups': result.get('skipped_groups') or [],
                'keyword_hits_summary': result.get('keyword_hits_summary') or [],
            }
            r_row.max_similarity_pct = Decimal(str(result['max_similarity_pct']))
            r_row.risk_level = result['risk_level']
            r_row.status = 'completed'
            r_row.progress = 100
            r_row.stage_detail = '交叉比对分析完成'
            r_row.error_msg = None
            r_row.finished_at = done_utc
            r_row.updated_at = done_utc
            sess.commit()
        except PipelineCancelled:
            sess.rollback()
            done_utc = _utc_now()
            r_row = sess.query(SimilarityReport).filter_by(id=report_id).first()
            if r_row is not None:
                r_row.status = 'failed'
                r_row.stage_detail = '用户中断'
                r_row.error_msg = '用户中断'
                r_row.finished_at = done_utc
                r_row.updated_at = done_utc
                sess.commit()
        except Exception as exc:
            sess.rollback()
            done_utc = _utc_now()
            r_row = sess.query(SimilarityReport).filter_by(id=report_id).first()
            if r_row is not None:
                r_row.status = 'failed'
                r_row.error_msg = str(exc)[:500]
                r_row.stage_detail = f"比对失败：{str(exc)[:120]}"
                r_row.finished_at = done_utc
                r_row.updated_at = done_utc
                sess.commit()
        finally:
            sess.close()

    worker.submit_background_job(job_key, _run_rerun_job, sync=False)
    db.expire_all()
    return _to_detail_out(_get_tenant_report_or_404(db, report_id, tenant_id))


@router.post('/{report_id}/cancel', response_model=OkResponse)
def cancel_similarity_report(
    report_id: int,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OkResponse:
    tenant_id = int(current_user.tenant_id)
    row = _get_tenant_report_or_404(db, report_id, tenant_id)
    if row.status not in ('queued', 'running'):
        raise HTTPException(
            status_code=409,
            detail={'code': 'TASK_NOT_RUNNING', 'message': f"当前任务状态为 {row.status}，无法中断"},
        )
    worker = get_worker()
    worker.request_cancel(f"similarity:{report_id}")
    now_utc = _utc_now()
    row.status = 'failed'
    row.stage_detail = '用户中断'
    row.error_msg = '用户中断'
    row.finished_at = now_utc
    row.updated_at = now_utc
    db.commit()
    return OkResponse(ok=True, message='已发出比对中断指令')


@router.get('', response_model=SimilarityReportListOut)
def list_similarity_reports(
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SimilarityReportListOut:
    """列出当前租户的历史多标书交叉比对记录。"""
    tenant_id = int(current_user.tenant_id)
    rows = (
        db.query(SimilarityReport)
        .filter_by(tenant_id=tenant_id)
        .order_by(SimilarityReport.id.desc())
        .all()
    )
    return SimilarityReportListOut(
        total=len(rows),
        items=[_to_summary_out(r) for r in rows],
    )


@router.get('/{report_id}', response_model=SimilarityReportDetailOut)
def get_similarity_report(
    report_id: int,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SimilarityReportDetailOut:
    """查询指定交叉比对报告详情（严格租户隔离）。"""
    row = _get_tenant_report_or_404(db, report_id, int(current_user.tenant_id))
    return _to_detail_out(row)


@router.get('/{report_id}/export')
def export_similarity_report(
    report_id: int,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """导出可读《多标书交叉比对与相似度分析报告.docx》。"""
    tenant_id = int(current_user.tenant_id)
    row = _get_tenant_report_or_404(db, report_id, tenant_id)
    if row.status in ('queued', 'running'):
        raise HTTPException(
            status_code=409,
            detail={'code': 'SIMILARITY_TASK_RUNNING', 'message': '比对任务仍在后台运行中，请稍候完成后再导出'},
        )
    out_file = (_SIMILARITY_OUTPUT_ROOT / f"{tenant_id}_{row.id}_similarity_report.docx").resolve()
    if not out_file.is_relative_to(_SIMILARITY_OUTPUT_ROOT):
        raise HTTPException(status_code=422, detail={'code': 'PATH_TRAVERSAL', 'message': '非法导出路径'})

    meta = _extract_analysis_meta(row)
    export_similarity_report_docx(
        {
            'title': row.title,
            'tender_filename': row.tender_filename,
            'bidders': row.bidders_json or [],
            'pair_matrix': row.pair_matrix_json or [],
            'findings': row.findings_json or [],
            'ai_review': row.ai_review_json,
            'custom_keywords': [str(k) for k in (getattr(row, 'custom_keywords_json', None) or []) if str(k).strip()],
            'groups_summary': meta['groups_summary'],
            'skipped_groups': meta['skipped_groups'],
            'keyword_hits_summary': meta['keyword_hits_summary'],
            'max_similarity_pct': f"{Decimal(str(row.max_similarity_pct or '0.00')):.2f}",
            'risk_level': row.risk_level,
        },
        out_file,
    )
    record_audit(
        db,
        action='similarity_export',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"similarity:{row.id}",
    )
    return FileResponse(
        str(out_file),
        media_type=_DOCX_MIME,
        filename=f"{row.title}_交叉比对分析报告.docx",
    )


@router.get('/{report_id}/media/{image_key:path}')
def get_similarity_matched_media(
    report_id: int,
    image_key: str,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """安全拉取本租户交叉比对命中的重复图片原图（严格租户隔离 + 路径穿越防线 + nosniff）。"""
    tenant_id = int(current_user.tenant_id)
    row = _get_tenant_report_or_404(db, report_id, tenant_id)
    clean_key = (image_key or '').strip()
    if '/' in clean_key or '\\' in clean_key or '..' in clean_key or not _MEDIA_KEY_RE.fullmatch(clean_key):
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_MEDIA_KEY', 'message': '非法媒体文件标识'},
        )
    media_dir = (_SIMILARITY_UPLOADS_ROOT / str(tenant_id) / str(row.id) / 'media').resolve()
    if not media_dir.is_relative_to(_SIMILARITY_UPLOADS_ROOT):
        raise HTTPException(
            status_code=422,
            detail={'code': 'PATH_TRAVERSAL', 'message': '非法媒体存储路径'},
        )
    target_file = (media_dir / clean_key).resolve()
    if not target_file.is_relative_to(media_dir):
        raise HTTPException(
            status_code=422,
            detail={'code': 'PATH_TRAVERSAL', 'message': '非法媒体存储路径'},
        )
    if not target_file.is_file():
        raise HTTPException(
            status_code=404,
            detail={'code': 'SIMILARITY_MEDIA_NOT_FOUND', 'message': '对应比对图片不存在或已清理'},
        )

    ext = target_file.suffix.lstrip('.').lower()
    if ext == 'jpeg':
        ext = 'jpg'
    headers = {
        'X-Content-Type-Options': 'nosniff',
        'Cache-Control': 'private, max-age=300',
    }
    if ext in _PREVIEW_MEDIA_MIME:
        return FileResponse(
            str(target_file),
            media_type=_PREVIEW_MEDIA_MIME[ext],
            headers=headers,
        )
    headers['Content-Disposition'] = f'attachment; filename="{clean_key}"'
    return FileResponse(
        str(target_file),
        media_type='application/octet-stream',
        filename=clean_key,
        headers=headers,
    )


@router.delete('/{report_id}', response_model=OkResponse)
def delete_similarity_report(
    report_id: int,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OkResponse:
    """删除比对报告并级联清理磁盘上传文件与导出文档。"""
    tenant_id = int(current_user.tenant_id)
    row = _get_tenant_report_or_404(db, report_id, tenant_id)
    if row.status in ('queued', 'running'):
        raise HTTPException(
            status_code=409,
            detail={'code': 'SIMILARITY_TASK_RUNNING', 'message': '任务正在运行中，请先点击中断后再删除'},
        )

    upload_dir = (_SIMILARITY_UPLOADS_ROOT / str(tenant_id) / str(row.id)).resolve()
    if upload_dir.is_dir() and upload_dir.is_relative_to(_SIMILARITY_UPLOADS_ROOT):
        shutil.rmtree(upload_dir, ignore_errors=True)
    out_file = (_SIMILARITY_OUTPUT_ROOT / f"{tenant_id}_{row.id}_similarity_report.docx").resolve()
    if out_file.is_file() and out_file.is_relative_to(_SIMILARITY_OUTPUT_ROOT):
        out_file.unlink(missing_ok=True)

    db.delete(row)
    db.commit()
    record_audit(
        db,
        action='similarity_delete',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"similarity:{report_id}",
    )
    return OkResponse(ok=True, message='交叉比对报告及上传文件已清理删除')
