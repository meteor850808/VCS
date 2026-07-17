"""回归测试：修复 Nemotron 后端 ``<blank>`` 泄漏到转写文本的问题。

根因：模型在 ``model.blank_id = 13087``（vocab.txt 中 ``<blank>``）处输出 blank，
而原代码硬编码 ``BLANK_ID = 0``（实际是 ``<unk>``）。静音/无语音时模型输出 13087，
被当作普通 token，把 ``<blank>`` 拼进了文本。

本测试全部使用 mock 构造 ``encoder_output`` / ``decoder_session`` / ``joint_session``
/ ``tokenizer``，**不加载任何真实 ONNX 模型**。
"""

from unittest.mock import MagicMock

import numpy as np
import pytest

from app.services.backends.nemotron import (
    BLANK_ID,
    SPECIAL_TOKENS,
    NemotronBackend,
    _greedy_decode,
    _mel_filterbank,
)

VOCAB_SIZE = 13088
# 测试用 tokenizer：覆盖特殊 token 与若干中文 token
TOKENS = {
    0: "<unk>",
    1: "<bg-BG>",
    13087: "<blank>",
    100: "你",
    200: "好",
    300: "世",
    400: "界",
}


def _make_decoder() -> MagicMock:
    """构造 decoder mock：每次 run 返回固定形状的 (dec_out, h, c)。"""
    dec = MagicMock()
    dec_out = np.zeros((1, 640, 1), dtype=np.float32)
    h = np.zeros((2, 1, 640), dtype=np.float32)
    c = np.zeros((2, 1, 640), dtype=np.float32)
    dec.run.return_value = [dec_out, h, c]
    return dec


def _make_joint(pred_ids: list[int]) -> MagicMock:
    """构造 joint mock：按 pred_ids 顺序，每次 run 返回 argmax = 对应 id 的 logits。"""
    joint = MagicMock()
    logits_list: list[np.ndarray] = []
    for pid in pred_ids:
        lg = np.zeros((1, 1, 1, VOCAB_SIZE), dtype=np.float32)
        lg[0, 0, 0, pid] = 1.0
        logits_list.append(lg)

    def _side_effect(*_args, **_kwargs):
        return [logits_list.pop(0)]

    joint.run.side_effect = _side_effect
    return joint


def _make_joint_all_blank(num_frames: int) -> MagicMock:
    """构造 joint mock：任意调用都返回 blank logits（用于静音场景）。"""
    joint = MagicMock()

    def _side_effect(*_args, **_kwargs):
        lg = np.zeros((1, 1, 1, VOCAB_SIZE), dtype=np.float32)
        lg[0, 0, 0, BLANK_ID] = 1.0
        return [lg]

    joint.run.side_effect = _side_effect
    return joint


def _encoder_output(num_frames: int) -> np.ndarray:
    return np.zeros((1, num_frames, 1024), dtype=np.float32)


# ---------- a) 连续 blank → 空文本 ----------

def test_all_blank_returns_empty():
    num = 12
    joint = _make_joint([BLANK_ID] * num)
    dec = _make_decoder()
    text = _greedy_decode(
        MagicMock(), dec, joint,
        _encoder_output(num), np.array([num]), TOKENS,
    )
    assert text == ""
    # 不应包含任何 <blank>
    assert "<blank>" not in text


# ---------- b) 正常 token 与 blank 混合 → 仅正常文本 ----------

def test_blank_mixed_with_text():
    pred_ids = [100, BLANK_ID, 200, BLANK_ID, 100, BLANK_ID, 200]
    joint = _make_joint(pred_ids)
    dec = _make_decoder()
    text = _greedy_decode(
        MagicMock(), dec, joint,
        _encoder_output(len(pred_ids)), np.array([len(pred_ids)]), TOKENS,
    )
    assert text == "你好你好"
    assert "<blank>" not in text


# ---------- c) <unk> 被过滤 ----------

def test_unk_is_filtered():
    # 0 = <unk>，13087 = <blank>
    pred_ids = [0, 100, 0, 13087, 100]
    joint = _make_joint(pred_ids)
    dec = _make_decoder()
    text = _greedy_decode(
        MagicMock(), dec, joint,
        _encoder_output(len(pred_ids)), np.array([len(pred_ids)]), TOKENS,
    )
    assert text == "你你"
    assert "<unk>" not in text
    assert "<blank>" not in text


# ---------- d) 多次解码结果相互独立（无可变默认值污染） ----------

def test_multiple_decode_calls_independent():
    pred_ids_a = [100, 200, 300, 400]
    pred_ids_b = [BLANK_ID] * 5

    text_a = _greedy_decode(
        MagicMock(), _make_decoder(), _make_joint(pred_ids_a),
        _encoder_output(len(pred_ids_a)), np.array([len(pred_ids_a)]), TOKENS,
    )
    text_b = _greedy_decode(
        MagicMock(), _make_decoder(), _make_joint(pred_ids_b),
        _encoder_output(len(pred_ids_b)), np.array([len(pred_ids_b)]), TOKENS,
    )
    assert text_a == "你好世界"
    assert text_b == ""
    # 第二次调用不应受第一次影响（独立实例）
    assert text_a != text_b


# ---------- e) BLANK_ID 与过滤器与模型配置一致 ----------

def test_blank_id_matches_model_config():
    assert BLANK_ID == 13087
    assert "<blank>" in SPECIAL_TOKENS
    assert "<unk>" in SPECIAL_TOKENS
    assert "<bg-BG>" in SPECIAL_TOKENS


# ---------- f) 端到端：静音音频不产生 segment（mock 后端，不加载 ONNX） ----------

def _mock_backend_for_transcribe(pred_ids: list[int]) -> NemotronBackend:
    """构造一个跳过真实模型加载、用 mock 会话驱动 transcribe 的后端。"""
    b = NemotronBackend()

    encoder = MagicMock()
    enc_out = np.zeros((1, 7, 1024), dtype=np.float32)
    enc_len = np.array([7], dtype=np.int64)
    cache_c = np.zeros((1, 24, 56, 1024), dtype=np.float32)
    cache_t = np.zeros((1, 24, 1024, 8), dtype=np.float32)
    cache_cl = np.array([1], dtype=np.int64)
    encoder.run.return_value = (enc_out, enc_len, cache_c, cache_t, cache_cl)

    b._encoder = encoder
    b._decoder = _make_decoder()
    # pred_ids 决定 joint 输出；不足处用 blank 补齐
    full = list(pred_ids) + [BLANK_ID] * max(0, 14 - len(pred_ids))
    b._joint = _make_joint(full[:14])
    b._tokenizer = dict(TOKENS)
    b._fbank = _mel_filterbank()
    return b


def test_transcribe_silence_produces_no_segment():
    b = _mock_backend_for_transcribe([])  # 全 blank
    audio = np.zeros(16000, dtype=np.float32)  # 1s 静音
    result = b.transcribe(audio)
    assert result.segments == []
    assert result.duration > 0


def test_transcribe_with_speech_produces_segment():
    b = _mock_backend_for_transcribe([100, 200, 300, 400])  # 你好世界
    audio = np.zeros(16000, dtype=np.float32)
    result = b.transcribe(audio)
    assert len(result.segments) == 1
    assert result.segments[0].text == "你好世界"
