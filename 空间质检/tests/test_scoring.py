"""P4: 五维质量评分测试 — app/services/quality/scoring.py 0% → 100%。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from app.services.quality.scoring import (
    QualityDimensions,
    _clamp,
    calculate_score,
    score_color,
)


class TestClamp:
    def test_bounds(self):
        assert _clamp(-1.0) == 0.0
        assert _clamp(2.0) == 1.0
        assert _clamp(0.5) == 0.5

    def test_boundary_values(self):
        assert _clamp(0.0) == 0.0
        assert _clamp(1.0) == 1.0


class TestCalculateScore:
    def test_perfect_data(self):
        d = calculate_score()
        assert d.completeness == 1.0
        assert d.accuracy == 1.0
        assert d.consistency == 1.0
        assert d.uniqueness == 1.0
        assert d.timeliness == 1.0
        assert d.score_overall == 1.0

    def test_all_failures(self):
        d = calculate_score(
            completeness_null_rate=1.0,
            accuracy_fail_rate=1.0,
            consistency_fail_rate=1.0,
            duplicate_rate=1.0,
            days_since_update=100,
        )
        assert d.completeness == 0.0
        assert d.accuracy == 0.0
        assert d.consistency == 0.0
        assert d.uniqueness == 0.0
        assert d.timeliness == pytest.approx(0.3)  # 30/100
        assert d.score_overall == pytest.approx(0.3 * 0.15)

    def test_mixed_case(self):
        d = calculate_score(
            completeness_null_rate=0.2,
            accuracy_fail_rate=0.1,
            consistency_fail_rate=0.0,
            duplicate_rate=0.05,
            days_since_update=2,
        )
        assert d.completeness == pytest.approx(0.8)
        assert d.accuracy == pytest.approx(0.9)
        assert d.consistency == 1.0
        assert d.uniqueness == pytest.approx(0.95)
        # timeliness = 30 / max(2,1) = 15 → clamp to 1.0
        assert d.timeliness == 1.0

    def test_timeliness_clamp_high(self):
        """天数少 → timeliness = min(1, 30/n) 取 1.0"""
        d = calculate_score(days_since_update=10)
        assert d.timeliness == 1.0

    def test_timeliness_low(self):
        d = calculate_score(days_since_update=120)
        assert d.timeliness == pytest.approx(0.25)  # 30/120

    def test_timeliness_zero_days(self):
        d = calculate_score(days_since_update=0)
        assert d.timeliness == 1.0

    def test_weighted_overall(self):
        """验证默认权重加权和"""
        d = calculate_score(
            completeness_null_rate=0.5,
            accuracy_fail_rate=0.5,
            consistency_fail_rate=0.5,
            duplicate_rate=0.5,
            days_since_update=60,
        )
        expected = (
            0.5 * 0.25 + 0.5 * 0.25 + 0.5 * 0.20 + 0.5 * 0.15 + 0.5 * 0.15
        )
        assert d.score_overall == pytest.approx(expected)

    def test_custom_weights(self):
        d = calculate_score(
            completeness_null_rate=1.0,
            completeness_weight=1.0,
            accuracy_weight=0.0,
            consistency_weight=0.0,
            uniqueness_weight=0.0,
            timeliness_weight=0.0,
        )
        assert d.completeness == 0.0
        assert d.score_overall == 0.0

    def test_rounding_precision(self):
        d = calculate_score(completeness_null_rate=0.12345)
        # round 四舍五入 → 4 位小数
        assert d.completeness == pytest.approx(0.8765, abs=1e-4)

    def test_negative_rates_clamped(self):
        d = calculate_score(completeness_null_rate=-0.5, duplicate_rate=1.5)
        assert d.completeness == 1.0
        assert d.uniqueness == 0.0


class TestScoreColor:
    def test_green(self):
        assert score_color(0.85) == "green"
        assert score_color(1.0) == "green"

    def test_orange(self):
        assert score_color(0.6) == "orange"
        assert score_color(0.84) == "orange"

    def test_red(self):
        assert score_color(0.59) == "red"
        assert score_color(0.0) == "red"


class TestDataclasses:
    def test_defaults(self):
        d = QualityDimensions()
        assert d.score_overall == 1.0
        assert d.completeness == 1.0