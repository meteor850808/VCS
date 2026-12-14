# 同类项目对标与调优路线图（2026-11-17）

> **基線**: v2.24.0（分支 `feat/docker-production-hardening`，HEAD `d1fa6cb`）
> **约束**: 五维度全面对标；增量兼容，不破坏现有 API 契约与表结构语义
> **方法**: 4 个并行研究任务实际访问 40+ 个 GitHub 仓库/官方文档 + 本地代码与运行环境实测
> **状态**: 路线图提案，未改动任何代码；所有性能倍数均为**估算/未实测**，须以基准脚本为准

---

## 1. 结论摘要

| 维度 | 总评 | 一句话结论 |
|---|---|---|
| 质检口径与数据标准 | **高差距** | 缺「未评价」语义与要素级分母；已有 v3 设计方案未落地，是当前最大产品正确性风险 |
| 转换与 CAD 生态 | **高差距（写库/内存）** | 选型方向正确，但入库是逐条 WKT + ORM，上传整包入内存；自定义 CRS 是反向优势 |
| 后端架构与工程化 | **高差距（契约/任务）** | 服务层测试扎实，但错误响应无统一契约、Celery 无幂等、跨进程 trace 断裂 |
| 性能与规模化 | **高差距** | `/features` 是伪分页、导出有逐要素 N+1、拓扑 LIMIT 只限返回不限计算 |
| 部署与产品化 | **中差距** | CI/Docker 已达标；缺性能预算、多租户纵深、审计 |

**第一优先级不是性能，是「数字可信」**：四个方向独立收敛到同一处——无结果得满分、`LIMIT 1000` 被当作真实违规数、分母口径藏在代码里。性能改造若建立在这个口径之上，只会更快地产出不可信报告。

---

## 2. 对标项目清单（合并去重，2026-11-17 快照）

### 2.1 质量模型与校验器

