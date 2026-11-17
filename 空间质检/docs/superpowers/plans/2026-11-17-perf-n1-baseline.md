# 规模化性能垂直切片（基准脚本 + 逐要素 N+1 批量化）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 交付可复跑的六场景基准脚本，并把 4 处逐要素几何查询的 N+1 批量化（每表 DB 往返 N+1→1），行为等价、测试全绿。

**Architecture:** 批量列下推——首次 bulk SELECT 即携带几何计算列（`ST_AsGeoJSON` 或 `ST_AsText`+`ST_SRID`），删除按 PK 的二次查询；只读路径（export/transform）共用模块级 helper，写回路径（transform_by_file/repair）保留 ORM 实体 + 附加列。写回语义不变、服务层不 commit（ADR-0002）。Transformer 用 `lru_cache` 按 CRS 对缓存。基准脚本独立 engine + create_all + 种子，用隔离库 `vcs_bench`。

**Tech Stack:** Python 3.13 / FastAPI / SQLAlchemy 2 async / asyncpg / PostGIS / geoalchemy2 / shapely / pyproj / pytest + pytest-asyncio

**Spec:** `docs/superpowers/specs/2026-11-17-perf-n1-baseline-design.md`

## Global Constraints

- 工作树：`C:\Users\Administrator\Desktop\AI项目.worktrees\quality-scoring-v3`，分支 `feat/quality-scoring-v3`，所有相对路径以 `空间质检/` 为基准。
- Python：`C:\Users\Administrator\Desktop\AI项目\空间质检\.venv\Scripts\python.exe`（worktree 无独立 venv）；运行测试/脚本时以 worktree 的 `空间质检` 目录为 CWD（pytest.ini `pythonpath = .`）。
- 测试命令统一带 `--no-cov`（避开 `--cov-fail-under=25` 的干扰）；全量回归另跑。
- 不改任何 API 契约、响应结构、数据库表结构语义；不改评分口径 v3。
- **ADR-0002**：服务层函数（helper / 4 处热点）内绝不出现 `db.commit()`；写回仍由 ORM 实体赋值，调用方 API 提交。
- **ADR-0001**：不拆分 `data.py`。
- 不引入任何新依赖（无 pytest-benchmark / faker）。
- 几何列无 SRID typmod（`spatial_feature.py`），SRID 必须随查询列取回，不得假设统一值。
- commit 用 conventional 格式；每个 Task 结束必须有一个独立 commit。

## Review Focus

规格暗示但任务测试可能不覆盖、最容易在交付后咬人的输入/失败模式（每行在拥有它的任务里配了测试）：

- **空/NULL 几何**（旧实现 `continue` 跳过且不计入失败）：批量化后必须仍跳过且不改变 stats —— Task 2（`test_feature_store_guards.py` 适配）、Task 3（p5m 适配）。
- **无 SRID typmod 的逐行 SRID**（`repair_features_by_file` 写回需保留原 SRID）：批量查询必须带 `ST_SRID` 列 —— Task 3。
- **ST_AsGeoJSON 与旧 ST_AsText→shapely.mapping 的输出等价性**（Z 值、Multi* 嵌套、coordinates 数组结构）：必须实测裁决，不等价则回退 ST_AsText —— Task 2（真实 PostGIS 等价性测试）。
- **N+1 真的消除**（不是把循环换个地方）：必须用 mock 计数证明每个批量函数对 N 要素的 DB 往返为常数 —— Task 2/3（`test_n1_batch.py`）。
- **Transformer 缓存不破坏自定义 CRS**（WKT/proj4 长字符串 key）：缓存只减构造次数，变换结果必须逐字节一致 —— Task 1。
- **基准脚本不能误伤生产库 vcs_db / 测试库 vcs_test**：必须用隔离 engine 和独立库 —— Task 4。

---

### Task 1: Transformer lru_cache

**Files:**
- Modify: `app/services/transform_engine.py`（`transform_geometry` 内 Transformer 构造处，约 :361-363）
- Test: `tests/test_transform_engine_p6c.py`（新增用例）

