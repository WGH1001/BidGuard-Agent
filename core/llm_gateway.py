# -*- coding: utf-8 -*-
"""T5 / T60 / E12 / E22 / E24 / E55 模型网关 [Gemini-Flash] —— 业务代码与模型/部署形态之间的唯一隔断层

实现规格（既有签名不得破坏）：
    get_llm_client(env=None) -> LLMClient
    build_client_from_user_config(base_url, api_key, model_flash, model_flagship=None, supports_reasoning_effort=False, model_embedding=None, supports_vision=False, custom_pricing=None) -> LLMClient
    encode_image_for_vlm(file_path, max_edge=2048, target_bytes=2*1024*1024) -> dict
    LLMClient.chat(messages, model_tier='flagship', max_tokens=None, reasoning_effort=None, temperature=None) -> LLMResponse
    LLMClient.chat_stream(messages, model_tier='flagship', max_tokens=None) -> Iterator[dict]
    LLMClient.embed(texts) -> list[list[float]]
    LLMClient.total_usage() -> dict   # 累计用量
"""
import base64
import copy
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import inspect
import ipaddress
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Iterator, Optional
from urllib.parse import urlparse
import yaml

from core.interfaces import LLMResponse
from core.privacy_sanitizer import sanitize_chat_messages, sanitize_text

CONFIG_PATH = Path(__file__).resolve().parents[1] / 'config' / 'models.yaml'

# E22 §2.1：思考相关参数键集合与内部非透传配置键集合
_THINKING_PARAM_KEYS = (
    'reasoning_effort',
    'thinking',
    'thinking_budget',
    'enable_thinking',
)
_INTERNAL_CHAT_OPTION_KEYS = (
    'max_tokens',
    'reasoning_effort_map',
)

# E22 §2.1：组合条件识别上游对思考参数的 400 拒绝（思考参数关键词 AND 拒绝语义词）
_THINKING_KEYWORDS_CF = (
    'reasoning_effort',
    'enable_thinking',
    'thinking_budget',
    'thinking',
)
_REJECT_SEMANTIC_WORDS_CF = (
    'invalid',
    'unsupported',
    'unknown',
    'not support',
    'unrecognized',
    'unexpected keyword',
    'extra fields',
    '非法',
    '无效',
    '不支持',
    '未知参数',
)

# E24 §2.4：组合条件识别上游对 VLM 视觉输入（image_url）的拒绝
_VISION_KEYWORDS_CF = (
    'image_url',
    'vision',
    'multimodal',
    'image input',
    'image_input',
    'image type',
    'image content',
    '图片',
    '图像',
    '视觉',
    '多模态',
)


def encode_image_for_vlm(
    file_path: str | Path,
    max_edge: int = 2048,
    target_bytes: int = 2 * 1024 * 1024,
) -> dict[str, Any]:
    """E24 §2.1.3：内存级 VLM 图片等比缩放与 Base64 编码辅助函数（置于网关层，磁盘原图零改动）。

    利用已安装的 PyMuPDF (import pymupdf)，不引入 Pillow 依赖：
    - 当原图长边 <= max_edge 且文件体积 <= target_bytes 时，直接按原始字节流编码；
    - 当长边 > max_edge 或体积 > target_bytes 时，在内存中按比例缩小并重编码为 JPEG (quality=85)，
      防止 10~20MB 大图经 Base64 膨胀后触发上游网关 HTTP 413 或超时。
    """
    import pymupdf

    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"图片文件不存在: {file_path}")

    raw_bytes = path.read_bytes()
    if not raw_bytes:
        raise ValueError("图片文件内容为空")

    ext = path.suffix.lower()
    orig_mime = 'image/png' if ext == '.png' else 'image/jpeg'

    src_pix = pymupdf.Pixmap(raw_bytes)
    orig_w = max(1, int(src_pix.width))
    orig_h = max(1, int(src_pix.height))
    src_pix = None

    longest = max(orig_w, orig_h)
    needs_resize = (longest > max_edge) or (len(raw_bytes) > target_bytes)

    if not needs_resize:
        b64_str = base64.b64encode(raw_bytes).decode('ascii')
        return {
            'data_url': f"data:{orig_mime};base64,{b64_str}",
            'mime_type': orig_mime,
            'width': orig_w,
            'height': orig_h,
            'original_width': orig_w,
            'original_height': orig_h,
            'original_bytes': len(raw_bytes),
            'encoded_bytes': len(raw_bytes),
            'resized': False,
        }

    scale = min(1.0, float(max_edge) / float(longest))
    if scale >= 1.0 and len(raw_bytes) > target_bytes:
        scale = 0.75
    target_w = max(1, int(round(orig_w * scale)))
    target_h = max(1, int(round(orig_h * scale)))

    with pymupdf.open(stream=raw_bytes, filetype=ext.lstrip('.') or 'png') as doc:
        if doc.page_count < 1:
            raise ValueError("无法解析图片尺寸")
        page = doc[0]
        rect_w = max(1.0, float(page.rect.width))
        rect_h = max(1.0, float(page.rect.height))
        mat = pymupdf.Matrix(float(target_w) / rect_w, float(target_h) / rect_h)
        pix = page.get_pixmap(matrix=mat, alpha=False)
        if pix.n not in (1, 3):
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)

        final_w, final_h = int(pix.width), int(pix.height)
        out_bytes = pix.tobytes(output='jpeg', jpg_quality=85)

        for q in (70, 55):
            if len(out_bytes) <= target_bytes:
                break
            out_bytes = pix.tobytes(output='jpeg', jpg_quality=q)

        b64_str = base64.b64encode(out_bytes).decode('ascii')
        return {
            'data_url': f"data:image/jpeg;base64,{b64_str}",
            'mime_type': 'image/jpeg',
            'width': final_w,
            'height': final_h,
            'original_width': orig_w,
            'original_height': orig_h,
            'original_bytes': len(raw_bytes),
            'encoded_bytes': len(out_bytes),
            'resized': True,
        }


