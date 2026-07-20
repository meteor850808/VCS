import logging
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

from app.config import settings

logger = logging.getLogger(__name__)

SUPPORTED_FORMATS = {".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aac", ".wma"}

_ffmpeg_path: Path | None = None


def _find_ffmpeg() -> Path | None:
    """查找 ffmpeg 可执行文件，优先项目内 bin/，其次系统 PATH。"""
    local = Path(__file__).resolve().parent.parent.parent / "bin" / "ffmpeg.exe"
    if local.exists():
        return local
    try:
        result = subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True)
        if result.returncode == 0:
            return Path("ffmpeg")
    except (FileNotFoundError, subprocess.CalledProcessError):
        pass
    return None


def has_ffmpeg() -> bool:
    """检查 ffmpeg 是否可用。"""
    global _ffmpeg_path
    if _ffmpeg_path is None:
        _ffmpeg_path = _find_ffmpeg()
    return _ffmpeg_path is not None


def get_ffmpeg_path() -> Path:
    """返回 ffmpeg 路径，不可用时抛出异常。"""
    global _ffmpeg_path
    if _ffmpeg_path is None:
        _ffmpeg_path = _find_ffmpeg()
    if _ffmpeg_path is None:
        msg = "ffmpeg 未安装，请在项目 bin/ 目录放置 ffmpeg.exe 或安装到系统 PATH"
        raise RuntimeError(msg)
    return _ffmpeg_path


def convert_to_wav(input_path: Path, output_path: Path) -> None:
    """用 ffmpeg 将任意音频文件转为 16kHz 单声道 WAV。"""
    ffmpeg = str(get_ffmpeg_path())
    cmd = [
        ffmpeg, "-y",
        "-i", str(input_path),
        "-ar", "16000",
        "-ac", "1",
        "-sample_fmt", "s16",
        str(output_path),
    ]
    subprocess.run(cmd, capture_output=True, check=True)


def load_audio(file_path: Path, sample_rate: int = 16000) -> np.ndarray:
    """加载音频文件，返回 16kHz 单声道 float32 数组。

    支持格式转换 + AI 降噪（可选）。
    """
    ext = file_path.suffix.lower()

    if ext == ".wav":
        audio, orig_sr = sf.read(file_path, dtype="float32")
        if orig_sr != sample_rate:
            audio = _resample(audio, orig_sr, sample_rate)
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
    else:
        if not has_ffmpeg():
            msg = f"不支持 {ext} 格式，请安装 ffmpeg 或使用 WAV 文件"
            raise RuntimeError(msg)
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            convert_to_wav(file_path, tmp_path)
            audio, _ = sf.read(tmp_path, dtype="float32")
            if audio.ndim > 1:
                audio = audio.mean(axis=1)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    # AI 降噪
    if settings.enable_noise_reduction:
        audio = _reduce_noise(audio, sample_rate)

    return audio


def _reduce_noise(audio: np.ndarray, sr: int) -> np.ndarray:
    """AI 降噪预处理（noisereduce）。"""
    if audio.size < sr:  # 小于 1 秒的音频跳过
        return audio
    try:
        import noisereduce as nr
        # 用前 0.5 秒作为噪声样本（假设开头无语音）
        noise_sample = audio[: min(int(sr * 0.5), audio.size)]
        reduced = nr.reduce_noise(
            y=audio,
            sr=sr,
            y_noise=noise_sample,
            prop_decrease=settings.noise_reduce_level,
            n_fft=512,
            n_jobs=1,
        )
        logger.debug("降噪完成: %.1f%% 强度", settings.noise_reduce_level * 100)
        return reduced.astype(np.float32)
    except ImportError:
        logger.warning("noisereduce 未安装，跳过降噪")
        return audio
    except Exception as e:
        logger.warning("降噪失败，跳过: %s", e)
        return audio


def _resample(audio: np.ndarray, orig_sr: int, target_sr: int) -> np.ndarray:
    """简单的线性重采样（scipy 不可用时回退）。"""
    try:
        from scipy import signal  # type: ignore[import-untyped]
        ratio = target_sr / orig_sr
        new_len = int(len(audio) * ratio)
        return signal.resample(audio, new_len)
    except ImportError:
        ratio = target_sr / orig_sr
        new_len = int(len(audio) * ratio)
        indices = (np.arange(new_len) / ratio).astype(np.int64)
        indices = np.clip(indices, 0, len(audio) - 1)
        return audio[indices]
