"""Whisper 后端 — faster-whisper 实现。"""

import logging
import os
import time

import numpy as np

from app.config import settings
from app.services.backends import (
    ASRBackend,
    Segment,
    TranscriptionResult,
    register,
)

logger = logging.getLogger(__name__)


@register("whisper")
class WhisperBackend(ASRBackend):
    _model = None

    @property
    def name(self) -> str:
        return "whisper"

    @property
    def model_label(self) -> str:
        """返回 whisper 真实模型标识。"""
        return settings.whisper_model_size

    def load(self) -> None:
        """预加载 Whisper 模型。"""
        self._get_model()

    def _get_model(self):
        if self._model is None:
            from faster_whisper import WhisperModel

            logger.info(
                "加载 Whisper 模型: %s (device=%s, compute_type=%s)",
                settings.whisper_model_size,
                settings.whisper_device,
                settings.whisper_compute_type,
            )

            old_endpoint = os.environ.pop("HF_ENDPOINT", None)
            old_offline = os.environ.get("HF_HUB_OFFLINE")

            if settings.offline_mode:
                os.environ["HF_HUB_OFFLINE"] = "1"
            elif settings.hf_endpoint:
                os.environ["HF_ENDPOINT"] = settings.hf_endpoint

            self._model = WhisperModel(
                settings.whisper_model_size,
                device=settings.whisper_device,
                compute_type=settings.whisper_compute_type,
            )

            if old_endpoint is not None:
                os.environ["HF_ENDPOINT"] = old_endpoint
            else:
                os.environ.pop("HF_ENDPOINT", None)
            if old_offline is not None:
                os.environ["HF_HUB_OFFLINE"] = old_offline
            else:
                os.environ.pop("HF_HUB_OFFLINE", None)

        return self._model

    def transcribe(self, audio: np.ndarray, language: str = "") -> TranscriptionResult:
        model = self._get_model()
        t0 = time.time()

        kwargs: dict = dict(
            beam_size=5,
            vad_filter=True,
            vad_parameters=dict(min_silence_duration_ms=500),
        )
        if language:
            # 强制语言：禁用自动检测，且不做翻译任务
            kwargs["language"] = language
            kwargs["task"] = "transcribe"
        if settings.whisper_hotwords:
            # 注意：faster-whisper 1.x 的 transcribe 接受 `hotwords` 但不接受
            # `hotword_weight`（该参数在旧版/其他分支存在，当前依赖版本会 500）。
            kwargs["hotwords"] = settings.whisper_hotwords
            logger.info("Whisper 热词: %s", settings.whisper_hotwords)

        segments_gen, info = model.transcribe(audio, **kwargs)

        result = TranscriptionResult(language=info.language, duration=info.duration)
        for seg in segments_gen:
            result.segments.append(
                Segment(
                    start=seg.start,
                    end=seg.end,
                    text=seg.text.strip(),
                    avg_logprob=seg.avg_logprob,
                )
            )
        result.elapsed = time.time() - t0
        logger.info(
            "Whisper: %.1fs 音频, %.1fs 处理 (%.1fx)",
            result.duration,
            result.elapsed,
            result.duration / result.elapsed if result.elapsed > 0 else 0,
        )
        return result

    def unload(self) -> None:
        if self._model is not None:
            self._model = None
            import gc
            gc.collect()
            logger.info("Whisper 模型已释放")
