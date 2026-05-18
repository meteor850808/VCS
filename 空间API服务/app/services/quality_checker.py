"""数据质量检查服务 — 属性完整性分析、关键字段验证、报告生成。"""

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from app.config import settings

CRITICAL_FIELDS = ["YWBH", "FEATURECODE", "ywbh", "featurecode", "FEATURE_CODE"]


@dataclass
class QualityIssue:
    severity: str         # "critical" | "warning" | "info"
    field: str
    issue_type: str       # "missing_field" | "null_values" | "type_mismatch" | "low_completeness"
    message: str
    affected_count: int


@dataclass
class QualityResult:
    file_name: str
    detected_format: str
    total_features: int
    total_fields: int
    completeness_score: float
    missing_fields: list[dict] = field(default_factory=list)
    null_value_counts: dict[str, int] = field(default_factory=dict)
    critical_fields_status: dict[str, dict] = field(default_factory=dict)
    issues: list[QualityIssue] = field(default_factory=list)
    attribute_schema: list = field(default_factory=list)


def check_quality(file_path: str, detected_format: str | None = None) -> QualityResult:
    """对文件执行数据质量检查。"""
    file_name = os.path.basename(file_path)

    # 格式检测
    from app.services.format_detection import detect_format, FieldSchema
    fmt_result = detect_format(file_path)
    fmt = detected_format or fmt_result.format_name

    result = QualityResult(
        file_name=file_name,
        detected_format=fmt,
        total_features=fmt_result.feature_count or 0,
        total_fields=len(fmt_result.attribute_schema),
        completeness_score=1.0,
        attribute_schema=[
            {"name": f.name, "field_type": f.field_type, "nullable": f.nullable}
            for f in fmt_result.attribute_schema
        ],
    )

    # 解析属性数据
    try:
        from app.services.attribute_processing import process_attributes
        attr = process_attributes(file_path, preserve_critical_fields=True)
        result.total_features = max(result.total_features, attr.total_input)
        result.total_fields = max(result.total_fields, len(attr.fields))

        # 分析 sample_data 中的空值
        if attr.sample_data:
            _analyze_null_values(result, attr.fields, attr.sample_data)
            _check_critical_fields(result, attr.fields, attr.sample_data)
    except Exception:
        pass

    # 计算综合评分
    result.completeness_score = _calculate_score(result)

    # 生成 issues 列表
    _build_issues(result)

    return result


def _analyze_null_values(result: QualityResult, fields: list[str], samples: list[dict]):
    """统计各字段空值数量。"""
    null_counts = {}
    for f in fields:
        null_counts[f] = sum(1 for row in samples if row.get(f) in (None, '', ' '))
    result.null_value_counts = null_counts

    missing = []
    total = len(samples)
    for f, count in null_counts.items():
        if count > 0:
            missing.append({"field": f, "null_count": count, "null_rate": round(count / total, 3)})
    result.missing_fields = sorted(missing, key=lambda x: x['null_count'], reverse=True)


def _check_critical_fields(result: QualityResult, fields: list[str], samples: list[dict]):
    """专项检查 YWBH 和 FEATURECODE。"""
    total = len(samples)

    # 匹配字段名（大小写不敏感）
    def find_field(pattern: str) -> str | None:
        for f in fields:
            if f.upper() == pattern.upper():
                return f
        return None

    for key in ["YWBH", "FEATURECODE"]:
        field = find_field(key)
        if not field:
            result.critical_fields_status[key] = {
                "present": False,
                "complete": False,
                "null_count": total,
                "message": f"关键字段 {key} 不存在",
            }
        else:
            null_count = sum(1 for row in samples if row.get(field) in (None, '', ' '))
            result.critical_fields_status[key] = {
                "present": True,
                "complete": null_count == 0,
                "null_count": null_count,
                "field_name": field,
            }


def _calculate_score(result: QualityResult) -> float:
    """计算完整性评分 0.0 - 1.0。"""
    total = result.total_features
    if total == 0:
        return 1.0

    scores = []

    # 通用字段得分 (50%)
    generic_score = 1.0
    null_rates = []
    for entry in result.missing_fields:
        null_rates.append(entry.get('null_rate', 0))
    if null_rates:
        generic_score = 1.0 - sum(null_rates) / len(null_rates)
    scores.append(generic_score * 0.5)

    # 关键字段得分 (50%)
    critical_score = 1.0
    for key, status in result.critical_fields_status.items():
        if not status.get('present'):
            critical_score -= 0.25
        elif not status.get('complete'):
            nc = status.get('null_count', 0)
            critical_score -= 0.25 * (nc / total)
    scores.append(max(0, critical_score) * 0.5)

    return round(sum(scores), 3)


def _build_issues(result: QualityResult):
    """生成问题列表。"""
    issues = []

    # 关键字段问题
    for key, status in result.critical_fields_status.items():
        if not status.get('present'):
            issues.append(QualityIssue(
                severity="critical",
                field=key,
                issue_type="missing_field",
                message=f"关键字段 {key} 在数据中缺失",
                affected_count=result.total_features,
            ))
        elif not status.get('complete'):
            issues.append(QualityIssue(
                severity="critical",
                field=key,
                issue_type="null_values",
                message=f"关键字段 {key} 有 {status.get('null_count')} 条空值",
                affected_count=status.get('null_count', 0),
            ))

    # 空值率高的字段
    for entry in result.missing_fields:
        if entry.get('null_rate', 0) > 0.3:
            severity = "warning" if entry['null_rate'] < 0.6 else "critical"
            issues.append(QualityIssue(
                severity=severity,
                field=entry['field'],
                issue_type="low_completeness",
                message=f"字段 {entry['field']} 空值率 {entry['null_rate']:.1%}",
                affected_count=entry.get('null_count', 0),
            ))

    result.issues = sorted(issues, key=lambda x: {"critical": 0, "warning": 1, "info": 2}[x.severity])


