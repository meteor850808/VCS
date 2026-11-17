# 规模化性能垂直切片 — 基准脚本 + 逐要素 N+1 批量化（设计方案）

> **状态**: 待批准
> **日期**: 2026-11-17
> **范围**: `空间质检/` 的几何读取 N+1、基准脚本基建；不改 API 契约、不改表结构语义、不引入新依赖
> **基线**: `feat/quality-scoring-v3` @ c2fcd12（v2.25.1，已含路线 A 评分口径 v3）
> **需求源**: `docs/review_2026-11-17_oss_benchmark.md` §5 P0-B + §8 度量原则
> **遵守决策**: ADR-0001（不拆 `data.py`）、ADR-0002（事务边界在 API 层，服务内不 commit）、评分口径 v3（本轮不碰）

---

## 1. 意图与为什么

对标报告 §1 判断"第一优先级是数字可信"——路线 A 已交付，数字可信已落地。下一步是**让性能可测、再把最明显的浪费去掉**。报告 §8 明确指出：仓库内目前没有任何基准脚本，报告里所有性能倍数（5–20x 等）都是外部估算、不可信。因此本轮不是"把系统变快多少倍"，而是两件事：

1. **先让数字可测**：交付一个可重复运行、结果入库的基准脚本，覆盖 1 千（smoke）/ 1 万 / 10 万要素规模，测四个真实路径。
2. **再消除确定的浪费**：把已证实的 4 处逐要素 N+1 查询批量化（查询数 N+1 → 1），用基准脚本前后对比，用现有测试保证行为等价。

不碰报告里的 P0-C（上传去内存）、P1-A（真分页）、P1-B（拓扑计数）、P1-C（COPY staging）——它们各自单独排期，本轮范围严格收敛。

## 2. 目标 / 非目标 / 反目标

**目标**
- G1：新增基准脚本，一条命令测 1千/1万/10万要素的入库、导出读回、首页分页、质检评分、坐标变换、几何修复六场景，结果以 JSON 入库并可复跑对比。其中 `export`/`transform`/`repair` 三场景直接命中 3 处被批量化的只读/写回函数，为前后对比提供实测数据；第 4 处 `transform_features_by_file` 无生产调用者，其 N+1 消除由往返测试（G4/AC4）证明。
- G2：4 处逐要素 `ST_AsText` N+1 改为批量列下推，每个函数的 DB 往返从 `1 + N` 降为常数（1）。
- G3：三处 `ST_AsText → shapely.wkt.loads → shapely.mapping` 重复管线收敛为一个共享批量 helper。
- G4：行为等价——几何输出、SRID、统计字段（total/transformed/failed/skipped）、写回语义与旧实现逐项一致；现有测试全绿。
- G5：Transformer 构造从每要素一次降为每 (src,dst) 组合一次（CPU 侧顺带优化）。

**非目标**
- 不消除伪分页（P1-A）、不改拓扑计数口径（P1-B）、不改入库 COPY（P1-C）、不改上传内存模型（P0-C）。
- 不改任何对外 API 签名、响应结构、数据库表结构语义。
- 不引入 pytest-benchmark / faker / 任何新依赖。

**反目标（出现即视为失败）**
- 基准脚本只在本地跑一次、结果不入库 → 无法复现，违背 G1。
- 批量化改变了失败要素的计数口径（如把 `failed` 当成 0/跳过），导致评分数字变化 → 触碰路线 A 红线。
- 服务层出现 `db.commit()` → 违反 ADR-0002。
- 用"外部报告的 5–20x"作为验收数字，而非本仓库基准实测 → 违背报告 §8。

## 3. 约束

- **ADR-0002**：服务层函数仍不 commit；写回路径只 `feat.geometry = WKTElement(...)`，由调用方 API 端点统一提交。
- **Geometry 列无 SRID typmod**（`spatial_feature.py:109-111/132-134/155-157`，`0005_remove_srid_typmod.py`）：每行自带 SRID，故 `ST_SRID(geometry)` 必须作为批量列一并取回，不能假设统一 SRID。
- **三张分区表**（Point/Line/Polygon，`ALL_FEATURE_TABLES`）：批量 helper 必须按表循环，每表 1 条 SQL，共 3 条，而非 1 条跨表（保持与现有分区/过滤逻辑一致）。
- **自定义坐标系链路受保护**：`resolve_transform_crs`（`transform_engine.py:62-91`）是 CRS 唯一权威，本轮不改动其调用位置，仍为每请求 2 次（循环外）。
- **测试网**：4 处热点均有现成测试（见 §5 表），批量化必须让它们全绿。
- **运行环境**：worktree 无独立 venv，基准/测试复用主仓库 Python `C:\Users\Administrator\Desktop\AI项目\空间质检\.venv\Scripts\python.exe`，以 worktree `空间质检` 目录为 CWD（pytest.ini 的 `pythonpath = .` 生效）。

## 4. 方案（Approaches）

### 4.1 考虑过的方案

