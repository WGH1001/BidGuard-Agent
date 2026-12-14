# -*- coding: utf-8 -*-
"""B2 / E11 · 第 3 组路由：/api/checks（双书上传、任务 CRUD、流水线触发、SSE 流、反馈、NEED_MANUAL 人工回填、分阶段耗时透出）。"""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import queue
import re
import shutil
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.orm import Session

from backend.auth import AuthUser, get_current_user, record_audit
from backend.database import PROJECT_ROOT, SessionLocal, get_db
from backend.utils.uploads import stream_upload_to_path
from backend.models import (
    BidCheckTask,
    BidFinding,
    QaSession,
    ensure_bid_check_tasks_columns,
    ensure_bid_check_tasks_e42_columns,
)
from backend.schemas import (
    BidFindingOut,
    BidTaskDetailOut as _BaseBidTaskDetailOut,
    BidTaskListOut as _BaseBidTaskListOut,
    BidTaskOut as _BaseBidTaskOut,
    BidTaskRenameRequest,
    FindingFeedbackRequest,
    FindingListOut,
    OkResponse,
    PriceManualBackfillOut,
    PriceManualBackfillRequest,
    PrivacyStatsOut,
    RunTaskTriggerOut,
    ScoreEstimateOut,
)
from backend.worker import (
    PipelineCancelled,
    _cleanup_task_deviation_artifacts,
    _utc_now,
    get_worker,
    call_resolve_effective_llm_client,
    resolve_effective_llm_client,
    resolve_project_path,
)
from core.bid_scorer import (
    SCORE_DISCLAIMER_TEXT,
    estimate_bid_score,
    export_score_estimate_docx,
)
from core.parser import parse_document
from core.price_sandbox import PriceSandbox
from core.privacy_sanitizer import merge_privacy_stats, scan_document_file, scan_document_text
from core.tender_extractor import check_tender_bid_role_swap

router = APIRouter(prefix='/api/checks', tags=['checks'])

_ALLOWED_EXTS = {'.docx', '.pdf', '.txt'}
_MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # 100MB
_UPLOADS_ROOT = (PROJECT_ROOT / 'data' / 'uploads').resolve()
_STRICT_ISO_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def _validate_optional_open_date(open_date: Optional[str]) -> Optional[str]:
    """E23：对用户手填的计划开标日期执行严格 YYYY-MM-DD 格式与合法日历校验。"""
    raw = str(open_date or '').strip()
    if not raw:
        return None
    if not _STRICT_ISO_DATE_RE.match(raw):
        raise HTTPException(
            status_code=422,
            detail={
                'code': 'INVALID_OPEN_DATE',
                'message': f"计划开标日期格式非法：{raw!r}，请使用有效 YYYY-MM-DD 日期（如 2026-11-05）或留空自动识别",
            },
        )
    try:
        parsed = date.fromisoformat(raw)
    except ValueError as e:
        raise HTTPException(
            status_code=422,
            detail={
                'code': 'INVALID_OPEN_DATE',
                'message': f"计划开标日期不是有效日历日期：{raw!r}（{e}）",
            },
        ) from e
    return parsed.isoformat()


# ── E11 扩展 Pydantic Out 模型：在不改动 backend/schemas.py 的前提下向前端透出 started_at / finished_at / duration ──
class BidTaskOut(_BaseBidTaskOut):
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    duration: Optional[dict[str, Optional[int]]] = None


class BidTaskListOut(_BaseBidTaskListOut):
    items: list[BidTaskOut]


class BidTaskDetailOut(_BaseBidTaskDetailOut):
    task: BidTaskOut


def _parse_duration_json(raw_text: Optional[str]) -> Optional[dict[str, Optional[int]]]:
    """解析数据库的 duration_json 字符串为字典；为空或非法 JSON 时返回 None。"""
    if not raw_text:
        return None
    if isinstance(raw_text, dict):
        return raw_text
    try:
        parsed = json.loads(raw_text)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _save_validated_upload(upload: UploadFile, tenant_id: int, task_id: int, role_prefix: str) -> tuple[str, str]:
    """按 INTERFACE.md §3.4 校验扩展名、大小（分块流式读防内存打爆）与路径穿越，保存为固定文件名并返回 (原始文件名, 数据库相对路径)。"""
    orig_name = Path(upload.filename or f"{role_prefix}.docx").name
    ext = Path(orig_name).suffix.lower()
    if ext not in _ALLOWED_EXTS:
        raise HTTPException(
            status_code=422,
            detail={'code': 'UNSUPPORTED_FILE_TYPE', 'message': f"不支持的文件类型: {ext}，仅支持 docx/pdf/txt"},
        )

    target_dir = (_UPLOADS_ROOT / str(tenant_id) / str(task_id)).resolve()
    if not target_dir.is_relative_to(_UPLOADS_ROOT):
        raise HTTPException(
            status_code=422,
            detail={'code': 'PATH_TRAVERSAL', 'message': '检测到非法路径穿越'},
        )
    target_dir.mkdir(parents=True, exist_ok=True)

    fixed_file = (target_dir / f"{role_prefix}{ext}").resolve()
    if not fixed_file.is_relative_to(_UPLOADS_ROOT):
        raise HTTPException(
            status_code=422,
            detail={'code': 'PATH_TRAVERSAL', 'message': '目标文件路径越界'},
        )
    stream_upload_to_path(
        upload,
        fixed_file,
        max_bytes=_MAX_UPLOAD_BYTES,
        empty_message=f"上传的文件 {orig_name} 内容为空",
        too_large_message='上传文件超过 100MB 上限',
    )
    rel_path = fixed_file.relative_to(PROJECT_ROOT.resolve()).as_posix()
    return orig_name, rel_path


