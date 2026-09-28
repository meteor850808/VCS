# v2.22.1 修订记录

> **版本**: v2.22.1
> **日期**: 2026-09-28
> **批次**: 架构优化 — 孤儿模块清除 + pytest 基建现代化 + 审慎放弃记录
> **契约守卫**: 全量回归（1525 passed in 44.66s）· `git diff` 装饰器账目复核（删除 629 / 新增 0）

---

## 一、孤儿模块清除：`app/services/quality/scoring.py`

### 背景
架构评审（Top 1 发现）指出 `scoring.py` 为五维评分模型孤儿实现。经证据核实：

- **生产零引用**：`scoring_in_prod = 0`，无任何 route/service/worker 导入；
- **真实评分路径存在两处且均独立**：
  - `app/services/quality_checker.py:345` — `_calculate_score_legacy`（单维通用评分，生产质量报告实际走此路径）；
  - `app/services/quality/reporter.py` — `_score_color`（评分颜色阈值）；
- **算法不一致**：scoring.py 的五维（完整性/准确性/一致性/唯一性/拓扑）weighted clamp 模型与 `_calculate_score_legacy` 的单维 generic 算法是**两套互不兼容**的实现——从 2026-06-18 Phase A 起从未接线；
- archive 文档（quality-check-refactor-plan.md）早以 "五维评分模型从未调用" 标注为死代码。

### 变更
- 删除 `app/services/quality/scoring.py`（85 行）；
- 删除 `tests/test_scoring.py`（16 例，该模块 0% → 100% 的唯一夹具）；
- **保留** `rule_engine.py`（同为质量子包孤儿但角色不同）：它是生产内**唯一的规则执行引擎**（`execute_rules` / `_RULE_CHECKERS`），存在待接线价值，删除将丢失唯一执行器能力 → 保留为 v2 规则执行接线对象。

### 验收
| 项 | 结果 |
|----|------|
| 残留 import 引用 | **0**（app + tests 双重 grep）|
| quality 相关测试 | **75 passed in 1.34s** |
| 全量回归 | **1525 passed** |

---

## 二、pytest 基建现代化：`asyncio_mode=auto`

### 背景
测试套件 629 处手写 `@pytest.mark.asyncio` 属 pytest-asyncio 旧式写法；pytest 9.0.3 / pytest-asyncio 1.4.0 已支持 `asyncio_mode=auto`（async def test 自动收集，无需装饰器）。

### 变更
- `pytest.ini` 新增 `asyncio_mode = auto`（注释含 v2.22.1 批次说明）；
- 全仓删除 **629 处** `@pytest.mark.asyncio`（AST 脚本逐文件处理，覆盖 41 个测试文件）；
- **账目闭环**：`git grep -c` 复核 HEAD 基线 = 629 行；工作区 grep = 0 残留；`git diff HEAD` 复核删除 629 行 / 新增 0 行——无装饰器误删、无其他 `@` 装饰器受影响。

### 漏跑误报纠正
早期帧扫描声称 "45 例 async 测试缺装饰器永久漏跑"（test_data_download_export ×13 / test_spatial_query ×17 / test_ws_flow ×13 / test_ws_guard ×3）。**git HEAD 复核为误报**——这些装饰器挂在**类级**（`@pytest.mark.asyncio` 置于 class 上，pytest 传播到类内 async 方法），AST 脚本只检查函数级 decorator_list 故误判缺失。真实基线 **0 缺漏**。全量收集数账目自洽：1541 − 16（test_scoring 删除）= 1525。

---

## 三、conftest 加固：审慎放弃（附审计结论）

### 提议（架构评审 Top 2）
`tests/conftest.py` 的 `client` fixture 不依赖 `test_db`/`api_key_header`，存在测试误连生产库 `vcs_db` 的理论风险。

### 审计结论（否决加固）
- conftest 注释明确声明非 autouse 是有意的分层设计：**纯路由/健康检查测试不应触碰数据库**，强制依赖会拖慢并扩大测试面；
- 19 个仅依赖 `client` 的测试函数逐一核查：11 例（health/401/api-key）确无 DB 触碰，8 例经 `_file_with_point_feature -> db_session -> test_db` 链路**已显式到达 test_db**——无 "client 裸连生产库" 路径；
- 14 处 `_autouse_test_db` 包装属既定 3A 文件夹具模式（每文件 1 处），去重收益 <1 行/文件且引入跨文件隐性依赖，**负收益**。

### 结论
不做改动。完整审计证据留存本档，避免后续重复评估。

---

## 四、验收汇总

| 项 | 结果 |
|----|------|
| main.py version 字段 | `2.22.1` ✅ |
| 六锚文档批次 | revision_history/CONTEXT/BASELINE/deploy_linux/deploy_windows/restart 全命中 v2.22.1 ✅ |
| 全量回归 pytest（Redis 在线）| **1525 passed in 44.66s** |
| 装饰器账目 | HEAD 629 = 删除 629 + 残 0，新增 0 ✅ |
| scoring 残留 | app/tests 双 grep 0 ✅ |
| README/BASELINE 目录树 | quality 子包 6 → 5 files ✅ |