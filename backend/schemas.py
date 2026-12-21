# -*- coding: utf-8 -*-
"""B2 · Pydantic v2 请求与响应强类型契约（严禁裸 dict 出路由）。

契约依据：INTERFACE.md §1 ~ §3 与 B2-backend路由层.md。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer

from backend.version import APP_VERSION
from core.privacy_sanitizer import is_contact_privacy_mask_enabled


# ── 0. 通用错误与基础响应 ─────────────────────────────────────────────────
class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    detail: ErrorDetail


class OkResponse(BaseModel):
    ok: bool = True
    message: str = 'ok'


# ── 1. /api/auth 契约 ────────────────────────────────────────────────────
class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class UserProfileOut(BaseModel):
    id: Optional[int] = None
    username: str
    display_name: str = ''
    role: str
    tenant_id: Optional[int] = None
    tenant_name: Optional[str] = None
    is_active: bool = True


class LoginResponse(BaseModel):
    token: str
    user: UserProfileOut


class ChangePasswordRequest(BaseModel):
    old_password: Optional[str] = None
    new_password: str = Field(min_length=6, max_length=128)


class HealthOut(BaseModel):
    status: str = 'ok'
    service: str = 'bidguard-agent'
    version: str = APP_VERSION
    show_demo_login: bool = False
    database: str = 'ok'


class TenantOut(BaseModel):
    id: int
    name: str
    is_active: bool = True
    created_at: Optional[str] = None


class TenantCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)


class TenantUpdateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)


class AdminUserOut(BaseModel):
    id: int
    username: str
    display_name: str = ''
    role: str
    tenant_id: int
    tenant_name: str = ''
    is_active: bool = True
    last_login_at: Optional[str] = None
    created_at: Optional[str] = None


class AdminUserCreateRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)
    display_name: str = Field(default='', max_length=128)
    role: str = 'member'
    tenant_id: int


class AdminUserUpdateRequest(BaseModel):
    username: Optional[str] = Field(default=None, max_length=64)
    display_name: Optional[str] = Field(default=None, max_length=128)
    role: Optional[str] = None
    tenant_id: Optional[int] = None
    is_active: Optional[bool] = None


class AdminUserResetPasswordRequest(BaseModel):
    new_password: str = Field(min_length=1, max_length=128)


# ── 2. /api/dashboard 契约 ───────────────────────────────────────────────
class DefenseMatrixItem(BaseModel):
    module: str
    title: str
    hit_count: int = 0
    status: str = 'ok'


class CountdownTaskItem(BaseModel):
    task_id: int
    title: str
    task_type: str
    status: str
    open_date: Optional[str] = None
    days_left: Optional[int] = None
    veto_count: int = 0
    warning_count: int = 0


class DashboardStatsOut(BaseModel):
    tenant_id: int
    total_projects: int = 0
    pre_check_count: int = 0
    radar_count: int = 0
    veto_intercepted_count: int = 0
    warning_count: int = 0
    deviation_tables_generated: int = 0
    star_recall_rate: float = 1.0
    expiring_certs_count: int = 0
    defense_matrix: list[DefenseMatrixItem] = Field(default_factory=list)
    countdown_alerts: list[CountdownTaskItem] = Field(default_factory=list)
    recent_tasks: list[BidTaskOut] = Field(default_factory=list)


# ── 3. /api/checks 契约 ──────────────────────────────────────────────────
class BidFindingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    task_id: int
    source_module: str
    code: str
    severity: str
    category: Optional[str] = None
    clause_no: Optional[str] = None
    quote: Optional[str] = None
    bid_quote: Optional[str] = None
    quote_offset: Optional[int] = None
    quote_verified: bool = True
    page: Optional[int] = None
    message: str
    suggestion: Optional[str] = None
    consequence: Optional[str] = None
    feedback: str = 'pending'
    feedback_note: Optional[str] = None
    detail_json: Optional[dict[str, Any]] = None
    created_at: Optional[str] = None


class PrivacyStatsOut(BaseModel):
    """E40 / E45：上传与脱敏只读统计（不展示明文敏感编号）。"""

    id_masked: int = 0
    bank_masked: int = 0
    phone_masked: int = 0
    email_masked: int = 0

    @model_serializer
    def _serialize_privacy_stats(self) -> dict[str, int]:
        out: dict[str, int] = {
            'id_masked': int(self.id_masked or 0),
            'bank_masked': int(self.bank_masked or 0),
        }
        if (
            is_contact_privacy_mask_enabled()
            or 'phone_masked' in self.model_fields_set
            or 'email_masked' in self.model_fields_set
            or int(self.phone_masked or 0) > 0
            or int(self.email_masked or 0) > 0
        ):
            out['phone_masked'] = int(self.phone_masked or 0)
            out['email_masked'] = int(self.email_masked or 0)
        return out


class BidTaskOut(BaseModel):
    id: int
    tenant_id: int
    user_id: Optional[int] = None
    task_type: str = 'pre_check'
    title: str
    status: str
    progress: int = 0
    stage_detail: Optional[str] = None
    tender_filename: Optional[str] = None
    bid_filename: Optional[str] = None
    tender_url: Optional[str] = None
    bid_url: Optional[str] = None
    error_msg: Optional[str] = None
    stats_json: Optional[dict[str, Any]] = None
    price_manual_json: Optional[dict[str, Any]] = None
    config_json: Optional[dict[str, Any]] = None
    llm_usage_json: Optional[dict[str, Any]] = None
    score_estimate_json: Optional[dict[str, Any]] = None
    privacy_stats: Optional[PrivacyStatsOut] = None
    delivered_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class BidTaskRenameRequest(BaseModel):
    title: str = Field(min_length=1, max_length=256)


class BidTaskListOut(BaseModel):
    total: int
    items: list[BidTaskOut] = Field(default_factory=list)


class BidTaskDetailOut(BaseModel):
    task: BidTaskOut
    findings: list[BidFindingOut] = Field(default_factory=list)


class FindingListOut(BaseModel):
    total: int
    items: list[BidFindingOut] = Field(default_factory=list)


class FindingFeedbackRequest(BaseModel):
    feedback: Literal['pending', 'accepted', 'rejected']
    feedback_note: Optional[str] = Field(default=None, max_length=500)


class PriceItemInput(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    qty: Decimal | float | int | str
    unit_price: Decimal | float | int | str
    total_price: Decimal | float | int | str


class PriceManualBackfillRequest(BaseModel):
    items: list[PriceItemInput] = Field(default_factory=list)
    table_total: Optional[Decimal | float | int | str] = None
    bid_total: Optional[Decimal | float | int | str] = None
    bid_total_upper: Optional[str] = None
    price_cap: Optional[Decimal | float | int | str] = None


class PriceManualBackfillOut(BaseModel):
    task_id: int
    status: str
    price_findings_count: int
    findings: list[BidFindingOut] = Field(default_factory=list)


class RunTaskTriggerOut(BaseModel):
    task_id: int
    status: str
    message: str


class ScoreEvidenceQuoteOut(BaseModel):
    quote: str = ''
    quote_verified: bool = False
    offset: Optional[int] = None
    page: Optional[int] = None


class ScoreVetoAlertOut(BaseModel):
    source_module: str
    code: str
    severity: str = 'error'
    clause_no: str = ''
    message: str
    suggestion: str = ''
    consequence: str = 'veto'


class ScoreCriterionItemOut(BaseModel):
    criterion_id: str
    section: str = ''
    factor: str
    category: str
    evaluation_mode: str
    max_score: str
    estimated_score: Optional[str] = None
    status: Literal['evaluated', 'pending_open_bid', 'veto_risk', 'need_llm'] = 'need_llm'
    status_reason: Optional[str] = None
    score_ratio_pct: Optional[float] = None
    deduction_reasons: list[str] = Field(default_factory=list)
    improvement_suggestions: list[str] = Field(default_factory=list)
    evidence_quotes: list[ScoreEvidenceQuoteOut] = Field(default_factory=list)


class ScorePriorityItemOut(BaseModel):
    criterion_id: str
    factor: str
    category: str
    max_score: str
    estimated_score: Optional[str] = None
    gap_score: str
    status: str
    action_summary: str
    f8_composer_hint: str = ''


class ScoreEstimateOut(BaseModel):
    task_id: int
    status: Literal['not_started', 'queued', 'running', 'completed', 'failed'] = 'completed'
    progress: int = 100
    stage_detail: str = ''
    error_msg: Optional[str] = None
    disclaimer: str = 'AI 质量自评预估（非最终评委实际打分）'
    llm_status: str = 'skipped'
    has_veto_risk: bool = False
    veto_alerts: list[ScoreVetoAlertOut] = Field(default_factory=list)
    total_declared_max_score: str = '100.00'
    items_sum_max_score: str = '0.00'
    assessed_max_score: str = '0.00'
    assessed_estimated_score: str = '0.00'
    assessed_ratio_pct: Optional[float] = None
    price_pending_max_score: str = '0.00'
    need_llm_max_score: str = '0.00'
    score_scale_warning: Optional[str] = None
    items: list[ScoreCriterionItemOut] = Field(default_factory=list)
    top_priorities: list[ScorePriorityItemOut] = Field(default_factory=list)
    updated_at: Optional[str] = None


# ── 4. /api/extract 契约 ─────────────────────────────────────────────────
class MatchedLedgerCertOut(BaseModel):
    id: int
    cert_name: str
    cert_no: Optional[str] = None
    valid_until: Optional[str] = None
    is_long_term: bool = False
    days_remaining: Optional[int] = None
    status: Literal['valid', 'expiring_soon', 'expired']
    has_attachment: bool = False
    attachment_name: Optional[str] = None


class RequiredCertItemOut(BaseModel):
    cert_name: str
    category: str
    requirement_level: Literal['mandatory', 'bonus'] = 'mandatory'
    source_section: str
    quote: str
    quote_verified: bool = True
    offset: Optional[int] = None
    page: Optional[int] = None
    score_hint: Optional[str] = None
    ledger_status: Literal['valid', 'expiring_soon', 'expired', 'not_in_ledger'] = 'not_in_ledger'
    matched_cert: Optional[MatchedLedgerCertOut] = None
    matched_count: int = 0


class CertLedgerSummaryOut(BaseModel):
    total: int = 0
    mandatory_count: int = 0
    bonus_count: int = 0
    valid_count: int = 0
    expiring_soon_count: int = 0
    expired_count: int = 0
    not_in_ledger_count: int = 0
    reference_date: str
    reference_date_source: Literal['open_date', 'today'] = 'today'


class BlindBidRequirementItemOut(BaseModel):
    category: str
    summary: str
    clause_no: str = ''
    quote: str = ''
    quote_verified: bool = True
    offset: int = 0
    page: Optional[int] = None
    recommended_rule: Optional[str] = None


class BlindBidInfoOut(BaseModel):
    is_blind_bid: bool = False
    requirements: list[BlindBidRequirementItemOut] = Field(default_factory=list)
    recommended_rules: list[str] = Field(default_factory=list)
    toc_forbidden: bool = False
    style_forbidden: bool = False
    no_images_strict: bool = False
    image_ban_scope: str = 'none'


class ExtractChecklistOut(BaseModel):
    filename: str
    source_type: str
    pages: int = 1
    chars: int = 0
    open_date: Optional[str] = None
    open_date_source: Optional[str] = None
    open_date_quote: Optional[str] = None
    llm_status: str = 'skipped'
    chapters: list[dict[str, Any]] = Field(default_factory=list)
    marked_clauses: list[dict[str, Any]] = Field(default_factory=list)
    invalid_bid_clauses: list[dict[str, Any]] = Field(default_factory=list)
    qualification_hits: list[dict[str, Any]] = Field(default_factory=list)
    compliance_hits: list[dict[str, Any]] = Field(default_factory=list)
    eval_chapter: Optional[dict[str, Any]] = None
    scoring_tables: list[dict[str, Any]] = Field(default_factory=list)
    scoring_prose: list[dict[str, Any]] = Field(default_factory=list)
    llm_structured: list[dict[str, Any]] = Field(default_factory=list)
    required_certificates: list[RequiredCertItemOut] = Field(default_factory=list)
    cert_ledger_summary: Optional[CertLedgerSummaryOut] = None
    blind_bid_info: Optional[BlindBidInfoOut] = None
    privacy_stats: Optional[PrivacyStatsOut] = None


# ── 5. /api/deviation 契约 ───────────────────────────────────────────────
class DeviationExportOut(BaseModel):
    task_id: int
    download_url: str
    output_filename: str
    total_rows: int = 0
    no_deviation_count: int = 0
    negative_deviation_count: int = 0
    missing_count: int = 0
    contradiction_count: int = 0
    rows: list[dict[str, Any]] = Field(default_factory=list)


# ── 6. /api/radar 契约 ───────────────────────────────────────────────────
class SuspiciousParamOut(BaseModel):
    quote: str
    offset: int = 0
    page: Optional[int] = None
    exclusive_type: str
    confidence: float = 0.8
    reason: str
    quote_verified: bool = True
    llm_status: str = 'skipped'


class RadarConclusionOut(BaseModel):
    recommendation: str
    summary: str


class RadarScanOut(BaseModel):
    task_id: int
    title: str
    open_date: Optional[str] = None
    open_date_source: Optional[str] = None
    open_date_quote: Optional[str] = None
    llm_status: str
    suspicious_params: list[SuspiciousParamOut] = Field(default_factory=list)
    conclusion: RadarConclusionOut

# ── 7. /api/qa 契约 ──────────────────────────────────────────────────────
class QaSessionCreateRequest(BaseModel):
    task_id: Optional[int] = None
    title: Optional[str] = Field(default=None, max_length=256)
    tender_path: Optional[str] = None
    bid_path: Optional[str] = None


class QaSessionRenameRequest(BaseModel):
    title: str = Field(min_length=1, max_length=256)


class QaAttachmentOut(BaseModel):
    attachment_id: str
    filename: str
    ext: str
    size_bytes: int
    is_image: bool = False
    ocr_chars: int = 0
    has_text: bool = False
    privacy_stats: Optional[PrivacyStatsOut] = None
    uploaded_at: Optional[str] = None


class QaAskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    max_rounds: Optional[int] = Field(default=None, ge=1, le=12)
    reasoning_effort: Optional[str] = None
    attachment_ids: list[str] = Field(default_factory=list)


class QaQuoteOut(BaseModel):
    source: str
    quote: str
    offset: Optional[int] = None
    page: Optional[int] = None
    quote_verified: bool = True
    note: Optional[str] = None
    attachment_id: Optional[str] = None
    attachment_name: Optional[str] = None


class QaAskResponseOut(BaseModel):
    session_id: int
    mode: str
    question: str
    answer: str
    quotes: list[QaQuoteOut] = Field(default_factory=list)
    steps: list[dict[str, Any]] = Field(default_factory=list)
    rounds_used: int = 1
    terminated_by_max_rounds: bool = False
    grounded: bool = True
    fast_path: bool = False
    route: Optional[str] = None


class QaSessionOut(BaseModel):
    id: int
    tenant_id: int
    user_id: Optional[int] = None
    task_id: Optional[int] = None
    title: str
    tender_path: Optional[str] = None
    bid_path: Optional[str] = None
    messages_json: list[dict[str, Any]] = Field(default_factory=list)
    attachments: list[QaAttachmentOut] = Field(default_factory=list)
    suggested_questions: list[str] = Field(default_factory=list)
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class QaLastTurnWithdrawOut(BaseModel):
    session_id: int
    withdrawn_question: str = ''
    withdrawn_attachment_ids: list[str] = Field(default_factory=list)
    remaining_messages: int = 0


# ── 8. /api/rules 契约 ───────────────────────────────────────────────────
class CustomRedlineItem(BaseModel):
    keyword: str = Field(min_length=1, max_length=128)
    severity: Literal['error', 'warning', 'info'] = 'error'
    consequence: Literal['veto', 'deduction', 'bonus', 'none'] = 'veto'


class BidRuleConfigUpsertRequest(BaseModel):
    name: str = Field(default='默认核查规则', max_length=128)
    price_cap: Optional[Decimal] = None
    open_date: Optional[date] = None
    buyer_name: Optional[str] = Field(default=None, max_length=256)
    required_social_months_json: list[str] = Field(default_factory=list)
    custom_redlines_json: list[CustomRedlineItem] = Field(default_factory=list)
    is_default: bool = True


class BidRuleConfigOut(BaseModel):
    id: int
    tenant_id: int
    name: str
    price_cap: Optional[str] = None
    open_date: Optional[str] = None
    buyer_name: Optional[str] = None
    required_social_months_json: list[str] = Field(default_factory=list)
    custom_redlines_json: list[dict[str, Any]] = Field(default_factory=list)
    is_default: bool = True
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class CertificateUpsertRequest(BaseModel):
    cert_name: str = Field(min_length=1, max_length=256)
    cert_no: Optional[str] = Field(default=None, max_length=128)
    valid_until: Optional[date] = None
    is_long_term: bool = False
    warn_days: int = Field(default=30, ge=1, le=365)
    remark: Optional[str] = Field(default=None, max_length=500)


class CertificateOut(BaseModel):
    id: int
    tenant_id: int
    cert_name: str
    cert_no: Optional[str] = None
    valid_until: Optional[str] = None
    is_long_term: bool = False
    warn_days: int = 30
    days_remaining: Optional[int] = None
    is_expired: bool = False
    is_expiring_soon: bool = False
    remark: Optional[str] = None
    attachment_name: Optional[str] = None
    attachment_size: Optional[int] = None
    has_attachment: bool = False
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class CertificateParseOut(BaseModel):
    cert_name_hint: Optional[str] = None
    cert_name_source: Optional[Literal['ocr', 'filename_fallback']] = None
    cert_no_hint: Optional[str] = None
    valid_until_hint: Optional[str] = None
    is_long_term_hint: bool = False
    ocr_chars: int = 0
    text_excerpt: str = ''

# ── 9. /api/reports 契约 ─────────────────────────────────────────────────
class AuditLogItemOut(BaseModel):
    id: int
    tenant_id: Optional[int] = None
    user_id: Optional[int] = None
    action: str
    target: Optional[str] = None
    detail_json: Optional[dict[str, Any]] = None
    ip: Optional[str] = None
    created_at: Optional[str] = None


class AuditLogListOut(BaseModel):
    total: int
    items: list[AuditLogItemOut] = Field(default_factory=list)


# ── 10. /api/model-config 契约 ───────────────────────────────────────────
class ModelCustomPricingItem(BaseModel):
    """E55：单个模型的自定义参考单价（单位：元 / 百万 Tokens，Decimal 字符串化）。"""
    model_config = ConfigDict(extra='ignore')

    prompt_per_1m: Optional[str] = None
    completion_per_1m: Optional[str] = None

    @field_validator('prompt_per_1m', 'completion_per_1m', mode='before')
    @classmethod
    def _validate_unit_price(cls, value: Any) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError('单价必须为非负有限数字')
        if isinstance(value, (int, float, Decimal)):
            value = str(value)
        if not isinstance(value, str):
            raise ValueError('单价必须为非负有限数字')
        text = value.strip()
        if not text:
            return None
        try:
            dec = Decimal(text)
        except (InvalidOperation, ValueError):
            raise ValueError('单价必须为合法数字')
        if not dec.is_finite() or dec < 0:
            raise ValueError('单价必须为非负有限数字')
        if dec > Decimal('100000'):
            raise ValueError('单价不能超过 100000 元 / 百万 Tokens')
        exponent = dec.as_tuple().exponent
        if isinstance(exponent, int) and exponent < -6:
            raise ValueError('单价最多保留 6 位小数')
        out = format(dec, 'f')
        if '.' in out:
            out = out.rstrip('0').rstrip('.')
        return out or '0'


class ModelConfigUpsertRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')

    base_url: str = Field(min_length=1, max_length=256)
    api_key: Optional[str] = Field(default=None, max_length=512)
    model_flash: str = Field(min_length=1, max_length=128)
    model_flagship: Optional[str] = Field(default=None, max_length=128)
    model_embedding: Optional[str] = Field(default=None, max_length=128)
    supports_reasoning_effort: bool = False
    supports_vision: bool = False
    # E55：None 表示保留库内旧值；显式传入字典（含 {}）表示覆盖
    custom_pricing: Optional[dict[str, ModelCustomPricingItem]] = None

    @field_validator('custom_pricing')
    @classmethod
    def _validate_custom_pricing_map(
        cls, value: Optional[dict[str, ModelCustomPricingItem]],
    ) -> Optional[dict[str, ModelCustomPricingItem]]:
        if value is None:
            return None
        cleaned: dict[str, ModelCustomPricingItem] = {}
        for raw_name, item in value.items():
            name = str(raw_name or '').strip()
            if not name:
                continue
            if len(name) > 128:
                raise ValueError('模型名称长度不能超过 128 个字符')
            cleaned[name] = item
        if len(cleaned) > 16:
            raise ValueError('custom_pricing 最多配置 16 个模型')
        return cleaned


class ModelConfigOut(BaseModel):
    configured: bool = False
    base_url: str = ''
    api_key_masked: str = ''
    api_key_last4: str = ''
    model_flash: str = ''
    model_flagship: str = ''
    model_embedding: str = ''
    supports_reasoning_effort: bool = False
    supports_vision: bool = False
    custom_pricing: dict[str, ModelCustomPricingItem] = Field(default_factory=dict)
    default_pricing_catalog: dict[str, Any] = Field(default_factory=dict)
    updated_at: Optional[str] = None


class ModelConfigTestOut(BaseModel):
    ok: bool
    latency_ms: int = 0
    model: str
    message: str
    embedding_ok: Optional[bool] = None
    embedding_message: Optional[str] = None


# ── 11. /api/similarity 契约（E36 多标书交叉比对）─────────────────────────
class SimilarityBidderOut(BaseModel):
    index: int
    label: str
    group_name: str = '默认组'
    filename: str
    chars: int = 0
    net_chars: int = 0
    pages: int = 1
    metadata: dict[str, Any] = Field(default_factory=dict)
    media_count: int = 0
    bid_total: Optional[str] = None


class SimilarityPairOut(BaseModel):
    a_index: int
    b_index: int
    a_label: str
    b_label: str
    group_name: str = '默认组'
    net_similarity_pct: float = 0.0
    raw_similarity_pct: float = 0.0
    risk_level: Literal['low', 'medium', 'high'] = 'low'
    shared_image_count: int = 0
    shared_passage_count: int = 0
    shared_passages: list[dict[str, Any]] = Field(default_factory=list)


class SimilarityFindingOut(BaseModel):
    code: str
    severity: Literal['error', 'warning', 'info'] = 'warning'
    dimension: str
    a_label: str
    b_label: str
    message: str
    detail: dict[str, Any] = Field(default_factory=dict)


class SimilarityAiReviewMatchOut(BaseModel):
    a_label: str = ''
    b_label: str = ''
    similarity_type: str = 'semantic_isomorphism'
    reason: str = ''
    a_quote: str = ''
    b_quote: str = ''
    quote_verified: bool = True


class SimilarityAiReviewOut(BaseModel):
    status: str = 'skipped'
    summary: str = ''
    semantic_matches: list[SimilarityAiReviewMatchOut] = Field(default_factory=list)
    false_positive_notes: list[str] = Field(default_factory=list)


class SimilarityReportSummaryOut(BaseModel):
    id: int
    tenant_id: int
    user_id: Optional[int] = None
    title: str
    status: str = 'completed'
    progress: int = 100
    stage_detail: str = ''
    error_msg: Optional[str] = None
    tender_filename: Optional[str] = None
    bidder_count: int = 0
    max_similarity_pct: float = 0.0
    risk_level: Literal['low', 'medium', 'high'] = 'low'
    finding_count: int = 0
    created_at: Optional[str] = None


class SimilarityReportDetailOut(SimilarityReportSummaryOut):
    bidders: list[SimilarityBidderOut] = Field(default_factory=list)
    pair_matrix: list[SimilarityPairOut] = Field(default_factory=list)
    findings: list[SimilarityFindingOut] = Field(default_factory=list)
    ai_review: Optional[SimilarityAiReviewOut] = None
    custom_keywords: list[str] = Field(default_factory=list)
    groups_summary: list[dict[str, Any]] = Field(default_factory=list)
    skipped_groups: list[dict[str, Any]] = Field(default_factory=list)
    keyword_hits_summary: list[dict[str, Any]] = Field(default_factory=list)
    export_url: str = ''


class SimilarityReportListOut(BaseModel):
    total: int = 0
    items: list[SimilarityReportSummaryOut] = Field(default_factory=list)


# ── 12. /api/composer 与 /clean-bid 契约（E37 + E38）─────────────────────
class SkillLayoutSpecSchema(BaseModel):
    cover_style: Literal['gov_clean', 'navy_business', 'tech_modern'] = 'gov_clean'
    font_zh: str = '仿宋'
    heading_font_zh: str = '黑体'
    font_size_pt: float = 11.5
    line_spacing: float = 1.35
    accent_color_hex: str = '0F172A'
    table_header_bg: str = 'F1F5F9'
    include_toc: bool = True
    append_checklist_at_end: bool = False
    target_section_words: int = 500
    tone: Literal['formal_gov', 'technical_deep', 'concise_direct'] = 'formal_gov'


class ComposerSkillOut(BaseModel):
    id: int
    tenant_id: int
    user_id: Optional[int] = None
    name: str
    description: str = ''
    biz_line: str = 'general'
    source_type: str = 'custom'
    source_url: Optional[str] = None
    writing_instructions: str = ''
    layout_spec: SkillLayoutSpecSchema = Field(default_factory=SkillLayoutSpecSchema)
    is_builtin: bool = False
    is_default: bool = False
    created_at: Optional[str] = None


class ComposerSkillListOut(BaseModel):
    total: int = 0
    items: list[ComposerSkillOut] = Field(default_factory=list)


class ComposerSkillUpsertRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    description: str = ''
    biz_line: str = 'general'
    writing_instructions: str = Field(..., min_length=1)
    layout_spec: dict[str, Any] = Field(default_factory=dict)
    is_default: bool = False


class SkillImportUrlRequest(BaseModel):
    url_or_repo: str = Field(..., min_length=3, max_length=512)
    allow_gitee_fallback: bool = True


class SkillImportPreviewOut(BaseModel):
    name: str
    description: str = ''
    biz_line: str = 'general'
    source_type: str = 'github'
    source_url: Optional[str] = None
    writing_instructions: str = ''
    layout_spec: SkillLayoutSpecSchema = Field(default_factory=SkillLayoutSpecSchema)
    fetched_from_provider: str = ''
    used_fallback: bool = False


class IndicatorScoringRefOut(BaseModel):
    typical_points: list[str] = Field(default_factory=list)
    weight_hint: str = ''
    high_score_tips: str = ''


class IndicatorMediaAssetOut(BaseModel):
    asset_id: str
    line: str = 'common'
    indicator_id: str
    caption: str = ''
    feature_tags: list[str] = Field(default_factory=list)
    filename: str = ''
    ext: str = 'png'
    size_bytes: int = 0
    width: Optional[int] = None
    height: Optional[int] = None
    created_at: Optional[str] = None
    media_url: str = ''


class IndicatorMediaListOut(BaseModel):
    line: str = 'common'
    indicator_id: str
    total: int = 0
    items: list[IndicatorMediaAssetOut] = Field(default_factory=list)


class IndicatorEntryOut(BaseModel):
    indicator_id: str
    line: str = 'common'
    category: str = '技术方案'
    indicator_name: str
    standard_response: str
    scoring_ref: IndicatorScoringRefOut = Field(default_factory=IndicatorScoringRefOut)
    param_slots: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    source_ref: str = ''
    media_assets: list[IndicatorMediaAssetOut] = Field(default_factory=list)


class LineScoringSummaryOut(BaseModel):
    dimension: str
    typical_weight: str = ''
    key_focus: str = ''


class BizLineIndicatorOverviewOut(BaseModel):
    biz_line: str = 'general'
    biz_line_label: str = ''
    included_lines: list[str] = Field(default_factory=list)
    review_status: str = 'pending_human_review'
    reviewed_notes: list[str] = Field(default_factory=list)
    total_indicators: int = 0
    line_scoring_summary: list[LineScoringSummaryOut] = Field(default_factory=list)
    indicators: list[IndicatorEntryOut] = Field(default_factory=list)


class IndicatorLineDetailOut(BaseModel):
    line: str
    display_name: str
    description: str = ''
    is_builtin: bool = False
    review_status: str = 'pending_human_review'
    reviewed_at: Optional[str] = None
    reviewed_by: Optional[str] = None
    content_hash: str = ''
    total_indicators: int = 0
    pending_slot_count: int = 0
    line_scoring_summary: list[LineScoringSummaryOut] = Field(default_factory=list)
    indicators: list[IndicatorEntryOut] = Field(default_factory=list)


class IndicatorLineListOut(BaseModel):
    total: int = 0
    items: list[IndicatorLineDetailOut] = Field(default_factory=list)


class IndicatorLineCreateRequest(BaseModel):
    line: str = Field(..., min_length=2, max_length=24)
    display_name: str = Field(..., min_length=1, max_length=128)
    description: str = Field(default='', max_length=500)
    line_scoring_summary: list[LineScoringSummaryOut] = Field(default_factory=list)


class IndicatorEntryUpsertRequest(BaseModel):
    line: str = Field(..., min_length=2, max_length=24)
    indicator_id: Optional[str] = Field(default=None, max_length=64)
    category: str = Field(default='技术方案', min_length=1, max_length=64)
    indicator_name: str = Field(..., min_length=1, max_length=160)
    standard_response: str = Field(..., min_length=1, max_length=8000)
    scoring_ref: IndicatorScoringRefOut = Field(default_factory=IndicatorScoringRefOut)
    param_slots: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    source_ref: str = Field(default='', max_length=300)


class IndicatorEntryUpsertOut(BaseModel):
    line: str = 'common'
    entry: IndicatorEntryOut
    created: bool = True
    money_sanitized: bool = False
    review_status: str = 'pending_human_review'
    line_review_status: str = 'pending_human_review'
    pending_slot_count: int = 0
    content_hash: str = ''


class IndicatorApproveRequest(BaseModel):
    line: str = Field(..., min_length=2, max_length=24)
    review_note: Optional[str] = Field(default=None, max_length=500)


class ComposerDraftMediaSelectionItem(BaseModel):
    section_id: Optional[str] = Field(default=None, max_length=64)
    block_id: Optional[str] = Field(default=None, max_length=64)
    indicator_id: str = Field(..., min_length=1, max_length=64)
    asset_id: str = Field(..., min_length=1, max_length=64)
    selected: bool = True


class ComposerDraftMediaSelectionsRequest(BaseModel):
    selections: list[ComposerDraftMediaSelectionItem] = Field(default_factory=list, max_length=200)


class ComposerTemplateUpdateRequest(BaseModel):
    template_mode: Literal['style_only', 'cover_and_style']
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)


class ComposerTemplateOut(BaseModel):
    template_id: str
    name: str
    original_filename: str
    template_mode: Literal['style_only', 'cover_and_style'] = 'cover_and_style'
    auto_recommended_mode: Literal['style_only', 'cover_and_style'] = 'cover_and_style'
    body_samples: int = 0
    style_summary: str = ''
    style_profile_spec: Optional[dict[str, Any]] = None
    style_evidence: list[dict[str, Any]] = Field(default_factory=list)
    has_toc: bool = False
    placeholders_detected: list[str] = Field(default_factory=list)
    unknown_placeholders: list[str] = Field(default_factory=list)
    has_header_footer: bool = False
    uploaded_by: Optional[str] = None
    created_at: Optional[str] = None
    size_bytes: int = 0


class ComposerTemplateListOut(BaseModel):
    total: int = 0
    items: list[ComposerTemplateOut] = Field(default_factory=list)


class ComposeDraftSummaryOut(BaseModel):
    id: int
    tenant_id: int
    user_id: Optional[int] = None
    skill_id: Optional[int] = None
    skill_name: str = ''
    template_id: Optional[str] = None
    template_name: Optional[str] = None
    template_mode: Optional[str] = None
    biz_line: str = 'general'
    use_indicator_library: bool = False
    blind_bid_mode: bool = False
    compose_scope: Literal['full', 'section'] = 'full'
    target_section_topic: Optional[str] = None
    density_preset: str = 'standard'
    table_density: str = 'rich'
    bid_role: Literal['main', 'backup'] = 'backup'
    title: str
    status: str = 'completed'
    progress: int = 100
    stage_detail: str = ''
    error_msg: Optional[str] = None
    tender_filename: str
    compose_mode: Literal['skeleton_v1', 'knowledge_draft_v2'] = 'skeleton_v1'
    project_name: str = ''
    project_code: str = ''
    open_date: Optional[str] = None
    price_cap: Optional[str] = None
    manual_item_count: int = 0
    scoring_fill_mode: str = 'outline_stub'
    ai_status: str = 'skipped'
    stats: dict[str, Any] = Field(default_factory=dict)
    download_url: str = ''
    created_at: Optional[str] = None


class ComposeDraftDetailOut(ComposeDraftSummaryOut):
    blueprint: dict[str, Any] = Field(default_factory=dict)


class ComposeDraftListOut(BaseModel):
    total: int = 0
    items: list[ComposeDraftSummaryOut] = Field(default_factory=list)


class CleanBidExportRequest(BaseModel):
    replacements: dict[int, str] = Field(default_factory=dict)
    finding_ids: Optional[list[int]] = None


class CleanBidAppliedItemOut(BaseModel):
    finding_id: Optional[int] = None
    code: str = ''
    clause_no: str = ''
    old_text: str = ''
    new_text: str = ''
    occurrences: int = 0


class CleanBidPendingItemOut(BaseModel):
    finding_id: Optional[int] = None
    code: str = ''
    severity: str = 'warning'
    clause_no: str = ''
    quote: str = ''
    message: str = ''
    suggestion: str = ''
    reason: str = ''


class CleanBidExportOut(BaseModel):
    task_id: int
    output_filename: str
    output_path: str
    download_url: str
    applied_count: int = 0
    manual_pending_count: int = 0
    applied_items: list[CleanBidAppliedItemOut] = Field(default_factory=list)
    manual_pending_items: list[CleanBidPendingItemOut] = Field(default_factory=list)


class FormatMarginsSchema(BaseModel):
    top: float = Field(default=37.0, ge=10.0, le=45.0)
    bottom: float = Field(default=35.0, ge=10.0, le=45.0)
    left: float = Field(default=28.0, ge=10.0, le=45.0)
    right: float = Field(default=26.0, ge=10.0, le=45.0)


class FormatHeadingLevelSchema(BaseModel):
    font_zh: str = Field(default='黑体', min_length=1, max_length=40)
    size_pt: float = Field(default=16.0, ge=10.5, le=26.0)
    bold: bool = True
    space_before_pt: float = Field(default=12.0, ge=0.0, le=36.0)
    space_after_pt: float = Field(default=6.0, ge=0.0, le=24.0)
    color_hex: str = Field(default='0F172A', min_length=6, max_length=7)


class FormatHeadingsSchema(BaseModel):
    h1: FormatHeadingLevelSchema = Field(default_factory=FormatHeadingLevelSchema)
    h2: FormatHeadingLevelSchema = Field(default_factory=lambda: FormatHeadingLevelSchema(size_pt=14.0, space_before_pt=8.0, space_after_pt=4.0))
    h3: FormatHeadingLevelSchema = Field(default_factory=lambda: FormatHeadingLevelSchema(font_zh='仿宋', size_pt=14.0, space_before_pt=6.0, space_after_pt=3.0))
    h4: FormatHeadingLevelSchema = Field(default_factory=lambda: FormatHeadingLevelSchema(font_zh='仿宋', size_pt=12.0, space_before_pt=4.0, space_after_pt=2.0))


class FormatBodySchema(BaseModel):
    font_zh: str = Field(default='仿宋', min_length=1, max_length=40)
    font_en: str = Field(default='Times New Roman', min_length=1, max_length=40)
    size_pt: float = Field(default=12.0, ge=9.0, le=16.0)
    line_spacing: float = Field(default=1.5, ge=1.0, le=2.5)
    first_line_indent_chars: float = Field(default=2.0, ge=0.0, le=4.0)
    space_before_pt: float = Field(default=0.0, ge=0.0, le=18.0)
    space_after_pt: float = Field(default=4.0, ge=0.0, le=18.0)


class FormatTableSchema(BaseModel):
    separate_font_size: bool = True
    preserve_existing_smaller_font: bool = True
    font_zh: str = Field(default='仿宋', min_length=1, max_length=40)
    size_pt: float = Field(default=9.5, ge=7.5, le=12.0)
    repeat_header_row: bool = True
    prevent_row_split: bool = True


class FormatHeaderFooterSchema(BaseModel):
    apply_header_footer: bool = False
    header_text: str = Field(default='', max_length=100)
    show_page_number: bool = True
    different_first_page: bool = True


class FormatProtectionSchema(BaseModel):
    protect_cover_zone: bool = True
    protect_landscape_sections: bool = True
    protect_media_paragraphs: bool = True
    protect_list_numbering: bool = True
    protect_fields_and_bookmarks: bool = True
    blind_mode_strip: bool = False


class DocLayoutSpecSchema(BaseModel):
    preset_id: str = 'gov_standard'
    preset_name: str = ''
    description: str = ''
    paper_size: str = 'A4'
    margins_mm: FormatMarginsSchema = Field(default_factory=FormatMarginsSchema)
    headings: FormatHeadingsSchema = Field(default_factory=FormatHeadingsSchema)
    body: FormatBodySchema = Field(default_factory=FormatBodySchema)
    table: FormatTableSchema = Field(default_factory=FormatTableSchema)
    header_footer: FormatHeaderFooterSchema = Field(default_factory=FormatHeaderFooterSchema)
    protection: FormatProtectionSchema = Field(default_factory=FormatProtectionSchema)
    insert_toc_if_missing: bool = False


class FormatPresetOut(BaseModel):
    preset_id: str
    preset_name: str
    description: str = ''
    spec: DocLayoutSpecSchema


class FormatPresetListOut(BaseModel):
    presets: list[FormatPresetOut] = Field(default_factory=list)
    cn_font_size_pt_map: dict[str, float] = Field(default_factory=dict)


class FormatEvidenceItemOut(BaseModel):
    field_key: str
    summary: str
    quote: str = ''
    quote_verified: bool = True
    source: str = 'regex'


class FormatExtractSpecOut(BaseModel):
    preset_id: str = 'gov_standard'
    extraction_mode: Literal['tender_llm', 'tender_regex', 'preset_fallback'] = 'preset_fallback'
    spec: DocLayoutSpecSchema
    field_sources: dict[str, dict[str, Any]] = Field(default_factory=dict)
    evidence_items: list[FormatEvidenceItemOut] = Field(default_factory=list)
    matched_window_count: int = 0


class FormatIntegrityCheckOut(BaseModel):
    passed: bool = True
    pre_text_chars: int = 0
    post_text_chars: int = 0
    pre_text_sha256: str = ''
    post_text_sha256: str = ''
    pre_image_count: int = 0
    post_image_count: int = 0
    pre_table_count: int = 0
    post_table_count: int = 0
    pre_unique_tc_count: int = 0
    post_unique_tc_count: int = 0
    pre_num_pr_count: int = 0
    post_num_pr_count: int = 0
    pre_bookmark_count: int = 0
    post_bookmark_count: int = 0
    pre_field_count: int = 0
    post_field_count: int = 0


class FormatAuditReportOut(BaseModel):
    elapsed_ms: int = 0
    integrity_check: FormatIntegrityCheckOut = Field(default_factory=FormatIntegrityCheckOut)
    modified_counts: dict[str, int] = Field(default_factory=dict)
    protected_counts: dict[str, int] = Field(default_factory=dict)
    protected_samples: list[dict[str, str]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class FormatJobOut(BaseModel):
    job_id: str
    source_filename: str
    output_filename: str
    preset_id: str = 'gov_standard'
    size_bytes: int = 0
    elapsed_ms: int = 0
    created_at: str
    download_url: str
    audit_report: FormatAuditReportOut


class FormatJobListOut(BaseModel):
    total: int = 0
    items: list[FormatJobOut] = Field(default_factory=list)


# ── E56 · Word 样稿样式自动吸取响应契约 ────────────────────────────────────
class FormatSampleEvidenceItemOut(BaseModel):
    field: str
    summary: str
    sample_count: int = 0
    confidence: Literal['high', 'medium', 'low', 'fallback'] = 'fallback'


class FormatSampleSkillPatchOut(BaseModel):
    font_zh: str
    heading_font_zh: str
    font_size_pt: float
    line_spacing: float
    include_toc: bool = False


class FormatSampleStatsOut(BaseModel):
    body_samples: int = 0
    table_samples: int = 0
    h1_samples: int = 0
    h2_samples: int = 0
    h3_samples: int = 0
    h4_samples: int = 0
    margins_source: str = 'fallback'
    warnings: list[str] = Field(default_factory=list)


class FormatSampleStyleOut(BaseModel):
    preset_id: str
    source_filename: str
    spec: DocLayoutSpecSchema
    skill_patch: FormatSampleSkillPatchOut
    has_header_footer: bool = False
    has_toc: bool = False
    stats: FormatSampleStatsOut
    evidence: list[FormatSampleEvidenceItemOut] = Field(default_factory=list)


# ── E54 · 全链路 LLM Token 用量与参考成本统计响应契约 ───────────────────────
class LlmUsageTenantItemOut(BaseModel):
    tenant_id: int
    tenant_name: str
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost: Optional[str] = None
    estimated_cost_exact: Optional[str] = None
    unpriced_calls: int = 0


class LlmUsageModuleItemOut(BaseModel):
    module: str
    module_label: str
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost: Optional[str] = None
    estimated_cost_exact: Optional[str] = None
    unpriced_calls: int = 0


class LlmUsageModelItemOut(BaseModel):
    model_name: str
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost: Optional[str] = None
    estimated_cost_exact: Optional[str] = None
    priced_calls: int = 0
    unpriced_calls: int = 0
    pricing_matched: bool = False
    unit_prompt_price: Optional[str] = None
    unit_completion_price: Optional[str] = None
    pricing_unit: str = 'per_1m_tokens'
    pricing_source: Literal['catalog', 'custom', 'unpriced'] = 'unpriced'
    currency: str = 'CNY'


class LlmUsageDailyItemOut(BaseModel):
    date: str
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost: Optional[str] = None
    estimated_cost_exact: Optional[str] = None
    unpriced_calls: int = 0


class LlmUsageSummaryOut(BaseModel):
    scope: Literal['tenant', 'all'] = 'tenant'
    days: int = 30
    module_filter: Optional[str] = None
    total_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost: Optional[str] = None
    estimated_cost_exact: Optional[str] = None
    currency: str = 'CNY'
    pricing_unit: str = 'per_1m_tokens'
    priced_calls: int = 0
    unpriced_calls: int = 0
    estimated_token_calls: int = 0
    by_tenant: list[LlmUsageTenantItemOut] = Field(default_factory=list)
    by_module: list[LlmUsageModuleItemOut] = Field(default_factory=list)
    by_model: list[LlmUsageModelItemOut] = Field(default_factory=list)
    daily_trend: list[LlmUsageDailyItemOut] = Field(default_factory=list)
    pricing_catalog: dict[str, Any] = Field(default_factory=dict)
    pricing_disclaimer: str = (
        '费用基于 config/models.yaml 参考单价或用户自定义单价估算（优先采用用户自定义单价，单位：元 / 百万 Tokens）；'
        '未配置单价的模型仅统计 Token，实际以网关账单为准；预设模型的自定义单价覆盖在历史汇总看板中不单独拆分。'
    )


DashboardStatsOut.model_rebuild()