**Interfaces:**
- Consumes: `transform_geometry(geojson: dict, src: ResolvedCRS, dst: ResolvedCRS, warnings: list[str] | None) -> dict | None`（现有签名，不变）
- Produces: 模块级私有 `_get_transformer(src_crs: str, dst_crs: str) -> pyproj.Transformer`（`@lru_cache(maxsize=16)`）；`transform_geometry` 行为/输出不变。

- [ ] **Step 1: 写失败测试——相同 CRS 对复用同一 transformer 实例**

在 `tests/test_transform_engine_p6c.py` 新增测试：用 `monkeypatch` 包裹 `pyproj.Transformer.from_crs` 计数构造次数；连续两次调用 `transform_geometry`（相同 src/dst，WGS→WGS 的简单 Point），断言 `from_crs` 调用次数 == 1（缓存命中）。再断言两次返回的 GeoJSON 相等。

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_transform_engine_p6c.py -k transformer_cache -v --no-cov`
Expected: FAIL（当前每要素构造，次数 == 2）

- [ ] **Step 3: 实现 `_get_transformer` 并改造 `transform_geometry`**

在 `transform_engine.py` 加 `@lru_cache(maxsize=16)` 装饰的 `_get_transformer(src_crs: str, dst_crs: str)`，内部调用 `pyproj.Transformer.from_crs(src_crs, dst_crs, always_xy=True)`。把 `transform_geometry:361-363` 的直接构造改为 `_get_transformer(src.pyproj_crs, dst.pyproj_crs)`。缓存 key 仅用字符串，不含可变对象。

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_transform_engine_p6c.py -k transformer_cache -v --no-cov`
Expected: PASS

- [ ] **Step 5: 跑该文件全量确认无回归**

Run: `pytest tests/test_transform_engine_p6c.py -q --no-cov`
Expected: 全绿（含真实 PostGIS 的 `TestTransformDbFeatures`，变换结果逐项一致）

- [ ] **Step 6: Commit**

```bash
git add app/services/transform_engine.py tests/test_transform_engine_p6c.py
git commit -m "perf(transform): cache pyproj Transformer per CRS pair"
```

---

### Task 2: 只读路径批量化（load_file_features_geojson / transform_db_features）

**Files:**
- Modify: `app/services/feature_store.py`（新增批量 helper + 改 `load_file_features_geojson` :489-524）
- Modify: `app/services/transform_engine.py`（改 `transform_db_features` :470-536）
- Modify: `tests/test_feature_store_guards.py`（适配单查询 mock）
- Test: `tests/test_n1_batch.py`（新建，往返计数 + 等价性）

**Interfaces:**
- Consumes: `ALL_FEATURE_TABLES`（`spatial_feature.py:171`）；`geo_func.ST_AsGeoJSON` / `ST_AsText` / `ST_SRID`；`transform_geometry` 签名（Task 1 不变）。
- Produces: `async def _iter_geometry_rows(db, stored_file_id, *, as_geojson: bool = True)` —— 按三表各发 1 条 SELECT，yield `(tbl, row)`（row 携带 id/feature_index/layer_name/properties/geometry 计算列）；`load_file_features_geojson` 与 `transform_db_features` 改为消费它，签名与返回结构不变。

- [ ] **Step 1: 写失败测试——批量 helper 对 N 要素每表仅 1 次 execute**