| 方案 | 描述 | 结论 |
|---|---|---|
| A. 批量列下推（选定） | 首条 bulk SELECT 增加 `ST_AsGeoJSON` / `ST_AsText`+`ST_SRID` 计算列，删掉按 PK 的二次查询；只读路径共用批量 helper，写回路径保留 ORM 实体 + 附加列 | ✅ 采纳 |
| B. 直读已加载 WKB | 第一次 `select(tbl)` 已把 geometry 读进 ORM，`shapely.wkb.loads(feat.geometry)` 直接解析，零计算列 | ❌ 否决：geometry 无 typmod 时 ORM 读回的是 EWKB bytes，SRID 需另解；且 shapely 直接吃 EWKB 的稳定性不如 `ST_AsGeoJSON`；不解决三处管线重复 |
| C. 不批量化，只调基准 | 只交付基准脚本 | ❌ 否决：无性能收益，浪费已证实的 N+1 |
| D. 顺带做 P1-A 真分页 | 加入 SQL 侧 LIMIT/OFFSET | ❌ 否决：超出本轮范围（用户已选"基准 + N+1 切片"） |

### 4.2 选定的做法

**批量化核心：查询数 N+1 → 1（每表）**

对每处热点，把"先 `select(tbl)` 拿到实体，再对每个实体发 `select(ST_AsText(geometry)).where(id==...)`"改为"一条 SELECT 同时取实体字段 + 几何计算列"，遍历结果行处理。因三张表结构不同，仍按表循环，每表一条 SQL。

- **只读路径**（`load_file_features_geojson`、`transform_db_features`）：
  `select(tbl.id, tbl.feature_index, tbl.layer_name, tbl.properties, geo_func.ST_AsGeoJSON(...计算列...))`，Python 侧 `json.loads(geojson)` 直接得 GeoJSON dict，跳过 shapely——**注意**：这两处旧实现用 `shp_wkt.loads → mapping`，产出的是 shapely 归一化后的 GeoJSON；改用 `ST_AsGeoJSON` 需验证坐标数组结构等价（尤其 Multi* 类型的嵌套、Z 值）。若不等价则回退为 `ST_AsText` + `shp_wkt.loads → mapping`（同样只 1 条 SQL，只是不做 json.loads）。**以行为等价为准，优先 ST_AsGeoJSON，失败则 ST_AsText**。
- **写回路径**（`transform_features_by_file`、`repair_features_by_file`）：保留 `select(tbl)` ORM 实体（写回需要），但用 `select(tbl, geo_func.ST_AsText(tbl.geometry).label("_wkt"), geo_func.ST_SRID(tbl.geometry).label("_srid"))` 让每行额外携带 WKT 与 SRID；遍历 `row` 时用 `feat = row[0]`、`wkt = row._wkt`、`srid = row._srid`，删掉二次查询。写回仍 `feat.geometry = WKTElement(...)`，不 commit。

**共享 helper（G3）**

在 `feature_store.py` 新增模块级 helper（建议名 `_iter_geometry_rows`），封装"按三表循环 + 附加几何计算列 + yield (model, row, geojson_or_wkt, srid)"，供只读与写回路径复用。写回路径因需 ORM 实体，helper 以参数控制是否 select 整实体。**helper 内部不得 commit**（ADR-0002）。

**Transformer 缓存（G5）**

`transform_geometry`（`transform_engine.py:323`）中的 `pyproj.Transformer.from_crs(src.pyproj_crs, dst.pyproj_crs, always_xy=True)`（:361-363）改为经一个 `@lru_cache(maxsize=16)` 的工厂函数获取。key 为 `(src.pyproj_crs, dst.pyproj_crs)` 字符串。transformer 对象无状态、可安全复用；`always_xy=True` 固定。缓存只减少构造开销，不改变变换结果。

**基准脚本（G1）**

新增 `scripts/bench_n1.py`（独立脚本，非 pytest）：
- CLI：`--features 1000|10000|100000 --scenario all|insert|export|page|quality|transform|repair --db-url ...`
- 七个场景（六类测量 + `all`）：
  1. `insert`：用 `write_features_batch` 灌 N 个 Point 要素到临时分区（复用 `tests/e2e/preview_attr.py:94-102` 的造数模式），计时。
  2. `export`：`load_file_features_geojson` 读回全部，计时。（命中批量化热点）
  3. `page`：`query_features_by_file(offset=0, limit=2000)` 首页延迟，计时。
  4. `quality`：`run_quality_check` 跑一遍评分，计时。
  5. `transform`：`transform_db_features` 对 N 要素做坐标变换，计时。（命中批量化热点）
  6. `repair`：`repair_features_by_file` 对 N 要素做几何修复，计时。（命中批量化热点）