def is_privacy_sanitize_enabled() -> bool:
    """E40：是否开启大模型网关统一脱敏（PRIVACY_SANITIZE_ENABLED 默认开启 '1'）。"""
    return os.environ.get('PRIVACY_SANITIZE_ENABLED', '1').strip().lower() not in ('0', 'false', 'no', 'off')


def is_strict_inner_model_only() -> bool:
    """E40：是否开启严格内网模型防外泄锁（STRICT_INNER_MODEL_ONLY 默认关闭 '0'）。"""
    return os.environ.get('STRICT_INNER_MODEL_ONLY', '0').strip().lower() in ('1', 'true', 'yes', 'on')


def _get_prod_gateway_hosts() -> set[str]:
    hosts: set[str] = set()
    try:
        with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
            cfg = yaml.safe_load(f) or {}
        prod_url = str(((cfg.get('envs') or {}).get('prod') or {}).get('base_url') or '').strip()
        if prod_url:
            h = (urlparse(prod_url).hostname or '').strip().lower()
            if h:
                hosts.add(h)
    except Exception:
        pass
    return hosts


def is_inner_model_url_allowed(raw_url: str) -> bool:
    """判定 base_url 是否属于合法的内网网关地址（RFC1918 私网 IP / prod 网关主机 / INNER_MODEL_EXTRA_HOSTS）。"""
    cleaned = (raw_url or '').strip()
    if not cleaned:
        return False
    parsed = urlparse(cleaned)
    if (parsed.scheme or '').lower() not in ('http', 'https') or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in ('localhost', '0.0.0.0', '::1') or host.startswith('127.') or host.startswith('169.254.'):
        return False

    try:
        ip_obj = ipaddress.ip_address(host)
        return bool(ip_obj.is_private and not ip_obj.is_loopback and not ip_obj.is_link_local and not ip_obj.is_unspecified)
    except ValueError:
        pass

    allowed_hosts = _get_prod_gateway_hosts()
    extra_raw = os.environ.get('INNER_MODEL_EXTRA_HOSTS', '')
    for token in extra_raw.split(','):
        tok = token.strip().lower()
        if tok:
            allowed_hosts.add(tok)

    for entry in allowed_hosts:
        if entry.startswith('.'):
            if host.endswith(entry) or host == entry.lstrip('.'):
                return True
        elif host == entry:
            return True
    return False


def get_llm_client(env=None) -> 'LLMClient':
    """按环境名构造客户端；env=None 时取 default_env（E40 strict 模式强制钉 prod 禁云端回退）。"""
    with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
        config = yaml.safe_load(f)

    strict_inner = is_strict_inner_model_only()
    if env is None:
        env = 'prod' if strict_inner else config.get('default_env')

    env_config = config.get('envs', {}).get(env)
    if not env_config:
        raise ValueError(f"环境中未找到配置: {env}")

    if strict_inner:
        provider = str(env_config.get('provider') or '').strip().lower()
        base_u = str(env_config.get('base_url') or '').strip()
        if env == 'demo' or provider == 'cloud' or not is_inner_model_url_allowed(base_u):
            raise RuntimeError('已开启 STRICT_INNER_MODEL_ONLY，严禁连接或回退至外网/云端大模型环境')

    api_key_env = env_config.get('api_key_env')
    api_key = os.environ.get(api_key_env)

    if not api_key:
        raise RuntimeError(f'未配置环境变量 {api_key_env}，禁止将 Key 硬编码进代码')

    return LLMClient(env_config, api_key)


def build_client_from_user_config(
    base_url: str,
    api_key: str,
    model_flash: str,
    model_flagship: Optional[str] = None,
    supports_reasoning_effort: bool = False,
    model_embedding: Optional[str] = None,
    supports_vision: bool = False,
    custom_pricing: Optional[dict[str, Any]] = None,
) -> 'LLMClient':
    """T60 / E12 / E24 / E55 根据用户级自定义配置构造 LLMClient 实例（不改既有 get_llm_client 签名）。

    Args:
        base_url: OpenAI 兼容接口地址（如 https://api.deepseek.com/v1）。
        api_key: 解密后的明文 API Key（仅驻留内存，绝不落盘或打印）。
        model_flash: 快速模型名（用于问答、摘要提取、轻量评估）。
        model_flagship: 旗舰模型名（用于语义审查；缺省与 model_flash 相同）。
        supports_reasoning_effort: 是否支持 reasoning_effort 参数透传。
        model_embedding: 可选向量模型名（E12：配置后激活 L2 混合检索 Rerank；
            缺省 None = 不配置向量模型，检索自动停留 Level 1）。
        supports_vision: E24 是否支持 OpenAI 多模态 image_url 视觉输入（缺省 False）。
        custom_pricing: E55 用户自定义模型单价（元 / 百万 Tokens，键为模型名，值为含
            prompt_per_1m / completion_per_1m 的字典）；缺省 None 表示无自定义单价。
    """
    if not base_url or not str(base_url).strip():
        raise ValueError("base_url 不能为空")
    if is_strict_inner_model_only() and not is_inner_model_url_allowed(str(base_url)):
        raise ValueError("已锁定公司 inner 模型，禁止连接外网自定义模型地址")
    if not api_key or not str(api_key).strip():
        raise ValueError("api_key 不能为空")
    if not model_flash or not str(model_flash).strip():
        raise ValueError("model_flash 不能为空")

    flash_clean = str(model_flash).strip()
    flagship_clean = str(model_flagship or flash_clean).strip() or flash_clean
    chat_options = {'reasoning_effort': 'low'} if supports_reasoning_effort else {}

    models_cfg: dict[str, Any] = {
        'flash': flash_clean,
        'flagship': flagship_clean,
        'supports_vision': bool(supports_vision),
    }
    if model_embedding and str(model_embedding).strip():
        models_cfg['embedding'] = str(model_embedding).strip()

    pricing_cfg: dict[str, Any] = (
        copy.deepcopy(custom_pricing) if isinstance(custom_pricing, dict) else {}
    )
    env_config = {
        'provider': 'user_custom',
        'base_url': str(base_url).strip().rstrip('/'),
        'models': models_cfg,
        'chat_options': chat_options,
        'supports_vision': bool(supports_vision),
        'pricing': pricing_cfg,
        # E55：实例含部分自定义单价时，未自定义模型仍可回退 config/models.yaml 预设参考价
        'pricing_fallback_to_catalog': True,
    }
    client = LLMClient(env_config, str(api_key).strip())
    client.supports_reasoning_effort = bool(supports_reasoning_effort)
    client.supports_vision = bool(supports_vision)
    return client


