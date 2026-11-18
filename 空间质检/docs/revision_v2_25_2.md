# v2.25.2 — N+1 批量化与可测基准

> 日期：2026-11-18
> 版本：v2.25.1 → v2.25.2
> 范围：几何读取 N+1 批量化、`pyproj` Transformer 缓存、六场景 N+1 基准脚本。
> **无 API 契约变更、无表结构语义变更、无评分口径变更**（不碰路线 A 的评分口径 v3）。
> 遵守决策：ADR-0001（不拆 `data.py`）、ADR-0002（事务边界在 API 层，`app/services/` 不 `commit()`）。
> 相关设计/计划：`docs/superpowers/specs/2026-11-17-perf-n1-baseline-design.md`、
> `docs/superpowers/plans/2026-11-17-perf-n1-baseline.md`。

路线 A（数字可信，v2.25.1）已交付；本版是路线 B（规模化性能）的**垂直切片**。设计初衷不是"把系统变快多少倍"，而是两件事：**先让性能可测**（基准脚本 + 结果入库），**再消除已证实的浪费**（4 处逐要素 N+1 查询 → 每表 1 次）。基线为 `feat/quality-scoring-v3` @ `c2fcd12`（v2.25.1）。

## 1. 批量几何读取 helper（只读路径）

`app/services/feature_store.py` 的 `_iter_geometry_rows` / `_geojson_from_geometry_row` 收敛为共享批量 helper：

- 跨三张要素分区表（`point` / `line` / `polygon_features`），**每表 1 条 SELECT**，几何计算列（`ST_AsGeoJSON` / `ST_AsText`）下推进批量查询，DB 往返从「每要素 1 次」降为「每表 1 次」、与要素数无关。
- 两条只读路径复用同一 helper：`load_file_features_geojson`（导出）、`transform_engine.transform_db_features`（只读坐标变换）。
- **Raw geometry，不加 `ST_Transform`**：PostGIS 3.6 对未知 SRID 的 `ST_AsGeoJSON` 会报错，故读取用 raw geometry，必要时 `ST_AsText` 回退；坐标变换仍由应用层 pyproj 完成。

## 2. 写回路径批量化

`app/services/feature_store.py` 的 `transform_features_by_file` / `repair_features_by_file` 同步批量化，消除写回时的逐要素查询：

- 写回返回 dict 的键（`total` / `transformed` / `failed` / `skipped` 等）与旧实现**逐项一致**。
- 行为等价由往返测试钉死：空 / NULL 几何、逐要素 SRID、GeoJSON 等价性均由 `tests/test_n1_batch.py` 覆盖。
- `transform_features_by_file` 无生产调用者，其 N+1 消除由往返测试证明，不进入基准场景。

## 3. Transformer 缓存

`app/services/transform_engine.py::_get_transformer` 以 `@lru_cache(maxsize=16)` 按 (源 CRS, 目标 CRS) 字符串缓存 pyproj `Transformer`，避免逐要素重复构造。`transform_geometry` 的签名与行为不变。

## 4. 六场景基准脚本

新增 `scripts/bench_n1.py`（独立程序，非 pytest 用例）：

| 场景 | 被测热点 | 路径类型 |
|------|----------|----------|
| `insert` | `feature_store.write_features_batch` | 写入（含 commit） |
| `export` | `feature_store.load_file_features_geojson` | 只读（批量化热点） |
| `page` | `feature_store.query_features_by_file` | 只读 |
| `quality` | `quality_checker.run_quality_check` | 只读（topology-only） |
| `transform` | `transform_engine.transform_db_features` | 只读（批量化热点，返回副本不写回） |
| `repair` | `feature_store.repair_features_by_file` | 写回（含 commit） |

- **隔离库**：独立 `AsyncEngine`，`validate_target_db()` 强制目标库名为 `vcs_bench`（拒绝其它库），幂等建库 + PostGIS。
- **测量**：每场景 3 次取中位数；准备 / seed / CRS 解析时间不计入。
- **结果入库**：JSON 落 `docs/benchmarks/YYYY-MM-DD-n1.json`（`schema_version: 1`）；单场景结果合并进当天文件，不覆盖其它场景。
- 入库的 `docs/benchmarks/2026-11-17-n1.json` 为 **1k 冒烟**（六场景），字段与前后对比方法见 `docs/benchmarks/README.md`。