新建 `tests/test_n1_batch.py`：构造 fake db，`execute` 计数；3 张表各返回含计算列的 2 行（`ST_AsGeoJSON` 列填合法 GeoJSON 字符串）。调用一个新函数 `load_file_features_geojson`，断言：`execute` 调用次数 == 3（每表 1 次，与要素数无关）；返回 Feature 数与行数一致；geometry 结构正确。**先导入会失败**（helper 未实现）——此步仅提交测试文件，允许红。

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_n1_batch.py -k roundtrip -v --no-cov`
Expected: FAIL（当前实现每要素多一次 execute，计数 > 3）

- [ ] **Step 3: 实现 `_iter_geometry_rows` 并改造 `load_file_features_geojson`**

在 `feature_store.py` 加 helper：对每表构造 `select(tbl.id, tbl.feature_index, tbl.layer_name, tbl.properties, geo_func.ST_AsGeoJSON(...).label("_geojson"))`（geometry 无 typmod，若项目既有预览逻辑用 `ST_Transform`（:352-357）则照此处理 SRID=4326 归一），`rows = (await db.execute(q)).all()`，逐行 yield。`load_file_features_geojson` 改：遍历 helper，`json.loads(row._geojson)` 得 geometry（空/SRID 空则 continue 保持旧行为），补 `layer_name`，组装 Feature。**不 commit。**

- [ ] **Step 4: 改造 `transform_db_features` 复用 helper**

`transform_db_features` 改为遍历 `_iter_geometry_rows`（`as_geojson=True`），删掉 :503-505 的二次 `ST_AsText` 查询；`geometry = json.loads(row._geojson)` 后走 `transform_geometry`。stats 计数语义（total/skipped/failed/transformed）逐项保持。若 `_geojson` 为空 → skipped（对应旧 wkt_str 空）。**不 commit。**

- [ ] **Step 5: 等价性裁决测试（ST_AsGeoJSON vs ST_AsText→mapping）**

在 `tests/test_n1_batch.py` 用真实 PostGIS（复用 `db_session` fixture，仿 `test_transform_engine_p6c.py:267-302` 建临时分区）：插入含 Point/LineString/MultiPolygon 各 1 行（含一个带 Z 的坐标），分别用新路径（`load_file_features_geojson`）与"旧逻辑等价的直接 SQL（`ST_AsText` + shapely.wkt.loads + mapping）"取 geometry，断言两者 `==`。若不等价（尤其 Z 值/嵌套结构），改 helper 用 `ST_AsText` 列 + shapely 管线（仍单查询），并把此决定写进代码注释。

- [ ] **Step 6: 适配旧的 mock 测试**

`tests/test_feature_store_guards.py` 的 `_FakeDb.execute` 现按 `str(stmt)` 含 `ST_AsText` 分流（:46-52），批量化后首查询含计算列。改 `_FakeDb` 使首次查询即返回带 `_geojson` 计算列的行（保留空 wkt → `None`、empty geometry → `{"type":...,"coordinates":[]}`/空几何 GeoJSON 的跳过语义），使三个守卫测试语义不变。`tests/test_feature_store_p5m.py` 若有 `load_file_features_geojson` 的 fake 用例一并适配。

- [ ] **Step 7: 运行相关测试全绿**

Run: `pytest tests/test_n1_batch.py tests/test_feature_store_guards.py tests/test_feature_store_p5m.py tests/test_transform_engine_p6c.py -q --no-cov`
Expected: 全绿

- [ ] **Step 8: Commit**

```bash
git add app/services/feature_store.py app/services/transform_engine.py tests/test_n1_batch.py tests/test_feature_store_guards.py tests/test_feature_store_p5m.py
git commit -m "perf(n1): batch geometry reads for export and transform paths"
```

---

### Task 3: 写回路径批量化（transform_features_by_file / repair_features_by_file）

**Files:**
- Modify: `app/services/feature_store.py`（`transform_features_by_file` :377-437、`repair_features_by_file` :440-486）
- Test: `tests/test_n1_batch.py`（追加往返计数）、`tests/test_feature_store_p5m.py`（适配 mock）

**Interfaces:**
- Consumes: Task 2 的批量模式（按表 1 条 `select(tbl, 计算列...)`）；`resolve_transform_crs`、`transform_geometry`、`WKTElement`、`make_valid`。
- Produces: 两个函数签名与返回 dict 不变（`{"transformed","total","failed"}` / `{"repaired","total"}`）；写回仍 `feat.geometry = WKTElement(...)`，不 commit。

- [ ] **Step 1: 写失败测试——写回路径每表 1 次 execute**

在 `tests/test_n1_batch.py` 追加：用 fake db（execute 计数，首查询返回带 `ST_AsText`+`ST_SRID` 附加列的实体行），分别调用 `transform_features_by_file` 与 `repair_features_by_file`，断言各函数对 N 要素的 execute 次数 == 3（每表 1），且返回 stats 与写回几何与旧实现一致（Point→有效修复、bowtie→buffer(0) 修复、空/NULL→跳过）。先红。

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_n1_batch.py -k writeback -v --no-cov`
Expected: FAIL（当前每次写回前有多余 execute）

