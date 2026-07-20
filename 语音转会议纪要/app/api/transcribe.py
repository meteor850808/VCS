"""REST API 路由：上传转写、历史、导出、说话人重命名。

改造要点（相较旧版）：
- 移除内存 ``_tasks``，全部读写走 ``SessionStore``（JSON 文件持久化）。
- ``/export/{id}`` 支持 ``?format=md|txt|srt|json``（默认 md，向后兼容）。
- 新增 ``GET /history``、``DELETE /transcribe/{id}``、
  ``POST /transcribe/{id}/speakers``。
- ``load_audio`` 后按音频时长在转写前 400 拒绝（max_duration_sec）。
- ``language`` 参数透传后端；``force_language`` 配置可强制语言。
- 纪要 frontmatter 写入真实后端名与模型标识。
"""

import logging
import uuid
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse, Response

from app.config import settings
from app.services.audio import SUPPORTED_FORMATS, load_audio
from app.services.backends import get_backend, list_backends
from app.services.diarization import assign_speakers, diarize
from app.services.export_formats import rename_speakers as apply_speaker_rename
from app.services.export_formats import to_json, to_srt, to_txt
from app.services.meeting_notes import generate_minutes
from app.services.runtime_settings import (
    SettingsValidationError,
    apply_overrides,
    snapshot,
)
from app.services.store import SessionStore

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1")

# 历史存储（JSON 文件，项目根 store/ 目录）
store = SessionStore(settings.store_dir)


def _segments_to_dict(segments: list) -> list[dict]:
    """将 segment 列表转为响应形态。

    输入既可能是存储中的字典（来自 ``SessionStore``），
    也可能是 ASR 后端返回的 ``Segment`` 对象（来自 ``TranscriptionResult``），
    此处统一兼容两种形态。
    """
    out: list[dict] = []
    for s in segments:
        if isinstance(s, dict):
            out.append({
                "start": round(float(s.get("start", 0.0)), 2),
                "end": round(float(s.get("end", 0.0)), 2),
                "text": s.get("text", ""),
                "speaker": s.get("speaker", ""),
            })
        else:
            out.append({
                "start": round(float(getattr(s, "start", 0.0)), 2),
                "end": round(float(getattr(s, "end", 0.0)), 2),
                "text": getattr(s, "text", ""),
                "speaker": getattr(s, "speaker", ""),
            })
    return out


@router.post("/transcribe")
async def upload_and_transcribe(
    file: UploadFile,
    language: str = Form("", description="强制识别语言，如 zh/en/ja，空=自动"),
):
    """上传音频，运行 ASR + 可选说话人分离，并持久化到历史。"""
    ext = Path(file.filename or "audio.wav").suffix.lower()
    if ext not in SUPPORTED_FORMATS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的格式: {ext}，支持: {', '.join(sorted(SUPPORTED_FORMATS))}",
        )

    file_id = uuid.uuid4().hex
    save_path = settings.upload_dir / f"{file_id}{ext}"

    content = await file.read()
    max_bytes = settings.max_file_size_mb * 1024 * 1024
    if len(content) > max_bytes:
        raise HTTPException(
            status_code=400,
            detail=f"文件过大，最大 {settings.max_file_size_mb}MB",
        )
    save_path.write_bytes(content)

    try:
        audio = load_audio(save_path)

        # 时长守卫：转写前按音频长度拒绝超长音频
        duration = len(audio) / 16000.0
        if duration > settings.max_duration_sec:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"音频时长约 {duration / 60:.1f} 分钟，超过上限 "
                    f"{settings.max_duration_sec / 60:.0f} 分钟"
                    f"（{settings.max_duration_sec} 秒），已拒绝处理。"
                ),
            )

        # 语言：请求参数优先，其次配置强制语言
        effective_language = language or settings.force_language

        backend = get_backend()
        model_label = backend.model_label
        backend_name = backend.name
        result = backend.transcribe(audio, effective_language)

        # 说话人分离（可选）
        if settings.enable_diarization and settings.pyannote_auth_token:
            try:
                diar_result = diarize(save_path, settings.pyannote_auth_token)
                merged = assign_speakers(_segments_to_dict(result.segments), diar_result)
                for i, seg in enumerate(result.segments):
                    seg.speaker = merged[i]["speaker"] if i < len(merged) else ""
            except Exception as e:
                logger.warning("说话人分离失败，跳过: %s", e)

    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    finally:
        try:
            save_path.unlink(missing_ok=True)
        except OSError:
            pass

    # 持久化
    record_language = result.language or effective_language
    record = store.result_to_record(
        result,
        file.filename or "audio.wav",
        backend_name,
        model_label,
        record_language or "",
        task_id=file_id,
    )
    store.save(record)

    return JSONResponse({
        "task_id": file_id,
        "backend": backend_name,
        "model_label": model_label,
        "language": record_language,
        "duration": round(result.duration, 1),
        "elapsed": round(result.elapsed, 1),
        "segments": _segments_to_dict(result.segments),
    })


@router.get("/transcribe/{task_id}")
async def get_transcription(task_id: str):
    """获取转写结果（含说话人重命名表与结构化纪要，若存在）。"""
    record = store.load(task_id)
    if record is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return JSONResponse({
        "task_id": task_id,
        "segments": _segments_to_dict(record.segments),
        "speaker_names": record.speaker_names,
        "summary_structured": record.summary_structured,
        # 前端 renderResult 依赖 duration/elapsed 渲染时长与处理耗时；
        # 缺失会导致 elapsed.toFixed 抛 TypeError，整段渲染中断并弹"读取历史失败"。
        "duration": round(float(record.duration), 1),
        "elapsed": round(float(record.elapsed), 1),
    })