def _task_to_out(t: BidCheckTask) -> BidTaskOut:
    raw_ps = (t.config_json or {}).get('privacy_stats') if isinstance(t.config_json, dict) else None
    p_stats_out = (
        PrivacyStatsOut(
            id_masked=int(raw_ps.get('id_masked') or 0),
            bank_masked=int(raw_ps.get('bank_masked') or 0),
        )
        if isinstance(raw_ps, dict)
        else None
    )
    return BidTaskOut(
        id=t.id,
        tenant_id=t.tenant_id,
        user_id=t.user_id,
        task_type=t.task_type,
        title=t.title,
        status=t.status,
        progress=t.progress,
        stage_detail=t.stage_detail,
        tender_filename=t.tender_filename,
        bid_filename=t.bid_filename,
        tender_url=f"/api/files/{t.tender_path}" if t.tender_path else None,
        bid_url=f"/api/files/{t.bid_path}" if t.bid_path else None,
        error_msg=t.error_msg,
        stats_json=t.stats_json,
        price_manual_json=t.price_manual_json,
        config_json=t.config_json,
        llm_usage_json=t.llm_usage_json,
        score_estimate_json=getattr(t, 'score_estimate_json', None),
        privacy_stats=p_stats_out,
        started_at=t.started_at.isoformat() if getattr(t, 'started_at', None) else None,
        finished_at=t.finished_at.isoformat() if getattr(t, 'finished_at', None) else None,
        duration=_parse_duration_json(getattr(t, 'duration_json', None)),
        delivered_at=t.delivered_at.isoformat() if t.delivered_at else None,
        created_at=t.created_at.isoformat() if t.created_at else None,
        updated_at=t.updated_at.isoformat() if t.updated_at else None,
    )


def _finding_to_out(f: BidFinding) -> BidFindingOut:
    return BidFindingOut(
        id=f.id,
        task_id=f.task_id,
        source_module=f.source_module,
        code=f.code,
        severity=f.severity,
        category=f.category,
        clause_no=f.clause_no,
        quote=f.quote,
        bid_quote=f.bid_quote,
        quote_offset=f.quote_offset,
        quote_verified=f.quote_verified,
        page=f.page,
        message=f.message,
        suggestion=f.suggestion,
        consequence=f.consequence,
        feedback=f.feedback,
        feedback_note=f.feedback_note,
        detail_json=f.detail_json,
        created_at=f.created_at.isoformat() if f.created_at else None,
    )


def _get_tenant_task_or_404(db: Session, task_id: int, tenant_id: int) -> BidCheckTask:
    ensure_bid_check_tasks_columns(db.get_bind())
    task = db.query(BidCheckTask).filter_by(id=task_id, tenant_id=tenant_id).first()
    if task is None:
        raise HTTPException(
            status_code=404,
            detail={'code': 'TASK_NOT_FOUND', 'message': '任务不存在或无权访问'},
        )
    return task