- [ ] **Step 3: 改造 `transform_features_by_file`**

把首查询改为 `select(tbl, geo_func.ST_AsText(tbl.geometry).label("_wkt"))`（本函数 `target_srid` 固定，无需 `ST_SRID`）；遍历结果行取 `feat = row[0]`、`wkt = row._wkt`，删除按 PK 的二次 `ST_AsText` 查询（:414-416）。wkt 空/empty → `continue`（旧行为），变换失败计 failed 且不写回损坏几何。`transform_geometry` / `resolve_transform_crs` 调用不变。**不 commit。**

- [ ] **Step 4: 改造 `repair_features_by_file`**

把首查询改为 `select(tbl, geo_func.ST_AsText(tbl.geometry).label("_wkt"), geo_func.ST_SRID(tbl.geometry).label("_srid"))`；遍历取 `feat, wkt, srid`，删除 :462-467 二次查询。wkt 空 → continue；`srid or 4326`（旧行为）作为写回 SRID；`buffer(0)`→`make_valid` 兜底不变。**不 commit。**

- [ ] **Step 5: 适配 p5m 的两阶段 mock**

`tests/test_feature_store_p5m.py` 的 `TestTransformFeaturesByFile.test_happy_skip_fail_error`（:432-462）与 `TestRepairFeaturesByFile`（:474-541）用 `_scalres` + 多个 `_wktres`/`_oneres` 预设 N+1 序列。改为首查询一次返回带 `_wkt`/`_srid` 附加列的实体行；保留每个用例的断言（stats、写回 WKTElement.srid、跳过/失败/异常兜底语义）。

- [ ] **Step 6: 运行相关测试全绿**

Run: `pytest tests/test_n1_batch.py tests/test_feature_store_p5m.py tests/test_feature_store_transform.py tests/test_spatial_routes.py -q --no-cov`
Expected: 全绿

- [ ] **Step 7: Commit**

```bash
git add app/services/feature_store.py tests/test_n1_batch.py tests/test_feature_store_p5m.py
git commit -m "perf(n1): batch geometry reads for writeback transform and repair"
```

---

### Task 4: 基准脚本 bench_n1.py

**Files:**
- Create: `scripts/bench_n1.py`
- Create: `tests/test_bench_n1.py`（脚本自举/CLI/输出结构的轻量测试，不实际跑 10 万）

**Interfaces:**
- Consumes: `write_features_batch`（`feature_store.py:172`）、`load_file_features_geojson`、`query_features_by_file`、`run_quality_check`（`quality_checker.py:212`）、`transform_db_features`、`repair_features_by_file`；造数仿 `tests/e2e/preview_attr.py:94-102`。
- Produces: CLI `--features {1000,10000,100000} --scenario {all,insert,export,page,quality,transform,repair} --db-url URL`；输出 `docs/benchmarks/YYYY-MM-DD-n1.json`。

- [ ] **Step 1: 写失败测试——CLI 解析与场景注册**

