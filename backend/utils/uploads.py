# -*- coding: utf-8 -*-
"""上传文件分块流式读取与体积上限守卫，防止超大恶意文件一次性 read() 耗尽内存。"""
from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException, UploadFile

DEFAULT_UPLOAD_CHUNK_BYTES = 1024 * 1024  # 1MB


def _reset_upload_stream(upload: UploadFile) -> None:
    try:
        upload.file.seek(0)
    except Exception:
        pass


def stream_upload_to_path(
    upload: UploadFile,
    target_path: Path,
    *,
    max_bytes: int,
    empty_message: str,
    too_large_message: str,
    chunk_bytes: int = DEFAULT_UPLOAD_CHUNK_BYTES,
) -> int:
    """分块流式写入磁盘并在超过 max_bytes 时立即中断与清理残片，返回总字节数。"""
    limit = max(0, int(max_bytes))
    step_base = max(1, int(chunk_bytes))
    total_bytes = 0
    _reset_upload_stream(upload)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target_path.open('wb') as out_fp:
            while True:
                to_read = min(step_base, (limit - total_bytes) + 1)
                chunk = upload.file.read(to_read)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > limit:
                    raise HTTPException(
                        status_code=422,
                        detail={'code': 'FILE_TOO_LARGE', 'message': too_large_message},
                    )
                out_fp.write(chunk)
        if total_bytes == 0:
            raise HTTPException(
                status_code=422,
                detail={'code': 'EMPTY_FILE', 'message': empty_message},
            )
    except Exception:
        target_path.unlink(missing_ok=True)
        raise
    return total_bytes


def read_upload_bytes_limited(
    upload: UploadFile,
    *,
    max_bytes: int,
    empty_message: str,
    too_large_message: str,
    chunk_bytes: int = DEFAULT_UPLOAD_CHUNK_BYTES,
) -> bytes:
    """分块受限读取上传内容到内存字节串，超过 max_bytes 时立即中断。"""
    limit = max(0, int(max_bytes))
    step_base = max(1, int(chunk_bytes))
    total_bytes = 0
    parts: list[bytes] = []
    _reset_upload_stream(upload)
    while True:
        to_read = min(step_base, (limit - total_bytes) + 1)
        chunk = upload.file.read(to_read)
        if not chunk:
            break
        total_bytes += len(chunk)
        if total_bytes > limit:
            raise HTTPException(
                status_code=422,
                detail={'code': 'FILE_TOO_LARGE', 'message': too_large_message},
            )
        parts.append(chunk)
    if total_bytes == 0:
        raise HTTPException(
            status_code=422,
            detail={'code': 'EMPTY_FILE', 'message': empty_message},
        )
    return b''.join(parts)