@router.post('', response_model=BidTaskOut)
def create_check_task(
    tender_file: UploadFile = File(...),
    bid_file: UploadFile = File(...),
    title: Optional[str] = Form(default=None),
    open_date: Optional[str] = Form(default=None),
    buyer_name: Optional[str] = Form(default=None),
    auto_run: bool = Form(default=False),
    ignore_role_check: bool = Form(default=False),
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> BidTaskOut:
    """上传招投标双书并创建体检任务（默认 status='created'；传 auto_run=True 时自动启动流水线）。"""
    ensure_bid_check_tasks_columns(db.get_bind())
    tenant_id = int(current_user.tenant_id)
    user_id = current_user.get('id')
    task_title = (title or '').strip() or Path(bid_file.filename or '封标防废标体检任务').stem

    cfg_snap = {}
    validated_open_date = _validate_optional_open_date(open_date)
    if validated_open_date:
        cfg_snap['open_date'] = validated_open_date
        cfg_snap['open_date_source'] = 'manual'
    if buyer_name:
        cfg_snap['buyer_name'] = buyer_name.strip()

    task = BidCheckTask(
        tenant_id=tenant_id,
        user_id=user_id,
        task_type='pre_check',
        title=task_title,
        status='created',
        progress=0,
        stage_detail='双书已上传，待启动核验',
        config_json=cfg_snap,
    )
    db.add(task)
    db.flush()

    def _cleanup_upload_and_rollback() -> None:
        db.rollback()
        task_upload_dir = (_UPLOADS_ROOT / str(tenant_id) / str(task.id)).resolve()
        if task_upload_dir.is_dir() and task_upload_dir.is_relative_to(_UPLOADS_ROOT):
            shutil.rmtree(task_upload_dir, ignore_errors=True)

    try:
        t_orig, t_rel = _save_validated_upload(tender_file, tenant_id, task.id, 'tender')
        b_orig, b_rel = _save_validated_upload(bid_file, tenant_id, task.id, 'bid')
    except Exception:
        _cleanup_upload_and_rollback()
        raise
    task.tender_filename = t_orig
    task.bid_filename = b_orig
    task.tender_path = t_rel
    task.bid_path = b_rel

    # E49 C1 + E40：上传受理零 OCR 快速只读解析一次，先检双书传反再计脱敏计数（原文件逐字节不动）
    t_text = ''
    b_text = ''
    try:
        t_text = getattr(parse_document(str(PROJECT_ROOT / t_rel), ocr_images=False), 'text', '') or ''
    except Exception:
        t_text = ''
    try:
        b_text = getattr(parse_document(str(PROJECT_ROOT / b_rel), ocr_images=False), 'text', '') or ''
    except Exception:
        b_text = ''

    if not ignore_role_check:
        role_check = check_tender_bid_role_swap(t_text, b_text)
        if role_check['is_reversed']:
            _cleanup_upload_and_rollback()
            raise HTTPException(
                status_code=422,
                detail={
                    'code': 'ROLE_REVERSED',
                    'message': '检测到招标文件与我方投标文件可能上传颠倒，请核对文件顺序或一键互换后重新创建',
                    'tender_filename': t_orig,
                    'bid_filename': b_orig,
                    'tender_detected_role': role_check['tender_detected_role'],
                    'bid_detected_role': role_check['bid_detected_role'],
                    'tender_evidence': list(role_check.get('tender_evidence') or [])[:5],
                    'bid_evidence': list(role_check.get('bid_evidence') or [])[:5],
                    'tender_score': role_check['tender_slot']['tender_score'],
                    'tender_bid_score': role_check['tender_slot']['bid_score'],
                    'bid_tender_score': role_check['bid_slot']['tender_score'],
                    'bid_score': role_check['bid_slot']['bid_score'],
                },
            )

    t_pstat = scan_document_text(t_text)
    b_pstat = scan_document_text(b_text)
    merged_ps = merge_privacy_stats(t_pstat, b_pstat)
    task.config_json = {**cfg_snap, 'privacy_stats': merged_ps}
    db.commit()
    db.refresh(task)

    record_audit(
        db,
        action='create_check_task',
        tenant_id=tenant_id,
        user_id=user_id,
        target=f"task:{task.id}",
        detail_json={'title': task.title, 'tender': t_orig, 'bid': b_orig},
    )

    if auto_run:
        get_worker().submit_check_task(task.id)

    return _task_to_out(task)


@router.get('', response_model=BidTaskListOut)
def list_check_tasks(
    status: Optional[str] = Query(default=None),
    task_type: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> BidTaskListOut:
    """分页查询本租户下的任务列表。"""
    ensure_bid_check_tasks_columns(db.get_bind())
    tenant_id = int(current_user.tenant_id)
    q = db.query(BidCheckTask).filter_by(tenant_id=tenant_id)
    if status:
        q = q.filter_by(status=status.strip())
    if task_type:
        q = q.filter_by(task_type=task_type.strip())
    total = q.count()
    rows = (
        q.order_by(BidCheckTask.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return BidTaskListOut(total=total, items=[_task_to_out(r) for r in rows])


@router.get('/{task_id}', response_model=BidTaskDetailOut)
def get_check_task_detail(
    task_id: int,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> BidTaskDetailOut:
    """获取单条任务详情与全部检出 findings（跨租户返回 404）。"""
    tenant_id = int(current_user.tenant_id)
    task = _get_tenant_task_or_404(db, task_id, tenant_id)
    findings = (
        db.query(BidFinding)
        .filter_by(task_id=task.id)
        .order_by(BidFinding.id.asc())
        .all()
    )
    return BidTaskDetailOut(
        task=_task_to_out(task),
        findings=[_finding_to_out(f) for f in findings],
    )


@router.patch('/{task_id}', response_model=BidTaskOut)
def rename_check_task(
    task_id: int,
    body: BidTaskRenameRequest,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> BidTaskOut:
    """E31 · Q1：重命名体检任务标题（多租户隔离 404 + 空标题 422 + 联动默认命名的 F7 会话标题 + 审计留痕）。"""
    new_title = (body.title or '').strip()
    if not new_title:
        raise HTTPException(
            status_code=422,
            detail={'code': 'EMPTY_TASK_TITLE', 'message': '任务名称不能为空'},
        )
    tenant_id = int(current_user.tenant_id)
    task = _get_tenant_task_or_404(db, task_id, tenant_id)
    old_title = task.title
    task.title = new_title[:256]
    task.updated_at = _utc_now()

    default_qa_titles = {f"{old_title} · 专家追问", old_title}
    linked_sessions = (
        db.query(QaSession)
        .filter_by(tenant_id=tenant_id, task_id=task.id)
        .all()
    )
    for qs in linked_sessions:
        if (qs.title or '').strip() in default_qa_titles:
            qs.title = f"{task.title} · 专家追问"[:256]
            qs.updated_at = task.updated_at

    db.commit()
    db.refresh(task)
    record_audit(
        db,
        action='rename_check_task',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"task:{task_id}",
        detail_json={'old_title': old_title, 'new_title': task.title},
    )
    return _task_to_out(task)


@router.post('/{task_id}/run', response_model=RunTaskTriggerOut)
def trigger_check_pipeline(
    task_id: int,
    sync: bool = Query(default=False),
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RunTaskTriggerOut:
    """触发后台核验流水线（支持后台异步入队与 sync=True 同步完成；E25 重跑前主动清理旧偏离表快照）。"""
    tenant_id = int(current_user.tenant_id)
    task = _get_tenant_task_or_404(db, task_id, tenant_id)

    worker = get_worker()
    if (
        task.status in ('extracting', 'checking', 'grading')
        and task.id in worker._in_flight
        and not worker.is_cancel_requested(task.id)
    ):
        raise HTTPException(
            status_code=409,
            detail={'code': 'TASK_ALREADY_RUNNING', 'message': '防废标核验正在运行中，请勿重复启动'},
        )

    _cleanup_task_deviation_artifacts(task.id)
    worker.submit_check_task(task.id, sync=sync)
    db.expire_all()
    task = _get_tenant_task_or_404(db, task_id, tenant_id)

    record_audit(
        db,
        action='run_check_task',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"task:{task.id}",
    )
    return RunTaskTriggerOut(
        task_id=task.id,
        status=task.status,
        message='防废标核验流水线已启动',
    )


@router.post('/{task_id}/cancel', response_model=OkResponse)
def cancel_check_task(
    task_id: int,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OkResponse:
    """E30：协作式中断运行中核验流水线（含控标雷达），置 failed('用户中断') 并清理半程产物。"""
    tenant_id = int(current_user.tenant_id)
    task = _get_tenant_task_or_404(db, task_id, tenant_id)
    worker = get_worker()

    is_running = (
        task.status in ('extracting', 'checking', 'grading')
        or task_id in worker._in_flight
    )
    if not is_running:
        raise HTTPException(
            status_code=409,
            detail={'code': 'TASK_NOT_RUNNING', 'message': '当前任务不在运行中，无需中断'},
        )

    worker.request_cancel(task_id)
    now_utc = _utc_now()
    db.query(BidFinding).filter_by(task_id=task_id).delete(synchronize_session=False)
    task.status = 'failed'
    task.stage_detail = '用户中断'
    task.error_msg = '用户中断'
    task.stats_json = None
    if task.started_at is None:
        task.started_at = now_utc
    task.finished_at = now_utc
    task.updated_at = now_utc
    cfg = dict(task.config_json or {})
    cfg['cancelled_by_user'] = True
    task.config_json = cfg
    db.commit()

    _cleanup_task_deviation_artifacts(task_id)
    worker.broadcaster.publish(
        task_id,
        'error',
        {
            'task_id': task_id,
            'status': 'failed',
            'stage_detail': '用户中断',
            'error_msg': '用户中断',
            'finished_at': now_utc.isoformat(),
            'updated_at': now_utc.isoformat(),
        },
    )

    record_audit(
        db,
        action='cancel_check_task',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"task:{task_id}",
        detail_json={'previous_status': 'running'},
    )
    return OkResponse(ok=True, message=f"任务 #{task_id} 已发送中断指令")


@router.get('/{task_id}/stream')
def stream_check_progress(
    task_id: int,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """SSE 实时进度流（严格按 INTERFACE.md §3.3 推送 event: progress / done / error）。"""
    tenant_id = int(current_user.tenant_id)
    task = _get_tenant_task_or_404(db, task_id, tenant_id)
    init_status = task.status
    init_progress = task.progress
    init_detail = task.stage_detail or ''
    init_stats = task.stats_json or {}
    init_err = task.error_msg or ''
    init_started_at = task.started_at.isoformat() if getattr(task, 'started_at', None) else None
    init_updated_at = task.updated_at.isoformat() if getattr(task, 'updated_at', None) else init_started_at

    # 连接池防耗尽（生产实锤：SSE 流存活整段任务期，yield 依赖的 db 会话要等响应结束才释放，
    # 每条 SSE 流白占 1 个池连接；3 条流水线 + 前端多页签并发即打满 QueuePool）。
    # 生成器只用 broadcaster，不碰 db，这里读完初始态立即归还连接。
    db.close()

    worker = get_worker()

    def _sse_gen():
        q = worker.broadcaster.subscribe(task_id)
        try:
            # 1. 若任务在连接前已处于终态，直接推送终态事件并闭合
            if init_status == 'delivered':
                payload = json.dumps(
                    {'task_id': task_id, 'status': 'delivered', 'stats': init_stats},
                    ensure_ascii=False,
                )
                yield f"event: done\ndata: {payload}\n\n"
                return
            if init_status == 'failed':
                payload = json.dumps(
                    {'task_id': task_id, 'status': 'failed', 'error_msg': init_err},
                    ensure_ascii=False,
                )
                yield f"event: error\ndata: {payload}\n\n"
                return

            # 2. 推送当前进度帧
            first_payload = json.dumps(
                {
                    'task_id': task_id,
                    'status': init_status,
                    'progress': init_progress,
                    'stage_detail': init_detail,
                    'started_at': init_started_at,
                    'updated_at': init_updated_at,
                },
                ensure_ascii=False,
            )
            yield f"event: progress\ndata: {first_payload}\n\n"

            # 3. 持续监听广播总线或轮询 DB 终态（上限 360s 覆盖长耗时大模型核验，每 15s 发送 keep-alive 注释帧）
            ticks = 0
            max_ticks = 720
            while ticks < max_ticks:
                try:
                    ev_name, ev_data = q.get(timeout=0.5)
                    data_str = json.dumps(ev_data, ensure_ascii=False)
                    yield f"event: {ev_name}\ndata: {data_str}\n\n"
                    if ev_name in ('done', 'error'):
                        return
                except queue.Empty:
                    latest = worker.broadcaster.latest(task_id)
                    if latest is not None and latest[0] in ('done', 'error'):
                        ev_name, ev_data = latest
                        yield f"event: {ev_name}\ndata: {json.dumps(ev_data, ensure_ascii=False)}\n\n"
                        return
                    ticks += 1
                    if ticks % 30 == 0:
                        yield ': keep-alive\n\n'
                    if ticks % 6 == 0 and task_id not in worker._in_flight:
                        check_sess = SessionLocal()
                        try:
                            cur = check_sess.query(BidCheckTask).filter_by(id=task_id).first()
                            if cur is None:
                                return
                            if cur.status == 'delivered':
                                payload = json.dumps(
                                    {'task_id': task_id, 'status': 'delivered', 'stats': cur.stats_json or {}},
                                    ensure_ascii=False,
                                )
                                yield f"event: done\ndata: {payload}\n\n"
                                return
                            if cur.status == 'failed':
                                payload = json.dumps(
                                    {'task_id': task_id, 'status': 'failed', 'error_msg': cur.error_msg or ''},
                                    ensure_ascii=False,
                                )
                                yield f"event: error\ndata: {payload}\n\n"
                                return
                            if cur.status == 'created':
                                return
                        finally:
                            check_sess.close()
        finally:
            worker.broadcaster.unsubscribe(task_id, q)

    return StreamingResponse(
        _sse_gen(),
        media_type='text/event-stream',
        headers={
            'Cache-Control': 'no-cache',
            'Connection': 'keep-alive',
            'X-Accel-Buffering': 'no',
        },
    )


@router.get('/{task_id}/findings', response_model=FindingListOut)
def list_task_findings(
    task_id: int,
    source_module: Optional[str] = Query(default=None),
    severity: Optional[str] = Query(default=None),
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FindingListOut:
    """查询指定任务的检出风险明细列表。"""
    tenant_id = int(current_user.tenant_id)
    _get_tenant_task_or_404(db, task_id, tenant_id)

    q = db.query(BidFinding).filter_by(task_id=task_id)
    if source_module:
        q = q.filter_by(source_module=source_module.strip())
    if severity:
        q = q.filter_by(severity=severity.strip())
    rows = q.order_by(BidFinding.id.asc()).all()
    return FindingListOut(total=len(rows), items=[_finding_to_out(r) for r in rows])


@router.post('/{task_id}/findings/{finding_id}/feedback', response_model=BidFindingOut)
def update_finding_feedback(
    task_id: int,
    finding_id: int,
    body: FindingFeedbackRequest,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> BidFindingOut:
    """更新单条 finding 的采纳/驳回状态（pending / accepted / rejected）。"""
    tenant_id = int(current_user.tenant_id)
    _get_tenant_task_or_404(db, task_id, tenant_id)

    finding = db.query(BidFinding).filter_by(id=finding_id, task_id=task_id).first()
    if finding is None:
        raise HTTPException(
            status_code=404,
            detail={'code': 'FINDING_NOT_FOUND', 'message': '未找到指定的风险项'},
        )

    finding.feedback = body.feedback
    finding.feedback_note = body.feedback_note
    db.commit()
    db.refresh(finding)

    record_audit(
        db,
        action='finding_feedback',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"finding:{finding.id}",
        detail_json={'task_id': task_id, 'feedback': body.feedback},
    )
    return _finding_to_out(finding)


@router.post('/{task_id}/price-manual', response_model=PriceManualBackfillOut)
def backfill_manual_price(
    task_id: int,
    body: PriceManualBackfillRequest,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PriceManualBackfillOut:
    """NEED_MANUAL 报价表人工框选回填接口：写入 price_manual_json 并调用 PriceSandbox 复算落库。"""
    tenant_id = int(current_user.tenant_id)
    task = _get_tenant_task_or_404(db, task_id, tenant_id)

    items_dicts = [
        {
            'name': item.name,
            'qty': str(item.qty),
            'unit_price': str(item.unit_price),
            'total_price': str(item.total_price),
        }
        for item in body.items
    ]
    manual_payload = {
        'items': items_dicts,
        'table_total': str(body.table_total) if body.table_total is not None else None,
        'bid_total': str(body.bid_total) if body.bid_total is not None else None,
        'bid_total_upper': body.bid_total_upper,
        'price_cap': str(body.price_cap) if body.price_cap is not None else (task.stats_json or {}).get('price_cap'),
    }
    task.price_manual_json = manual_payload

    sandbox = PriceSandbox(
        items=items_dicts,
        table_total=manual_payload['table_total'],
        bid_total=manual_payload['bid_total'],
        bid_total_upper=manual_payload['bid_total_upper'],
        price_cap=manual_payload['price_cap'],
    )
    price_findings = sandbox.run()

    # 替换该任务原有的 F2 findings
    db.query(BidFinding).filter_by(task_id=task.id, source_module='F2').delete()
    inserted: list[BidFinding] = []
    for pf in price_findings:
        bf = BidFinding(
            task_id=task.id,
            source_module='F2',
            code=str(pf.get('code') or 'PRICE_ERROR'),
            severity=str(pf.get('severity') or 'error'),
            category='报价算术核验（人工回填）',
            clause_no='开标一览表/分项报价表',
            quote=str(pf.get('actual') or ''),
            quote_verified=True,
            message=str(pf.get('message') or ''),
            suggestion='请根据算术沙盒复算结果修正报价表数值或大写金额',
            consequence='veto',
            detail_json=pf,
        )
        db.add(bf)
        inserted.append(bf)

    stats = dict(task.stats_json or {})
    stats['price_status'] = 'OK'
    stats['bid_total'] = manual_payload['bid_total']
    task.stats_json = stats
    if task.status == 'need_manual':
        task.status = 'delivered'
        task.progress = 100
    db.commit()
    for bf in inserted:
        db.refresh(bf)

    record_audit(
        db,
        action='price_manual_backfill',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"task:{task.id}",
        detail_json={'items_count': len(items_dicts), 'findings_count': len(inserted)},
    )
    return PriceManualBackfillOut(
        task_id=task.id,
        status=task.status,
        price_findings_count=len(inserted),
        findings=[_finding_to_out(x) for x in inserted],
    )


@router.delete('/{task_id}', response_model=OkResponse)
def delete_check_task(
    task_id: int,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OkResponse:
    """删除本租户下的指定任务（运行中任务拒删 409，终态任务级联清理 findings / qa_sessions 与落盘文件）。"""
    tenant_id = int(current_user.tenant_id)
    task = _get_tenant_task_or_404(db, task_id, tenant_id)

    worker = get_worker()
    if task.status in ('extracting', 'checking', 'grading') or (
        task_id in worker._in_flight and not worker.is_cancel_requested(task_id)
    ):
        raise HTTPException(
            status_code=409,
            detail={'code': 'TASK_RUNNING', 'message': '运行中任务请先中断后再删除'},
        )

    worker.mark_deleted(task_id)
    worker.request_cancel(f"score:{task_id}")
    worker.broadcaster.clear(task_id)

    db.query(QaSession).filter_by(task_id=task_id).delete(synchronize_session=False)
    db.query(BidFinding).filter_by(task_id=task_id).delete(synchronize_session=False)
    db.delete(task)
    db.commit()

    # 清理上传目录及 OCR 伴生缓存文件
    task_upload_dir = (_UPLOADS_ROOT / str(tenant_id) / str(task_id)).resolve()
    if task_upload_dir.is_dir() and str(task_upload_dir).startswith(str(_UPLOADS_ROOT)):
        shutil.rmtree(task_upload_dir, ignore_errors=True)

    # 清理导出的偏离表、红线批注件、评分报告与交付压缩包产物
    for sub in ('deviation', 'redline', 'deliver', 'score'):
        out_dir = (PROJECT_ROOT / 'output' / sub).resolve()
        if out_dir.is_dir():
            for artifact in out_dir.glob(f"{task_id}_*"):
                try:
                    artifact.unlink(missing_ok=True)
                except OSError:
                    pass

    record_audit(
        db,
        action='delete_check_task',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"task:{task_id}",
    )
    return OkResponse(ok=True, message=f"任务 #{task_id} 已删除")


# ── E42 · 标书评分预估与提分建议端点 ─────────────────────────────────────────
_SCORE_OUTPUT_ROOT = (PROJECT_ROOT / 'output' / 'score').resolve()


def _to_score_estimate_out(task: BidCheckTask) -> ScoreEstimateOut:
    raw = getattr(task, 'score_estimate_json', None)
    upd = task.updated_at.isoformat() if task.updated_at else None
    if not isinstance(raw, dict) or not raw:
        return ScoreEstimateOut(
            task_id=task.id,
            status='not_started',
            progress=0,
            stage_detail='尚未发起标书评分预估',
            disclaimer=SCORE_DISCLAIMER_TEXT,
            updated_at=upd,
        )
    payload = dict(raw)
    payload['task_id'] = task.id
    payload['disclaimer'] = SCORE_DISCLAIMER_TEXT
    payload.setdefault('updated_at', upd)
    return ScoreEstimateOut(**payload)


@router.post('/{task_id}/score-estimate', response_model=ScoreEstimateOut)
def trigger_score_estimate(
    task_id: int,
    async_run: bool = Query(default=False),
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ScoreEstimateOut:
    """E42 §2.2.3：发起或重跑标书评分预估与提分诊断（支持 async_run 后台异步与同步模式）。"""
    ensure_bid_check_tasks_e42_columns(db.get_bind())
    tenant_id = int(current_user.tenant_id)
    user_id = current_user.get('id')
    task = _get_tenant_task_or_404(db, task_id, tenant_id)

    worker = get_worker()
    job_key = f"score:{task.id}"
    if task.status in ('extracting', 'checking', 'grading') or (
        task.id in worker._in_flight and not worker.is_cancel_requested(task.id)
    ):
        raise HTTPException(
            status_code=409,
            detail={'code': 'CHECK_TASK_RUNNING', 'message': '防废标体检流水线正在运行中，请等待体检完成后再评估得分'},
        )
    if job_key in worker._in_flight and not worker.is_cancel_requested(job_key):
        raise HTTPException(
            status_code=409,
            detail={'code': 'SCORE_ESTIMATE_RUNNING', 'message': '该任务正在执行标书评分预估，请勿重复提交'},
        )

    tender_abs = resolve_project_path(task.tender_path)
    bid_abs = resolve_project_path(task.bid_path)
    if not tender_abs.is_file() or not bid_abs.is_file():
        raise HTTPException(
            status_code=422,
            detail={'code': 'SOURCE_FILES_MISSING', 'message': '招标文件或投标文件原件不存在，无法执行评分预估'},
        )

    init_snap: dict[str, Any] = {
        'status': 'queued' if async_run else 'running',
        'progress': 5,
        'stage_detail': '评分预估已入队…' if async_run else '正在启动标书评分预估…',
        'error_msg': None,
        'disclaimer': SCORE_DISCLAIMER_TEXT,
    }
    task.score_estimate_json = init_snap
    task.updated_at = _utc_now()
    db.commit()

    target_task_id = int(task.id)
    sync_error_box: list[Exception] = []

    def _run_score_job(cancel_ev) -> None:
        sess: Session = worker.session_factory()
        last_pct = 5
        try:
            t_row = sess.query(BidCheckTask).filter_by(id=target_task_id).first()
            if t_row is None:
                return
            t_row.score_estimate_json = {
                **dict(t_row.score_estimate_json or {}),
                'status': 'running',
                'progress': 10,
                'stage_detail': '正在加载体检风险结果与招标评分细则…',
                'error_msg': None,
                'disclaimer': SCORE_DISCLAIMER_TEXT,
            }
            t_row.updated_at = _utc_now()
            sess.commit()

            all_findings = (
                sess.query(BidFinding)
                .filter(BidFinding.task_id == target_task_id, BidFinding.feedback != 'rejected')
                .order_by(BidFinding.id.asc())
                .all()
            )
            f2_rows = [f for f in all_findings if f.source_module == 'F2']
            f3_rows = [f for f in all_findings if f.source_module == 'F3']
            f4_rows = [f for f in all_findings if f.source_module == 'F4']
            blind_rows = [
                f for f in all_findings
                if f.source_module == 'BLIND_BID' or str(f.code or '').startswith('BLIND_BID_')
            ]
            stats_snap = dict(t_row.stats_json or {})
            f2_res_snap: Optional[dict[str, Any]] = None
            if f2_rows or stats_snap.get('price_status'):
                f2_res_snap = {
                    'status': stats_snap.get('price_status', 'OK'),
                    'findings': [
                        {
                            'code': f.code,
                            'severity': f.severity,
                            'message': f.message,
                        }
                        for f in f2_rows
                    ],
                }

            llm_client, _ = call_resolve_effective_llm_client(
                resolve_effective_llm_client,
                sess,
                user_id,
                tenant_id=tenant_id,
                module='check',
                target_id=f"task:{target_task_id}",
            )

            def _on_prog(pct: int, detail: str) -> None:
                nonlocal last_pct
                worker.check_cancelled(job_key, cancel_ev)
                if pct - last_pct < 8:
                    return
                last_pct = pct
                try:
                    cur = sess.query(BidCheckTask).filter_by(id=target_task_id).first()
                    if cur is not None:
                        cur.score_estimate_json = {
                            **dict(cur.score_estimate_json or {}),
                            'status': 'running',
                            'progress': min(96, max(10, int(pct))),
                            'stage_detail': str(detail)[:240],
                            'disclaimer': SCORE_DISCLAIMER_TEXT,
                        }
                        cur.updated_at = _utc_now()
                        sess.commit()
                except Exception:
                    sess.rollback()

            result_dict = estimate_bid_score(
                tender_abs,
                bid_abs,
                f2_res=f2_res_snap,
                f3_findings=f3_rows,
                f4_findings=f4_rows,
                blind_bid_findings=blind_rows,
                client=llm_client,
                progress_cb=_on_prog,
                cancel_check=lambda: worker.check_cancelled(job_key, cancel_ev),
            )
            worker.check_cancelled(job_key, cancel_ev)
            now_utc = _utc_now()
            result_dict['updated_at'] = now_utc.isoformat()

            t_row = sess.query(BidCheckTask).filter_by(id=target_task_id).first()
            if t_row is None:
                return
            t_row.score_estimate_json = result_dict
            t_row.updated_at = now_utc
            sess.commit()

            record_audit(
                sess,
                action='score_estimate',
                tenant_id=tenant_id,
                user_id=user_id,
                target=f"task:{target_task_id}",
                detail_json={
                    'assessed_estimated_score': result_dict.get('assessed_estimated_score'),
                    'assessed_max_score': result_dict.get('assessed_max_score'),
                    'price_pending_max_score': result_dict.get('price_pending_max_score'),
                    'veto_count': len(result_dict.get('veto_alerts') or []),
                    'llm_status': result_dict.get('llm_status'),
                },
            )
        except PipelineCancelled:
            sess.rollback()
            t_row = sess.query(BidCheckTask).filter_by(id=target_task_id).first()
            if t_row is not None:
                t_row.score_estimate_json = {
                    **dict(t_row.score_estimate_json or {}),
                    'status': 'failed',
                    'stage_detail': '用户中断',
                    'error_msg': '用户中断评分预估',
                    'disclaimer': SCORE_DISCLAIMER_TEXT,
                }
                t_row.updated_at = _utc_now()
                sess.commit()
        except Exception as exc:
            sess.rollback()
            t_row = sess.query(BidCheckTask).filter_by(id=target_task_id).first()
            if t_row is not None:
                t_row.score_estimate_json = {
                    **dict(t_row.score_estimate_json or {}),
                    'status': 'failed',
                    'stage_detail': '评分预估执行异常',
                    'error_msg': str(exc)[:300],
                    'disclaimer': SCORE_DISCLAIMER_TEXT,
                }
                t_row.updated_at = _utc_now()
                sess.commit()
            if not async_run:
                sync_error_box.append(exc)
        finally:
            sess.close()

    worker.submit_background_job(job_key, _run_score_job, sync=(not async_run))
    if not async_run and sync_error_box:
        raise HTTPException(
            status_code=500,
            detail={'code': 'SCORE_ESTIMATE_FAILED', 'message': f"标书评分预估失败：{sync_error_box[0]}"},
        )

    db.expire_all()
    fresh_task = _get_tenant_task_or_404(db, target_task_id, tenant_id)
    return _to_score_estimate_out(fresh_task)


@router.get('/{task_id}/score-estimate', response_model=ScoreEstimateOut)
def get_score_estimate(
    task_id: int,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ScoreEstimateOut:
    """E42 §2.2.3：获取标书评分预估快照（对重启遗留的 queued/running 状态执行自动懒恢复）。"""
    ensure_bid_check_tasks_e42_columns(db.get_bind())
    tenant_id = int(current_user.tenant_id)
    task = _get_tenant_task_or_404(db, task_id, tenant_id)

    worker = get_worker()
    job_key = f"score:{task.id}"
    raw = getattr(task, 'score_estimate_json', None)
    if (
        isinstance(raw, dict)
        and raw.get('status') in ('queued', 'running')
        and job_key not in worker._in_flight
    ):
        recovered = dict(raw)
        recovered['status'] = 'failed'
        recovered['stage_detail'] = '服务重启中断'
        recovered['error_msg'] = '服务重启中断评分预估，请重新发起'
        recovered['disclaimer'] = SCORE_DISCLAIMER_TEXT
        task.score_estimate_json = recovered
        task.updated_at = _utc_now()
        db.commit()

    return _to_score_estimate_out(task)


@router.get('/{task_id}/score-estimate/export')
def export_score_estimate_report(
    task_id: int,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FileResponse:
    """E42 §2.2.3：生成并下载《标书预估得分与提分诊断报告.docx》（含强标注免责声明）。"""
    ensure_bid_check_tasks_e42_columns(db.get_bind())
    tenant_id = int(current_user.tenant_id)
    task = _get_tenant_task_or_404(db, task_id, tenant_id)

    raw = getattr(task, 'score_estimate_json', None)
    if not isinstance(raw, dict) or raw.get('status') != 'completed':
        raise HTTPException(
            status_code=404,
            detail={'code': 'SCORE_ESTIMATE_NOT_FOUND', 'message': '尚未完成标书评分预估，请先发起评分预估后再导出诊断报告'},
        )

    _SCORE_OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    out_file = (_SCORE_OUTPUT_ROOT / f"{task.id}_标书预估得分与提分诊断报告.docx").resolve()
    if not out_file.is_relative_to(_SCORE_OUTPUT_ROOT):
        raise HTTPException(status_code=422, detail={'code': 'PATH_TRAVERSAL', 'message': '非法输出路径'})

    export_score_estimate_docx(raw, out_file, task_title=task.title)
    record_audit(
        db,
        action='export_score_estimate',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"task:{task.id}",
        detail_json={
            'assessed_estimated_score': raw.get('assessed_estimated_score'),
            'assessed_max_score': raw.get('assessed_max_score'),
        },
    )
    safe_title = re.sub(r'[\\/:*?"<>|]+', '_', task.title or f"task_{task.id}")[:60]
    return FileResponse(
        path=str(out_file),
        media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        filename=f"{safe_title}_标书预估得分与提分诊断报告.docx",
    )