@router.get("/backends")
async def get_available_backends():
    """列出所有可用的 ASR 后端和当前激活的后端（含 implemented 状态）。"""
    return {
        "current": settings.asr_backend,
        "available": list_backends(),
    }


@router.get("/settings")
async def get_settings():
    """返回当前运行时设置（8 白名单字段 + 只读元信息 pyannote_configured）。

    ``pyannote_configured`` 由 ``bool(settings.pyannote_auth_token)`` 得出，
    用于前端判断是否需要提示"需配置 token"；该字段不在白名单、PUT 忽略。
    """
    data = snapshot()
    data["pyannote_configured"] = bool(settings.pyannote_auth_token)
    return data


@router.put("/settings")
async def put_settings(body: dict):
    """扁平 JSON 部分更新运行时设置；可选 ``persist`` 落盘 .env；可选 ``restart`` 重启进程。

    请求体仅含要变更的字段子集；``persist`` / ``restart`` 为可选顶层布尔
    （缺省 False）。白名单外字段（host/port/pyannote_auth_token 等）静默忽略。
    当 ``restart`` 为 True 时，先经 ``apply_overrides`` 写回内存/.env，再于
    后台线程延迟重启进程；本接口立即返回 200 并附 ``"restarting": true``，
    由前端显示遮罩并轮询 ``GET /settings`` 至服务恢复。
    """
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")

    persist = bool(body.get("persist", False))
    restart = bool(body.get("restart", False))
    # 顶层 persist / restart 不参与白名单字段更新；restart 在 apply 成功后才触发。
    partial = {k: v for k, v in body.items() if k not in ("persist", "restart")}

    try:
        updated = apply_overrides(partial, persist=persist)
    except SettingsValidationError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    # 校验已通过、内存/.env 已更新，再触发后台重启（避免校验失败却重启）。
    if restart:
        from app.services.restart import schedule_restart

        schedule_restart()
        return {**updated, "restarting": True}

    return updated


@router.get("/history")
async def get_history():
    """历史会话列表（倒序）。"""
    return [
        {
            "task_id": r.task_id,
            "filename": r.filename,
            "created_at": r.created_at,
            "backend": r.backend,
            "language": r.language,
            "duration": r.duration,
            "segment_count": len(r.segments),
        }
        for r in store.list()
    ]


@router.get("/export/{task_id}")
async def export_notes(
    task_id: str,
    fmt: str = Query("md", alias="format", description="md|txt|srt|json"),
):
    """导出会话（Markdown 默认 / TXT / SRT / JSON）。"""
    record = store.load(task_id)
    if record is None:
        raise HTTPException(status_code=404, detail="任务不存在")

    try:
        fmt = (fmt or "md").lower()
        if fmt not in ("md", "txt", "srt", "json"):
            raise HTTPException(
                status_code=400, detail=f"不支持的导出格式: {fmt}（支持 md/txt/srt/json）"
            )

        # mimetype + 文件名
        meta = {
            "md": ("text/markdown; charset=utf-8", f"minutes_{task_id[:8]}.md"),
            "txt": ("text/plain; charset=utf-8", f"minutes_{task_id[:8]}.txt"),
            "srt": ("application/x-subrip; charset=utf-8", f"minutes_{task_id[:8]}.srt"),
            "json": ("application/json; charset=utf-8", f"record_{task_id[:8]}.json"),
        }[fmt]

        if fmt == "md":
            from app.services.meeting_notes import parse_structure

            result = store.record_to_result(record)
            md = generate_minutes(
                result, record.backend, record.model_label, record.filename
            )
            # 若启用 LLM 且本次确实生成了结构化纪要，则持久化
            if settings.enable_llm_summary:
                from app.services.llm import check_ollama

                if check_ollama():
                    structure = parse_structure(md)
                    if structure["topics"] or structure["decisions"] or structure["todos"]:
                        record.summary_structured = structure
                        store.save(record)
            content = md
        elif fmt == "txt":
            result = store.record_to_result(record)
            content = to_txt(result, record.speaker_names)
        elif fmt == "srt":
            result = store.record_to_result(record)
            content = to_srt(result, record.speaker_names)
        else:  # json
            content = to_json(record.to_dict())

        return Response(
            content=content,
            media_type=meta[0],
            headers={
                "Content-Disposition": f'attachment; filename="{meta[1]}"',
            },
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("导出失败")
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.delete("/transcribe/{task_id}")
async def delete_transcription(task_id: str):
    """删除一条历史会话。"""
    ok = store.delete(task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="任务不存在")
    return Response(status_code=204)


@router.post("/transcribe/{task_id}/speakers")
async def rename_speaker_names(task_id: str, body: dict):
    """合并说话人重命名映射并持久化。

    请求体: ``{"mapping": {"SPEAKER_00": "张三"}}``
    """
    mapping = body.get("mapping") if isinstance(body, dict) else None
    if not isinstance(mapping, dict) or not mapping:
        raise HTTPException(
            status_code=400,
            detail="请求体需包含非空 mapping 对象，如 {\"mapping\": {\"SPEAKER_00\": \"张三\"}}",
        )

    record = store.rename_speakers(task_id, mapping)
    if record is None:
        raise HTTPException(status_code=404, detail="任务不存在")

    renamed = apply_speaker_rename(record.segments, record.speaker_names)
    return JSONResponse({
        "task_id": task_id,
        "speaker_names": record.speaker_names,
        "segments": _segments_to_dict(renamed),
    })
