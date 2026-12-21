# -*- coding: utf-8 -*-
"""E37 + E38 · 第 13 组路由：/api/composer（写作 Skills 管理/GitHub·Gitee·本地导入 + 异步/AI 动态编制 + 取消/下载/清理）。"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import threading
from typing import Any, Optional
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from urllib.parse import quote as url_quote
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from backend.auth import AuthUser, get_current_user, record_audit, require_admin
from backend.database import PROJECT_ROOT, get_db
from backend.models import (
    BidCheckTask,
    BidComposeDraft,
    BidFinding,
    BidRuleConfig,
    CompanyCertificate,
    ComposerSkill,
    Tenant,
)
from backend.schemas import (
    BizLineIndicatorOverviewOut,
    ComposerSkillListOut,
    ComposerSkillOut,
    ComposerSkillUpsertRequest,
    ComposerTemplateListOut,
    ComposerTemplateOut,
    ComposerTemplateUpdateRequest,
    ComposerDraftMediaSelectionsRequest,
    ComposeDraftDetailOut,
    ComposeDraftListOut,
    ComposeDraftSummaryOut,
    DocLayoutSpecSchema,
    FormatAuditReportOut,
    FormatExtractSpecOut,
    FormatJobListOut,
    FormatJobOut,
    FormatPresetListOut,
    FormatPresetOut,
    FormatSampleStyleOut,
    IndicatorApproveRequest,
    IndicatorEntryUpsertOut,
    IndicatorEntryUpsertRequest,
    IndicatorLineCreateRequest,
    IndicatorLineDetailOut,
    IndicatorLineListOut,
    IndicatorMediaAssetOut,
    OkResponse,
    SkillImportPreviewOut,
    SkillImportUrlRequest,
    SkillLayoutSpecSchema,
)
from backend.utils.uploads import read_upload_bytes_limited, stream_upload_to_path
from backend.worker import (
    PipelineCancelled,
    get_worker,
    call_resolve_effective_llm_client,
    resolve_effective_llm_client,
    resolve_project_path,
)
from core.bid_composer import (
    LocalKnowledgeSnippetProvider,
    _normalize_blind_rules,
    _normalize_custom_words,
    build_sample_company_template_docx,
    compose_bid_blueprint,
    export_composed_bid_docx,
    inspect_docx_template,
)
from core.composer_skills import (
    BUILTIN_WRITING_SKILLS,
    SkillImportError,
    import_skill_from_git_url,
    normalize_layout_spec,
    parse_skill_markdown_or_json,
)
from core.doc_formatter import (
    CN_FONT_SIZE_PT_MAP,
    FORMAT_PRESETS,
    extract_docx_style_profile,
    extract_tender_layout_spec,
    normalize_doc_layout_spec,
    reformat_docx_document,
)
from core.indicator_library import (
    CompositeKnowledgeSnippetProvider,
    IndicatorLibraryProvider,
    MAX_INDICATOR_MEDIA_BYTES,
    approve_indicator_line,
    attach_indicator_media,
    create_indicator_line,
    delete_indicator_entry,
    delete_indicator_media,
    get_biz_line_indicator_overview,
    list_indicator_lines,
    list_indicator_media_for_tenant,
    normalize_skill_biz_line,
    purge_indicator_entry_media,
    resolve_indicator_media_file,
    upsert_indicator_entry,
)

router = APIRouter(prefix='/api/composer', tags=['composer'])

_ALLOWED_EXTS = {'.docx', '.pdf', '.txt'}
_ALLOWED_SKILL_EXTS = {'.md', '.markdown', '.txt', '.json'}
_MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # 100MB
_MAX_SKILL_BYTES = 256 * 1024          # 256KB
_MAX_TEMPLATE_BYTES = 50 * 1024 * 1024 # 50MB
_COMPOSER_UPLOADS_ROOT = (PROJECT_ROOT / 'data' / 'uploads' / 'composer').resolve()
_COMPOSER_TEMPLATES_ROOT = (PROJECT_ROOT / 'data' / 'composer_templates').resolve()
_COMPOSER_FORMAT_ROOT = (PROJECT_ROOT / 'data' / 'composer_formats').resolve()
_COMPOSER_OUTPUT_ROOT = (PROJECT_ROOT / 'output' / 'composer').resolve()
_FORMAT_JOB_MAX_AGE_SECONDS = 24 * 3600
_FORMAT_JOB_ID_RE = re.compile(r'^fmt_[0-9a-f]{12,24}$')
_DOCX_MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
_INDICATOR_MEDIA_MIMES: dict[str, str] = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
    '.bmp': 'image/bmp',
}
_TEMPLATE_MANIFEST_LOCK = threading.Lock()
_SAFE_STEM_RE = re.compile(r'[^0-9A-Za-z\u4e00-\u9fff_-]+')


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _validate_and_read_upload(upload: UploadFile, role_label: str) -> tuple[str, str, bytes]:
    orig_name = Path(upload.filename or f"{role_label}.docx").name
    ext = Path(orig_name).suffix.lower()
    if ext not in _ALLOWED_EXTS:
        raise HTTPException(
            status_code=422,
            detail={
                'code': 'UNSUPPORTED_FILE_TYPE',
                'message': f"不支持的文件格式 {ext}（{orig_name}），仅支持 .docx/.pdf/.txt",
            },
        )
    content = read_upload_bytes_limited(
        upload,
        max_bytes=_MAX_UPLOAD_BYTES,
        empty_message=f"上传的文件 {orig_name} 内容为空",
        too_large_message=f"文件 {orig_name} 超过 100MB 上限",
    )
    return orig_name, ext, content


def ensure_builtin_composer_skills(db: Session, tenant_id: int) -> list[ComposerSkill]:
    """为租户幂等初始化/补种内置投标写作 Skills（支持存量老库自动补齐 E41 业务线新预设）。"""
    existing = (
        db.query(ComposerSkill)
        .filter_by(tenant_id=tenant_id)
        .order_by(ComposerSkill.is_default.desc(), ComposerSkill.id.asc())
        .all()
    )
    by_name = {str(r.name): r for r in existing}
    has_any_default = any(bool(r.is_default) for r in existing)
    dirty = False

    for item in BUILTIN_WRITING_SKILLS:
        item_name = str(item['name'])
        item_biz = normalize_skill_biz_line(item.get('biz_line'))
        existing_row = by_name.get(item_name)
        if existing_row is not None:
            if bool(existing_row.is_builtin) and normalize_skill_biz_line(getattr(existing_row, 'biz_line', 'general')) != item_biz:
                existing_row.biz_line = item_biz
                dirty = True
            continue
        row = ComposerSkill(
            tenant_id=tenant_id,
            user_id=None,
            name=item_name,
            description=item['description'],
            biz_line=item_biz,
            source_type=item['source_type'],
            source_url=None,
            writing_instructions=item['writing_instructions'],
            layout_spec_json=normalize_layout_spec(item['layout_spec']),
            is_builtin=bool(item.get('is_builtin', True)),
            is_default=(bool(item.get('is_default', False)) and not has_any_default),
        )
        db.add(row)
        dirty = True

    if dirty:
        db.commit()
    return (
        db.query(ComposerSkill)
        .filter_by(tenant_id=tenant_id)
        .order_by(ComposerSkill.is_default.desc(), ComposerSkill.id.asc())
        .all()
    )


def _skill_to_out(row: ComposerSkill) -> ComposerSkillOut:
    layout = normalize_layout_spec(row.layout_spec_json or {})
    biz_line = normalize_skill_biz_line(getattr(row, 'biz_line', 'general'))
    return ComposerSkillOut(
        id=row.id,
        tenant_id=row.tenant_id,
        user_id=row.user_id,
        name=row.name,
        description=row.description or '',
        biz_line=biz_line,  # type: ignore[arg-type]
        source_type=row.source_type or 'custom',
        source_url=row.source_url,
        writing_instructions=row.writing_instructions or '',
        layout_spec=SkillLayoutSpecSchema(**layout),
        is_builtin=bool(row.is_builtin),
        is_default=bool(row.is_default),
        created_at=row.created_at.isoformat() if row.created_at else None,
    )


def _get_tenant_skill_or_404(db: Session, skill_id: int, tenant_id: int) -> ComposerSkill:
    row = db.query(ComposerSkill).filter_by(id=skill_id, tenant_id=tenant_id).first()
    if row is None:
        raise HTTPException(
            status_code=404,
            detail={'code': 'SKILL_NOT_FOUND', 'message': '写作 Skill 不存在或无权访问'},
        )
    return row


def _get_tenant_draft_or_404(db: Session, draft_id: int, tenant_id: int) -> BidComposeDraft:
    row = (
        db.query(BidComposeDraft)
        .filter_by(id=draft_id, tenant_id=tenant_id)
        .first()
    )
    if row is None:
        raise HTTPException(
            status_code=404,
            detail={'code': 'COMPOSER_DRAFT_NOT_FOUND', 'message': '标书编制草稿不存在或无权访问'},
        )
    return row


def _to_summary_out(row: BidComposeDraft) -> ComposeDraftSummaryOut:
    bp = row.blueprint_json or {}
    stats = row.stats_json or bp.get('stats') or {}
    mode = row.compose_mode if row.compose_mode in ('skeleton_v1', 'knowledge_draft_v2') else 'skeleton_v1'
    scope_raw = str(bp.get('compose_scope') or stats.get('compose_scope') or 'full')
    compose_scope = 'section' if scope_raw == 'section' else 'full'
    return ComposeDraftSummaryOut(
        id=row.id,
        tenant_id=row.tenant_id,
        user_id=row.user_id,
        skill_id=row.skill_id,
        skill_name=str(stats.get('skill_name') or bp.get('skill_name') or ''),
        template_id=(stats.get('template_id') or bp.get('template_id')),
        template_name=(stats.get('template_name') or bp.get('template_name')),
        template_mode=(stats.get('template_mode') or bp.get('template_mode')),
        biz_line=normalize_skill_biz_line(stats.get('biz_line') or 'general'),
        use_indicator_library=bool(stats.get('use_indicator_library', False)),
        blind_bid_mode=bool(bp.get('blind_bid_mode') or stats.get('blind_bid_applied', False)),
        compose_scope=compose_scope,  # type: ignore[arg-type]
        target_section_topic=(bp.get('target_section_topic') or stats.get('target_section_topic')),
        density_preset=str(bp.get('density_preset') or stats.get('density_preset') or 'standard'),
        table_density=str(bp.get('table_density') or stats.get('table_density') or 'rich'),
        bid_role=('main' if str(bp.get('bid_role') or stats.get('bid_role') or 'backup').strip().lower() == 'main' else 'backup'),
        title=row.title,
        status=str(row.status or 'completed'),
        progress=int(row.progress if row.progress is not None else 100),
        stage_detail=str(row.stage_detail or ''),
        error_msg=row.error_msg,
        tender_filename=row.tender_filename,
        compose_mode=mode,  # type: ignore[arg-type]
        project_name=str(bp.get('project_name') or row.title or ''),
        project_code=str(bp.get('project_code') or ''),
        open_date=bp.get('open_date'),
        price_cap=bp.get('price_cap'),
        manual_item_count=int(stats.get('manual_item_count') or len(bp.get('manual_checklist') or [])),
        scoring_fill_mode=str(stats.get('scoring_fill_mode') or 'outline_stub'),
        ai_status=str(stats.get('ai_status') or bp.get('ai_status') or 'skipped'),
        stats=stats,
        download_url=f"/api/composer/drafts/{row.id}/download",
        created_at=row.created_at.isoformat() if row.created_at else None,
    )


def _to_detail_out(row: BidComposeDraft) -> ComposeDraftDetailOut:
    summary = _to_summary_out(row)
    return ComposeDraftDetailOut(
        **summary.model_dump(),
        blueprint=row.blueprint_json or {},
    )


# ── E41 + E45 企业指标与业务线评分库管理端点 ──────────────────────────────

@router.get('/indicators', response_model=BizLineIndicatorOverviewOut)
def get_composer_indicators_overview(
    biz_line: str = 'general',
    current_user: AuthUser = Depends(get_current_user),
) -> BizLineIndicatorOverviewOut:
    """E41 + E45 + E52：按业务线（general/security/maas 或自定义业务线）预览常见/专精指标标准应答与当前租户图文绑定信息。"""
    overview = get_biz_line_indicator_overview(
        biz_line,
        tenant_id=int(current_user.tenant_id),
    )
    return BizLineIndicatorOverviewOut(**overview)


@router.get('/indicators/lines', response_model=IndicatorLineListOut)
def get_indicator_lines_api(
    current_user: AuthUser = Depends(get_current_user),
) -> IndicatorLineListOut:
    """E45 + E52：列出全部业务线指标库文件（common / security / maas 及自定义业务线）、终审状态、待确认槽位数及当前租户配图列表。"""
    items = list_indicator_lines(tenant_id=int(current_user.tenant_id))
    return IndicatorLineListOut(
        total=len(items),
        items=[IndicatorLineDetailOut(**it) for it in items],
    )


@router.post('/indicators/lines', response_model=IndicatorLineDetailOut)
def create_indicator_line_api(
    body: IndicatorLineCreateRequest,
    current_user: AuthUser = Depends(require_admin),
    db: Session = Depends(get_db),
) -> IndicatorLineDetailOut:
    """E45：新增自定义业务线指标库文件（仅 admin）。"""
    try:
        created = create_indicator_line(
            line=body.line,
            display_name=body.display_name,
            description=body.description,
            line_scoring_summary=[item.model_dump() for item in (body.line_scoring_summary or [])],
        )
    except FileExistsError as exc:
        raise HTTPException(
            status_code=409,
            detail={'code': 'INDICATOR_LINE_EXISTS', 'message': str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_INDICATOR_LINE', 'message': str(exc)},
        ) from exc

    record_audit(
        db,
        action='indicator_line_create',
        tenant_id=int(current_user.tenant_id),
        user_id=current_user.get('id'),
        target=f"indicator_line:{created['line']}",
        detail_json={'line': created['line'], 'display_name': created['display_name']},
    )
    return IndicatorLineDetailOut(**created)


@router.post('/indicators/entries', response_model=IndicatorEntryUpsertOut)
def create_indicator_entry_api(
    body: IndicatorEntryUpsertRequest,
    current_user: AuthUser = Depends(require_admin),
    db: Session = Depends(get_db),
) -> IndicatorEntryUpsertOut:
    """E45：向指定业务线新增指标条目（强制经过 _BID_MONEY_RE 金额防造假锁，仅 admin）。"""
    try:
        res = upsert_indicator_entry(
            line=body.line,
            entry_payload=body.model_dump(),
            indicator_id=body.indicator_id,
        )
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail={'code': 'INDICATOR_LINE_NOT_FOUND', 'message': str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_INDICATOR_ENTRY', 'message': str(exc)},
        ) from exc

    entry_obj = res['entry']
    media_map = list_indicator_media_for_tenant(
        int(current_user.tenant_id),
        line=str(res.get('line') or body.line),
        indicator_id=str(entry_obj.get('indicator_id') or ''),
    )
    entry_obj['media_assets'] = list(
        media_map.get((str(res.get('line') or body.line), str(entry_obj.get('indicator_id') or '')), [])
    )
    record_audit(
        db,
        action='indicator_entry_create',
        tenant_id=int(current_user.tenant_id),
        user_id=current_user.get('id'),
        target=f"indicator:{body.line}:{entry_obj['indicator_id']}",
        detail_json={
            'line': body.line,
            'indicator_id': entry_obj['indicator_id'],
            'indicator_name': entry_obj['indicator_name'],
            'money_sanitized': bool(res.get('money_sanitized')),
            'review_status': res.get('review_status'),
        },
    )
    return IndicatorEntryUpsertOut(**res)


@router.put('/indicators/entries/{indicator_id}', response_model=IndicatorEntryUpsertOut)
def update_indicator_entry_api(
    indicator_id: str,
    body: IndicatorEntryUpsertRequest,
    current_user: AuthUser = Depends(require_admin),
    db: Session = Depends(get_db),
) -> IndicatorEntryUpsertOut:
    """E45：在线编辑指定业务线指标条目（强制经过 _BID_MONEY_RE 金额防造假锁，仅 admin）。"""
    try:
        res = upsert_indicator_entry(
            line=body.line,
            entry_payload=body.model_dump(),
            indicator_id=indicator_id,
        )
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail={'code': 'INDICATOR_LINE_NOT_FOUND', 'message': str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_INDICATOR_ENTRY', 'message': str(exc)},
        ) from exc

    entry_obj = res['entry']
    media_map = list_indicator_media_for_tenant(
        int(current_user.tenant_id),
        line=str(res.get('line') or body.line),
        indicator_id=str(entry_obj.get('indicator_id') or ''),
    )
    entry_obj['media_assets'] = list(
        media_map.get((str(res.get('line') or body.line), str(entry_obj.get('indicator_id') or '')), [])
    )
    record_audit(
        db,
        action='indicator_entry_update',
        tenant_id=int(current_user.tenant_id),
        user_id=current_user.get('id'),
        target=f"indicator:{body.line}:{entry_obj['indicator_id']}",
        detail_json={
            'line': body.line,
            'indicator_id': entry_obj['indicator_id'],
            'indicator_name': entry_obj['indicator_name'],
            'money_sanitized': bool(res.get('money_sanitized')),
            'review_status': res.get('review_status'),
        },
    )
    return IndicatorEntryUpsertOut(**res)


@router.delete('/indicators/entries/{indicator_id}', response_model=OkResponse)
def delete_indicator_entry_api(
    indicator_id: str,
    line: str = 'common',
    current_user: AuthUser = Depends(require_admin),
    db: Session = Depends(get_db),
) -> OkResponse:
    """E45 + E52：从指定业务线删除指标条目（仅 admin），并跨全部租户清理该条目对应的孤儿截图。"""
    try:
        delete_indicator_entry(line=line, indicator_id=indicator_id)
    except (FileNotFoundError, KeyError) as exc:
        raise HTTPException(
            status_code=404,
            detail={'code': 'INDICATOR_NOT_FOUND', 'message': str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_INDICATOR_LINE', 'message': str(exc)},
        ) from exc

    purged_media = purge_indicator_entry_media(
        line=line,
        indicator_id=indicator_id,
        tenant_id=None,
    )
    record_audit(
        db,
        action='indicator_entry_delete',
        tenant_id=int(current_user.tenant_id),
        user_id=current_user.get('id'),
        target=f"indicator:{line}:{indicator_id}",
        detail_json={
            'line': line,
            'indicator_id': indicator_id,
            'purged_media_count': purged_media,
        },
    )
    return OkResponse(ok=True, message=f"指标条目 {indicator_id} 已从 {line} 业务线删除")


def _parse_indicator_media_tags(raw: Optional[str]) -> Optional[list[str] | str]:
    if raw is None or not str(raw).strip():
        return None
    txt = str(raw).strip()
    if txt.startswith('['):
        try:
            parsed = json.loads(txt)
            if isinstance(parsed, list):
                return [str(x) for x in parsed if x is not None]
        except Exception:
            pass
    return txt


@router.post('/indicators/entries/{indicator_id}/media', response_model=IndicatorMediaAssetOut)
def upload_indicator_entry_media_api(
    indicator_id: str,
    file: UploadFile = File(...),
    line: str = Form(default='common'),
    caption: str = Form(default=''),
    feature_tags: Optional[str] = Form(default=None),
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> IndicatorMediaAssetOut:
    """E52：部门业务人员为指定指标条目上传/绑定功能系统截图（严格 tenant_id 隔离 + 魔数检验 + _BID_MONEY_RE 锁）。"""
    tenant_id = int(current_user.tenant_id)
    raw_bytes = read_upload_bytes_limited(
        file,
        max_bytes=MAX_INDICATOR_MEDIA_BYTES,
        empty_message='上传的指标配图文件为空',
        too_large_message='单张指标配图文件不能超过 20MB',
    )
    parsed_tags = _parse_indicator_media_tags(feature_tags)
    try:
        asset = attach_indicator_media(
            tenant_id,
            line,
            indicator_id,
            file.filename or 'screenshot.png',
            raw_bytes,
            caption=caption,
            feature_tags=parsed_tags,
        )
    except (FileNotFoundError, KeyError) as exc:
        raise HTTPException(
            status_code=404,
            detail={'code': 'INDICATOR_NOT_FOUND', 'message': str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_INDICATOR_MEDIA', 'message': str(exc)},
        ) from exc

    record_audit(
        db,
        action='indicator_media_upload',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"indicator_media:{asset['line']}:{indicator_id}:{asset['asset_id']}",
        detail_json={
            'line': asset['line'],
            'indicator_id': indicator_id,
            'asset_id': asset['asset_id'],
            'filename': asset['filename'],
            'size_bytes': asset['size_bytes'],
        },
    )
    return IndicatorMediaAssetOut(**asset)


@router.delete('/indicators/entries/{indicator_id}/media/{asset_id}', response_model=OkResponse)
def delete_indicator_entry_media_api(
    indicator_id: str,
    asset_id: str,
    line: str = 'common',
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OkResponse:
    """E52：删除当前租户为指定指标条目绑定的单张功能截图。"""
    tenant_id = int(current_user.tenant_id)
    try:
        delete_indicator_media(tenant_id, line, indicator_id, asset_id)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail={'code': 'INDICATOR_MEDIA_NOT_FOUND', 'message': str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_INDICATOR_MEDIA', 'message': str(exc)},
        ) from exc

    record_audit(
        db,
        action='indicator_media_delete',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"indicator_media:{line}:{indicator_id}:{asset_id}",
        detail_json={'line': line, 'indicator_id': indicator_id, 'asset_id': asset_id},
    )
    return OkResponse(ok=True, message='指标配图已解绑删除')


@router.get('/indicators/media/{line}/{indicator_id}/{asset_id}')
def get_indicator_media_file_api(
    line: str,
    indicator_id: str,
    asset_id: str,
    current_user: AuthUser = Depends(get_current_user),
):
    """E52：受租户鉴权与路径穿越防护保护的指标截图原件读取接口。"""
    tenant_id = int(current_user.tenant_id)
    try:
        img_path = resolve_indicator_media_file(tenant_id, line, indicator_id, asset_id)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail={'code': 'INDICATOR_MEDIA_NOT_FOUND', 'message': str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_INDICATOR_MEDIA', 'message': str(exc)},
        ) from exc

    mime = _INDICATOR_MEDIA_MIMES.get(img_path.suffix.lower(), 'application/octet-stream')
    return FileResponse(
        str(img_path),
        media_type=mime,
        headers={'X-Content-Type-Options': 'nosniff'},
    )


@router.post('/indicators/approve', response_model=IndicatorLineDetailOut)
def approve_indicator_line_api(
    body: IndicatorApproveRequest,
    current_user: AuthUser = Depends(require_admin),
    db: Session = Depends(get_db),
) -> IndicatorLineDetailOut:
    """E45：将指定业务线指标库正式签批为 approved（人工终审通过，仅 admin）。"""
    reviewer_name = str(current_user.get('username') or current_user.get('display_name') or 'admin')
    try:
        detail = approve_indicator_line(
            line=body.line,
            reviewed_by=reviewer_name,
            review_note=body.review_note,
        )
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail={'code': 'INDICATOR_LINE_NOT_FOUND', 'message': str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_INDICATOR_LINE', 'message': str(exc)},
        ) from exc

    record_audit(
        db,
        action='approve_indicator_library',
        tenant_id=int(current_user.tenant_id),
        user_id=current_user.get('id'),
        target=f"indicator_line:{detail['line']}",
        detail_json={
            'line': detail['line'],
            'review_status': detail['review_status'],
            'reviewed_by': detail['reviewed_by'],
            'reviewed_at': detail['reviewed_at'],
            'content_hash': detail['content_hash'],
            'pending_slot_count': detail['pending_slot_count'],
        },
    )
    return IndicatorLineDetailOut(**detail)


@router.get('/skills', response_model=ComposerSkillListOut)
def list_composer_skills(
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ComposerSkillListOut:
    rows = ensure_builtin_composer_skills(db, int(current_user.tenant_id))
    return ComposerSkillListOut(
        total=len(rows),
        items=[_skill_to_out(r) for r in rows],
    )


@router.post('/skills', response_model=ComposerSkillOut)
def create_composer_skill(
    body: ComposerSkillUpsertRequest,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ComposerSkillOut:
    tenant_id = int(current_user.tenant_id)
    ensure_builtin_composer_skills(db, tenant_id)
    if body.is_default:
        db.query(ComposerSkill).filter_by(tenant_id=tenant_id).update({'is_default': False})
    row = ComposerSkill(
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        name=body.name.strip()[:120],
        description=(body.description or '').strip()[:500],
        biz_line=normalize_skill_biz_line(body.biz_line),
        source_type='custom',
        writing_instructions=body.writing_instructions.strip()[:16_000],
        layout_spec_json=normalize_layout_spec(body.layout_spec),
        is_builtin=False,
        is_default=bool(body.is_default),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    record_audit(
        db,
        action='composer_skill_create',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"skill:{row.id}",
        detail_json={'name': row.name, 'biz_line': row.biz_line},
    )
    return _skill_to_out(row)


@router.put('/skills/{skill_id}', response_model=ComposerSkillOut)
def update_composer_skill(
    skill_id: int,
    body: ComposerSkillUpsertRequest,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ComposerSkillOut:
    tenant_id = int(current_user.tenant_id)
    row = _get_tenant_skill_or_404(db, skill_id, tenant_id)
    if body.is_default:
        db.query(ComposerSkill).filter_by(tenant_id=tenant_id).update({'is_default': False})
    row.name = body.name.strip()[:120]
    row.description = (body.description or '').strip()[:500]
    row.biz_line = normalize_skill_biz_line(body.biz_line)
    row.writing_instructions = body.writing_instructions.strip()[:16_000]
    row.layout_spec_json = normalize_layout_spec(body.layout_spec)
    row.is_default = bool(body.is_default)
    row.updated_at = _utc_now()
    db.commit()
    db.refresh(row)
    record_audit(
        db,
        action='composer_skill_update',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"skill:{row.id}",
        detail_json={'name': row.name, 'biz_line': row.biz_line},
    )
    return _skill_to_out(row)


@router.delete('/skills/{skill_id}', response_model=OkResponse)
def delete_composer_skill(
    skill_id: int,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OkResponse:
    tenant_id = int(current_user.tenant_id)
    row = _get_tenant_skill_or_404(db, skill_id, tenant_id)
    total = db.query(ComposerSkill).filter_by(tenant_id=tenant_id).count()
    if total <= 1:
        raise HTTPException(
            status_code=409,
            detail={'code': 'LAST_SKILL_PROTECTED', 'message': '至少需保留 1 个可用写作 Skill'},
        )
    was_default = bool(row.is_default)
    db.delete(row)
    db.flush()
    if was_default:
        first_left = db.query(ComposerSkill).filter_by(tenant_id=tenant_id).order_by(ComposerSkill.id.asc()).first()
        if first_left is not None:
            first_left.is_default = True
    db.commit()
    record_audit(
        db,
        action='composer_skill_delete',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"skill:{skill_id}",
    )
    return OkResponse(ok=True, message='写作 Skill 已删除')


@router.post('/skills/preview-url', response_model=SkillImportPreviewOut)
def preview_skill_from_url(
    body: SkillImportUrlRequest,
    _current_user: AuthUser = Depends(get_current_user),
) -> SkillImportPreviewOut:
    """从 GitHub / Gitee 拉取并预览纯文本 Skill（含离线优雅降级提示）。"""
    try:
        parsed = import_skill_from_git_url(
            body.url_or_repo,
            allow_gitee_fallback=body.allow_gitee_fallback,
        )
    except SkillImportError as exc:
        raise HTTPException(
            status_code=422,
            detail={'code': exc.code, 'message': exc.message, **exc.detail},
        ) from exc
    return SkillImportPreviewOut(
        name=parsed['name'],
        description=parsed['description'],
        biz_line=normalize_skill_biz_line(parsed.get('biz_line')),  # type: ignore[arg-type]
        source_type=parsed['source_type'],
        source_url=parsed.get('source_url'),
        writing_instructions=parsed['writing_instructions'],
        layout_spec=SkillLayoutSpecSchema(**parsed['layout_spec']),
        fetched_from_provider=parsed.get('fetched_from_provider', ''),
        used_fallback=bool(parsed.get('used_fallback', False)),
    )


@router.post('/skills/import-url', response_model=ComposerSkillOut)
def import_skill_by_url(
    body: SkillImportUrlRequest,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ComposerSkillOut:
    tenant_id = int(current_user.tenant_id)
    ensure_builtin_composer_skills(db, tenant_id)
    try:
        parsed = import_skill_from_git_url(
            body.url_or_repo,
            allow_gitee_fallback=body.allow_gitee_fallback,
        )
    except SkillImportError as exc:
        raise HTTPException(
            status_code=422,
            detail={'code': exc.code, 'message': exc.message, **exc.detail},
        ) from exc

    row = ComposerSkill(
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        name=parsed['name'],
        description=parsed['description'],
        biz_line=normalize_skill_biz_line(parsed.get('biz_line')),
        source_type=parsed['source_type'],
        source_url=parsed.get('source_url'),
        writing_instructions=parsed['writing_instructions'],
        layout_spec_json=normalize_layout_spec(parsed['layout_spec']),
        is_builtin=False,
        is_default=False,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    record_audit(
        db,
        action='composer_skill_import_url',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"skill:{row.id}",
        detail_json={'name': row.name, 'source_type': row.source_type, 'source_url': row.source_url},
    )
    return _skill_to_out(row)


@router.post('/skills/import-file', response_model=ComposerSkillOut)
def import_skill_from_file(
    file: UploadFile = File(...),
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ComposerSkillOut:
    """离线兜底：上传本地 SKILL.md / Markdown / JSON 文件直接解析入库（无需外网）。"""
    orig_name = Path(file.filename or 'SKILL.md').name
    ext = Path(orig_name).suffix.lower()
    if ext not in _ALLOWED_SKILL_EXTS:
        raise HTTPException(
            status_code=422,
            detail={'code': 'UNSUPPORTED_SKILL_FILE', 'message': 'Skill 文件仅支持 .md / .markdown / .txt / .json'},
        )
    raw_bytes = read_upload_bytes_limited(
        file,
        max_bytes=_MAX_SKILL_BYTES,
        empty_message='上传的 Skill 文件为空',
        too_large_message='Skill 文件大小不可超过 256KB',
    )

    try:
        raw_text = raw_bytes.decode('utf-8')
    except UnicodeDecodeError:
        raw_text = raw_bytes.decode('gb18030', errors='replace')

    try:
        parsed = parse_skill_markdown_or_json(
            raw_text,
            source_name=orig_name,
            default_source_type='local_file',
        )
    except SkillImportError as exc:
        raise HTTPException(status_code=422, detail={'code': exc.code, 'message': exc.message}) from exc

    tenant_id = int(current_user.tenant_id)
    ensure_builtin_composer_skills(db, tenant_id)
    row = ComposerSkill(
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        name=parsed['name'],
        description=parsed['description'],
        biz_line=normalize_skill_biz_line(parsed.get('biz_line')),
        source_type='local_file',
        source_url=None,
        writing_instructions=parsed['writing_instructions'],
        layout_spec_json=normalize_layout_spec(parsed['layout_spec']),
        is_builtin=False,
        is_default=False,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    record_audit(
        db,
        action='composer_skill_import_file',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"skill:{row.id}",
        detail_json={'name': row.name, 'filename': orig_name},
    )
    return _skill_to_out(row)


# ── 标书编制任务（支持 async_run=True 后台异步运行 & 切页保活）────────────────

def _parse_blind_json_list(raw_json: Optional[str], field_name: str) -> Optional[list[str]]:
    if raw_json is None or not str(raw_json).strip():
        return None
    try:
        parsed = json.loads(raw_json)
    except Exception as exc:
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_BLIND_CONFIG', 'message': f"{field_name} JSON 格式非法：{exc}"},
        ) from exc
    if not isinstance(parsed, list):
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_BLIND_CONFIG', 'message': f"{field_name} 必须为字符串数组"},
        )
    return [str(x).strip() for x in parsed if str(x or '').strip()]


def _tenant_templates_dir(tenant_id: int) -> Path:
    t_dir = (_COMPOSER_TEMPLATES_ROOT / str(int(tenant_id))).resolve()
    if not t_dir.is_relative_to(_COMPOSER_TEMPLATES_ROOT):
        raise HTTPException(status_code=422, detail={'code': 'PATH_TRAVERSAL', 'message': '非法母版目录'})
    return t_dir


def _read_template_manifest_unlocked(tenant_id: int) -> list[dict[str, Any]]:
    t_dir = _tenant_templates_dir(tenant_id)
    m_path = t_dir / 'manifest.json'
    if not m_path.is_file():
        return []
    try:
        raw = json.loads(m_path.read_text(encoding='utf-8'))
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    return [it for it in raw if isinstance(it, dict) and str(it.get('template_id') or '').strip()]


def _write_template_manifest_unlocked(tenant_id: int, items: list[dict[str, Any]]) -> None:
    t_dir = _tenant_templates_dir(tenant_id)
    t_dir.mkdir(parents=True, exist_ok=True)
    m_path = t_dir / 'manifest.json'
    tmp_path = t_dir / f"manifest.{uuid.uuid4().hex[:8]}.tmp"
    payload = json.dumps(items, ensure_ascii=False, indent=2)
    with tmp_path.open('w', encoding='utf-8', newline='\n') as fp:
        fp.write(payload)
        fp.write('\n')
    os.replace(tmp_path, m_path)


def _format_template_style_summary(spec: dict[str, Any]) -> str:
    body = spec.get('body') or {}
    h1 = (spec.get('headings') or {}).get('h1') or {}
    tbl = spec.get('table') or {}
    m = spec.get('margins_mm') or {}
    parts: list[str] = []
    if body.get('font_zh'):
        parts.append(f"正文 {body.get('font_zh')} {float(body.get('size_pt') or 12):g}pt · {float(body.get('line_spacing') or 1.5):g}倍行距")
    if h1.get('font_zh'):
        parts.append(f"H1 {h1.get('font_zh')} {float(h1.get('size_pt') or 16):g}pt")
    if tbl.get('font_zh'):
        parts.append(f"表格 {tbl.get('font_zh')} {float(tbl.get('size_pt') or 9.5):g}pt")
    if all(m.get(k) is not None for k in ('top', 'bottom', 'left', 'right')):
        parts.append(f"页边距 上{float(m['top']):g}/下{float(m['bottom']):g}/左{float(m['left']):g}/右{float(m['right']):g}mm")
    return ' · '.join(parts)


def _normalize_template_mode(raw: Any, default: str = 'cover_and_style') -> str:
    val = str(raw or '').strip().lower()
    if val in ('style_only', 'cover_and_style'):
        return val
    return default


def _template_item_to_out(item: dict[str, Any]) -> ComposerTemplateOut:
    # 老 manifest.json 缺新字段时默认 cover_and_style 保持 E46 完全兼容
    mode = _normalize_template_mode(item.get('template_mode'), default='cover_and_style')
    auto_mode = _normalize_template_mode(item.get('auto_recommended_mode'), default=mode)
    spec = item.get('style_profile_spec') if isinstance(item.get('style_profile_spec'), dict) else None
    summary = str(item.get('style_summary') or '').strip()
    if not summary and spec:
        summary = _format_template_style_summary(spec)
    return ComposerTemplateOut(
        template_id=str(item.get('template_id') or ''),
        name=str(item.get('name') or '企业投标母版'),
        original_filename=str(item.get('original_filename') or 'template.docx'),
        template_mode=mode,  # type: ignore[arg-type]
        auto_recommended_mode=auto_mode,  # type: ignore[arg-type]
        body_samples=int(item.get('body_samples') or 0),
        style_summary=summary,
        style_profile_spec=spec,
        style_evidence=list(item.get('style_evidence') or []),
        has_toc=bool(item.get('has_toc')),
        placeholders_detected=[str(x) for x in (item.get('placeholders_detected') or [])],
        unknown_placeholders=[str(x) for x in (item.get('unknown_placeholders') or [])],
        has_header_footer=bool(item.get('has_header_footer')),
        uploaded_by=item.get('uploaded_by'),
        created_at=item.get('created_at'),
        size_bytes=int(item.get('size_bytes') or 0),
    )


def _resolve_template_abs(rel_p: str) -> Path:
    raw = str(rel_p or '').strip()
    if not raw:
        return Path('')
    if raw.startswith('data/'):
        return resolve_project_path(raw)
    return (_COMPOSER_TEMPLATES_ROOT / raw).resolve()


def _resolve_tenant_template_or_404(tenant_id: int, template_id: str) -> tuple[dict[str, Any], Path]:
    tpl_clean = str(template_id or '').strip()
    if not tpl_clean or '/' in tpl_clean or '\\' in tpl_clean or '..' in tpl_clean:
        raise HTTPException(
            status_code=404,
            detail={'code': 'TEMPLATE_NOT_FOUND', 'message': '选定的企业 Word 母版不存在或无权访问'},
        )
    t_dir = _tenant_templates_dir(tenant_id)
    with _TEMPLATE_MANIFEST_LOCK:
        items = _read_template_manifest_unlocked(tenant_id)
    hit = next((it for it in items if str(it.get('template_id')) == tpl_clean), None)
    if hit is None:
        raise HTTPException(
            status_code=404,
            detail={'code': 'TEMPLATE_NOT_FOUND', 'message': '选定的企业 Word 母版不存在或无权访问'},
        )
    rel_p = str(hit.get('file_rel_path') or '').strip()
    abs_p = _resolve_template_abs(rel_p) if rel_p else Path('')
    if not rel_p or not abs_p.is_file() or not abs_p.is_relative_to(t_dir):
        raise HTTPException(
            status_code=404,
            detail={'code': 'TEMPLATE_NOT_FOUND', 'message': '企业 Word 母版磁盘文件已不存在，请重新上传'},
        )
    return dict(hit), abs_p


@router.get('/templates', response_model=ComposerTemplateListOut)
def list_composer_templates(
    current_user: AuthUser = Depends(get_current_user),
) -> ComposerTemplateListOut:
    """E46：列出当前租户已上传的企业自有 `.docx` 投标母版。"""
    tenant_id = int(current_user.tenant_id)
    t_dir = _tenant_templates_dir(tenant_id)
    with _TEMPLATE_MANIFEST_LOCK:
        items = _read_template_manifest_unlocked(tenant_id)
    valid_out: list[ComposerTemplateOut] = []
    for it in items:
        rel_p = str(it.get('file_rel_path') or '').strip()
        abs_p = _resolve_template_abs(rel_p) if rel_p else Path('')
        if rel_p and abs_p.is_file() and abs_p.is_relative_to(t_dir):
            valid_out.append(_template_item_to_out(it))
    valid_out.sort(key=lambda x: str(x.created_at or ''), reverse=True)
    return ComposerTemplateListOut(total=len(valid_out), items=valid_out)


@router.get('/templates/sample-docx')
def download_sample_company_template(
    current_user: AuthUser = Depends(get_current_user),
) -> Response:
    """E57：内存动态生成带中文标准占位符的空白企业 `.docx` 母版样例供一键下载。"""
    del current_user
    data = build_sample_company_template_docx()
    fn = '智标-标准空白企业母版样例.docx'
    cd = f"attachment; filename=\"bidguard_sample_template.docx\"; filename*=UTF-8''{url_quote(fn)}"
    return Response(
        content=data,
        media_type=_DOCX_MIME,
        headers={'Content-Disposition': cd},
    )


@router.post('/templates', response_model=ComposerTemplateOut)
def upload_composer_template(
    file: UploadFile = File(...),
    name: Optional[str] = Form(default=None),
    template_mode: Optional[str] = Form(default=None),
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ComposerTemplateOut:
    """E46 + E57：按租户流式上传企业 `.docx` 母版/历史标书样稿，0-Token 扫描占位符并自动吸取样式与智能判定模式。"""
    orig_name = Path(file.filename or 'template.docx').name
    ext = Path(orig_name).suffix.lower()
    if ext != '.docx':
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_TEMPLATE_DOCX', 'message': f"企业母版仅支持 .docx 格式，收到：{orig_name}"},
        )

    max_mb = max(1, _MAX_TEMPLATE_BYTES // (1024 * 1024))
    content = read_upload_bytes_limited(
        file,
        max_bytes=_MAX_TEMPLATE_BYTES,
        empty_message='母版文件不能为空',
        too_large_message=f"母版文件体积超出限制（最大 {max_mb}MB）",
    )
    if content[:4] != b'PK\x03\x04':
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_TEMPLATE_DOCX', 'message': '无效的 .docx 文件（ZIP 文件头校验失败）'},
        )

    tenant_id = int(current_user.tenant_id)
    t_dir = _tenant_templates_dir(tenant_id)
    t_dir.mkdir(parents=True, exist_ok=True)
    tpl_id = f"tpl_{uuid.uuid4().hex[:12]}"
    safe_stem = _SAFE_STEM_RE.sub('_', Path(orig_name).stem).strip('_')[:48] or 'template'
    dest_abs = (t_dir / f"{tpl_id}_{safe_stem}.docx").resolve()
    if not dest_abs.is_relative_to(t_dir):
        raise HTTPException(status_code=422, detail={'code': 'PATH_TRAVERSAL', 'message': '非法母版存储路径'})

    dest_abs.write_bytes(content)
    try:
        scan_info = inspect_docx_template(dest_abs)
        style_prof = extract_docx_style_profile(dest_abs, base_preset='gov_standard')
    except Exception as exc:
        dest_abs.unlink(missing_ok=True)
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_TEMPLATE_DOCX', 'message': f".docx 母版解析失败：{exc}"},
        ) from exc

    body_samples = int((style_prof.get('stats') or {}).get('body_samples') or 0)
    has_insert_anchor = bool(scan_info.get('content_anchors'))
    recommended_mode = 'style_only' if (body_samples >= 10 and not has_insert_anchor) else 'cover_and_style'
    eff_mode = _normalize_template_mode(template_mode, default=recommended_mode)
    style_spec = dict(style_prof.get('spec') or {})
    style_summary = _format_template_style_summary(style_spec)

    rel_path = dest_abs.relative_to(_COMPOSER_TEMPLATES_ROOT).as_posix()
    disp_name = (name or '').strip()[:120] or Path(orig_name).stem[:120] or '企业投标母版'
    entry: dict[str, Any] = {
        'template_id': tpl_id,
        'name': disp_name,
        'original_filename': orig_name[:200],
        'file_rel_path': rel_path,
        'template_mode': eff_mode,
        'auto_recommended_mode': recommended_mode,
        'body_samples': body_samples,
        'style_summary': style_summary,
        'style_profile_spec': style_spec,
        'style_evidence': list(style_prof.get('evidence') or []),
        'has_toc': bool(style_prof.get('has_toc')),
        'placeholders_detected': list(scan_info.get('placeholders_detected') or []),
        'unknown_placeholders': list(scan_info.get('unknown_placeholders') or []),
        'has_header_footer': bool(scan_info.get('has_header_footer')),
        'uploaded_by': str(current_user.get('username') or ''),
        'created_at': _utc_now().isoformat(),
        'size_bytes': len(content),
    }

    with _TEMPLATE_MANIFEST_LOCK:
        items = _read_template_manifest_unlocked(tenant_id)
        items.append(entry)
        _write_template_manifest_unlocked(tenant_id, items)

    record_audit(
        db,
        action='upload_composer_template',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"composer_template:{tpl_id}",
        detail_json={
            'name': disp_name,
            'size_bytes': len(content),
            'template_mode': eff_mode,
            'auto_recommended_mode': recommended_mode,
            'body_samples': body_samples,
            'placeholders_detected': entry['placeholders_detected'],
            'has_header_footer': entry['has_header_footer'],
        },
    )
    return _template_item_to_out(entry)


@router.patch('/templates/{template_id}', response_model=ComposerTemplateOut)
def update_composer_template(
    template_id: str,
    body: ComposerTemplateUpdateRequest,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ComposerTemplateOut:
    """E57：切换企业母版的使用模式（style_only / cover_and_style）或修改显示名称。"""
    tenant_id = int(current_user.tenant_id)
    tpl_clean = str(template_id or '').strip()
    updated_item: Optional[dict[str, Any]] = None
    with _TEMPLATE_MANIFEST_LOCK:
        items = _read_template_manifest_unlocked(tenant_id)
        for it in items:
            if str(it.get('template_id')) == tpl_clean:
                it['template_mode'] = body.template_mode
                if body.name is not None and body.name.strip():
                    it['name'] = body.name.strip()[:120]
                updated_item = dict(it)
                break
        if updated_item is None:
            raise HTTPException(
                status_code=404,
                detail={'code': 'TEMPLATE_NOT_FOUND', 'message': '企业 Word 母版不存在或无权修改'},
            )
        _write_template_manifest_unlocked(tenant_id, items)

    record_audit(
        db,
        action='update_composer_template',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"composer_template:{tpl_clean}",
        detail_json={
            'name': str(updated_item.get('name') or ''),
            'template_mode': body.template_mode,
            'body_samples': int(updated_item.get('body_samples') or 0),
        },
    )
    return _template_item_to_out(updated_item)


@router.delete('/templates/{template_id}', response_model=OkResponse)
def delete_composer_template(
    template_id: str,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OkResponse:
    """E46：校验租户归属后删除企业 `.docx` 母版及清单索引。"""
    tenant_id = int(current_user.tenant_id)
    tpl_clean = str(template_id or '').strip()
    t_dir = _tenant_templates_dir(tenant_id)
    removed: Optional[dict[str, Any]] = None
    with _TEMPLATE_MANIFEST_LOCK:
        items = _read_template_manifest_unlocked(tenant_id)
        remaining: list[dict[str, Any]] = []
        for it in items:
            if str(it.get('template_id')) == tpl_clean and removed is None:
                removed = it
            else:
                remaining.append(it)
        if removed is None:
            raise HTTPException(
                status_code=404,
                detail={'code': 'TEMPLATE_NOT_FOUND', 'message': '企业 Word 母版不存在或无权删除'},
            )
        _write_template_manifest_unlocked(tenant_id, remaining)

    rel_p = str(removed.get('file_rel_path') or '').strip()
    if rel_p:
        abs_p = _resolve_template_abs(rel_p)
        if abs_p.is_file() and abs_p.is_relative_to(t_dir):
            abs_p.unlink(missing_ok=True)

    record_audit(
        db,
        action='delete_composer_template',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"composer_template:{tpl_clean}",
        detail_json={'name': str(removed.get('name') or '')},
    )
    return OkResponse(ok=True, message='企业 Word 母版已删除')


@router.post('/generate', response_model=ComposeDraftDetailOut)
def generate_composed_draft(
    tender_file: Optional[UploadFile] = File(default=None),
    task_id: Optional[int] = Form(default=None),
    knowledge_files: list[UploadFile] = File(default=[]),
    compose_mode: str = Form(default='skeleton_v1'),
    compose_scope: str = Form(default='full'),
    target_section_topic: Optional[str] = Form(default=None),
    target_section_guidance: Optional[str] = Form(default=None),
    density_preset: str = Form(default='standard'),
    table_density: str = Form(default='rich'),
    bid_role: str = Form(default='backup'),
    title: Optional[str] = Form(default=None),
    package_no: Optional[int] = Form(default=None),
    skill_id: Optional[int] = Form(default=None),
    template_id: Optional[str] = Form(default=None),
    use_ai: bool = Form(default=True),
    use_indicator_library: bool = Form(default=False),
    blind_bid_mode: bool = Form(default=False),
    blind_rules_json: Optional[str] = Form(default=None),
    blind_custom_words_json: Optional[str] = Form(default=None),
    async_run: bool = Form(default=False),
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ComposeDraftDetailOut:
    """E37 + E38 + E43 + E45 + E46：上传招标书或复用体检任务，结合写作 Skill、可选企业母版与暗标/单章模式生成标书初稿。"""
    mode_clean = (compose_mode or 'skeleton_v1').strip()
    if mode_clean not in ('skeleton_v1', 'knowledge_draft_v2'):
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_COMPOSE_MODE', 'message': f"非法编制模式: {mode_clean}"},
        )
    scope_clean = (compose_scope or 'full').strip().lower()
    if scope_clean not in ('full', 'section'):
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_COMPOSE_SCOPE', 'message': f"非法生成范围: {scope_clean}，仅支持 full / section"},
        )
    tpl_id_clean = (template_id or '').strip() or None
    topic_clean = str(target_section_topic or '').strip()[:120] or None
    guidance_clean = str(target_section_guidance or '').strip()[:1500] or None
    density_clean = (density_preset or 'standard').strip().lower()
    if density_clean not in ('concise', 'standard', 'detailed'):
        density_clean = 'standard'
    table_density_clean = (table_density or 'rich').strip().lower()
    if table_density_clean not in ('rich', 'moderate', 'none'):
        table_density_clean = 'rich'
    bid_role_clean = (bid_role or 'backup').strip().lower()
    if bid_role_clean not in ('main', 'backup'):
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_BID_ROLE', 'message': f"非法主/副标定位: {bid_role_clean}，仅支持 main / backup"},
        )

    parsed_blind_rules = _parse_blind_json_list(blind_rules_json, 'blind_rules_json')
    parsed_custom_words = _parse_blind_json_list(blind_custom_words_json, 'blind_custom_words_json')
    active_blind_rules = _normalize_blind_rules(bool(blind_bid_mode), parsed_blind_rules)
    clean_custom_words = _normalize_custom_words(parsed_custom_words) if blind_bid_mode else []

    tenant_id = int(current_user.tenant_id)
    user_id = current_user.get('id')
    has_upload = tender_file is not None and bool((tender_file.filename or '').strip())
    if not has_upload and task_id is None:
        raise HTTPException(
            status_code=422,
            detail={'code': 'MISSING_TENDER_INPUT', 'message': '请上传招标文件，或指定一个已有的体检任务进行装配'},
        )

    skills = ensure_builtin_composer_skills(db, tenant_id)
    selected_skill: Optional[ComposerSkill] = None
    if skill_id is not None:
        selected_skill = _get_tenant_skill_or_404(db, int(skill_id), tenant_id)
    elif skills:
        selected_skill = next((s for s in skills if s.is_default), skills[0])

    skill_snapshot: Optional[dict[str, Any]] = None
    skill_biz_line = 'general'
    if selected_skill is not None:
        skill_biz_line = normalize_skill_biz_line(getattr(selected_skill, 'biz_line', 'general'))
        skill_snapshot = {
            'id': selected_skill.id,
            'name': selected_skill.name,
            'biz_line': skill_biz_line,
            'writing_instructions': selected_skill.writing_instructions,
            'layout_spec': normalize_layout_spec(selected_skill.layout_spec_json or {}),
        }
    should_use_indicator_lib = bool(use_indicator_library) or (skill_biz_line != 'general')

    source_task: Optional[BidCheckTask] = None
    if task_id is not None:
        source_task = db.query(BidCheckTask).filter_by(id=int(task_id), tenant_id=tenant_id).first()
        if source_task is None:
            raise HTTPException(
                status_code=404,
                detail={'code': 'TASK_NOT_FOUND', 'message': '关联的体检任务不存在或无权访问'},
            )

    tpl_meta: Optional[dict[str, Any]] = None
    tpl_abs: Optional[Path] = None
    tpl_mode_eff: Optional[str] = None
    tpl_style_spec_frozen: Optional[dict[str, Any]] = None
    if tpl_id_clean:
        tpl_meta, tpl_abs = _resolve_tenant_template_or_404(tenant_id, tpl_id_clean)
        tpl_mode_eff = _normalize_template_mode(tpl_meta.get('template_mode'), default='cover_and_style')
        raw_tpl_spec = tpl_meta.get('style_profile_spec')
        if isinstance(raw_tpl_spec, dict) and raw_tpl_spec:
            tpl_style_spec_frozen = copy.deepcopy(raw_tpl_spec)
        elif tpl_abs is not None and tpl_abs.is_file():
            try:
                tpl_style_spec_frozen = copy.deepcopy(extract_docx_style_profile(tpl_abs, base_preset='gov_standard').get('spec') or {})
            except Exception:
                tpl_style_spec_frozen = None

        # E46 + E57：仅 cover_and_style 严格维持暗标/单章硬互斥；style_only 允许单章与暗标（暗标素颜规范优先）
        if tpl_mode_eff == 'cover_and_style':
            if bool(blind_bid_mode):
                raise HTTPException(
                    status_code=422,
                    detail={
                        'code': 'BLIND_BID_TEMPLATE_CONFLICT',
                        'message': '开启暗标素颜模式时严禁套用含身份标识的企业 Word 母版，请关闭暗标或将模板切为「仅提取格式」',
                    },
                )
            if scope_clean == 'section':
                raise HTTPException(
                    status_code=422,
                    detail={
                        'code': 'SECTION_COMPOSE_TEMPLATE_UNSUPPORTED',
                        'message': '单章节专项补写模式不支持套用全书企业 Word 母版，请切为「仅提取格式」或切回完整投标文件',
                    },
                )
        else:
            # style_only：不传入物理模板文件，杜绝任何旧正文/旧图/旧元数据残留
            tpl_abs = None

    tender_bytes_info: Optional[tuple[str, str, bytes]] = None
    if has_upload and tender_file is not None:
        tender_bytes_info = _validate_and_read_upload(tender_file, 'tender')
    else:
        assert source_task is not None
        task_tender_abs = resolve_project_path(source_task.tender_path)
        if not task_tender_abs.is_file():
            raise HTTPException(
                status_code=422,
                detail={'code': 'TENDER_FILE_MISSING', 'message': '关联任务的招标源文件缺失，请重新上传招标文件'},
            )

    valid_knowledge_payloads: list[tuple[str, str, bytes]] = []
    for idx, kf in enumerate(knowledge_files or []):
        if kf is None or not (kf.filename or '').strip():
            continue
        valid_knowledge_payloads.append(_validate_and_read_upload(kf, f"knowledge_{idx}"))

    tender_filename_disp = (
        tender_bytes_info[0]
        if tender_bytes_info is not None
        else (source_task.tender_filename or '招标文件.docx')  # type: ignore[union-attr]
    )
    custom_title = (title or '').strip()
    base_title = (
        source_task.title if source_task is not None and not tender_bytes_info else Path(tender_filename_disp).stem
    ) or '未命名投标编制初稿'
    if custom_title:
        eff_title = custom_title
    elif scope_clean == 'section' and topic_clean:
        eff_title = f"{base_title} · 专项补写：{topic_clean}"
    else:
        eff_title = base_title

    draft = BidComposeDraft(
        tenant_id=tenant_id,
        user_id=user_id,
        skill_id=selected_skill.id if selected_skill is not None else None,
        title=eff_title[:250],
        status='queued' if async_run else 'running',
        progress=5,
        stage_detail='任务已入队，等待后台开始编制…' if async_run else '正在编制标书初稿…',
        tender_filename=tender_filename_disp[:250],
        tender_path='',
        compose_mode=mode_clean,
        blueprint_json={},
        output_path='',
        stats_json={
            'skill_name': selected_skill.name if selected_skill else '',
            'template_id': tpl_id_clean,
            'template_name': str(tpl_meta.get('name') or '') if tpl_meta else None,
            'biz_line': skill_biz_line,
            'use_indicator_library': should_use_indicator_lib,
            'blind_bid_applied': bool(blind_bid_mode),
            'blind_rules': list(active_blind_rules),
            'blind_custom_word_count': len(clean_custom_words),
            'compose_scope': scope_clean,
            'target_section_topic': topic_clean,
            'density_preset': density_clean,
            'table_density': table_density_clean,
            'bid_role': bid_role_clean,
        },
        started_at=_utc_now(),
    )
    db.add(draft)
    db.flush()

    upload_dir = (_COMPOSER_UPLOADS_ROOT / str(tenant_id) / str(draft.id)).resolve()
    if not upload_dir.is_relative_to(_COMPOSER_UPLOADS_ROOT):
        db.rollback()
        raise HTTPException(status_code=422, detail={'code': 'PATH_TRAVERSAL', 'message': '非法上传目录'})
    upload_dir.mkdir(parents=True, exist_ok=True)

    saved_k_paths: list[Path] = []
    try:
        if tender_bytes_info is not None:
            _orig_t_name, t_ext, t_bytes = tender_bytes_info
            tender_abs = (upload_dir / f"tender{t_ext}").resolve()
            tender_abs.write_bytes(t_bytes)
            tender_rel = tender_abs.relative_to(PROJECT_ROOT.resolve()).as_posix()
        else:
            assert source_task is not None
            tender_abs = resolve_project_path(source_task.tender_path)
            tender_rel = source_task.tender_path

        for idx, (_k_name, k_ext, k_bytes) in enumerate(valid_knowledge_payloads):
            k_abs = (upload_dir / f"knowledge_{idx}{k_ext}").resolve()
            k_abs.write_bytes(k_bytes)
            saved_k_paths.append(k_abs)

        draft.tender_path = tender_rel
        db.commit()
        db.refresh(draft)
    except HTTPException:
        db.rollback()
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise
    except Exception as exc:
        db.rollback()
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise HTTPException(
            status_code=422,
            detail={'code': 'COMPOSER_UPLOAD_FAILED', 'message': f"上传源文件存储失败：{exc}"},
        ) from exc

    draft_id = int(draft.id)
    source_task_id = int(source_task.id) if source_task is not None else None
    worker = get_worker()
    job_key = f"composer:{draft_id}"
    sync_error_box: list[Exception] = []

    def _run_composer_job(cancel_ev) -> None:
        sess: Session = worker.session_factory()
        last_pct = 5
        last_stage = ''
        try:
            d_row = sess.query(BidComposeDraft).filter_by(id=draft_id).first()
            if d_row is None:
                return
            d_row.status = 'running'
            d_row.progress = 8
            d_row.stage_detail = '正在加载证照台账与写作 Skill…'
            d_row.updated_at = _utc_now()
            sess.commit()

            certs = sess.query(CompanyCertificate).filter_by(tenant_id=tenant_id).all()
            rule_cfg = (
                sess.query(BidRuleConfig)
                .filter_by(tenant_id=tenant_id)
                .order_by(BidRuleConfig.is_default.desc(), BidRuleConfig.id.asc())
                .first()
            )
            f4_rows: list[BidFinding] = []
            if source_task_id is not None:
                f4_rows = (
                    sess.query(BidFinding)
                    .filter(BidFinding.task_id == source_task_id, BidFinding.feedback != 'rejected')
                    .order_by(BidFinding.id.asc())
                    .all()
                )

            llm_client = None
            if use_ai:
                llm_client, _ = call_resolve_effective_llm_client(
                    resolve_effective_llm_client,
                    sess,
                    user_id,
                    tenant_id=tenant_id,
                    module='composer',
                    target_id=f"draft:{draft_id}",
                )

            def _on_prog(pct: int, detail: str) -> None:
                nonlocal last_pct, last_stage
                worker.check_cancelled(job_key, cancel_ev)
                if pct - last_pct < 5 and detail == last_stage:
                    return
                last_pct = pct
                last_stage = detail
                try:
                    cur = sess.query(BidComposeDraft).filter_by(id=draft_id).first()
                    if cur is not None:
                        cur.progress = min(98, max(5, int(pct)))
                        cur.stage_detail = str(detail)[:250]
                        cur.updated_at = _utc_now()
                        sess.commit()
                except Exception:
                    sess.rollback()

            effective_provider: Any = None
            if should_use_indicator_lib:
                ind_provider = IndicatorLibraryProvider(biz_line=skill_biz_line, tenant_id=tenant_id)
                if saved_k_paths:
                    local_provider = LocalKnowledgeSnippetProvider(saved_k_paths, client=llm_client)
                    effective_provider = CompositeKnowledgeSnippetProvider([ind_provider, local_provider])
                else:
                    effective_provider = ind_provider

            tenant_row = sess.query(Tenant).filter_by(id=tenant_id).first()
            tenant_name = str(tenant_row.name or '').strip() if tenant_row else ''
            bidder_hints: list[str] = []
            if (
                tenant_name
                and len(tenant_name) >= 4
                and tenant_name not in ('默认租户', '默认部门', '系统默认部门', 'Default Tenant')
            ):
                bidder_hints.append(tenant_name)

            blueprint = compose_bid_blueprint(
                tender_abs,
                ledger_certs=certs,
                rule_config=rule_cfg,
                f4_findings=f4_rows,
                task_title=eff_title,
                package_no=package_no,
                compose_mode=mode_clean,
                compose_scope=scope_clean,
                target_section_topic=topic_clean,
                target_section_guidance=guidance_clean,
                density_preset=density_clean,
                table_density=table_density_clean,
                bid_role=bid_role_clean,
                knowledge_provider=effective_provider,
                knowledge_paths=saved_k_paths,
                client=llm_client,
                skill=skill_snapshot,
                use_ai=use_ai,
                blind_bid_mode=bool(blind_bid_mode),
                blind_rules=active_blind_rules,
                blind_custom_words=clean_custom_words,
                bidder_hints=bidder_hints,
                template_docx_path=tpl_abs,
                progress_cb=_on_prog,
                cancel_check=lambda: worker.check_cancelled(job_key, cancel_ev),
            )
            bp_dict = blueprint.to_dict()
            bp_stats = bp_dict.setdefault('stats', {})
            bp_stats['template_id'] = tpl_id_clean
            bp_stats['template_name'] = str(tpl_meta.get('name') or '') if tpl_meta else None
            bp_stats['template_mode'] = tpl_mode_eff
            if tpl_style_spec_frozen:
                bp_stats['template_style_spec'] = copy.deepcopy(tpl_style_spec_frozen)
                bp_dict['template_style_spec'] = copy.deepcopy(tpl_style_spec_frozen)
            if tpl_mode_eff:
                bp_dict['template_mode'] = tpl_mode_eff
            bp_stats['biz_line'] = skill_biz_line
            bp_stats['use_indicator_library'] = should_use_indicator_lib
            bp_stats['compose_scope'] = scope_clean
            bp_stats['target_section_topic'] = topic_clean
            bp_stats['density_preset'] = density_clean
            bp_stats['table_density'] = table_density_clean
            bp_stats['bid_role'] = bid_role_clean

            _COMPOSER_OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
            out_docx_abs = (_COMPOSER_OUTPUT_ROOT / f"{tenant_id}_{draft_id}_投标文件初稿骨架.docx").resolve()
            if not out_docx_abs.is_relative_to(_COMPOSER_OUTPUT_ROOT):
                raise RuntimeError('非法输出路径')
            export_composed_bid_docx(
                bp_dict,
                out_docx_abs,
                template_docx_path=tpl_abs,
                style_profile_spec=tpl_style_spec_frozen,
                tenant_id=tenant_id,
            )
            out_rel = out_docx_abs.relative_to(PROJECT_ROOT.resolve()).as_posix()

            # 持久化前剔除宿主机本地磁盘路径，避免 DB/API 暴露服务器存储结构
            for sec in bp_dict.get('sections') or []:
                for blk in sec.get('content_blocks') or []:
                    if isinstance(blk, dict) and 'attachment_path' in blk:
                        blk.pop('attachment_path', None)

            worker.check_cancelled(job_key, cancel_ev)
            now_utc = _utc_now()
            d_row = sess.query(BidComposeDraft).filter_by(id=draft_id).first()
            if d_row is None:
                return
            d_row.blueprint_json = bp_dict
            d_row.stats_json = bp_dict.get('stats') or {}
            d_row.output_path = out_rel
            if not custom_title and bp_dict.get('project_name'):
                if scope_clean == 'section' and topic_clean:
                    d_row.title = f"{bp_dict['project_name']} · 专项补写：{topic_clean}"[:250]
                else:
                    d_row.title = str(bp_dict['project_name'])[:250]
            d_row.status = 'completed'
            d_row.progress = 100
            d_row.stage_detail = '标书初稿编排与导出完成'
            d_row.error_msg = None
            d_row.finished_at = now_utc
            d_row.updated_at = now_utc
            sess.commit()

            record_audit(
                sess,
                action='composer_generate',
                tenant_id=tenant_id,
                user_id=user_id,
                target=f"composer:{draft_id}",
                detail_json={
                    'title': d_row.title,
                    'compose_mode': mode_clean,
                    'compose_scope': scope_clean,
                    'target_section_topic': topic_clean,
                    'density_preset': density_clean,
                    'table_density': table_density_clean,
                    'skill_name': bp_dict.get('skill_name'),
                    'template_id': tpl_id_clean,
                    'template_name': str(tpl_meta.get('name') or '') if tpl_meta else None,
                    'ai_status': bp_dict.get('ai_status'),
                    'knowledge_count': len(saved_k_paths),
                    'blind_bid_mode': bool(blind_bid_mode),
                    'blind_rules': list(bp_dict.get('blind_rules') or []),
                    'blind_custom_word_count': int(bp_stats.get('blind_custom_word_count') or 0),
                },
            )
        except PipelineCancelled:
            sess.rollback()
            now_utc = _utc_now()
            d_row = sess.query(BidComposeDraft).filter_by(id=draft_id).first()
            if d_row is not None:
                d_row.status = 'failed'
                d_row.stage_detail = '用户中断'
                d_row.error_msg = '用户中断'
                d_row.finished_at = now_utc
                d_row.updated_at = now_utc
                sess.commit()
        except Exception as exc:
            sess.rollback()
            if not async_run:
                sync_error_box.append(exc)
            now_utc = _utc_now()
            d_row = sess.query(BidComposeDraft).filter_by(id=draft_id).first()
            if d_row is not None:
                d_row.status = 'failed'
                d_row.error_msg = str(exc)[:500]
                d_row.stage_detail = f"生成失败：{str(exc)[:120]}"
                d_row.finished_at = now_utc
                d_row.updated_at = now_utc
                sess.commit()
        finally:
            sess.close()

    worker.submit_background_job(job_key, _run_composer_job, sync=(not async_run))

    if not async_run and sync_error_box:
        shutil.rmtree(upload_dir, ignore_errors=True)
        row_del = db.query(BidComposeDraft).filter_by(id=draft_id).first()
        if row_del is not None:
            db.delete(row_del)
            db.commit()
        raise HTTPException(
            status_code=422,
            detail={'code': 'COMPOSER_GENERATE_FAILED', 'message': f"标书初稿生成失败：{sync_error_box[0]}"},
        )

    db.expire_all()
    fresh = _get_tenant_draft_or_404(db, draft_id, tenant_id)
    return _to_detail_out(fresh)


@router.post('/drafts/{draft_id}/cancel', response_model=OkResponse)
def cancel_composed_draft(
    draft_id: int,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OkResponse:
    tenant_id = int(current_user.tenant_id)
    row = _get_tenant_draft_or_404(db, draft_id, tenant_id)
    if row.status not in ('queued', 'running'):
        raise HTTPException(
            status_code=409,
            detail={'code': 'TASK_NOT_RUNNING', 'message': f"草稿当前状态为 {row.status}，无法中断"},
        )
    worker = get_worker()
    worker.request_cancel(f"composer:{draft_id}")
    now_utc = _utc_now()
    row.status = 'failed'
    row.stage_detail = '用户中断'
    row.error_msg = '用户中断'
    row.finished_at = now_utc
    row.updated_at = now_utc
    db.commit()
    return OkResponse(ok=True, message='已发出中断指令')


@router.get('/drafts', response_model=ComposeDraftListOut)
def list_composed_drafts(
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ComposeDraftListOut:
    """列出当前租户的历史标书编制初稿草稿箱。"""
    tenant_id = int(current_user.tenant_id)
    rows = (
        db.query(BidComposeDraft)
        .filter_by(tenant_id=tenant_id)
        .order_by(BidComposeDraft.id.desc())
        .all()
    )
    return ComposeDraftListOut(
        total=len(rows),
        items=[_to_summary_out(r) for r in rows],
    )


@router.get('/drafts/{draft_id}', response_model=ComposeDraftDetailOut)
def get_composed_draft(
    draft_id: int,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ComposeDraftDetailOut:
    """查看标书编制初稿蓝图详情（严格租户隔离）。"""
    row = _get_tenant_draft_or_404(db, draft_id, int(current_user.tenant_id))
    return _to_detail_out(row)


@router.put('/drafts/{draft_id}/media-selections', response_model=ComposeDraftDetailOut)
def update_draft_media_selections(
    draft_id: int,
    body: ComposerDraftMediaSelectionsRequest,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ComposeDraftDetailOut:
    """E52：人工确认/取消章节配图选型（深拷贝 + flag_modified 并清缓存 .docx 触发按需重导）。"""
    tenant_id = int(current_user.tenant_id)
    row = _get_tenant_draft_or_404(db, draft_id, tenant_id)
    if row.status in ('queued', 'running'):
        raise HTTPException(
            status_code=409,
            detail={'code': 'COMPOSER_TASK_RUNNING', 'message': '标书初稿正在生成中，请完成后再确认配图'},
        )

    bp_copy = copy.deepcopy(row.blueprint_json or {})
    updated_count = 0
    for sel in body.selections:
        sec_filter = str(sel.section_id or '').strip()
        blk_filter = str(sel.block_id or '').strip()
        target_ind = str(sel.indicator_id or '').strip()
        target_aid = str(sel.asset_id or '').strip()
        for sec in bp_copy.get('sections') or []:
            if not isinstance(sec, dict):
                continue
            if sec_filter and str(sec.get('section_id') or '') != sec_filter:
                continue
            for blk in sec.get('content_blocks') or []:
                if not isinstance(blk, dict):
                    continue
                if blk_filter:
                    blk_keys = {
                        str(blk.get('chapter_id') or '').strip(),
                        str(blk.get('topic_id') or '').strip(),
                        str(blk.get('bookmark_name') or '').strip(),
                    }
                    if blk_filter not in blk_keys:
                        continue
                for mc in blk.get('media_candidates') or []:
                    if not isinstance(mc, dict):
                        continue
                    if (
                        str(mc.get('indicator_id') or '').strip() == target_ind
                        and str(mc.get('asset_id') or '').strip() == target_aid
                    ):
                        mc['selected'] = bool(sel.selected)
                        updated_count += 1

    row.blueprint_json = bp_copy
    flag_modified(row, 'blueprint_json')
    row.updated_at = _utc_now()
    db.commit()
    db.refresh(row)

    out_file = (_COMPOSER_OUTPUT_ROOT / f"{tenant_id}_{row.id}_投标文件初稿骨架.docx").resolve()
    if out_file.is_file() and out_file.is_relative_to(_COMPOSER_OUTPUT_ROOT):
        out_file.unlink(missing_ok=True)

    record_audit(
        db,
        action='composer_media_selections_update',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"composer:{draft_id}",
        detail_json={
            'selection_count': len(body.selections),
            'updated_count': updated_count,
        },
    )
    return _to_detail_out(row)


@router.get('/drafts/{draft_id}/download')
def download_composed_draft(
    draft_id: int,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """下载生成的《投标文件初稿.docx》（支持 E52 选图更新后按需重导并内存回填证照原件扫描图）。"""
    tenant_id = int(current_user.tenant_id)
    row = _get_tenant_draft_or_404(db, draft_id, tenant_id)
    if row.status in ('queued', 'running'):
        raise HTTPException(
            status_code=409,
            detail={'code': 'COMPOSER_TASK_RUNNING', 'message': '标书初稿正在后台生成中，请稍候完成后再下载'},
        )
    if row.status == 'failed':
        raise HTTPException(
            status_code=422,
            detail={'code': 'COMPOSER_DRAFT_FAILED', 'message': row.error_msg or '该草稿生成失败，无法导出文件'},
        )

    out_file = (_COMPOSER_OUTPUT_ROOT / f"{tenant_id}_{row.id}_投标文件初稿骨架.docx").resolve()
    if not out_file.is_relative_to(_COMPOSER_OUTPUT_ROOT):
        raise HTTPException(status_code=422, detail={'code': 'PATH_TRAVERSAL', 'message': '非法下载路径'})
    if not out_file.is_file():
        row_stats = row.stats_json or {}
        regen_tpl_abs: Optional[Path] = None
        regen_tpl_id = str(row_stats.get('template_id') or '').strip()
        regen_tpl_mode = _normalize_template_mode(
            row_stats.get('template_mode') or (row.blueprint_json or {}).get('template_mode'),
            default='cover_and_style',
        )
        frozen_style_spec = (
            copy.deepcopy(row_stats['template_style_spec'])
            if isinstance(row_stats.get('template_style_spec'), dict)
            else (
                copy.deepcopy((row.blueprint_json or {})['template_style_spec'])
                if isinstance((row.blueprint_json or {}).get('template_style_spec'), dict)
                else None
            )
        )
        if regen_tpl_id and regen_tpl_mode == 'cover_and_style':
            try:
                _, regen_tpl_abs = _resolve_tenant_template_or_404(tenant_id, regen_tpl_id)
            except HTTPException:
                regen_tpl_abs = None
        bp_for_export = copy.deepcopy(row.blueprint_json or {})
        blind_mode = bool(bp_for_export.get('blind_bid_mode'))
        blind_rules = set(bp_for_export.get('blind_rules') or ())
        hide_media = blind_mode and (('hide_logo_media' in blind_rules) or not blind_rules)
        if not hide_media:
            cert_ids: set[int] = set()
            for sec in bp_for_export.get('sections') or []:
                for blk in sec.get('content_blocks') or []:
                    if isinstance(blk, dict) and blk.get('matched_cert_id'):
                        try:
                            cert_ids.add(int(blk['matched_cert_id']))
                        except (TypeError, ValueError):
                            continue
            if cert_ids:
                cert_rows = (
                    db.query(CompanyCertificate)
                    .filter(
                        CompanyCertificate.tenant_id == tenant_id,
                        CompanyCertificate.id.in_(list(cert_ids)),
                    )
                    .all()
                )
                cert_path_map = {
                    int(c.id): str(c.attachment_path or '').strip()
                    for c in cert_rows
                    if str(c.attachment_path or '').strip()
                }
                for sec in bp_for_export.get('sections') or []:
                    for blk in sec.get('content_blocks') or []:
                        if isinstance(blk, dict) and blk.get('matched_cert_id'):
                            try:
                                cid = int(blk['matched_cert_id'])
                            except (TypeError, ValueError):
                                continue
                            att_p = cert_path_map.get(cid)
                            if att_p:
                                blk['attachment_path'] = att_p
        export_composed_bid_docx(
            bp_for_export,
            out_file,
            template_docx_path=regen_tpl_abs,
            style_profile_spec=frozen_style_spec,
            tenant_id=tenant_id,
        )

    record_audit(
        db,
        action='composer_download',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"composer:{row.id}",
    )
    return FileResponse(
        str(out_file),
        media_type=_DOCX_MIME,
        filename=f"{row.title}_投标文件初稿.docx",
    )


@router.delete('/drafts/{draft_id}', response_model=OkResponse)
def delete_composed_draft(
    draft_id: int,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OkResponse:
    """删除编制草稿并级联清理磁盘上传文件与导出文档。"""
    tenant_id = int(current_user.tenant_id)
    row = _get_tenant_draft_or_404(db, draft_id, tenant_id)
    if row.status in ('queued', 'running'):
        raise HTTPException(
            status_code=409,
            detail={'code': 'COMPOSER_TASK_RUNNING', 'message': '任务正在后台运行，请先中断后再删除'},
        )

    upload_dir = (_COMPOSER_UPLOADS_ROOT / str(tenant_id) / str(row.id)).resolve()
    if upload_dir.is_dir() and upload_dir.is_relative_to(_COMPOSER_UPLOADS_ROOT):
        shutil.rmtree(upload_dir, ignore_errors=True)
    out_file = (_COMPOSER_OUTPUT_ROOT / f"{tenant_id}_{row.id}_投标文件初稿骨架.docx").resolve()
    if out_file.is_file() and out_file.is_relative_to(_COMPOSER_OUTPUT_ROOT):
        out_file.unlink(missing_ok=True)

    db.delete(row)
    db.commit()
    record_audit(
        db,
        action='composer_delete',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"composer:{draft_id}",
    )
    return OkResponse(ok=True, message='标书编制草稿及生成文件已清理删除')


# ── E53 · 百页合标动态排版引擎路由（/api/composer/format/*，零数据库表改动）──────


def _cleanup_expired_format_jobs(max_age_seconds: int = _FORMAT_JOB_MAX_AGE_SECONDS) -> int:
    """清理过期的租户排版作业与临时抽取目录，控制磁盘膨胀。"""
    if not _COMPOSER_FORMAT_ROOT.is_dir():
        return 0
    ttl = max(60, int(max_age_seconds))
    now_ts = datetime.now(timezone.utc).timestamp()
    removed = 0
    for tenant_dir in list(_COMPOSER_FORMAT_ROOT.iterdir()):
        try:
            if not tenant_dir.is_dir() or not tenant_dir.resolve().is_relative_to(_COMPOSER_FORMAT_ROOT):
                continue
            for job_dir in list(tenant_dir.iterdir()):
                try:
                    resolved = job_dir.resolve()
                    if not resolved.is_dir() or not resolved.is_relative_to(_COMPOSER_FORMAT_ROOT):
                        continue
                    age_ref = resolved.stat().st_mtime
                    meta_p = resolved / 'meta.json'
                    if meta_p.is_file():
                        try:
                            meta = json.loads(meta_p.read_text(encoding='utf-8'))
                            if isinstance(meta, dict) and meta.get('created_ts') is not None:
                                age_ref = float(meta['created_ts'])
                        except Exception:
                            pass
                    if (now_ts - age_ref) > ttl:
                        shutil.rmtree(resolved, ignore_errors=True)
                        removed += 1
                except OSError:
                    continue
        except OSError:
            continue
    return removed


def _tenant_format_dir(tenant_id: int) -> Path:
    t_dir = (_COMPOSER_FORMAT_ROOT / str(int(tenant_id))).resolve()
    if not t_dir.is_relative_to(_COMPOSER_FORMAT_ROOT):
        raise HTTPException(status_code=422, detail={'code': 'PATH_TRAVERSAL', 'message': '非法排版目录'})
    return t_dir


def _resolve_tenant_format_job_dir(tenant_id: int, job_id: str) -> Path:
    clean_id = str(job_id or '').strip()
    if not _FORMAT_JOB_ID_RE.fullmatch(clean_id):
        raise HTTPException(
            status_code=404,
            detail={'code': 'FORMAT_JOB_NOT_FOUND', 'message': '排版重排作业不存在或无权访问'},
        )
    t_dir = _tenant_format_dir(tenant_id)
    job_dir = (t_dir / clean_id).resolve()
    if not job_dir.is_relative_to(t_dir) or not job_dir.is_dir():
        raise HTTPException(
            status_code=404,
            detail={'code': 'FORMAT_JOB_NOT_FOUND', 'message': '排版重排作业不存在或已过期清理'},
        )
    return job_dir


def _atomic_write_json_file(target_path: Path, payload: dict[str, Any]) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = target_path.parent / f".{target_path.name}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with tmp_p.open('w', encoding='utf-8', newline='\n') as fp:
            fp.write(json.dumps(payload, ensure_ascii=False, indent=2))
            fp.write('\n')
        os.replace(str(tmp_p), str(target_path))
    finally:
        tmp_p.unlink(missing_ok=True)


def _format_meta_to_out(meta: dict[str, Any]) -> FormatJobOut:
    raw_rep = meta.get('audit_report') or {}
    clean_rep = {
        'elapsed_ms': int(raw_rep.get('elapsed_ms') or meta.get('elapsed_ms') or 0),
        'integrity_check': dict(raw_rep.get('integrity_check') or {}),
        'modified_counts': dict(raw_rep.get('modified_counts') or {}),
        'protected_counts': dict(raw_rep.get('protected_counts') or {}),
        'protected_samples': list(raw_rep.get('protected_samples') or []),
        'warnings': list(raw_rep.get('warnings') or []),
    }
    jid = str(meta.get('job_id') or '')
    return FormatJobOut(
        job_id=jid,
        source_filename=str(meta.get('source_filename') or 'bid.docx'),
        output_filename=str(meta.get('output_filename') or 'formatted.docx'),
        preset_id=str(meta.get('preset_id') or 'gov_standard'),
        size_bytes=int(meta.get('size_bytes') or 0),
        elapsed_ms=int(meta.get('elapsed_ms') or clean_rep['elapsed_ms'] or 0),
        created_at=str(meta.get('created_at') or ''),
        download_url=f"/api/composer/format/jobs/{jid}/download",
        audit_report=FormatAuditReportOut(**clean_rep),
    )


@router.get('/format/presets', response_model=FormatPresetListOut)
def get_composer_format_presets(
    _current_user: AuthUser = Depends(get_current_user),
) -> FormatPresetListOut:
    """E53：获取内置国标/常用标书排版规范预设与中文字号磅值映射表。"""
    presets_out: list[FormatPresetOut] = []
    for pid, p_raw in FORMAT_PRESETS.items():
        norm = normalize_doc_layout_spec(p_raw, base_preset=pid)
        presets_out.append(
            FormatPresetOut(
                preset_id=norm['preset_id'],
                preset_name=str(norm.get('preset_name') or pid),
                description=str(norm.get('description') or ''),
                spec=DocLayoutSpecSchema(**norm),
            )
        )
    return FormatPresetListOut(
        presets=presets_out,
        cn_font_size_pt_map=dict(CN_FONT_SIZE_PT_MAP),
    )


@router.post('/format/extract-spec', response_model=FormatExtractSpecOut)
def extract_composer_format_spec(
    tender_file: Optional[UploadFile] = File(default=None),
    task_id: Optional[int] = Form(default=None),
    base_preset: str = Form(default='gov_standard'),
    use_ai: bool = Form(default=True),
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FormatExtractSpecOut:
    """E53 阶段 A：从招标文件（.docx/.pdf/.txt，禁同步 OCR）或体检任务提取带原文溯源的排版规范 JSON。"""
    _cleanup_expired_format_jobs()
    tenant_id = int(current_user.tenant_id)
    user_id = current_user.get('id')
    has_upload = tender_file is not None and bool((tender_file.filename or '').strip())
    if not has_upload and task_id is None:
        raise HTTPException(
            status_code=422,
            detail={'code': 'MISSING_TENDER_INPUT', 'message': '请上传招标文件，或指定一个已有体检任务用于抽取排版规范'},
        )

    llm_client = None
    if use_ai:
        llm_client, _ = call_resolve_effective_llm_client(
            resolve_effective_llm_client,
            db,
            user_id,
            tenant_id=tenant_id,
            module='format',
            target_id=(f"task:{task_id}" if task_id is not None else None),
        )

    temp_extract_dir: Optional[Path] = None
    try:
        if has_upload and tender_file is not None:
            orig_name = Path(tender_file.filename or 'tender.docx').name
            ext = Path(orig_name).suffix.lower()
            if ext not in ('.docx', '.pdf', '.txt'):
                raise HTTPException(
                    status_code=422,
                    detail={'code': 'UNSUPPORTED_FILE_TYPE', 'message': f"仅支持从 .docx / .pdf / .txt 招标文件抽取规范（收到：{orig_name}）"},
                )
            t_dir = _tenant_format_dir(tenant_id)
            temp_extract_dir = (t_dir / f"_extract_{uuid.uuid4().hex[:10]}").resolve()
            if not temp_extract_dir.is_relative_to(t_dir):
                raise HTTPException(status_code=422, detail={'code': 'PATH_TRAVERSAL', 'message': '非法临时目录'})
            temp_extract_dir.mkdir(parents=True, exist_ok=True)
            tmp_target = (temp_extract_dir / f"tender{ext}").resolve()
            stream_upload_to_path(
                tender_file,
                tmp_target,
                max_bytes=_MAX_UPLOAD_BYTES,
                empty_message='上传的招标文件内容为空',
                too_large_message='招标文件大小不可超过 100MB',
            )
            if ext == '.docx':
                with tmp_target.open('rb') as fp:
                    if fp.read(4) != b'PK\x03\x04':
                        raise HTTPException(
                            status_code=422,
                            detail={'code': 'INVALID_DOCX_FILE', 'message': '招标 .docx 文件头校验失败'},
                        )
            target_p = tmp_target
            source_label = orig_name
        else:
            task = db.query(BidCheckTask).filter_by(id=int(task_id or 0), tenant_id=tenant_id).first()
            if task is None:
                raise HTTPException(
                    status_code=404,
                    detail={'code': 'TASK_NOT_FOUND', 'message': '指定的体检任务不存在或无权访问'},
                )
            target_p = resolve_project_path(task.tender_path)
            if not target_p.is_file():
                raise HTTPException(
                    status_code=422,
                    detail={'code': 'TENDER_FILE_MISSING', 'message': '关联体检任务的招标源文件缺失'},
                )
            source_label = task.tender_filename or target_p.name

        try:
            extracted = extract_tender_layout_spec(
                target_p,
                client=llm_client,
                base_preset=base_preset,
            )
        except Exception as exc:
            raise HTTPException(
                status_code=422,
                detail={'code': 'FORMAT_EXTRACT_FAILED', 'message': f"排版规范解析失败：{exc}"},
            ) from exc

        record_audit(
            db,
            action='composer_format_extract',
            tenant_id=tenant_id,
            user_id=user_id,
            target=f"composer_format_extract:{source_label[:80]}",
            detail_json={
                'preset_id': extracted['preset_id'],
                'extraction_mode': extracted['extraction_mode'],
                'matched_window_count': extracted['matched_window_count'],
                'evidence_count': len(extracted.get('evidence_items') or []),
            },
        )
        return FormatExtractSpecOut(
            preset_id=extracted['preset_id'],
            extraction_mode=extracted['extraction_mode'],
            spec=DocLayoutSpecSchema(**extracted['spec']),
            field_sources=dict(extracted.get('field_sources') or {}),
            evidence_items=list(extracted.get('evidence_items') or []),
            matched_window_count=int(extracted.get('matched_window_count') or 0),
        )
    finally:
        if temp_extract_dir is not None and temp_extract_dir.is_dir():
            shutil.rmtree(temp_extract_dir, ignore_errors=True)


@router.post('/format/sample-style', response_model=FormatSampleStyleOut)
def sample_composer_docx_style(
    sample_file: UploadFile = File(...),
    base_preset: str = Form(default='gov_standard'),
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FormatSampleStyleOut:
    """E56 · 0-Token 纯 Python 确定性吸取 .docx 样稿真实排版样式（原件只读不落库，临时文件即刻清理）。"""
    tenant_id = int(current_user.tenant_id)
    orig_name = Path(sample_file.filename or 'sample.docx').name
    if Path(orig_name).suffix.lower() != '.docx':
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_DOCX_FILE', 'message': f"样稿样式吸取仅支持 .docx 文档（收到：{orig_name}）"},
        )

    t_dir = _tenant_format_dir(tenant_id)
    temp_sample_dir = (t_dir / f"_sample_{uuid.uuid4().hex[:10]}").resolve()
    if not temp_sample_dir.is_relative_to(t_dir):
        raise HTTPException(status_code=422, detail={'code': 'PATH_TRAVERSAL', 'message': '非法临时目录'})
    temp_sample_dir.mkdir(parents=True, exist_ok=True)
    tmp_target = (temp_sample_dir / 'sample.docx').resolve()
    try:
        stream_upload_to_path(
            sample_file,
            tmp_target,
            max_bytes=_MAX_UPLOAD_BYTES,
            empty_message='上传的样稿 .docx 文件为空',
            too_large_message='样稿文件不能超过 100MB',
        )
        with tmp_target.open('rb') as fp:
            magic = fp.read(4)
        if magic != b'PK\x03\x04':
            raise HTTPException(
                status_code=422,
                detail={'code': 'INVALID_DOCX_FILE', 'message': '无效的 .docx 文件（ZIP 文件头校验失败）'},
            )
        try:
            raw_profile = extract_docx_style_profile(tmp_target, base_preset=base_preset)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=422,
                detail={'code': 'INVALID_DOCX_FILE', 'message': f"样稿 .docx 解析失败，文件可能已损坏：{exc}"},
            ) from exc
    finally:
        if temp_sample_dir.is_dir():
            shutil.rmtree(temp_sample_dir, ignore_errors=True)

    raw_profile['source_filename'] = orig_name[:200]
    record_audit(
        db,
        action='composer_format_sample_style',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target='composer_format:sample_style',
        detail_json={
            'source_filename': orig_name[:120],
            'base_preset': raw_profile['preset_id'],
            'body_samples': int(raw_profile['stats']['body_samples']),
            'table_samples': int(raw_profile['stats']['table_samples']),
            'has_header_footer': bool(raw_profile['has_header_footer']),
            'has_toc': bool(raw_profile['has_toc']),
        },
    )
    return FormatSampleStyleOut(**raw_profile)


@router.post('/format/apply', response_model=FormatJobOut)
def apply_composer_format_reformat(
    bid_file: UploadFile = File(...),
    spec_json: Optional[str] = Form(default=None),
    base_preset: str = Form(default='gov_standard'),
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FormatJobOut:
    """E53 阶段 B：对合标 .docx 执行 OOXML 无损动态重排（原件逐字节不动 + 原子写盘导出副本）。"""
    _cleanup_expired_format_jobs()
    tenant_id = int(current_user.tenant_id)
    orig_name = Path(bid_file.filename or 'bid.docx').name
    if Path(orig_name).suffix.lower() != '.docx':
        raise HTTPException(
            status_code=422,
            detail={'code': 'INVALID_DOCX_FILE', 'message': f"无损重排仅支持 .docx 文档（收到：{orig_name}）"},
        )

    parsed_spec_raw: Any = None
    if spec_json is not None and spec_json.strip():
        try:
            parsed_obj = json.loads(spec_json)
            if not isinstance(parsed_obj, dict):
                raise ValueError('spec_json 必须为 JSON 对象')
            parsed_spec_raw = DocLayoutSpecSchema(**parsed_obj).model_dump()
        except Exception as exc:
            raise HTTPException(
                status_code=422,
                detail={'code': 'INVALID_FORMAT_SPEC', 'message': f"排版参数格式非法：{exc}"},
            ) from exc

    norm_spec = normalize_doc_layout_spec(parsed_spec_raw, base_preset=base_preset)

    job_id = f"fmt_{uuid.uuid4().hex[:12]}"
    t_dir = _tenant_format_dir(tenant_id)
    job_dir = (t_dir / job_id).resolve()
    if not job_dir.is_relative_to(t_dir):
        raise HTTPException(status_code=422, detail={'code': 'PATH_TRAVERSAL', 'message': '非法作业目录'})
    job_dir.mkdir(parents=True, exist_ok=True)

    tmp_upload = (job_dir / f".source.{uuid.uuid4().hex[:8]}.uploading").resolve()
    source_abs = (job_dir / 'source.docx').resolve()
    formatted_abs = (job_dir / 'formatted.docx').resolve()
    meta_abs = (job_dir / 'meta.json').resolve()

    try:
        stream_upload_to_path(
            bid_file,
            tmp_upload,
            max_bytes=_MAX_UPLOAD_BYTES,
            empty_message='上传的待排版 .docx 文件为空',
            too_large_message='待排版文件不能超过 100MB',
        )
        with tmp_upload.open('rb') as fp:
            magic = fp.read(4)
        if magic != b'PK\x03\x04':
            raise HTTPException(
                status_code=422,
                detail={'code': 'INVALID_DOCX_FILE', 'message': '无效的 .docx 文件（ZIP 文件头校验失败）'},
            )
        os.replace(str(tmp_upload), str(source_abs))

        try:
            report = reformat_docx_document(
                source_abs,
                formatted_abs,
                norm_spec,
                base_preset=norm_spec['preset_id'],
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=422,
                detail={'code': 'INVALID_DOCX_FILE', 'message': f".docx 文档重排失败，请检查原文件是否损坏或加密：{exc}"},
            ) from exc

        safe_stem = _SAFE_STEM_RE.sub('_', Path(orig_name).stem).strip('_')[:80] or '投标文件'
        output_filename = f"{safe_stem}_已规范排版.docx"
        now_dt = datetime.now(timezone.utc)
        created_at = now_dt.replace(microsecond=0).isoformat().replace('+00:00', 'Z')
        public_report = {
            'elapsed_ms': int(report.get('elapsed_ms') or 0),
            'integrity_check': dict(report.get('integrity_check') or {}),
            'modified_counts': dict(report.get('modified_counts') or {}),
            'protected_counts': dict(report.get('protected_counts') or {}),
            'protected_samples': list(report.get('protected_samples') or []),
            'warnings': list(report.get('warnings') or []),
        }
        meta_payload: dict[str, Any] = {
            'job_id': job_id,
            'tenant_id': tenant_id,
            'user_id': current_user.get('id'),
            'source_filename': orig_name[:200],
            'output_filename': output_filename,
            'preset_id': norm_spec['preset_id'],
            'size_bytes': int(formatted_abs.stat().st_size),
            'elapsed_ms': public_report['elapsed_ms'],
            'created_at': created_at,
            'created_ts': now_dt.timestamp(),
            'audit_report': public_report,
        }
        _atomic_write_json_file(meta_abs, meta_payload)
    except HTTPException:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(
            status_code=422,
            detail={'code': 'FORMAT_APPLY_FAILED', 'message': f"无损排版处理异常：{exc}"},
        ) from exc
    finally:
        tmp_upload.unlink(missing_ok=True)

    record_audit(
        db,
        action='composer_format_apply',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"composer_format:{job_id}",
        detail_json={
            'source_filename': orig_name[:120],
            'preset_id': norm_spec['preset_id'],
            'elapsed_ms': public_report['elapsed_ms'],
            'integrity_passed': bool(public_report['integrity_check'].get('passed')),
        },
    )
    return _format_meta_to_out(meta_payload)


@router.get('/format/jobs', response_model=FormatJobListOut)
def list_composer_format_jobs(
    current_user: AuthUser = Depends(get_current_user),
) -> FormatJobListOut:
    """E53：按时间倒序列出当前租户有效期内的排版重排作业列表。"""
    tenant_id = int(current_user.tenant_id)
    _cleanup_expired_format_jobs()
    t_dir = _tenant_format_dir(tenant_id)
    if not t_dir.is_dir():
        return FormatJobListOut(total=0, items=[])

    raw_items: list[tuple[float, dict[str, Any]]] = []
    for job_dir in t_dir.iterdir():
        if not job_dir.is_dir() or not _FORMAT_JOB_ID_RE.fullmatch(job_dir.name):
            continue
        meta_p = job_dir / 'meta.json'
        fmt_p = job_dir / 'formatted.docx'
        if not meta_p.is_file() or not fmt_p.is_file():
            continue
        try:
            meta = json.loads(meta_p.read_text(encoding='utf-8'))
            if not isinstance(meta, dict) or int(meta.get('tenant_id') or 0) != tenant_id:
                continue
            ts = float(meta.get('created_ts') or meta_p.stat().st_mtime)
            raw_items.append((ts, meta))
        except Exception:
            continue

    raw_items.sort(key=lambda pair: (pair[0], str(pair[1].get('created_at') or '')), reverse=True)
    out_items = [_format_meta_to_out(m) for _, m in raw_items]
    return FormatJobListOut(total=len(out_items), items=out_items)


@router.get('/format/jobs/{job_id}/download')
def download_composer_format_job(
    job_id: str,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """E53：下载指定租户重排作业的 `*_已规范排版.docx` 副本。"""
    tenant_id = int(current_user.tenant_id)
    job_dir = _resolve_tenant_format_job_dir(tenant_id, job_id)
    fmt_p = (job_dir / 'formatted.docx').resolve()
    meta_p = (job_dir / 'meta.json').resolve()
    if not fmt_p.is_relative_to(job_dir) or not fmt_p.is_file():
        raise HTTPException(
            status_code=404,
            detail={'code': 'FORMAT_JOB_NOT_FOUND', 'message': '排版结果文件不存在或已过期清理'},
        )
    out_filename = f"{job_id}_已规范排版.docx"
    if meta_p.is_file():
        try:
            meta = json.loads(meta_p.read_text(encoding='utf-8'))
            if isinstance(meta, dict) and meta.get('output_filename'):
                out_filename = str(meta['output_filename'])
        except Exception:
            pass

    record_audit(
        db,
        action='composer_format_download',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"composer_format:{job_id}",
    )
    return FileResponse(
        str(fmt_p),
        media_type=_DOCX_MIME,
        filename=out_filename,
    )


@router.delete('/format/jobs/{job_id}', response_model=OkResponse)
def delete_composer_format_job(
    job_id: str,
    current_user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OkResponse:
    """E53：物理清理当前租户的指定排版作业目录及副本（跨租户 404）。"""
    tenant_id = int(current_user.tenant_id)
    job_dir = _resolve_tenant_format_job_dir(tenant_id, job_id)
    shutil.rmtree(job_dir, ignore_errors=True)
    record_audit(
        db,
        action='composer_format_delete',
        tenant_id=tenant_id,
        user_id=current_user.get('id'),
        target=f"composer_format:{job_id}",
    )
    return OkResponse(ok=True, message='排版重排作业及相关副本已清理')