def generate_html_report(result: QualityResult, output_path: str) -> str:
    """生成 HTML 质量报告。"""
    score_color = _score_color(result.completeness_score)
    issues_html = ""
    for issue in (result.issues or []):
        sev_color = {"critical": "#e74c3c", "warning": "#f39c12", "info": "#3498db"}.get(issue.severity, "#666")
        issues_html += f"""
        <tr>
          <td><span style="color:{sev_color};font-weight:bold">{issue.severity.upper()}</span></td>
          <td>{issue.field}</td>
          <td>{issue.issue_type}</td>
          <td>{issue.message}</td>
          <td>{issue.affected_count}</td>
        </tr>"""

    critical_rows = ""
    for key, status in (result.critical_fields_status or {}).items():
        icon = "✓" if status.get('complete') else "✗"
        color = "#27ae60" if status.get('complete') else "#e74c3c"
        critical_rows += f"""
        <tr>
          <td>{key}</td>
          <td style="color:{color}">{icon} {'存在' if status.get('present') else '缺失'}</td>
          <td>{'完整' if status.get('complete') else f"{status.get('null_count', 0)} 条空值"}</td>
        </tr>"""

    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>质量报告 — {result.file_name}</title>
<style>
  body {{ font-family: -apple-system, "Microsoft YaHei", sans-serif; max-width: 960px; margin: 40px auto; padding: 20px; background: #f8f9fa; color: #333; }}
  h1 {{ border-bottom: 3px solid {score_color}; padding-bottom: 10px; }}
  .score {{ font-size: 48px; font-weight: bold; color: {score_color}; text-align: center; margin: 20px 0; }}
  .score-label {{ text-align: center; color: #666; font-size: 14px; }}
  .stats {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 16px; margin: 24px 0; }}
  .stat-card {{ background: white; border-radius: 8px; padding: 16px; text-align: center; box-shadow: 0 1px 3px rgba(0,0,0,.1); }}
  .stat-value {{ font-size: 28px; font-weight: bold; color: #2c3e50; }}
  .stat-label {{ font-size: 12px; color: #888; margin-top: 4px; }}
  table {{ width: 100%; border-collapse: collapse; margin: 16px 0; background: white; border-radius: 8px; overflow: hidden; box-shadow: 0 1px 3px rgba(0,0,0,.1); }}
  th, td {{ padding: 10px 14px; text-align: left; border-bottom: 1px solid #eee; }}
  th {{ background: #f1f3f4; font-weight: 600; font-size: 13px; }}
  h2 {{ margin-top: 32px; color: #2c3e50; }}
  .footer {{ text-align: center; color: #999; font-size: 12px; margin-top: 40px; }}
</style>
</head>
<body>
<h1>矢量数据质量报告</h1>
<p>文件名: {result.file_name} &nbsp;|&nbsp; 格式: {result.detected_format} &nbsp;|&nbsp; 检测时间: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}</p>

<div class="score">{result.completeness_score:.1%}</div>
<div class="score-label">数据完整性评分</div>

<div class="stats">
  <div class="stat-card"><div class="stat-value">{result.total_features:,}</div><div class="stat-label">要素总数</div></div>
  <div class="stat-card"><div class="stat-value">{result.total_fields}</div><div class="stat-label">字段总数</div></div>
  <div class="stat-card"><div class="stat-value">{len(result.missing_fields)}</div><div class="stat-label">含空值字段</div></div>
  <div class="stat-card"><div class="stat-value">{len(result.issues or [])}</div><div class="stat-label">问题总数</div></div>
</div>

<h2>关键字段状态 (YWBH / FEATURECODE)</h2>
<table>
  <tr><th>字段</th><th>状态</th><th>详情</th></tr>
  {critical_rows}
</table>

<h2>问题列表</h2>
<table>
  <tr><th>级别</th><th>字段</th><th>类型</th><th>描述</th><th>影响数量</th></tr>
  {issues_html or '<tr><td colspan="5" style="text-align:center;color:#888">未发现问题</td></tr>'}
</table>

<h2>空值统计</h2>
<table>
  <tr><th>字段</th><th>空值数</th><th>空值率</th></tr>
  {"".join(f'<tr><td>{e["field"]}</td><td>{e["null_count"]}</td><td>{e["null_rate"]:.1%}</td></tr>' for e in result.missing_fields[:20]) or '<tr><td colspan="3" style="text-align:center;color:#888">所有字段完整</td></tr>'}
</table>

<div class="footer">Vector Conversion Service — 自动生成质量报告</div>
</body>
</html>"""

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, 'w', encoding='utf-8') as f:
        f.write(html)
    return output_path


def generate_json_report(result: QualityResult, output_path: str) -> str:
    """生成 JSON 格式质量报告。"""
    data = {
        "file_name": result.file_name,
        "detected_format": result.detected_format,
        "total_features": result.total_features,
        "total_fields": result.total_fields,
        "completeness_score": result.completeness_score,
        "missing_fields": result.missing_fields,
        "null_value_counts": result.null_value_counts,
        "critical_fields_status": result.critical_fields_status,
        "issues": [
            {"severity": i.severity, "field": i.field, "issue_type": i.issue_type,
             "message": i.message, "affected_count": i.affected_count}
            for i in (result.issues or [])
        ],
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return output_path


def _score_color(score: float) -> str:
    if score >= 0.85:
        return "#27ae60"
    elif score >= 0.6:
        return "#f39c12"
    return "#e74c3c"