def _is_thinking_reject(e: Exception) -> bool:
    """识别上游对 thinking / reasoning_effort 等思考参数的 400 拒绝。

    E22 §2.1 升级规则：
    1. '1210'（智谱参数错误码）保留为独立捷径，单独命中即返回 True；
    2. 其余情况必须同时满足：(含思考参数关键词) AND (含拒绝/非法语义词)，
       严禁裸匹配 'unsupported' 误伤 'unsupported image type' / 'unsupported model'。

    典型场景：私有化端点不支持某种 thinking 参数形状——此时网关自动去参
    重试，保证「换部署形态只改配置」的承诺不被附加参数卡死。
    """
    msg = str(e or '')
    if not msg:
        return False
    msg_cf = msg.casefold()
    if '1210' in msg_cf and not any(vk in msg_cf for vk in ('image_url', 'vision', 'multimodal')):
        return True
    has_thinking_key = any(k in msg_cf for k in _THINKING_KEYWORDS_CF)
    if not has_thinking_key:
        return False
    has_reject_word = any(w in msg_cf for w in _REJECT_SEMANTIC_WORDS_CF)
    return has_reject_word


def _is_temperature_reject(e: Exception) -> bool:
    """E47：识别上游网关对 temperature 参数值（如 temperature=0.0）的 400 拒绝。"""
    msg = str(e or '')
    if not msg:
        return False
    msg_cf = msg.casefold()
    if 'temperature' not in msg_cf:
        return False
    return (
        any(w in msg_cf for w in _REJECT_SEMANTIC_WORDS_CF)
        or '1210' in msg_cf
        or '0.0' in msg_cf
    )


def _is_vision_reject(e: Exception) -> bool:
    """E24 §2.4：精准识别上游网关对多模态视觉输入（image_url）的 400 拒绝。

    严禁误伤 401/403/429/500/502/503 与 _is_thinking_reject。
    """
    status_code = getattr(e, 'status_code', None)
    if status_code is None and getattr(e, 'response', None) is not None:
        status_code = getattr(e.response, 'status_code', None)
    if status_code in (401, 403, 429, 500, 502, 503, 504):
        return False

    msg = str(e or '')
    if not msg:
        return False
    msg_cf = msg.casefold()

    if any(code in msg_cf for code in ('401 ', '403 ', '429 ', '500 ', '502 ', '503 ', 'rate limit', 'unauthorized')):
        if not any(vk in msg_cf for vk in ('image_url', 'multimodal')):
            return False

    has_vision_key = any(vk in msg_cf for vk in _VISION_KEYWORDS_CF)
    if not has_vision_key:
        return False

    has_reject_word = any(rw in msg_cf for rw in _REJECT_SEMANTIC_WORDS_CF) or (
        'expect' in msg_cf and 'string' in msg_cf
    )
    return has_reject_word


def _messages_have_image_blocks(messages: list) -> bool:
    """判断 messages 列表中是否包含多模态 image_url 内容块。"""
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        content = m.get('content')
        if isinstance(content, list):
            for blk in content:
                if isinstance(blk, dict) and blk.get('type') == 'image_url':
                    return True
    return False


def _strip_image_blocks(messages: list) -> list[dict[str, Any]]:
    """E24 §2.4：从 messages 副本中剥离所有 image_url 块并折叠为纯文本消息（附带降级说明），不修改原列表。"""
    cleaned_msgs: list[dict[str, Any]] = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        content = m.get('content')
        if not isinstance(content, list):
            cleaned_msgs.append(dict(m))
            continue

        text_parts: list[str] = []
        removed_images = 0
        for blk in content:
            if isinstance(blk, dict):
                if blk.get('type') == 'image_url':
                    removed_images += 1
                elif blk.get('type') == 'text' and blk.get('text'):
                    text_parts.append(str(blk['text']))
            elif isinstance(blk, str):
                text_parts.append(blk)

        if removed_images > 0:
            text_parts.append(
                f"\n[系统注：当前模型端点不支持直接传入图像（已剥离 {removed_images} 张图片），请依据已提供的文本与 OCR 内容作答]"
            )
        cleaned_msgs.append({
            **m,
            'content': '\n'.join(p for p in text_parts if p).strip(),
        })
    return cleaned_msgs


def _estimate_messages_prompt_chars(messages: list) -> int:
    """E24 §2.4：安全估算多模态 messages 的字符数（对 image_url 按固定 512 字符折算，严禁将 Base64 长度 // 2 当 token）。"""
    total_chars = 0
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        content = m.get('content')
        if isinstance(content, str):
            total_chars += len(content)
        elif isinstance(content, list):
            for blk in content:
                if isinstance(blk, dict):
                    if blk.get('type') == 'image_url':
                        total_chars += 512
                    elif blk.get('text'):
                        total_chars += len(str(blk['text']))
    return total_chars


def _strip_thinking_params(extra_body: dict) -> dict:
    """E22 §2.1：返回剥除了全部思考相关参数后的新字典副本（严禁原地修改 self.chat_options）。"""
    if not extra_body:
        return {}
    return {
        k: v for k, v in extra_body.items()
        if k not in _THINKING_PARAM_KEYS
    }


def _format_gateway_error_hint(base_url: Optional[str], err: Exception) -> str:
    """E27 §2.2.1：当内网私有 IP 网关发生连接中断或超时时，附带可读的 TUN/路由排查提示。"""
    msg = str(err)
    url_str = str(base_url or '')
    is_private_ip = bool(
        re.search(r'https?://(?:10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.)', url_str)
    )
    if is_private_ip and any(
        k in msg.lower() for k in ('connection', 'timed out', 'timeout', 'connect', 'unreachable')
    ):
        return (
            f"{msg}（内网模型网关 {url_str} 连接不可达或超时，请排查是否开启了代理软件 TUN 模式拦截内网路由，"
            f"或在「私有模型服务配置」切换至外网/兜底网关）"
        )
    return msg


