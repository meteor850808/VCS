"""五维质量评分模型 — 完整性/准确性/一致性/唯一性/及时性。

评分维度:
  completeness: 字段空值率（权重 0.25）
  accuracy:     字段类型/值域匹配度（权重 0.25）
  consistency:  跨字段逻辑一致性（权重 0.20）
  uniqueness:   重复记录率（权重 0.15）
  timeliness:   数据时效性（权重 0.15）
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class QualityDimensions:
    completeness: float = 1.0   # 完整性
    accuracy: float = 1.0       # 准确性
    consistency: float = 1.0    # 一致性
    uniqueness: float = 1.0     # 唯一性
    timeliness: float = 1.0     # 及时性
    score_overall: float = 1.0  # 综合评分


def _clamp(v: float) -> float:
    return max(0.0, min(1.0, v))


def calculate_score(
    completeness_null_rate: float = 0.0,
    accuracy_fail_rate: float = 0.0,
    consistency_fail_rate: float = 0.0,
    duplicate_rate: float = 0.0,
    days_since_update: int = 0,
    completeness_weight: float = 0.25,
    accuracy_weight: float = 0.25,
    consistency_weight: float = 0.20,
    uniqueness_weight: float = 0.15,
    timeliness_weight: float = 0.15,
) -> QualityDimensions:
    """五维评分计算。

    Args:
        completeness_null_rate: 字段空值率（0~1）。
        accuracy_fail_rate: 类型/值域检查失败率（0~1）。
        consistency_fail_rate: 逻辑一致性失败率（0~1）。
        duplicate_rate: 重复记录率（0~1）。
        days_since_update: 距上次更新的天数。
        *_weight: 各维度权重。

    Returns:
        QualityDimensions 包含各维度得分和综合评分。
    """
    completeness = _clamp(1.0 - completeness_null_rate)
    accuracy = _clamp(1.0 - accuracy_fail_rate)
    consistency = _clamp(1.0 - consistency_fail_rate)
    uniqueness = _clamp(1.0 - duplicate_rate)
    timeliness = _clamp(min(1.0, 30.0 / max(days_since_update, 1)) if days_since_update > 0 else 1.0)

    score_overall = _clamp(
        completeness * completeness_weight
        + accuracy * accuracy_weight
        + consistency * consistency_weight
        + uniqueness * uniqueness_weight
        + timeliness * timeliness_weight
    )

    return QualityDimensions(
        completeness=round(completeness, 4),
        accuracy=round(accuracy, 4),
        consistency=round(consistency, 4),
        uniqueness=round(uniqueness, 4),
        timeliness=round(timeliness, 4),
        score_overall=round(score_overall, 4),
    )


def score_color(score: float) -> str:
    """评分 → 颜色（用于前端展示）。"""
    if score >= 0.85:
        return "green"
    if score >= 0.6:
        return "orange"
    return "red"