| 项目 | Star | License | 可借鉴点 |
|---|---:|---|---|
| [val3dity](https://github.com/tudelft3d/val3dity) | ~114 | GPL-3.0 | 稳定错误码契约；分层校验并在低层失败时截断级联；报告写 `parameters`/`features_overview{total,valid}` |
| [ISO 19157-3 DQM Register](https://github.com/ogcincubator/iso19157-3-dqm-register) | ~1 | 未确认 | 123 条度量的结构化字段；BM1–BM6 基本度量严格分型（指示量/错误率/计数不可混算） |
| [3d-tiles-validator](https://github.com/CesiumGS/3d-tiles-validator) | ~479 | Apache-2.0 | `ValidationIssue{type,path,severity,causes[]}`；检查范围是一等配置，未纳入范围≠通过 |
| [ETS OGC API - Features](https://github.com/opengeospatial/ets-ogcapi-features10) | ~17 | Apache-2.0 | `SkipException → SKIPPED`；conformance class 决定适用性，未声明即跳过 |
| [QGIS Geometry Checker](https://github.com/qgis/QGIS) | ~14.9k | GPL-2.0 | 错误对象 = 状态机 + 定位 + 量化值 + `involvedFeatures`；裂隙类错误无归属要素，须单独建度量 |
| [shapely](https://github.com/shapely/shapely) | ~4.5k | BSD-3 | `explain_validity` / `make_valid`：失效原因与修复建议 |
| [GDAL 3.12 `check-geometry`/`check-coverage`](https://github.com/OSGeo/gdal) | ~6.2k | MIT 系 | `--include-valid` 保输入/输出 1:1，可直接按要素算通过率；多处致错只报一个错误点 |
| [Great Expectations](https://github.com/great-expectations/great_expectations) | ~11.9k | Apache-2.0 | Validation Result 把规则失败与引擎异常分开；`result_format` 四级详略；`unexpected_percent` 要素级比率 |
| [dbt-core](https://github.com/dbt-labs/dbt-core) | ~14.2k | Apache-2.0 | 测试即「返回不想要行的 SQL」；`severity`/`error_if`/`warn_if` 三态与阈值 |
| [soda-core](https://github.com/sodadata/soda-core) | ~2.5k | Elastic-2.0 | check type 成对注册（YAML 解析 + 执行器）；仅借鉴模型，不引代码 |
| [GISQCWorkbench](https://github.com/1693938110/GISQCWorkbench) | ~0 | 无 | 国内同类典型流程：规则模板→执行→结果中心→报告；原型级，仅作流程参照 |

### 2.2 转换、CAD 与批量入库

| 项目 | Star | License | 可借鉴点 |
|---|---:|---|---|
| [GDAL/OGR](https://github.com/OSGeo/gdal) | ~6.2k | MIT 系 | `/vsizip` 零解压直读；`OpenFileGDB` 读写；`PG_USE_COPY=YES`；`SPATIAL_INDEX=NONE` 先灌后建 |
| [pyogrio](https://github.com/geopandas/pyogrio) | ~0.34k | MIT | Arrow 通道 + 分块读；官方给出读 5–100x / 写 5–20x（其自身基准，非我方实测） |
| [Fiona](https://github.com/Toblerity/Fiona) | ~1.3k | BSD-3 | 当前主力；逐要素流式，但仍是 Python 对象层 |
| [ezdxf](https://github.com/mozman/ezdxf) | ~1.5k | MIT | `iterdxf` 逐实体遍历 >5GB ASCII DXF；DWG 仅经用户自装 ODA |
| [LibreDWG](https://github.com/LibreDWG/libredwg) | ~1.7k | **GPL-3.0** | 全版本 DWG 读写的唯一开源选择；保持 `subprocess` 隔离，不做进程内链接 |
| [libdxfrw](https://github.com/LibreCAD/libdxfrw) | ~0.3k | GPL-2.0+ | DWG 读写备选 |
| [mdbtools](https://github.com/mdbtools/mdbtools) | ~1.2k | LGPL/GPL | `mdb-export` 流式 CSV；写入仍实验性 |
| [FlatGeobuf](https://github.com/flatgeobuf/flatgeobuf) | ~829 | BSD-2 | 流式 + Hilbert R-Tree；适合大图层交换（本地 fiona 驱动可读写） |
| [PMTiles](https://github.com/protomaps/PMTiles) | ~3.2k | BSD-3 | 单文件瓦片 + HTTP Range，静态托管即可；本地 fiona 驱动表无此项，需 GDAL CLI ≥3.8 |
| [PostGIS shp2pgsql](https://github.com/postgis/postgis) | ~2.3k | GPL-2.0 | dump(COPY) 格式远快于 INSERT |
| [DuckDB Spatial](https://github.com/duckdb/duckdb-spatial) | ~0.72k | MIT | `ST_Read`/`ST_AsMVT` 外存空间计算；暂不引入 |

### 2.3 架构、工程化与性能

| 项目 | Star | License | 可借鉴点 |
|---|---:|---|---|
| [full-stack-fastapi-template](https://github.com/fastapi/full-stack-fastapi-template) | ~46k | MIT | 极薄分层；OpenAPI → 前端 client；E2E + compose 分层 CI |
| [fastapi-best-practices](https://github.com/zhanymkanov/fastapi-best-practices) | ~18.3k | 未声明 | 按领域分目录；BackgroundTasks 不能替代任务队列 |
| [FastAPI Best Architecture](https://github.com/fastapi-practices/fastapi_best_architecture) | ~2.6k | MIT | 统一响应 + 全局异常 + trace_id；PG result backend；OTel Celery 埋点 |
| [FastAPI-boilerplate](https://github.com/benavlabs/FastAPI-boilerplate) | ~2.1k | MIT | 垂直切片；迁移本身的测试；testcontainers + markers |
| [pygeoapi](https://github.com/geopython/pygeoapi) | ~633 | MIT | `PLUGINS` + `load_plugin()`；作业是一等实体（wait / respond-async） |
| [GeoNode](https://github.com/GeoNode/geonode) | ~1.7k | GPL-2.0+ | handler 注册表 + `ExecutionRequest` 逐步状态 |
| [Martin](https://github.com/maplibre/martin) | ~4.1k | MIT/Apache | PostGIS 直出 MVT + 自动 TileJSON；SRID=0 会被跳过（我方可经函数源绕过） |
| [pg_tileserv](https://github.com/CrunchyData/pg_tileserv) | ~1.1k | Apache-2.0 | 函数图层参数化；近一年无提交，选型优先 Martin |
| [asyncpg](https://github.com/MagicStack/asyncpg) | ~8.1k | Apache-2.0 | `copy_records_to_table()` 二进制 COPY；已在依赖中 |
| [Celery](https://github.com/celery/celery) | ~29k | BSD-3 | chord/chunks；`autoretry_for` + 退避；`rate_limit` 是单 worker 级 |
| [testcontainers-python](https://github.com/testcontainers/testcontainers-python) | ~2.3k | Apache-2.0 | 真实 PostGIS 容器测试，替代本机固定库 |
| [Schemathesis](https://github.com/schemathesis/schemathesis) | ~3.8k | MIT | 从 OpenAPI 生成 property-based 契约测试 |
| [pg_partman](https://github.com/pgpartman/pg_partman) | ~2.9k | PostgreSQL | 分区生命周期自动化（我方已手工 LIST 分区，可保留自研） |
| [pgaudit](https://github.com/pgaudit/pgaudit) | ~1.7k | PostgreSQL | DB 层审计 |

---

## 3. 差距矩阵

| 维度 | 我们现状（本地实测） | 同类最佳实践 | 差距 |
|---|---|---|---|
| 规则模型 | 规则码 31010001–09 + T01–13，字符串散落 | ISO 19157-3 measureId/QC/BM/valueType/parameter/version；ETS 需求可追溯 | 高 |
| 结果模型 | pass/fail + 违规描述为主 | QGIS 状态机 + 定位 + value + involvedFeatures；3d-tiles causes 树；GE exception_info | 高 |
| 聚合口径 | 检查条目通过率；无结果 = 1.0 | BM2/BM6 要素级比率；val3dity 显式 total/valid；GDAL 1:1 | 高 |
| 未评价语义 | 不区分 SKIPPED / N/A / 执行异常 | SkipException→SKIPPED；dbt 三态；GE 异常分离 | 高 |
| 截断透明 | `LIMIT 1000`/`5000` 未标记，`failed_count` 当真实数 | 真计数 + `truncated` 标记 + 分级详略 | 高 |
| 批量入库 | 逐条 WKT + ORM + 每行 `ST_IsValid` + 8 索引同步维护 | staging + COPY/EWKB + 装载后建索引 | 高 |
| 大结果集下发 | 三表全量取回 → Python 排序 → 切片（伪分页） | SQL 分页 / keyset / MVT 视口瓦片 | 高 |
| 导出与变换 | 9 处逐要素 `ST_AsText` 查询；每要素新建 Transformer | 单条 SQL `ST_Transform` / 批量读 | 高 |
| 上传与解压 | 整包入内存（上限 500MB）+ 解压成员 bytes 常驻 | 流式落盘 + `/vsizip` 按需读 | 高 |
| 预览渲染 | Leaflet 1.9.4 + 全量 GeoJSON（≤2000/10000） | MapLibre + MVT；deck.gl 百万级 | 高 |
| 任务编排 | `acks_late` 已开但无幂等；batch 在 worker 内 `result.get(7200)` 阻塞 | 幂等守卫 + chord 回调 + 分队列 + 超时 | 高 |
| 错误契约 | ~180 处 `raise HTTPException`，`detail`/`message` 混用，无错误码/trace_id 回传 | 统一 envelope + 全局异常处理器 + trace_id | 高 |
| 测试策略 | `create_all` 建库；19 个迁移从未被测；148 端点无契约测试 | testcontainers + 迁移测试 + OpenAPI 契约测试 | 高 |
| 存储索引 | LIST 分区（领先）+ 8 索引/分区（3 个恒值无效） | 精简索引 + 装载后建 + ANALYZE | 中 |
| 可观测性 | HTTP 有 structlog/Prometheus；worker 非结构化；无业务指标 | 全链路 trace（W3C）+ 业务指标 + 慢查询统计 | 中 |
| 多租户 | 应用层 `api_key_id` 过滤 | RLS + FORCE RLS + 非 owner 角色 + 配额审计 | 中 |
| 离线交付 | Windows/Linux 脚本 + compose | 够用 | 低 |

---

## 4. 本地实测事实清单（证据优先）

| # | 事实 | 证据 | 来源 |
|---|---|---|---|
| V1 | 维度分 = 检查条目通过率；无结果返回 1.0 | `app/services/quality_checker.py:54-60` | 本地 |
| V2 | 结构类 A1/A2/A3 的 fail 分支未写 `failed_count`/`total_checked` | `app/services/quality/attribute_checker.py:258/296/317` | 本地 |
| V3 | 重叠类 `LIMIT 1000`，分子是要素对数、分母是要素数 | `app/services/topology_checker.py:541-571` | 本地 |
| V4 | 另有 `LIMIT 5000` 截断且未标记 | `app/services/topology_checker.py:784/812` | 本地 |
| V5 | 9 处逐要素 `ST_AsText` 查询 | `feature_store.py:415/464/509`、`spatial_query.py:51/85/128`、`topology_checker.py:409/773`、`transform_engine.py:504` | 本地（比报告的 3 处更多） |
| V6 | `max_entities` 声明后从未使用 | `app/services/cad_preview.py:16-17` | 本地 |
| V7 | 上传整包攒 `chunks` 再 `b"".join()` | `app/api/v1/data.py:253-262` | 本地 |
| V8 | 全仓无 `COPY`/`execute_values`，入库逐条 + `flush_every=1000` | `app/services/feature_store.py:172-232` | 本地 |
| V9 | 每个分区 8 个索引，其中 3 个在分区内取值恒定 | `app/models/spatial_feature.py:69/73/77/100-107` | 本地 |
| V10 | 每行 `CHECK (ST_IsValid)` | `app/models/spatial_feature.py:96/119/142` | 本地 |
| V11 | `/features` 全表取回后 Python 排序切片 | `app/services/feature_store.py:327-374` | 本地 |
| V12 | 质检在同步 POST handler 内执行 | `app/api/v1/quality.py:169` | 本地 |
| V13 | batch 在 worker 内阻塞 `result.get(timeout=7200)`，模块级 `create_engine` | `app/workers/batch_tasks.py:29/45-47` | 本地 |
| V14 | worker 日志用 stdlib logging，未走 `setup_logging()` | `tasks.py:32`、`batch_tasks.py:11`、`beat_schedule.py:16` | 本地 |
| V15 | 测试库硬编码 + `create_all`/`drop_all`，alembic 不参与 | `tests/conftest.py:22/47/50`；`alembic/versions` 已有 0013 | 本地 |
| V16 | 运行环境 fiona 1.10.1 / GDAL 3.9.1；FlatGeobuf/OpenFileGDB/GPKG 可读写；PMTiles 不在 fiona 驱动表 | `.venv` 实测 | 本地 |
| V17 | 已 LIST 分区（按 `stored_file_id`），删除走 DETACH+DROP | `app/services/feature_store.py:87-114`、`app/models/spatial_feature.py:48-55` | 本地（领先点） |
| V18 | 已 CI 三段（test/smoke/prod-config） | `.github/workflows/ci.yml` | 本地 |
| — | 修正：`data.py` 为 33 个 `def` + 19 路由，非 52；`HTTPException` 匹配 236 处（约 180 raise），非 209 | 本地复核 | 报告数字校准 |

---

## 5. 优化路线图（按 P0 → P2，均为增量兼容）

### P0-A｜落地质检口径 v3（正确性优先）

- **依据**: `docs/superpowers/specs/2026-11-10-quality-scoring-optimization-design.md`（状态：待批准）
- **外部佐证**: ISO 19157-3 BM 分型、ETS SKIPPED、QGIS 无归属要素错误、GDAL `--include-valid` 1:1 分母、GE 异常分离——均指向同一设计方向
- **做法**: 按既有设计 P0→P4 分层落地；`total_checked`/`denominator_scope`/`evaluated_status` 写入结果 JSON 与新增可空列；T06–T10 降为诊断项不计分；无结果/异常不得为 1.0
- **兼容**: 保留 `score_*` 原列；历史报告不重算；旧报告显示「口径未知」而非默认 v2
- **三处写分路径必须同时改**（spec 约束）：`quality.py:192-221`、`quality.py:316-336`、`data.py:2483-2508`
- **验收**: 契约测试 `tests/test_quality_checker_p6a.py:77-96` 只参数化不删除；任一界面同一报告同一总分
- **风险**: 前端需按 `scoring_profile` 选显示；三处漏改会导致新分数被标成 v2
- **工作量**: 中（设计已完成，主要是实现与回归）

### P0-B｜消除逐要素 N+1 与死代码（最快见效）

- **做法**: `feature_store.py:415/464/509`、`transform_engine.py:504` 改为单条 SQL；保留 `resolve_transform_crs` 为 CRS 唯一权威与未注册 SRID 的 Python 回退；启用 `CADPreviewGenerator.max_entities`
- **兼容**: 输出几何/SRID 与旧实现等价；不改接口
- **验收**: 新增 1 万/10 万要素基准脚本并入库为基线；现有测试全绿
- **风险**: 无效几何导致 `ST_Transform` 报错，需 `ST_IsValid` 过滤或 `ST_MakeValid`
- **工作量**: 小（0.5–1 人日）

### P0-C｜上传与解压去全内存

- **做法**: `data.py:253-262` 改为边写临时文件边算 sha256；`archive_extractor` 从「解压器」降为「索引器」，GDB/SHP 走 `/vsizip/` 按需读
- **兼容**: 外部 API 不变；rar 与中文名修复逻辑保留例外路径
- **验收**: 上传 500MB zip 进程 RSS 增量 < 50MB（目标值，需实测）
- **工作量**: 中

### P1-A｜`/features` 真分页（响应结构不变）

- **做法**: `query_features_by_file` 改 SQL 侧 `ORDER BY feature_index LIMIT/OFFSET`，`count(*)` 独立；去掉 Python 全表排序
- **验收**: 第 1 页延迟与总要素数无关
- **工作量**: 小

### P1-B｜拓扑真实计数 + bbox 预筛

- **做法**: `LIMIT 1000` 改 `LIMIT 1001` 判截断或并行 `COUNT(*)`；`failed_count` 用真实数；`denominator_scope=truncated`；显式 `a.geometry && b.geometry` 预筛；大面 `ST_Subdivide`
- **兼容**: 与 P0-A 联动；报告标注全量/采样口径
- **风险**: 用户可见违规数会变化（这是修复，不是回归）；块边界要素需重叠处理
- **工作量**: 中

### P1-C｜入库 staging + COPY + 索引精简

- **做法**: 新增 `write_features_copy()`，旧 `write_features_batch*` 保留 fallback；EWKB 写无索引 staging → `INSERT ... SELECT ST_GeomFromWKB` → 建索引 + `ANALYZE`；Alembic 删 3 个恒值索引
- **兼容**: 遵守 ADR-0002——事务边界仍在 API 层，服务内不 commit
- **验收**: 10 万点要素入库对比 ≥3x（目标，需实测）；新旧路径逐字段 diff 为空
- **工作量**: 中（3–5 人日 + 基准 1 人日）

### P1-D｜Celery 编排硬化

- **做法**: 条件 UPDATE 幂等守卫（`status IN ('pending','failed')`）；batch 改 `group | chord` 非阻塞；`task_routes` 三队列 + 超时；worker 调用 `setup_logging()`
- **兼容**: 新增 `attempt`/`last_error` 列，不改现有列；Redis result backend 保留
- **工作量**: 中

### P1-E｜契约网先行（不拆路由）

- **做法**: 新增 `tests/test_openapi_snapshot.py` + 迁移测试（`upgrade head` → `downgrade base` → `upgrade head`，并比对 metadata 与迁移后 schema）；标记 `unit/integration/slow`
- **重要**: 本项**不**包含路由拆分，见 §6 ADR-0001
- **工作量**: 中

### P2｜产品化与观测（按收益排序）

1. 加法新增 `GET /api/v1/tiles/{file_id}/{z}/{x}/{y}.pbf`（`ST_AsMVT`，因几何列无 SRID typmod 须走函数源）；前端按阈值切换，旧 GeoJSON 接口不变
2. 加法新增 FlatGeobuf 导出（本地 fiona 驱动已支持）
3. 统一错误 envelope：保留 `detail`，追加 `code`/`message`/`trace_id`/`errors[]`；先新增后收口
4. `pg_stat_statements` + `log_min_duration_statement=200ms` + 业务指标 `vcs_*`（job_id 不进 label）
5. RLS + 专用非 owner 角色 + 应用层审计表（**必须先解决 postgres 超级用户绕过 RLS 的问题**）

### 明确不建议做

| 不做 | 理由 |
|---|---|
| 现在机械拆分 `data.py` | ADR-0001 已因 98% 覆盖与测试先行无触发而暂缓；纯重构风险大于收益 |
| 换 Celery 为 Dramatiq/arq/Temporal | Dramatiq GPL-3.0；arq 半年无更新；Temporal 引入成本远高于画布改造 |
| 用 GDAL `CAD` 驱动替代 LibreDWG | libopencad 仅 R15 只读，覆盖度低于现状 |
| 自研 GDB 二进制解析 | OpenFileGDB 已读写齐全（本地 GDAL 3.9.1 可用） |
| 引入 titiler 做矢量预览 | 它解决栅格动态切片，与本痛点正交 |
| 双轨并存 `score_*` + `score_*_v2` | 已被 2026-11-10 方案的「路线二」否决 |

---

## 6. 与现有决策的关系

| 决策 | 本路线图的处理 |
|---|---|
| **ADR-0001** 路由拆分需测试先行 | **遵守**：`data.py` 覆盖已达 98%、P5 系列未触发拆分需求，本轮不提拆分；只补 OpenAPI 快照与迁移测试。若未来新增功能使文件超 1500 行或需 worker 独立部署，再重开该 ADR |
| **ADR-0002** 事务边界在 API 层 | **遵守**：COPY staging 不引入服务层 `db.commit()`，仍由端点统一提交 |
| **2026-11-10 评分口径 v3** | **采纳并作为 P0-A**：不另立双轨分数，不改权重，不重算历史报告，T06–T10 降诊断项 |
| 自定义地方坐标系链路（`custom_crs.py`） | **保护**：任何变换下推都必须保留假东/假北纠正与 SRID 注册，作为唯一权威入口 |

---

## 7. 反向优势（调优时不要丢）

1. **自定义地方坐标系**：假东/假北互换纠正 + SRID 注册 + pyproj/PostGIS 双端一致，同类项目少见
2. **坐标域校验**：±180/±90 越界告警 + inf/NaN 拦截 + 逐要素失败计数
3. **LIST 分区按数据源**：删除走 DETACH+DROP 秒级，优于多数同类项目的 `DELETE WHERE`
4. **压缩包安全**：zip-slip 过滤 + 大小限额 + 中文名 cp437→GBK 修复
5. **测试纵深**：P5 系列后服务层大面积 100% 覆盖，是后续改造的安全网

---

## 8. 度量与验收原则

- 仓库内**目前没有任何基准脚本**（全仓无 benchmark 配置），所有倍数均不可信
- P0-B 必须先交付基准脚本（1 万 / 10 万要素：入库、导出、分页、质检），把基线写进仓库
- 性能预算进 CI 门禁；`--cov-fail-under=25` 与注释声称的 98.40% 口径不一致，需统一测量口径后再谈覆盖率门禁
- 口径类改动以「同一报告在任一界面同一总分」为验收，不以性能数字为验收

---

## 9. 未确认项

- 生产镜像的 GDAL 版本（本地 `.venv` 为 3.9.1，Dockerfile 同时装系统 gdal-bin 与 pip fiona，两套并存）——需 `gdalinfo --version` 与 `fiona.__gdal_version__` 双查
- `/vsirar/`、`/vsi7z/` 在目标镜像是否启用（取决于编译选项）
- PMTiles 由 GDAL CLI 还是 pyogrio 提供（fiona 驱动表无此项）
- LibreDWG 0.13.3 对 R2018 高级对象的覆盖度
- ODA File Converter 的分发与商用条款（需法务）
- `pg_partman`、`pgaudit`、`Schemathesis` 是否引入（本轮只做参考，不引依赖）