def _is_timeout_error(err: Exception) -> bool:
    """E49 B3：判断异常是否属于请求超时（TimeoutError / APITimeoutError / ReadTimeout / timed out）。"""
    if isinstance(err, TimeoutError):
        return True
    err_cls = type(err).__name__.lower()
    if 'timeout' in err_cls:
        return True
    msg = str(err or '').lower()
    return any(k in msg for k in ('timed out', 'read timeout', 'connect timeout', 'timeout'))


def _to_non_negative_decimal(raw_val: Any) -> Optional[Decimal]:
    """将 YAML 或字典中的单价安全转为非负 Decimal（严格走 str 转换，禁 float 尾差）。"""
    if raw_val is None or isinstance(raw_val, bool):
        return None
    try:
        dec = Decimal(str(raw_val).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not dec.is_finite() or dec < Decimal('0'):
        return None
    return dec


_PRICING_META_KEYS = frozenset({'currency', 'unit'})
_PRICING_UNIT_PER_1M = 'per_1m_tokens'


def _format_decimal_trimmed(dec: Decimal) -> str:
    """E55：Decimal 转非科学计数法字符串并去除多余尾零（零值固定返回 '0'）。"""
    if dec == 0:
        return '0'
    text = format(dec, 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text or '0'


def _parse_pricing_entry(raw_entry: Any) -> Optional[tuple[Decimal, Decimal]]:
    """E55：解析单模型单价条目，统一返回 (输入, 输出) 元 / 百万 Tokens 的 Decimal 元组。

    优先新口径 prompt_per_1m / completion_per_1m（仅当至少一侧为合法非空 Decimal 时生效）；
    否则回落旧千 Token 键 prompt / completion 并乘以 1000 归一为每百万单价。
    """
    if not isinstance(raw_entry, dict):
        return None
    new_in = _to_non_negative_decimal(raw_entry.get('prompt_per_1m'))
    new_out = _to_non_negative_decimal(raw_entry.get('completion_per_1m'))
    if new_in is not None or new_out is not None:
        return (
            new_in if new_in is not None else Decimal('0'),
            new_out if new_out is not None else Decimal('0'),
        )
    p_in = _to_non_negative_decimal(raw_entry.get('prompt'))
    p_out = _to_non_negative_decimal(raw_entry.get('completion'))
    if p_in is None and p_out is None:
        return None
    scale = Decimal('1000')
    return (
        (p_in if p_in is not None else Decimal('0')) * scale,
        (p_out if p_out is not None else Decimal('0')) * scale,
    )


def get_effective_pricing_catalog() -> dict[str, Any]:
    """E54 / E55：从 config/models.yaml 只读合并各环境参考单价（prod 优先，单位：元 / 百万 Tokens）。"""
    default_currency = 'CNY'
    empty_catalog = {
        'currency': default_currency,
        'unit': _PRICING_UNIT_PER_1M,
        'models': {},
    }
    merged_models: dict[str, dict[str, str]] = {}
    cf_to_canonical: dict[str, str] = {}
    try:
        with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
            cfg = yaml.safe_load(f) or {}
    except Exception:
        return dict(empty_catalog)

    envs = cfg.get('envs') if isinstance(cfg, dict) else None
    if not isinstance(envs, dict):
        return dict(empty_catalog)

    ordered_env_names = [k for k in envs.keys() if k != 'prod']
    if 'prod' in envs:
        ordered_env_names.append('prod')

    thousand = Decimal('1000')
    for env_name in ordered_env_names:
        env_cfg = envs.get(env_name)
        if not isinstance(env_cfg, dict):
            continue
        p_map = env_cfg.get('pricing')
        if not isinstance(p_map, dict):
            continue
        raw_cur = p_map.get('currency')
        if isinstance(raw_cur, str) and raw_cur.strip():
            default_currency = raw_cur.strip().upper()[:12]
        for k, v in p_map.items():
            key_str = str(k or '').strip()
            if not key_str or key_str.lower() in _PRICING_META_KEYS:
                continue
            parsed = _parse_pricing_entry(v)
            if parsed is None:
                continue
            p_in, p_out = parsed
            key_cf = key_str.lower()
            prev_key = cf_to_canonical.get(key_cf)
            if prev_key is not None and prev_key != key_str:
                merged_models.pop(prev_key, None)
            cf_to_canonical[key_cf] = key_str
            merged_models[key_str] = {
                'prompt_per_1m': _format_decimal_trimmed(p_in),
                'completion_per_1m': _format_decimal_trimmed(p_out),
                'prompt': _format_decimal_trimmed(p_in / thousand),
                'completion': _format_decimal_trimmed(p_out / thousand),
            }

    return {
        'currency': default_currency,
        'unit': _PRICING_UNIT_PER_1M,
        'models': merged_models,
    }


def _resolve_model_pricing(
    pricing_map: dict,
    model_name: str,
    *,
    fallback_to_catalog: bool = False,
) -> tuple[Optional[Decimal], Optional[Decimal], bool, str]:
    """E54 / E55：大小写不敏感匹配模型单价（元 / 百万 Tokens），支持三层优先级回退。

    1. 实例 pricing_map 命中；
    2. 无实例模型，或 fallback_to_catalog=True 且实例未命中时回查 config/models.yaml；
    3. 均未命中返回未定价。
    """
    target_name = str(model_name or '').strip()
    target_cf = target_name.lower()

    currency = 'CNY'
    source_map: dict[str, Any] = pricing_map if isinstance(pricing_map, dict) else {}
    raw_cur = source_map.get('currency')
    if isinstance(raw_cur, str) and raw_cur.strip():
        currency = raw_cur.strip().upper()[:12]

    def _lookup_in_map(m: dict[str, Any]) -> Optional[tuple[Decimal, Decimal]]:
        if not target_name or target_cf in _PRICING_META_KEYS:
            return None
        if target_name in m and target_cf not in _PRICING_META_KEYS:
            parsed = _parse_pricing_entry(m.get(target_name))
            if parsed is not None:
                return parsed
        for k, v in m.items():
            ks = str(k or '').strip().lower()
            if ks in _PRICING_META_KEYS or ks != target_cf:
                continue
            parsed = _parse_pricing_entry(v)
            if parsed is not None:
                return parsed
        return None

    has_instance_models = any(
        str(k or '').strip().lower() not in _PRICING_META_KEYS and isinstance(v, dict)
        for k, v in source_map.items()
    )
    if has_instance_models:
        hit = _lookup_in_map(source_map)
        if hit is not None:
            return hit[0], hit[1], True, currency
        if not fallback_to_catalog:
            return None, None, False, currency

    catalog = get_effective_pricing_catalog()
    cat_currency = str(catalog.get('currency') or currency).strip().upper()[:12] or 'CNY'
    cat_models = catalog.get('models') if isinstance(catalog.get('models'), dict) else {}
    hit = _lookup_in_map(cat_models)
    if hit is not None:
        return hit[0], hit[1], True, cat_currency
    return None, None, False, cat_currency


def _callable_accepts_kwarg(fn: Any, kw_name: str) -> bool:
    """检测可调用对象是否接受指定关键字参数（含 **kwargs），兼容简化 Mock 测试桩。"""
    if not callable(fn):
        return False
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    if kw_name in params:
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


class LLMClient:
    def __init__(
        self,
        env_config: dict,
        api_key: str,
        usage_hook: Optional[Callable[[dict[str, Any]], None]] = None,
    ):
        self.env_config = env_config
        self.api_key = api_key
        self.base_url = env_config.get('base_url')
        self.models = env_config.get('models', {})
        self.pricing = env_config.get('pricing', {})
        self._pricing_fallback_to_catalog = bool(env_config.get('pricing_fallback_to_catalog', False))
        self.chat_options = env_config.get('chat_options', {}) or {}
        raw_timeout = env_config.get('timeout', self.chat_options.get('timeout', 60.0))
        try:
            self.timeout = float(raw_timeout) if raw_timeout is not None else 60.0
        except (TypeError, ValueError):
            self.timeout = 60.0
        self.supports_vision = bool(
            env_config.get('supports_vision', False)
            or (self.models.get('supports_vision', False) if isinstance(self.models, dict) else False)
        )
        self._lock = threading.Lock()  # 并发批次下的用量累加保护
        self._usage_hook: Optional[Callable[[dict[str, Any]], None]] = usage_hook
        raw_cur = self.pricing.get('currency') if isinstance(self.pricing, dict) else None
        init_currency = (
            raw_cur.strip().upper()[:12]
            if isinstance(raw_cur, str) and raw_cur.strip()
            else 'CNY'
        )
        self._usage_cost_dec = Decimal('0')
        self._by_model_cost_dec: dict[str, Decimal] = {}

        self._usage: dict[str, Any] = {
            'prompt_tokens': 0,
            'completion_tokens': 0,
            'total_tokens': 0,
            'cost': 0.0,
            'cost_decimal': '0.000000',
            'currency': init_currency,
            'calls': 0,
            'priced_calls': 0,
            'unpriced_calls': 0,
            'by_model': {},
            'privacy_id_masked': 0,
            'privacy_bank_masked': 0,
            'privacy_phone_masked': 0,
            'privacy_email_masked': 0,
        }

        try:
            from openai import OpenAI
            try:
                self.client = OpenAI(
                    api_key=self.api_key,
                    base_url=self.base_url,
                    timeout=self.timeout,
                    max_retries=0,
                )
            except TypeError:
                self.client = OpenAI(api_key=self.api_key, base_url=self.base_url)
            self.use_openai = True
        except ImportError:
            import requests
            self.client = requests
            self.use_openai = False

    def _mark_effort_unsupported(self) -> None:
        """E22 §2.1：单实例内记录上游已拒绝思考参数（熔断记忆仅存活于当前实例内存）。"""
        self.supports_reasoning_effort = False

    def _mark_vision_unsupported(self) -> None:
        """E24 §2.4：单实例内记录上游已拒绝视觉多模态输入（熔断记忆仅存活于当前实例内存）。"""
        self.supports_vision = False

    def translate_reasoning_effort(self, value: str) -> Optional[str]:
        """E22 §2.1.6：读取 chat_options.reasoning_effort_map 做 UI 挡位值 -> 上游值翻译。

        当 chat_options 未配置 reasoning_effort_map 或 value 不在映射表中时，
        严格返回 None（交由调用方安全回退至内置 _EFFORT_UPSTREAM_MAP，严禁原样返回 'medium'）。
        """
        if not value or not str(value).strip():
            return None
        raw_map = self.chat_options.get('reasoning_effort_map')
        if not isinstance(raw_map, dict) or not raw_map:
            return None
        norm_key = str(value).strip().lower()
        for k, v in raw_map.items():
            if str(k).strip().lower() == norm_key and v is not None:
                mapped = str(v).strip().lower()
                return mapped if mapped else None
        return None

    def _resolve_max_tokens(self, max_tokens: Optional[int]) -> Optional[int]:
        """解析生效的 max_tokens（显式传参优先，其次读 chat_options.max_tokens，均无返 None）。"""
        if max_tokens is not None:
            return int(max_tokens)
        cfg_mt = self.chat_options.get('max_tokens')
        if cfg_mt is not None:
            return int(cfg_mt)
        return None

    def _build_extra_body(self) -> dict:
        """构建请求附加参数：chat_options 通用透传（max_tokens 与 reasoning_effort_map 除外）。

        v2.0.4：glm-5.3-flash 为强制思考型模型且思考量不可控——
        thinking.budget / thinking.effort 均被上游静默忽略，思考可烧穿
        max_tokens 导致 content 为空（finish=length）。实测上游支持
        OpenAI 风格 reasoning_effort=low 直出完整答案，故 yaml 配
        chat_options.reasoning_effort: low 即生效。本方法把 chat_options
        中除 max_tokens（由 _resolve_max_tokens 消费）外的键全部透传，
        历史兼容：thinking_budget 旧键映射为 thinking dict。

        E22 加固：
        - 无条件剔除内部配置键 reasoning_effort_map，绝不透传给上游 HTTP 请求；
        - 当 getattr(self, 'supports_reasoning_effort', True) 为 False（含熔断后）时，
          同步跳过 reasoning_effort / enable_thinking / thinking / thinking_budget。
        """
        effort_supported = getattr(self, 'supports_reasoning_effort', True)
        extra_body = {}
        for key, value in self.chat_options.items():
            if key in _INTERNAL_CHAT_OPTION_KEYS:
                continue
            if not effort_supported and key in _THINKING_PARAM_KEYS:
                continue
            extra_body[key] = value
        if 'thinking_budget' in extra_body:
            budget = extra_body.pop('thinking_budget')
            if effort_supported:
                extra_body['thinking'] = {'type': 'enabled', 'budget': int(budget)}
        return extra_body

    def set_usage_hook(self, cb: Optional[Callable[[dict[str, Any]], None]]) -> None:
        """E54：线程安全地设置/清除单次调用用量上报回调。"""
        with self._lock:
            self._usage_hook = cb

    def _calc_and_record_usage(
        self,
        model_name: str,
        prompt_tokens: int,
        completion_tokens: int,
        *,
        call_type: str = 'chat',
        usage_estimated: bool = False,
    ) -> float:
        """E54：以 Decimal 精算单次调用成本，线程安全累加账本并在锁外触发可选 usage_hook。"""
        pt = max(0, int(prompt_tokens or 0))
        ct = max(0, int(completion_tokens or 0))
        tot = pt + ct
        m_name = str(model_name or '')

        p_in, p_out, matched, currency = _resolve_model_pricing(
            self.pricing,
            m_name,
            fallback_to_catalog=self._pricing_fallback_to_catalog,
        )
        if matched and p_in is not None and p_out is not None:
            cost_dec: Optional[Decimal] = (
                (Decimal(pt) * p_in + Decimal(ct) * p_out) / Decimal('1000000')
            ).quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP)
            cost_float = float(cost_dec)
        else:
            cost_dec = None
            cost_float = 0.0

        with self._lock:
            self._usage['prompt_tokens'] += pt
            self._usage['completion_tokens'] += ct
            self._usage['total_tokens'] += tot
            self._usage['calls'] += 1
            self._usage['currency'] = currency
            if matched and cost_dec is not None:
                self._usage['priced_calls'] += 1
                self._usage_cost_dec = (self._usage_cost_dec + cost_dec).quantize(
                    Decimal('0.000001'), rounding=ROUND_HALF_UP
                )
            else:
                self._usage['unpriced_calls'] += 1
            self._usage['cost_decimal'] = format(
                self._usage_cost_dec.quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP),
                'f',
            )
            self._usage['cost'] = float(self._usage_cost_dec)

            by_model = self._usage['by_model']
            m_entry = by_model.get(m_name)
            if m_entry is None:
                m_entry = {
                    'calls': 0,
                    'prompt_tokens': 0,
                    'completion_tokens': 0,
                    'total_tokens': 0,
                    'cost_decimal': '0.000000',
                    'pricing_matched': matched,
                }
                by_model[m_name] = m_entry
                self._by_model_cost_dec[m_name] = Decimal('0')

            m_entry['calls'] += 1
            m_entry['prompt_tokens'] += pt
            m_entry['completion_tokens'] += ct
            m_entry['total_tokens'] += tot
            if matched and cost_dec is not None:
                m_entry['pricing_matched'] = True
                self._by_model_cost_dec[m_name] = (
                    self._by_model_cost_dec[m_name] + cost_dec
                ).quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP)
            m_entry['cost_decimal'] = format(
                self._by_model_cost_dec[m_name].quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP),
                'f',
            )
            hook = self._usage_hook

        if hook is not None:
            event_payload = {
                'model_name': m_name,
                'call_type': call_type,
                'prompt_tokens': pt,
                'completion_tokens': ct,
                'total_tokens': tot,
                'estimated_cost': format(cost_dec, 'f') if cost_dec is not None else None,
                'currency': currency,
                'pricing_matched': matched,
                'usage_estimated': bool(usage_estimated),
            }
            try:
                hook(event_payload)
            except Exception:
                pass

        return cost_float

    def _record_privacy_stats(self, stats: dict[str, int]) -> None:
        """E40 / E45：线程安全记录网关出口脱敏屏蔽数量（不写日志明细、不打印号码）。"""
        id_cnt = int((stats or {}).get('id_masked') or 0)
        bank_cnt = int((stats or {}).get('bank_masked') or 0)
        phone_cnt = int((stats or {}).get('phone_masked') or 0)
        email_cnt = int((stats or {}).get('email_masked') or 0)
        if id_cnt <= 0 and bank_cnt <= 0 and phone_cnt <= 0 and email_cnt <= 0:
            return
        with self._lock:
            self._usage['privacy_id_masked'] = int(self._usage.get('privacy_id_masked') or 0) + id_cnt
            self._usage['privacy_bank_masked'] = int(self._usage.get('privacy_bank_masked') or 0) + bank_cnt
            self._usage['privacy_phone_masked'] = int(self._usage.get('privacy_phone_masked') or 0) + phone_cnt
            self._usage['privacy_email_masked'] = int(self._usage.get('privacy_email_masked') or 0) + email_cnt

    def _apply_outgoing_privacy(self, messages: list) -> list:
        if not is_privacy_sanitize_enabled():
            return messages
        cleaned, stats = sanitize_chat_messages(messages)
        self._record_privacy_stats(stats)
        return cleaned

    def chat(
        self,
        messages: list,
        model_tier: str = 'flagship',
        max_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        temperature: Optional[float] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        retry_on_timeout: bool = True,
    ) -> LLMResponse:
        """调用模型并返回 LLMResponse（含 token 与成本计量）。

        Args:
            messages: OpenAI 格式消息列表（E24 支持多模态 content 数组）。
            model_tier: 'flagship' | 'flash'。
            max_tokens: 可选生成 token 硬上限（None 时读取 chat_options.max_tokens）。
            reasoning_effort: 可选思考档位覆盖（v2.0.6，'low'|'medium'|'high'）——
                传入时覆盖 models.yaml chat_options 里的默认值，不传用配置默认。
            temperature: 可选采样温度覆盖（E47，默认 None 沿用 0.2；传入 0.0 时透传上游并在拒收时自动回退 0.2）。
            timeout: 可选单次请求超时秒数覆盖（E49 B3，默认 None 沿用 self.timeout）。
            max_retries: 可选最大重试次数覆盖（E49 B3，默认 None 沿用现行 1 次重试，F7/F8 零变化）。
            retry_on_timeout: E49 B3，设为 False 时超时异常不睡不重试立即上抛（仍保留 E22/E24/E47 400 自愈重试）。
        """
        model_name = self.models.get(model_tier)
        if not model_name:
            raise ValueError(f"未找到 model_tier '{model_tier}' 对应的模型名")

        active_messages = list(messages or [])
        if _messages_have_image_blocks(active_messages) and not getattr(self, 'supports_vision', False):
            active_messages = _strip_image_blocks(active_messages)
        active_messages = self._apply_outgoing_privacy(active_messages)

        extra_body = self._build_extra_body()
        if reasoning_effort and getattr(self, 'supports_reasoning_effort', True):
            extra_body['reasoning_effort'] = reasoning_effort
        resolved_max_tokens = self._resolve_max_tokens(max_tokens)

        effective_temp = float(temperature) if temperature is not None else 0.2
        req_timeout = max(1.0, float(timeout)) if timeout is not None else self.timeout
        eff_retries = max(0, int(max_retries)) if max_retries is not None else 1

        for attempt in range(eff_retries + 1):
            try:
                if self.use_openai:
                    req_kwargs = {
                        'model': model_name,
                        'messages': active_messages,
                        'temperature': effective_temp,
                        'extra_body': extra_body,
                    }
                    if resolved_max_tokens is not None:
                        req_kwargs['max_tokens'] = resolved_max_tokens
                    if timeout is not None and _callable_accepts_kwarg(
                        self.client.chat.completions.create, 'timeout'
                    ):
                        req_kwargs['timeout'] = req_timeout

                    response = self.client.chat.completions.create(**req_kwargs)
                    content = response.choices[0].message.content
                    usage_obj = getattr(response, 'usage', None)
                    prompt_tokens = max(0, int(getattr(usage_obj, 'prompt_tokens', 0) or 0))
                    completion_tokens = max(0, int(getattr(usage_obj, 'completion_tokens', 0) or 0))
                else:
                    headers = {
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json"
                    }
                    payload = {
                        "model": model_name,
                        "messages": active_messages,
                        "temperature": effective_temp,
                        **extra_body
                    }
                    if resolved_max_tokens is not None:
                        payload["max_tokens"] = resolved_max_tokens

                    post_kwargs: dict[str, Any] = {
                        'headers': headers,
                        'json': payload,
                    }
                    if timeout is not None and _callable_accepts_kwarg(self.client.post, 'timeout'):
                        post_kwargs['timeout'] = req_timeout

                    resp = self.client.post(
                        f"{self.base_url}/chat/completions",
                        **post_kwargs,
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    content = data['choices'][0]['message']['content']
                    usage_dict = data.get('usage') or {}
                    prompt_tokens = max(0, int(usage_dict.get('prompt_tokens', 0) or 0))
                    completion_tokens = max(0, int(usage_dict.get('completion_tokens', 0) or 0))

                cost = self._calc_and_record_usage(
                    model_name,
                    prompt_tokens,
                    completion_tokens,
                    call_type='chat',
                    usage_estimated=False,
                )

                return LLMResponse(
                    content=content,
                    model=model_name,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cost_estimate=cost
                )

            except Exception as e:
                if (not retry_on_timeout and _is_timeout_error(e)) or attempt >= eff_retries:
                    raise RuntimeError(f"API 请求失败重试耗尽: {_format_gateway_error_hint(self.base_url, e)}")
                if _is_vision_reject(e) and _messages_have_image_blocks(active_messages):
                    self._mark_vision_unsupported()
                    active_messages = _strip_image_blocks(active_messages)
                elif _is_thinking_reject(e):
                    extra_body = _strip_thinking_params(extra_body)
                    self._mark_effort_unsupported()
                    if _is_temperature_reject(e):
                        effective_temp = 0.2
                elif _is_temperature_reject(e):
                    effective_temp = 0.2
                time.sleep(1)

        raise RuntimeError("不可达状态")

    def chat_stream(
        self,
        messages: list,
        model_tier: str = 'flagship',
        max_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
    ) -> Iterator[dict]:
        """流式调用模型，逐 chunk 产出 {'type': 'delta', 'text': str}，
        结束时产出 {'type': 'final', 'response': LLMResponse}。

        reasoning_effort: 可选思考档位覆盖（v2.0.6），传入时覆盖 yaml 默认值。
        """
        model_name = self.models.get(model_tier)
        if not model_name:
            raise ValueError(f"未找到 model_tier '{model_tier}' 对应的模型名")

        active_messages = list(messages or [])
        if _messages_have_image_blocks(active_messages) and not getattr(self, 'supports_vision', False):
            active_messages = _strip_image_blocks(active_messages)
        active_messages = self._apply_outgoing_privacy(active_messages)

        extra_body = self._build_extra_body()
        if reasoning_effort and getattr(self, 'supports_reasoning_effort', True):
            extra_body['reasoning_effort'] = reasoning_effort
        resolved_max_tokens = self._resolve_max_tokens(max_tokens)
        temperature = 0.2

        if not self.use_openai:
            sync_resp = self.chat(
                active_messages,
                model_tier=model_tier,
                max_tokens=resolved_max_tokens,
                reasoning_effort=reasoning_effort,
            )
            if sync_resp.content:
                yield {'type': 'delta', 'text': sync_resp.content}
            yield {'type': 'final', 'response': sync_resp}
            return

        def _build_stream_kwargs(cur_msgs: list, cur_extra: dict) -> dict:
            kw = {
                'model': model_name,
                'messages': cur_msgs,
                'temperature': temperature,
                'extra_body': cur_extra,
                'stream': True,
            }
            if resolved_max_tokens is not None:
                kw['max_tokens'] = resolved_max_tokens
            return kw

        include_usage_supported = True

        def _create_stream(cur_msgs: list, cur_extra: dict):
            nonlocal include_usage_supported
            kw = _build_stream_kwargs(cur_msgs, cur_extra)
            if include_usage_supported:
                try:
                    return self.client.chat.completions.create(
                        **kw,
                        stream_options={'include_usage': True},
                    )
                except TypeError:
                    include_usage_supported = False
            return self.client.chat.completions.create(**kw)

        try:
            stream_iter = _create_stream(active_messages, extra_body)
        except Exception as e:
            if _is_vision_reject(e) and _messages_have_image_blocks(active_messages):
                self._mark_vision_unsupported()
                active_messages = _strip_image_blocks(active_messages)
                stream_iter = _create_stream(active_messages, extra_body)
            elif _is_thinking_reject(e):
                extra_body = _strip_thinking_params(extra_body)
                self._mark_effort_unsupported()
                stream_iter = _create_stream(active_messages, extra_body)
            else:
                raise

        collected_chunks: list[str] = []
        prompt_tokens: Optional[int] = None
        completion_tokens: Optional[int] = None

        for chunk in stream_iter:
            usage_obj = getattr(chunk, 'usage', None)
            if usage_obj is not None:
                pt = getattr(usage_obj, 'prompt_tokens', None)
                ct = getattr(usage_obj, 'completion_tokens', None)
                if pt is not None:
                    prompt_tokens = int(pt)
                if ct is not None:
                    completion_tokens = int(ct)

            choices = getattr(chunk, 'choices', None) or []
            if choices:
                delta = getattr(choices[0], 'delta', None)
                text_piece = getattr(delta, 'content', None) if delta is not None else None
                if text_piece:
                    collected_chunks.append(text_piece)
                    yield {'type': 'delta', 'text': text_piece}

        full_text = "".join(collected_chunks)

        # 若上游流未返回 usage，先记录 usage_estimated 再执行安全字符估算（严禁把 Base64 长度 // 2 当 token）
        usage_estimated = (prompt_tokens is None) or (completion_tokens is None)
        if prompt_tokens is None:
            total_prompt_chars = _estimate_messages_prompt_chars(active_messages)
            prompt_tokens = max(1, total_prompt_chars // 2)
        if completion_tokens is None:
            completion_tokens = max(1, len(full_text) // 2) if full_text else 0

        cost = self._calc_and_record_usage(
            model_name,
            prompt_tokens,
            completion_tokens,
            call_type='chat_stream',
            usage_estimated=usage_estimated,
        )
        final_resp = LLMResponse(
            content=full_text,
            model=model_name,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_estimate=cost,
        )
        yield {'type': 'final', 'response': final_resp}

    def total_usage(self) -> dict:
        """线程安全返回累计用量深拷贝快照（含 E54 Decimal 成本与 by_model 明细）。"""
        with self._lock:
            snap = dict(self._usage)
            snap['by_model'] = copy.deepcopy(self._usage.get('by_model') or {})
            return snap

    def embed(self, texts, *, timeout: float = 15.0) -> list:
        """E12 / E49 B4：调用向量模型返回浮点向量列表（OpenAI 兼容 /v1/embeddings 规范，支持 timeout 保护）。"""
        model_name = self.models.get('embedding')
        if not model_name:
            raise ValueError("未配置 embedding 向量模型（models.yaml 或用户配置的 models.embedding），"
                             "L2 混合检索不可用，调用方应降级 Level 1")

        if isinstance(texts, str):
            texts_list = [texts]
        else:
            texts_list = [str(t) for t in (texts or [])]
        if not texts_list:
            return []

        if is_privacy_sanitize_enabled():
            sanitized_texts: list[str] = []
            emb_id_cnt = 0
            emb_bank_cnt = 0
            emb_phone_cnt = 0
            emb_email_cnt = 0
            for item_t in texts_list:
                cleaned_t, st = sanitize_text(item_t)
                sanitized_texts.append(cleaned_t)
                emb_id_cnt += int(st.get('id_masked') or 0)
                emb_bank_cnt += int(st.get('bank_masked') or 0)
                emb_phone_cnt += int(st.get('phone_masked') or 0)
                emb_email_cnt += int(st.get('email_masked') or 0)
            self._record_privacy_stats({
                'id_masked': emb_id_cnt,
                'bank_masked': emb_bank_cnt,
                'phone_masked': emb_phone_cnt,
                'email_masked': emb_email_cnt,
            })
            texts_list = sanitized_texts

        eff_timeout = min(self.timeout, max(1.0, float(timeout)))
        if self.use_openai:
            emb_kwargs: dict[str, Any] = {'model': model_name, 'input': texts_list}
            if _callable_accepts_kwarg(self.client.embeddings.create, 'timeout'):
                emb_kwargs['timeout'] = eff_timeout
            resp = self.client.embeddings.create(**emb_kwargs)
            data = sorted(resp.data, key=lambda d: getattr(d, 'index', 0))
            vecs = [list(map(float, d.embedding)) for d in data]
            usage_obj = getattr(resp, 'usage', None)
            prompt_tokens = int(getattr(usage_obj, 'prompt_tokens', 0) or 0)
        else:
            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json"
            }
            resp = self.client.post(
                f"{self.base_url}/embeddings",
                headers=headers,
                json={"model": model_name, "input": texts_list},
                timeout=eff_timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            items = sorted(data.get('data', []), key=lambda d: d.get('index', 0))
            vecs = [[float(x) for x in d['embedding']] for d in items]
            usage_obj = data.get('usage') or {}
            prompt_tokens = int(usage_obj.get('prompt_tokens', 0) or 0)

        if len(vecs) != len(texts_list):
            raise RuntimeError(f"embeddings 返回数量与输入不一致：{len(vecs)} != {len(texts_list)}")

        self._calc_and_record_usage(
            model_name,
            prompt_tokens,
            0,
            call_type='embed',
            usage_estimated=False,
        )
        return vecs
