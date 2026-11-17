# N+1 基准测量（`scripts/bench_n1.py`）

> 用途：为 2026-11-17 的 N+1 批量化改造提供可重复的「改造前 / 改造后」量化对比。
> 结果文件：`docs/benchmarks/YYYY-MM-DD-n1.json`（`schema_version: 1`）。

## 1. 运行

```bash
# 全六场景（推荐，一次写完当天 JSON）
python scripts/bench_n1.py \
    --features 1000 \
    --scenario all \
    --db-url postgresql+asyncpg://postgres:postgres@localhost:5432/vcs_bench

# 只跑单场景（结果会合并进当天已有 JSON，不会覆盖其它场景）
python scripts/bench_n1.py \
    --features 10000 \
    --scenario transform \
    --db-url postgresql+asyncpg://postgres:postgres@localhost:5432/vcs_bench
```

| 参数 | 取值 | 说明 |
|------|------|------|
| `--features` | `1000` / `10000` / `100000`（默认 `1000`） | 每次测量的要素数量 |
| `--scenario` | `all` 或 `insert`/`export`/`page`/`quality`/`transform`/`repair`（默认 `all`） | 被测场景；`all` 跑全部六个 |
| `--db-url` | 必填，库名必须为 `vcs_bench` | 基准库 async 连接串；库名不符直接报错退出 |

脚本是**独立程序，不是 pytest 用例**，不需要测试夹具。运行依赖本机 PostgreSQL + PostGIS；
仅需要能连到维护库 `postgres`（用于建库）与目标库 `vcs_bench`。

## 2. `vcs_bench` 隔离说明

- 脚本只用 `--db-url` 自建 `AsyncEngine` / session factory，不引用项目全局会话工厂。
- `validate_target_db()` 强制 `--db-url` 的库名等于 `vcs_bench`，否则 `ValueError` 拒绝运行——
  从入口杜绝误写 `vcs` / `vcs_test` 等库。
- 建库（`CREATE DATABASE`）与 `CREATE EXTENSION postgis` 沿用 `scripts/create_test_db.py`
  的 admin-URL 派生思路，**幂等可重复执行**；只触及 `--db-url` 指定的库。
- 每个场景结束时清理种子数据（`cleanup`），不同运行之间互不污染。

## 3. 六场景含义

| 场景 | 被测热点 | 路径类型 | 说明 |
|------|----------|----------|------|
| `insert` | `feature_store.write_features_batch` | 写入 | 批量写入要素；每轮重灌干净数据，`commit` 计入耗时 |
| `export` | `feature_store.load_file_features_geojson` | 只读 | 全量导出 GeoJSON（本次 N+1 批量化热点之一）；只 seed 一次 |
| `page` | `feature_store.query_features_by_file` | 只读 | 分页预览查询（`offset=0, limit=2000`）；只 seed 一次 |
| `quality` | `quality_checker.run_quality_check` | 只读 | 无数据标准 → topology-only 路径（`no_standard: true`）；只 seed 一次 |
| `transform` | `transform_engine.transform_db_features` | 只读 | 只读批量坐标变换 EPSG:4326 → 4490（命中批量化热点，返回副本不写回）；CRS 解析在计时循环外 |
| `repair` | `feature_store.repair_features_by_file` | 写回 | 原地写回几何修复；每轮重灌干净数据，`commit` 计入耗时 |

每个场景重复 3 次（`runs_per_scenario`），取 `time.perf_counter()` 耗时的**中位数**；
准备/seed/CRS 解析时间不计入测量。

## 4. JSON 字段

```json
{
  "schema_version": 1,
  "created_at": "2026-11-17T11:10:36.383299+00:00",
  "date": "2026-11-17",
  "features": 1000,
  "runs_per_scenario": 3,
  "target_db": "vcs_bench",
  "scenarios": ["transform"],
  "env": { "python": "3.13.5", "pg": "...", "asyncpg": "0.31.0", "fiona": "1.10.1", "gdal": null, "os": "..." },
  "results": {
    "transform": {
      "features": 1000,
      "median_seconds": 0.049869,
      "runs": [0.068436, 0.049869, 0.024867],
      "no_standard": false
    }
  }
}
```

| 字段 | 含义 |
|------|------|
| `schema_version` | 结果结构版本（当前 `1`） |
| `created_at` / `date` | 生成时间（UTC ISO）/ 生成日期（决定文件名） |
| `features` | 本文件每场景的要素数量 |
| `runs_per_scenario` | 每场景重复次数（3） |
| `target_db` | 目标库名，恒为 `vcs_bench` |
| `scenarios` | **最近一次运行**选取的场景列表 |
| `env` | 运行环境快照（python / pg / asyncpg / fiona / gdal / os） |
| `results.<场景>.median_seconds` | 该场景中位数耗时（秒） |
| `results.<场景>.runs` | 该场景 3 次原始耗时（秒） |
| `results.<场景>.no_standard` | 是否未指定数据标准（仅 `quality` 为 `true`） |

> ⚠️ 注意 `scenarios` 字段只反映**最近一次** `--scenario` 的取值：单场景运行通过
> `_write_results` 把结果**合并**进当天已有文件的 `results`，但不会回写 `scenarios`。
> 因此对比时请以 `results` 的键为准，不要只看 `scenarios`。仓库入库的
> `2026-11-17-n1.json` 即由多次单场景运行合并而成：`results` 含全部六场景，
> 而 `scenarios` 保留最后一次运行时的 `["transform"]`。

## 5. 前后对比方法

1. 固定同一组 `--features`、`--scenario`、`env`（尤其 PostgreSQL/PostGIS 版本与机器负载）。
2. 改造前后各跑一次，分别落在不同日期的 JSON（或先备份旧文件）。
3. 逐场景比较 `results.<场景>.median_seconds`：
   - 下降 = 变快；同时看 `runs` 三次离散度，避免单次抖动误判。
   - N+1 批量化的预期收益随要素数增长而放大，建议同时跑 `1000` 与 `10000` 两档。
4. `insert` / `repair` 为写路径（含 `commit`），与只读路径不要横向比较，只做同场景前后对比。

最近一次入库结果：`docs/benchmarks/2026-11-17-n1.json`（1k 冒烟，六场景）。
