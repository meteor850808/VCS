"""Nemotron 后端 — NVIDIA Nemotron-3.5-ASR-0.6B (ONNX INT4)。

支持中文 (zh-CN) 语音识别，流式推理。
模型下载: scripts/download_nemotron.py
"""

import json
import logging
import time
from pathlib import Path

import numpy as np
import onnxruntime as ort

from app.services.backends import (
    ASRBackend,
    Segment,
    TranscriptionResult,
    register,
)

logger = logging.getLogger(__name__)

# ---------- 常量 ----------
MODEL_DIR = Path(__file__).resolve().parent.parent.parent.parent / "models" / "nemotron"
SAMPLE_RATE = 16000
N_FFT = 512
HOP_LENGTH = 160        # 10ms
N_MELS = 128
WINDOW_LENGTH = 400     # 25ms
FMIN = 0
FMAX = 8000
PREEMPHASIS = 0.97
DITHER = 1e-5

# 编码器参数
ENCODER_FRAME_LEN = 65    # 编码器每次输入的 mel 帧数
ENCODER_OUT_LEN = 7       # 编码器每次输出的帧数 (8x 下采样)
ENCODER_STRIDE = 58       # 帧移 (65 - 7)
VOCAB_SIZE = 13088


def _load_blank_id() -> int:
    """从模型 genai_config.json 读取真实 blank_id。

    本项目模型在 ``model.blank_id = 13087`` 处放置 ``<blank>``（见 vocab.txt 第
    13088 行），而 ``0`` 实际是 ``<unk>``。此前硬编码 ``BLANK_ID = 0`` 导致模型对
    静音/无语音输出 13087 时，被当作普通 token，把 ``<blank>`` 拼进了转写文本。

    读取失败时回退到 13087，保证不破坏转写。
    """
    try:
        cfg_path = MODEL_DIR / "genai_config.json"
        with open(cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
        return int(cfg["model"]["blank_id"])
    except Exception:  # noqa: BLE001 - 配置缺失时回退到安全默认值
        return 13087


BLANK_ID = _load_blank_id()
SOS_ID = 1                # <bg-BG> 作为起始符

# 不应泄漏到输出文本的特殊 token。模型对静音/无语音输出 <blank>，其余为占位/控制
# 符（<unk>、<bg-BG> 等），解码拼接时一律过滤。
SPECIAL_TOKENS = frozenset(
    {"<blank>", "<unk>", "<bg-BG>", "</s>", "<s>", "<pad>"}
)

# 语言 ID 映射
LANG_IDS = {
    "zh": 30,    # zh-CN
    "en": 10,    # en-US
    "ja": 20,    # ja-JP
    "auto": -1,  # 自动
}

# ---------- 音频预处理 ----------


def _preemphasis(signal: np.ndarray, coeff: float = PREEMPHASIS) -> np.ndarray:
    """预加重滤波器。"""
    return np.append(signal[0], signal[1:] - coeff * signal[:-1])


def _stft(audio: np.ndarray) -> np.ndarray:
    """短时傅里叶变换，返回幅度谱 [freq, time]。"""
    # 使用 scipy 的 stft
    from scipy import signal as sg
    _, _, Zxx = sg.stft(
        audio,
        fs=SAMPLE_RATE,
        window="hann",
        nperseg=WINDOW_LENGTH,
        noverlap=WINDOW_LENGTH - HOP_LENGTH,
        nfft=N_FFT,
        boundary=None,
        padded=True,
    )
    return np.abs(Zxx)  # [freq, time]


def _mel_filterbank() -> np.ndarray:
    """构建 Mel 滤波器组 [n_mels, n_fft//2+1]。"""
    from scipy.signal import windows
    # Mel 刻度转换
    n_fft_half = N_FFT // 2 + 1
    mel_min = 2595 * np.log10(1 + FMIN / 700)
    mel_max = 2595 * np.log10(1 + FMAX / 700)
    mel_points = np.linspace(mel_min, mel_max, N_MELS + 2)
    hz_points = 700 * (10 ** (mel_points / 2595) - 1)
    bins = np.floor((n_fft_half - 1) * hz_points / (SAMPLE_RATE / 2)).astype(int)
    bins = np.clip(bins, 0, n_fft_half - 1)

    fbank = np.zeros((N_MELS, n_fft_half), dtype=np.float32)
    for m in range(1, N_MELS + 1):
        left = bins[m - 1]
        center = bins[m]
        right = bins[m + 1]
        for i in range(left, center):
            fbank[m - 1, i] = (i - left) / (center - left)
        for i in range(center, right):
            fbank[m - 1, i] = (right - i) / (right - center)
    return fbank


def _log_mel_spectrogram(audio: np.ndarray) -> np.ndarray:
    """提取 128-bin log-mel 频谱 [time, n_mels]。

    参数匹配 audio_processor_config.json:
        sample_rate=16000, n_fft=512, hop_length=160,
        n_mels=128, window_length=400, fmin=0, fmax=8000
    """
    # 加 dither（噪声注入）
    if DITHER > 0:
        audio = audio + np.random.randn(*audio.shape) * DITHER

    # 预加重
    audio = _preemphasis(audio)

    # STFT → 幅度谱 [freq, time]
    mag = _stft(audio)  # [freq, time]

    # Mel 滤波 [n_mels, time]
    fbank = _mel_filterbank()  # [n_mels, freq]
    mel_spec = fbank @ mag      # [n_mels, time]

    # 限制最小值，避免 log(0)
    mel_spec = np.maximum(mel_spec, 1e-10)

    # 取 log
    log_mel = np.log(mel_spec)  # [n_mels, time]

    return log_mel.T  # [time, n_mels]


# ---------- RNN-T 贪心解码 ----------


def _greedy_decode(
    encoder_session: ort.InferenceSession,
    decoder_session: ort.InferenceSession,
    joint_session: ort.InferenceSession,
    encoder_output: np.ndarray,
    encoded_length: np.ndarray,
    tokenizer: dict[int, str],
    language: str = "zh",
) -> str:
    """RNN-T 贪婪解码。"""
    tokens: list[str] = []

    # 初始化 decoder 状态
    h = np.zeros((2, 1, 640), dtype=np.float32)
    c = np.zeros((2, 1, 640), dtype=np.float32)
    prev_token = np.array([[SOS_ID]], dtype=np.int64)

    # 逐帧解码
    T = encoder_output.shape[1]
    for t in range(T):
        # Decoder 前向
        dec_out, h, c = decoder_session.run(
            ["decoder_output", "h_out", "c_out"],
            {"targets": prev_token, "h_in": h, "c_in": c},
        )

        # Joint 前向
        enc_t = encoder_output[:, t:t+1, :]  # [1, 1, 1024]
        # decoder 输出为 [1, 640, T]，joint 期望 [1, T, 640]
        dec_out_t = np.transpose(dec_out, (0, 2, 1))  # [1, T, 640]
        joint_out = joint_session.run(
            ["joint_output"],
            {"encoder_output": enc_t, "decoder_output": dec_out_t},
        )[0]  # [1, 1, 1, vocab]

        logits = joint_out[0, 0, 0, :]

        # 采样
        pred_id = int(np.argmax(logits))
        if pred_id != BLANK_ID:
            token = tokenizer.get(pred_id, "")
            if token:
                tokens.append(token)
            # 仅当预测为非空白 token 时，才把该 token 作为下一步 decoder 输入；
            # 这样 decoder 始终基于"已发出的最末非空白 token"（初始为 SOS）继续解码。
            prev_token = np.array([[pred_id]], dtype=np.int64)
        # 预测为空白(BLANK)：RNN-T 标准行为——保留上一步的 prev_token 不变，
        # 仅推进编码器帧、不向 decoder 喂回 BLANK token（否则 decoder 会卡死在
        # 持续输出 blank，导致整段转写为空）。

    # 过滤 <blank>/<unk>/<bg-BG> 等特殊 token，避免泄漏到输出文本；
    # 同时剔除空串（tokenizer.get 缺省值）。
    return "".join(t for t in tokens if t and t not in SPECIAL_TOKENS)


# ---------- 后端实现 ----------


@register("nemotron")
class NemotronBackend(ASRBackend):
    # 该后端当前不可用，已从可选列表禁用。
    # 根因：本 ONNX 模型(onnx-community/nemotron-3.5-asr-streaming-0.6b-onnx-int4)
    # 设计为配合 onnxruntime-genai 的 nemotron_speech 专有管线运行
    # (含特定特征归一化 / VAD 分段 / 内层 RNN-T 解码循环)，
    # 而本项目用手写裸 onnxruntime 跑 RNNT。实测 encoder 对任意输入
    # (静音/语音/纯音) 输出近乎恒定 -> joint 每帧都判 blank -> 0 段 -> 无文字。
    # 简单修正(mag_power / STFT 居中 / blank 处理)均无效，须接入官方管线方可修复。
    implemented = False

    def __init__(self):
        self._encoder = None
        self._decoder = None
        self._joint = None
        self._tokenizer: dict[int, str] = {}
        self._tokenizer_rev: dict[str, int] = {}
        self._fbank: np.ndarray | None = None

    @property
    def name(self) -> str:
        return "nemotron"

    @property
    def model_label(self) -> str:
        """返回 Nemotron 真实模型标识。"""
        return "Nemotron-3.5-ASR-0.6B (ONNX INT4)"

    @property
    def supports_streaming(self) -> bool:
        return True

    def load(self) -> None:
        """加载 ONNX 模型和 tokenizer。"""
        if self._encoder is not None:
            return

        if not MODEL_DIR.exists():
            msg = (
                f"Nemotron 模型未找到: {MODEL_DIR}\n"
                "请运行: python scripts/download_nemotron.py"
            )
            raise FileNotFoundError(msg)

        logger.info("Nemotron: 加载 ONNX 模型...")
        providers = ["CPUExecutionProvider"]

        self._encoder = ort.InferenceSession(
            str(MODEL_DIR / "encoder.onnx"), providers=providers
        )
        self._decoder = ort.InferenceSession(
            str(MODEL_DIR / "decoder.onnx"), providers=providers
        )
        self._joint = ort.InferenceSession(
            str(MODEL_DIR / "joint.onnx"), providers=providers
        )

        # 加载 tokenizer
        with open(MODEL_DIR / "vocab.txt", encoding="utf-8") as f:
            for i, line in enumerate(f):
                token = line.strip()
                if token:
                    self._tokenizer[i] = token
                    self._tokenizer_rev[token] = i

        # 预计算 mel 滤波器组
        self._fbank = _mel_filterbank()

        logger.info(
            "Nemotron: 模型加载完成 (vocab=%d)",
            len(self._tokenizer),
        )

    def transcribe(self, audio: np.ndarray, language: str = "") -> TranscriptionResult:
        if self._encoder is None:
            self.load()

        t0 = time.time()
        audio_len = len(audio)
        duration = audio_len / SAMPLE_RATE

        # 1. 提取 log-mel 特征 [time, 128]
        features = _log_mel_spectrogram(audio)

        # 2. 分块处理（编码器每次处理 65 帧，输出 7 帧）
        all_probs: list[np.ndarray] = []
        total_frames = features.shape[0]

        # 初始化缓存
        cache_channel = np.zeros((1, 24, 56, 1024), dtype=np.float32)
        cache_time = np.zeros((1, 24, 1024, 8), dtype=np.float32)
        cache_channel_len = np.array([0], dtype=np.int64)
        # 强制语言：空则自动（-1）
        lang_id = np.array(
            [LANG_IDS.get(language, LANG_IDS.get("auto", -1))],
            dtype=np.int64,
        )

        # 拼接到 65 的整数倍
        pad = ENCODER_FRAME_LEN - (total_frames % ENCODER_FRAME_LEN)
        if pad < ENCODER_FRAME_LEN:
            features = np.pad(features, ((0, pad), (0, 0)), mode="constant")

        num_chunks = features.shape[0] // ENCODER_FRAME_LEN

        for i in range(num_chunks):
            chunk = features[i * ENCODER_FRAME_LEN:(i + 1) * ENCODER_FRAME_LEN]
            chunk = np.expand_dims(chunk, axis=0).astype(np.float32)  # [1, 65, 128]
            chunk_len = np.array([chunk.shape[1]], dtype=np.int64)

            enc_out, enc_len, cache_channel, cache_time, cache_channel_len = (
                self._encoder.run(
                    [
                        "outputs",
                        "encoded_lengths",
                        "cache_last_channel_next",
                        "cache_last_time_next",
                        "cache_last_channel_len_next",
                    ],
                    {
                        "audio_signal": chunk,
                        "length": chunk_len,
                        "cache_last_channel": cache_channel,
                        "cache_last_time": cache_time,
                        "cache_last_channel_len": cache_channel_len,
                        "lang_id": lang_id,
                    },
                )
            )
            all_probs.append(enc_out)

        # 拼接编码器输出
        encoder_output = np.concatenate(all_probs, axis=1)  # [1, T', 1024]

        # 3. RNN-T 解码
        text = _greedy_decode(
            self._encoder,
            self._decoder,
            self._joint,
            encoder_output,
            np.array([encoder_output.shape[1]], dtype=np.int64),
            self._tokenizer,
        )

        elapsed = time.time() - t0

        # 4. 构建结果
        result = TranscriptionResult(
            language=language or "zh", duration=duration, elapsed=elapsed
        )
        if text.strip():
            result.segments.append(
                Segment(start=0.0, end=duration, text=text.strip())
            )

        logger.info(
            "Nemotron: %.1fs 音频, %.1fs 处理 (%.1fx), 文本=%s",
            duration,
            elapsed,
            duration / elapsed if elapsed > 0 else 0,
            text[:80] if text else "(空)",
        )
        return result

    def unload(self) -> None:
        self._encoder = None
        self._decoder = None
        self._joint = None
        self._tokenizer.clear()
        import gc

        gc.collect()