- 每场景跑 3 次取中位数；输出 `docs/benchmarks/<date>-n1.json`，含环境元数据（Python/GDAL/fiona 版本、DB 版本、要素数、每次耗时、中位数）。
- **隔离数据库 bootstrap**：脚本自建 `AsyncEngine`（从 `--db-url` 构造，不碰 `settings.database_url` 指向的 `vcs_db`）。库本身用 `scripts/create_test_db.py` 的 admin-URL 派生模式创建（`CREATE DATABASE vcs_bench` + `CREATE EXTENSION postgis`，若无 `--db-url` 时自动建库），但**表结构由脚本自己 `from app import models` + `Base.metadata.create_all(engine)` 建立**——因为 `create_test_db.py` 只建库不建表。种子数据：建一个 `ApiKey`（供 `api_key_id` FK 与 `run_quality_check` 归属）+ 一个 `StoredFile`（`feature_count = N`，满足 `quality_checker.py:254-291` 的零要素守卫），写入的要素都挂到这个文件。脚本结束 DROP 自己创建的分区与种子行，不改 `vcs_test`/`vcs_db`。
- 造数：`tests/e2e/preview_attr.py:94-102` 的 `gen_geojson` 模式（确定性坐标），不引入 faker。`transform`/`repair` 为原地写回语义，基准测量前需重新 seed 一份干净要素。
- 说明：本脚本是系统级基准（可复跑、结果入库），但同时覆盖 3 处被批量化的函数，为前后对比提供实测；第 4 处 `transform_features_by_file` 无生产调用者，不单独设场景。

## 5. 影响面与测试网

| 热点 | 生产调用方 | 覆盖测试 | 语义 |
|---|---|---|---|
| `feature_store.transform_features_by_file` | 无（保留兼容） | `tests/test_feature_store_p5m.py:428-463`、`tests/test_feature_store_transform.py` | 写回，返回 stats |
| `feature_store.repair_features_by_file` | `spatial.py:438` | `tests/test_feature_store_p5m.py:465-588`、`tests/test_spatial_routes.py:543` | 写回，返回 stats |
| `feature_store.load_file_features_geojson` | `data.py:1665`（导出） | `tests/test_feature_store_guards.py:59-83`、`test_feature_store_p5m.py` | 只读，返回 Feature 列表 |
| `transform_engine.transform_db_features` | `spatial.py:244` | `tests/test_transform_engine_p6c.py:261-380`、`test_spatial_routes.py:167` | 只读，返回 (features, stats) |

新增测试：`tests/test_n1_batch.py`，用 monkeypatch 计数 `db.execute` 调用，断言每个批量函数对 N 个要素的 DB 往返数 = 常数（每表 1 条），且输出与旧实现逐字段一致（几何、SRID、stats）。

## 6. 验收标准

- AC1：`pytest tests/test_feature_store_p5m.py tests/test_feature_store_transform.py tests/test_feature_store_guards.py tests/test_transform_engine_p6c.py tests/test_spatial_routes.py tests/test_n1_batch.py -q --no-cov` 全绿。
- AC2：全量 `pytest tests/ -q --no-cov` 全绿（不得新增失败）。
- AC3：基准脚本在 1 千要素 smoke 跑通，产出 JSON 含 `insert`/`export`/`page`/`quality`/`transform`/`repair` 六场景耗时；1 万/10 万可运行（受本机资源限制，不设硬性时长门槛）。`vcs_bench` 能从空库自举（建库 + PostGIS + create_all + 种子）并清理。
- AC4：`tests/test_n1_batch.py` 证明 4 处热点 DB 往返为常数，N+1 消除。
- AC5：`ST_AsGeoJSON` 与旧 `ST_AsText→mapping` 输出等价性有测试覆盖；若不等价，采用 ST_AsText 回退并记入文档。
- AC6：服务层无新增 `db.commit()`（ADR-0002 静态守卫仍绿）。
- AC7：文档同步——`BASELINE.md` 更新服务模块/脚本清单，`docs/revision_*` 追加（版本号不变，随下次发版统一 bump）。

## 7. 风险与缓解

| 风险 | 缓解 |
|---|---|
| `ST_AsGeoJSON` 与 shapely `mapping` 输出结构差异（Z 值、空几何、Multi* 嵌套） | AC5 等价性测试；不等价则用 `ST_AsText` + 原 shapely 管线（仍批量），保证逐字节一致 |
| 无 SRID typmod → SRID 需随列取回 | 写回路径显式 `ST_SRID` 附加列（§4.2） |
| Transformer lru_cache 在自定义 CRS（WKT/proj4 长字符串）key 上内存占用 | `maxsize=16` 上限；key 为字符串，可接受 |
| 基准 `quality` 场景需 attribute standard 才有完整覆盖 | 无 standard 时 topology-only 也能跑（quality_checker 本就支持），JSON 记录"无 standard" |
| 10 万要素 `export` 场景本机内存/时长 | 场景可单独 `--scenario` 运行；smoke 用 1 千；不设硬门槛 |
| 批量 helper 改动触及写回事务 | ADR-0002：helper 与函数内均不 commit；现有事务测试回归 |

## 8. 留给实施者的决定

- helper 的确切签名/命名、放置位置（建议 `feature_store.py` 模块级私有函数）。
- 只读路径最终选 `ST_AsGeoJSON` 还是 `ST_AsText` 回退——由 AC5 等价性实测决定，不预先拍死。
- 基准 JSON 的字段细节、是否加入 `time.perf_counter` 之外的计时（不强制）。
- 分区清理策略（脚本结束 DROP 自己的分区 vs 保留供复跑对比）。