> **transform 场景用只读 `transform_db_features`**：写回路径 `transform_features_by_file` 无生产调用者；基准要测的是被批量化的只读热点，故场景绑定只读变换函数（CRS 解析移到计时循环外）。这是设计裁决，非遗漏。

## 5. 验收

| 项 | 结果 | 口径 |
|---|---|---|
| 全量回归 | **1915 passed / 9 skipped / 1 failed** | `pytest tests/ -q --no-cov`，HEAD `bc7c43c` |
| ADR-0002 守卫 | **31 passed** | `-k "guard or transaction or commit"` |
| 服务层零 `commit()` | `app/services/` 全目录 0 命中 | `grep -r "\.commit()" app/services/` |
| 基准 1k 冒烟 | 六场景入库 `docs/benchmarks/2026-11-17-n1.json` | transform 中位 0.0499s / export 0.0165s / repair 0.0234s（1k 规模） |
| 新增测试 | `tests/test_n1_batch.py`（批量化行为等价）、`tests/test_bench_n1.py`（脚本契约） | 不连库即可跑的契约 + 批量 helper 单测 |

**唯一失败为既有环境缺口**：`tests/test_api.py::TestConversion::test_submit_conversion` 报 `'running' != 'pending'`。根因是 Redis 未启动 → 转换任务降级路径的状态语义差异（`app/api/v1/convert.py:134` 日志 + status 语义 + `docs/revision_history.md` v2.22.0 条已有记载）；启动 Redis 后单跑该例 **1 passed**。与 Tasks 1–5 无关，不重跑 3–4h 全量。`data_standard_template.xlsx` / LibreDWG 两个既有缺口未再现。

## 6. 任务与提交序列

| 提交 | 内容 |
|---|---|
| `4b9db00` | 设计方案（spec） |
| `f07ade9` | 实施计划（plan） |
| `e1b3a03` | Task 1：`_get_transformer` lru_cache |
| `be1fa2c` | Task 2：只读批量几何 helper |
| `ab8f0c9` | Task 3：写回批量化 |
| `5692418` | Task 4：基准脚本 |
| `852bde7` | Task 4 fix：transform 场景改只读 `transform_db_features` |
| `bc7c43c` | Task 5：文档 + 基线 JSON + 回归 |

整分支终审：**Ready to merge = Yes**，无 Critical / Important；9 项 deferred-minor 均 safely deferrable。

## 7. 本版发版补齐（v2.25.2 收尾）

设计 AC7 原文为「版本号不变，随下次发版 bump」。此前 Task 5 将该约束窄化为「本次不触发发版 / BASELINE 完整清单」，导致收尾漏做版本 bump 与 BASELINE 补全。本次发版一并修正：

- **六个版本位点**（`test_release_positions_are_consistent` 校验）：`app/main.py` `2.25.2`、`CONTEXT.md` `v2.25.2`、`deploy_linux.sh` `v2.25.2`、`restart.bat` `v2.25.2`、`BASELINE.md` 顶部 + §15、本文档（新建）。
- **BASELINE 补全**：§2 目录树（scripts/bench_n1.py、tests/test_n1_batch.py、tests/test_bench_n1.py）、§10 docs 体系（benchmarks/、本 revision），§13 测试计数（1899 → 1915 passed / 9 skipped）、顶部 changelog。
- **docs 索引**：`docs/revision_history.md` 追加本版段落、`docs/README.md` 索引更新（本 revision + benchmarks/ + superpowers 2026-11-17 材料）。

## 8. 部署与回滚

本版为**纯后端性能改造 + 文档**，无数据库迁移、无 API 契约变更、无配置项变更。部署只需正常发布新代码；回滚切回 v2.25.1 代码即可，无需数据迁移。`vcs_bench` 仅为基准隔离库，与生产 `vcs_db` 无关，生产环境不创建。
