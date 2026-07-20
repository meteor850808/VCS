"""ASR 后端插件系统。

统一接口 + 工厂模式，支持多模型热插拔。

约定（所有 ASRBackend 子类必须遵守）：
- ``implemented: bool = True``（类属性；stub 覆写为 ``False``）
- ``name: str``（实例属性，后端标识）
- ``model_label: str``（实例属性，返回该后端真实模型标识）
- ``transcribe(audio, language: str = "")``（language 非空时强制该语言）
"""

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class Segment:
    start: float
    end: float
    text: str
    speaker: str = ""
    avg_logprob: float = 0.0


@dataclass
class TranscriptionResult:
    segments: list[Segment] = field(default_factory=list)
    language: str = ""
    duration: float = 0.0
    elapsed: float = 0.0


class ASRBackend(ABC):
    """所有 ASR 模型需实现的统一接口。"""

    # 子类覆写：stub 后端置为 False，避免静默返回空结果。
    implemented: bool = True

    @abstractmethod
    def transcribe(self, audio: np.ndarray, language: str = "") -> TranscriptionResult:
        """转写音频数组 (16kHz 单声道 float32)，返回统一格式结果。

        ``language`` 非空时强制该语言、禁用自动检测。
        """
        ...

    @property
    @abstractmethod
    def name(self) -> str:
        """后端标识，如 'whisper', 'nemotron', 'qwen3', 'sensevoice'。"""
        ...

    @property
    @abstractmethod
    def model_label(self) -> str:
        """该后端真实模型标识（用于纪要 frontmatter，如 whisper→large-v3）。"""
        ...

    @property
    def requires_fp16(self) -> bool:
        return False

    @property
    def supports_streaming(self) -> bool:
        return False

    def load(self) -> None:
        """预加载模型（默认为懒加载，首次 transcribe 时初始化）。"""
        pass

    def unload(self) -> None:
        """释放模型资源。"""
        pass


@dataclass
class BackendInfo:
    """后端元信息（/backends 接口返回项）。"""

    name: str
    implemented: bool
    supports_streaming: bool
    requires_fp16: bool


# ---------- 注册表 & 工厂 ----------

_registry: dict[str, type[ASRBackend]] = {}


def register(name: str):
    """装饰器：注册后端到全局注册表。"""
    def decorator(cls: type[ASRBackend]):
        _registry[name] = cls
        logger.debug("注册 ASR 后端: %s", name)
        return cls
    return decorator


def get_backend(name: str | None = None) -> ASRBackend:
    """工厂：根据名称创建后端实例，默认由 settings.asr_backend 指定。

    若选中的后端未实现（stub），直接抛出清晰错误，
    而不是返回空结果让调用方难以排查。
    """
    if name is None:
        from app.config import settings
        name = settings.asr_backend

    if name not in _registry:
        available = ", ".join(sorted(_registry))
        msg = f"未知 ASR 后端: {name}，可用: {available}"
        raise ValueError(msg)

    cls = _registry[name]
    if not getattr(cls, "implemented", True):
        msg = (
            f"ASR 后端 '{name}' 当前不可用（已禁用：模型管线不兼容，"
            "转写结果恒为空）。请改用其它已实现的后端（如 whisper）。"
        )
        raise ValueError(msg)

    logger.info("创建 ASR 后端: %s (%s)", name, cls.__name__)
    return cls()


def list_backends() -> list[BackendInfo]:
    """列出所有已注册后端的元信息（含 implemented 状态）。"""
    infos: list[BackendInfo] = []
    for name in sorted(_registry):
        cls = _registry[name]
        try:
            inst = cls()
            supports_streaming = inst.supports_streaming
            requires_fp16 = inst.requires_fp16
        except Exception:  # 实例化失败也尽量返回元信息
            supports_streaming = False
            requires_fp16 = False
        infos.append(BackendInfo(
            name=name,
            implemented=getattr(cls, "implemented", True),
            supports_streaming=supports_streaming,
            requires_fp16=requires_fp16,
        ))
    return infos


# 延迟导入各后端模块（触发 register 装饰器，必须在 register 定义之后）
from app.services.backends import whisper  # noqa: F401, E402
from app.services.backends import nemotron  # noqa: F401, E402
from app.services.backends import qwen3  # noqa: F401, E402
from app.services.backends import sensevoice  # noqa: F401, E402