新建 `tests/test_bench_n1.py`：断言 `bench_n1.build_parser()` 解析 `--features 10000 --scenario export --db-url ...` 得正确 Namespace；断言 `SCENARIOS` 集合含六个场景名；断言 `bench_n1.bootstrap` 使用从 `--db-url` 构造的独立 engine（不引用 `settings.database_url`）。先红（模块不存在）。

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_bench_n1.py -v --no-cov`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现脚本骨架 + bootstrap**

`scripts/bench_n1.py`：`build_parser()`；`SCENARIOS` 常量；`make_engine(db_url)` 自建 `create_async_engine`；`bootstrap(engine, n)`：`from app import models` + `async with engine.begin() as conn: await conn.run_sync(Base.metadata.create_all)`，建一个 ApiKey + 一个 StoredFile（`feature_count=n`，满足零要素守卫）；库创建沿用 `scripts/create_test_db.py` 的 admin-URL 派生（`CREATE DATABASE vcs_bench` + `CREATE EXTENSION postgis`），但由本脚本 `--db-url` 指定目标、不改 vcs_db/vcs_test；`cleanup(engine)` 删种子行与分区。测试用轻量版即可，不实际建库。

- [ ] **Step 4: 实现六场景测量函数**

每场景 `async def bench_<scenario>(session, n) -> float`：准备干净数据（transform/repair 为原地写回，需重新 seed），`time.perf_counter()` 包裹目标函数调用 3 次取中位数；`quality` 场景无 standard 时 topology-only 也能跑（记录 `no_standard=true`）。`main()` 按 `--scenario` 分派或 `all` 全跑，汇总含环境元数据（python/gdal/fiona/pg 版本、features、各场景中位数）写 `docs/benchmarks/YYYY-MM-DD-n1.json`。

- [ ] **Step 5: 运行测试确认通过 + smoke**

Run: `pytest tests/test_bench_n1.py -q --no-cov` → PASS
Smoke: `cd 空间质检; <venv-python> scripts/bench_n1.py --features 1000 --scenario all`（需本机 PG 可用；若 PG 不可用则记录跳过原因，测试本身不依赖 PG）
Expected: 测试全绿；smoke 产出 JSON（或明确的环境跳过说明）

- [ ] **Step 6: Commit**

```bash
git add scripts/bench_n1.py tests/test_bench_n1.py
git commit -m "perf(bench): add six-scenario N+1 benchmark harness with isolated DB"
```

---

### Task 5: 文档同步 + 全量回归

**Files:**
- Modify: `BASELINE.md`（服务模块/脚本清单、最后更新日期）
- Modify: `docs/revision_history.md`（追加本批说明，版本号不变，随下次发版统一 bump）
- Create: `docs/benchmarks/README.md`（基准脚本用法 + 结果解读）

**Interfaces:**
- Consumes: Task 1–4 的产出。
- Produces: 同步后的文档；全量回归通过记录。

- [ ] **Step 1: 更新 BASELINE.md 服务模块与脚本清单**

在 §服务模块补 `feature_store` 批量几何读取 helper 与 `transform_engine` Transformer 缓存说明；§脚本清单补 `scripts/bench_n1.py`；顶部"最后更新"改为 2026-11-17。不改版本号。

- [ ] **Step 2: 追加 docs/revision_history.md**

追加一段本批 perf 改动摘要（基准脚本 + 4 处 N+1 批量化 + Transformer 缓存），注明"无 API/表结构/评分口径变更，版本号不变"。

- [ ] **Step 3: 写 docs/benchmarks/README.md**

说明 `bench_n1.py` 用法、六场景含义、JSON 字段、如何前后对比、`vcs_bench` 隔离说明。

- [ ] **Step 4: 全量回归**

Run: `pytest tests/ -q --no-cov`
Expected: 全绿（不得新增失败）。若有失败，定位修复后重跑，不得忽略。

- [ ] **Step 5: ADR-0002 静态守卫确认**

Run: `pytest tests/ -q --no-cov -k "guard or transaction or commit"`（或仓库既有守卫用例名）
Expected: 服务层无新增 commit 的守卫仍绿。

- [ ] **Step 6: Commit**

```bash
git add BASELINE.md docs/revision_history.md docs/benchmarks/README.md
git commit -m "docs(perf): sync baseline and benchmark docs for N+1 batching"
```

---

## Self-Review

- **Spec coverage**：§1 意图→Task 1-4；G1 基准→Task 4；G2 四处 N+1→Task 2（2 处只读）+Task 3（2 处写回）；G3 共享 helper→Task 2；G4 行为等价→Task 2 Step5 + Task 3 Step1/5；G5 Transformer 缓存→Task 1；§5 测试网→Task 2/3 适配；§6 验收→Task 5 全量回归；§7 风险逐条落在对应任务测试。无遗漏。
- **Review Focus**：6 行均有 owning task 的测试（空几何/NULL、逐行 SRID、GeoJSON 等价性、N+1 往返计数、缓存一致性、隔离库）。
- **Type consistency**：`transform_geometry` 签名全程不变；`_get_transformer` / `_iter_geometry_rows` 名称各处一致；两处写回函数返回 dict 键一致；CLI 参数名六场景一致。
- **Proportion**：计划长度与 spec 相当，未把函数体写成转录；代码仅出现在签名/测试断言处。
